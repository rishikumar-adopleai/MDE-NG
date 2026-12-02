# Security Layer 3 — Roles, permissions, and case access

Layer 3 extends the request protections and development session controls from [Layer 1](SECURITY_LAYER_01.md) and [Layer 2](SECURITY_LAYER_02.md). Legacy accounts used workflow stages as login roles. The current project uses the four roles approved in the implementation conversation. Intake, Medical Triage, Scheduling, Clinical Evaluation, Internal QA, and VA Delivery & Review remain workflow stages.

Closure review on December 1, 2026 covered `feature/ajay` at `b006e204fb80ca0596e8a6c0a7c9918fb5ccbe12` and the three backend corrections in the review working tree. The corrections are not part of that commit.

| Role | Server access | Scope required |
| --- | --- | --- |
| Staff | Assigned workflow operations and case records | Functional permission, active organization membership, and explicit ESR grant |
| VA | Oversight projection of case references and status | Active VA organization scope |
| Claimant | Own examination status and eligible confirmed or completed appointments | Verified binding to a Veteran record and the corresponding read permissions |
| Admin | Account lifecycle, permission management, assignment administration, and an optional development overview | Administrative permission for each operation. Staff access requires a separately granted workspace mode and the relevant Staff permissions and case assignments |

## Legacy accounts and staff permission bundles

Legacy Intake, Case Builder, Scheduler, Clinician, QA, and Delivery accounts migrate to Staff with their respective functional grants. Existing administrators remain Admin and receive administrative grants. New Staff accounts begin with no workflow grants. Controlled self-registration, when enabled by the existing development settings, also creates unassigned accounts. VA and Claimant accounts have limited read permissions and require a separate scope or identity binding.

| Legacy bundle | Main permission areas |
| --- | --- |
| Intake | Case creation, receipt, document upload and review, and intake validation |
| Case Builder | Evidence reading and triage preparation, editing, and approval |
| Scheduler | Appointment search, management, and confirmation |
| Clinician | Clinical reading, editing, attestation, and diagnostics |
| QA | Report and evidence reading, QA review, findings, and approval |
| Delivery | Package preparation, validation, and reconciliation |
| Admin | Account lifecycle, permission management, and assignment management |

The exact bundles, action grants, and stage permissions are in [roles.py](../../backend/app/security/roles.py). Account UUIDs, ESR IDs, Veteran IDs, and examiner IDs have distinct uses. Active Staff membership and ESR grants are checked together. An Admin can assign an individual existing development case using the scoped assignment API. Importing an ESR grants its creator access to that case as part of the same transaction.

For an existing synthetic case, create or select an approved development organization, set the Staff account's functional grants through `PUT /api/auth/accounts/{account_id}/permissions`, and assign the case through `PUT /api/auth/cases/{esr_id}/grant` with `accountId` and `organizationId`. The Admin's authenticated session and CSRF token are required. Add an examiner identity binding for Staff who need to edit or sign clinical reports.

## Enforcement inventory

### Development workspace switching

An explicitly enrolled development Admin can select Staff, VA, or Claimant from the Workspace selector. The browser stores the selection for the current tab and sends it as `X-MDE-Workspace`. The backend checks the selection against the authenticated account's current `workspace:switch:<role>` grants on each request. An unknown, ungranted, or duplicate selection header is rejected. The selected workspace receives the intersection of the account's permissions and the selected role's permitted set. The original account ID is retained for auditing and separation of duties. Admin endpoints require returning to Admin mode. Workspace-wide scheduling distance settings remain restricted to primary Staff accounts.

Workspace enrollment is a local operator action. Switch grants are outside the ordinary permission management API. Another authorized Admin can configure ESR grants, VA organization scope, and verified Claimant or examiner bindings for an enrolled account. Staff mode requires its own case access. VA and Claimant modes use the existing scoped views. A primary Staff account opens the contractor workspace directly. See [security.py](../../backend/app/core/security.py) and [roles.py](../../backend/app/security/roles.py).

| Surface | Enforcement |
| --- | --- |
| `GET /api/workspace` | Separate server projections for Staff, VA, and Claimant. Admin uses the authenticated account view |
| `GET /api/cases`, `GET /api/cases/{esr_id}`, and work item detail | Staff access with scoped collections, case grants, and functional checks on work item details |
| `POST /api/workspace/commands` | Action permission, known case resolution, case access, and authorization before idempotency replay |
| `/api/intake/*` | Intake permission plus the applicable create, upload, or review grant. Existing cases require case access |
| `/api/scheduling/match*` and `POST /api/triage/esrs/{id}/prepare` | Functional permission and case scope. Coordinated matches must reference requirements from the selected ESR |
| `/api/clinical/*` | Clinical permission and an active examiner roster binding matching the assigned examination |
| `POST /api/qa/reviews/{id}/audit` and QA commands | QA permission, case scope, and independence checks on approval and review operations |
| Delivery and rework commands | Delivery permission and case scope. Rework assessment and technical delivery also check access to the linked original ESR when present. The delivery rules check report revision integrity, restricted material, diagnostic readiness, and case closure as applicable |
| `POST /api/workspace/ai-review` | AI and stage grants with a projection limited to the requested case |
| `/api/auth/me`, `/api/auth/accounts/*`, `/api/auth/organizations`, and `/api/auth/cases/*` | Verified development session. Administration routes require the corresponding Admin grant |
| `GET /api/auth/workspace-overview` | Admin and `workspace:overview`. Returns aggregate counts for cases marked as development fixtures and open work by stage |

The Staff projection limits visible collections, case ownership, and sensitive fields by functional permission. An authorized ESR that shares a Veteran record with another ESR can receive that Veteran's ID, display name, and initials when the full record has no single authorized owner. This lets the queues and Dashboard show the stored claimant name above the ESR reference while keeping the projection scoped. The original SQLite records and ESR identifiers stay intact. VA and Claimant views use small field allowlists and exclude internal evidence, clinical drafts, and QA findings. See [authorization.py](../../backend/app/security/authorization.py).

Approval compares the verified QA actor and their examiner binding against signing attribution. Deterministic failures block QA approval. Human review findings can satisfy eligible review checks when the resolved finding matches the same check and signed revision. Sensitive saves recheck current Staff authority, and the command handler rejects subprocess changes to existing cases outside the command scope.

Creating a linked rework ESR assigns the new record to the original ESR's organization and grants access to the initiating Staff principal in the same transaction. Other Staff accounts still require grants. Stage 6 preserves its revision and evidence checks alongside the added delivery gates and database duplicate checks for applicable RAP and rework operations. See [workspace.py](../../backend/app/api/workspace.py) and [delivery_rules.py](../../backend/app/services/delivery_rules.py).

Document, triage, and QA jobs carry the initiating account and task permissions. Workers check the active account and case grant after claim and before result publication. The closure change adds a fresh job, lease, resource, and authority check immediately before each primary or fallback model POST, including retries. Policy denials stop retries and failover. The triage error path also checks authority before retrying or saving a failure result. The shared transport blocks all external model POSTs in local mode even if provider credentials are present. The workflow runner receives a limited environment.

Intake preview only presents duplicate ESR IDs and document metadata from assigned cases. Submission still uses the existing generic duplicate conflict message.

### Operational reports and exports

The development report API requires a verified Staff context, `case:read`, and the report's functional permission. Case reports use the authorized Staff projection. Examiner status only queries roster records linked to visible appointments or examinations. The Dashboard sends exports through the authenticated API client, including selected workspace context where applicable. CSV output escapes cells that could be interpreted as spreadsheet formulas.

| Route under `/api/reports` | Functional permission | Result |
| --- | --- | --- |
| `GET /daily-nightly-status` | `case:read` | Daily case status, JSON or CSV |
| `GET /monthly-reconciliation` | `delivery:reconcile` | Contention dispositions and open rework, JSON or CSV |
| `GET /monthly-status-travel` | `appointment:read` | Appointment and travel details, JSON or CSV |
| `GET /examiner-status` | `appointment:read` | Status of linked examiners, JSON or CSV |
| `GET /turnaround` | `delivery:prepare` | Scoped turnaround detail and metrics, JSON |
| `GET /ecr-reconsiderations` | `delivery:reconcile` | Records for authorized ESRs |
| `POST /ecr-reconsiderations` | `delivery:reconcile` | Records an ECR reconsideration on an assigned rework ESR after CSRF, case, and date checks |

The report router uses the existing request security middleware. Raw Uvicorn access logging remains disabled. See [reports.py](../../backend/app/api/reports.py).

## Migration and rollback

Use the existing configured accounts SQLite file. Account migration preserves account IDs, credentials, timestamps, and active state. It increments the authorization epoch and revokes legacy sessions. The configured development database was migrated in place from schema 1 to schema 2 with three records preserved. Existing users need to sign in again.

For another installation, stop writes and make a consistent backup of both configured databases. In the backend environment, run the following commands. The backup argument must name a new file in a protected location.

```bash
python -m app.provision_account --preview-migration
python -m app.provision_account --migrate --backup /path/to/protected/accounts-before-layer3.sqlite3
alembic upgrade 20261130_0003
```

The account command uses SQLite's backup API. Development also initializes missing workspace tables at startup. The Alembic revision creates the seven organization, case, and identity tables for managed workspace migrations. Existing ESRs remain unassigned until an administrator grants access. For rollback, stop writes, restore the matched pre-migration database backups and previous code, then require users to sign in again. A workspace-only downgrade to `20261123_0002` removes Layer 3 grants and bindings.

## Closure verification

The Layer 1 and 2 baseline reported 96 backend and 28 frontend tests. The verification commands are `PYTHONPATH=backend backend/venv/bin/python -m unittest discover -s backend/tests -v` from the repository root, plus `npm run test:workspace`, `npm run test:intake`, `npm run test:sites`, `tsc --noEmit`, and `npm run build` in the frontend. Workspace migration upgrade, downgrade, and re-upgrade passed on disposable SQLite. The live development API returned HTTP 200 for health and HTTP 401 for a signed-out workspace request after the account migration.

| Check | Evidence |
| --- | --- |
| Backend suite | All 119 existing tests passed before and after the closure corrections, with zero failures on the final working tree. The final run took 95.262 seconds using disposable SQLite and local provider mode |
| Frontend | 28 passed across the workspace, Intake, and Sites suites. `tsc --noEmit` and the production bundle build passed. Vite reported a chunk size advisory |
| Workspace switching | Unknown, duplicate, and unauthorized selections returned 403 in development. Staff and VA views held disjoint functional permissions and the original account UUID. Switched Staff could not use Admin endpoints. Synthetic production bearer requests retained the verified bearer role when a selection header was supplied, and production `/api/auth/me` returned 404 |
| ESR, examiner, and QA | Shared Veteran projection returned display identity while excluding the unrelated ESR and the fixture Veteran's other fields. A Staff principal without an examiner binding was denied. A switched actor could not QA their own signed report |
| Reporting and Intake | Scoped JSON and CSV contained only the assigned ESR. The CSV endpoint neutralized a synthetic formula, and serializer checks covered eight formula and control-character variants and four ordinary values. ECR create and list stayed within assigned cases, and an unassigned write returned 404. Intake preview withheld file metadata from the unassigned duplicate |
| Local models and jobs | All application model POST paths use the transport guard. Mocked primary and fallback checks sent zero requests in local mode or after job authority was withdrawn. Intake reached `blocked` without a model POST or workspace publication after mid-job revocation. Isolated SQLite checks also revoked a grant inside mocked Triage and QA pipelines. Triage success, Triage error, and QA all reached `blocked` without a result write or retry |
| Browser | Headless Chromium ran the production bundle against mocked API responses. A delayed Staff poll was held during a switch to Claimant and could not repopulate that view. A same-revision response removed the revoked case from the visible Staff Dashboard on the next successful poll. The local evidence directory `/tmp/mde-l3-closure.ZuRkok` contains the synthetic captures `staff-before-revocation.png`, `claimant-after-switch.png`, and `staff-after-revocation.png` |
| Migration and rollback | Disposable account SQLite passed the v1 preview, v1-to-v2 migration, legacy session invalidation, and restore from backup. Disposable workspace SQLite passed Alembic upgrade, downgrade to `20261123_0002`, and re-upgrade to `20261130_0003`. Working databases were not migrated or reset |
| Ruff | Ruff 0.17.6 checked 34 Python paths changed since baseline `4bf473a`, including the closure diff. The focused syntax and undefined-name checks (`E9,F63,F7,F82`) passed with zero findings. The configured profile reported 1,280 findings, including 1,042 line-length findings and 86 dependency-default findings |

### F-01 through F-13 remediation matrix

Layer 5 follow-up evidence is documented in [Security Layer 5](SECURITY_LAYER_05.md). F-03 adds per-purpose model inputs and live disclosure checks. F-05 adds explicit HTTPS origins on both transports and blocks ambient proxy use. F-09 adds browser response invalidation and cleared component state when the visible scope shrinks. F-11 remains open for the trusted Node mutation engine. F-13 adds privacy export and model denial events. Hosting controls, offline-tab revocation and uniform decision logging remain open.

[Layer 6 verification](SECURITY_LAYER_06.md) adds operation and evidence binding, leased worker and publication guards, equivalent provider limits and correlated AI events for F-03 through F-06 and F-13. F-10 gains strict AI request and output boundaries plus dedicated Intake review disposition. General command validation, cross-store revocation and aggregate Node state exposure under F-11 remain open.

Finding descriptions and original severity are in the [Layer 1 and 2 architecture baseline](SECURITY_ARCHITECTURE_BASELINE_L01_L02.md).

| Finding | Closure status | Evidence and remaining scope |
| --- | --- | --- |
| F-01 Workspace disclosure | Mitigated | Role projections, per-case reports, and command replay checks replace broad responses. Shared Veteran display fields were verified on isolated case scope |
| F-02 Case and action authorization | Mitigated | ESR grants and functional permissions govern Staff work. Examiner binding applies independently of workspace selection |
| F-03 AI context authorization | Partially mitigated | Generic reviews require case and stage permissions and receive a scoped projection. A complete audit of every field sent by the dedicated pipelines and their linked-case relationships remains open |
| F-04 Worker authorization | Mitigated with residual race | Current grants are checked after claim, before model POSTs, and before result publication. Isolated worker checks exercised revocation in Intake, Triage, and QA |
| F-05 Local mode and model destination | Partially mitigated | Local-mode denial is enforced at every model HTTP transport. Secondary provider destination policy and tenant approval remain open |
| F-06 Revocation around persistence | Partially mitigated | Sensitive saves and worker publication recheck authority. Account and workspace stores do not share an atomic revocation and write transaction |
| F-07 QA independence and attribution | Mitigated for sign-off, partial for history | Verified login and examiner identities protect QA approval, including across workspace modes. Historical and nested attribution has not been fully normalized |
| F-08 Intake duplicate disclosure | Mitigated for identifying metadata | Intake preview only reveals case and file metadata from assigned ESRs. A generic duplicate submission conflict can still indicate that a duplicate exists |
| F-09 Client data isolation | Partially mitigated | Chromium verified workspace switch isolation and visible case eviction after a successful poll. Revocation is not pushed to offline tabs or tabs with suspended polling |
| F-10 Command schemas | Partially mitigated | Permission registry, case resolution, and persistence checks exist. Action-specific schemas and parity across all command fields remain incomplete |
| F-11 Workflow subprocess boundary | Partially mitigated | Node receives an allowlisted environment and results are checked for unauthorized mutations to existing cases. Trusted workflow commands can still receive aggregate state |
| F-12 Deployment transport and cookies | Open deployment verification | Existing request protections remain in place. Production proxy topology and duplicate cookie behavior were not verified in this closure |
| F-13 Authorization decision audit | Partially mitigated | Correlated denials and selected case, job, and delivery audit events are present. A uniform policy decision record for all sensitive resources is not implemented |

### Remaining limits

VA and Claimant views cover oversight and own-status reads. Their release policies and integration contracts require product approval. Production bearer authentication grants no local case permissions to issuer subjects. Live identity mapping and production workflow writes remain unavailable. The checks above do not establish production readiness, federal compliance, or complete cross-database revocation atomicity. Browser tests used mocked API responses, and model results used synthetic fixtures or mocked transports.

The implementation is in the authorization and role modules, account service and provisioning CLI, workspace models and Alembic migration, authentication and workflow API routes, job and QA services, React identity context and navigation, and the backend security and stage regression tests.
