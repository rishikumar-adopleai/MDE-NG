# MDE-NG Security Layer 5

## Scope and starting point

December 1, 2026. Implementation started on `feature/ajay` at `b006e20` with uncommitted Layer 3, Layer 4 and session-timeout work. The four existing roles and six workflow stages remain in use. Verification used disposable synthetic SQLite databases and mocked provider requests.

The [data inventory](PII_DATA_INVENTORY.md) covers the workspace, accounts, evidence, background jobs, subprocesses, transport, reports and browser state. The [policy matrix](PRIVACY_POLICY_MATRIX.md) defines the approved fields and purposes. The main risks were overbroad projection of historical objects, unrestricted model context, browser responses racing revocation, and report downloads carrying fields beyond the operational purpose.

## Implemented controls

- Server-side projection follows the existing role, organization, ESR and resource authorization checks. Staff records have collection-specific field allowlists and selected nested allowlists. Unknown fields are classified confidential by default. Known government identifiers, birth dates, residential addresses and secrets are withheld. Direct contact details are available for the authorized scheduling function. VA, Claimant and Admin retain purpose-specific views.
- Structured omission and deterministic text redaction cover supported identifiers in authorized narratives, result objects, errors and filenames. Authoritative evidence and signed clinical records retain their stored values. Free text can contain indirect identifiers and remains confidential after redaction.
- Clinical and QA API replies, cached command values, work items and Intake error messages use the privacy boundary. Case search matches visible case identifiers and display names. Reports have fixed operational columns, row and byte limits, separate download authority and CSV formula neutralization. The ECR browser request uses the shared authenticated, CSRF-aware client and asks for one rework ESR.
- Both model transports require a live Staff grant, ESR and evidence authority, an approved purpose and an approved HTTPS origin. Local provider mode and synthetic or legacy-test evidence prohibit external disclosure. Per-purpose schemas cap inputs, remove unrelated fields, redact known identity markers and pseudonymize references. Output checks reject detected sensitive fields and text and recheck authority before accepting a reply. Only approved citation fields can resolve issued aliases. HTTP redirects and environment proxy discovery are disabled for the model client. LangChain and LangGraph invocation disables LangSmith tracing for sensitive state.
- API security events carry reason and correlation information. Browser-auth, server errors, worker failures and HTTP client logging avoid raw model responses and credentials. New document jobs resolve the subject from the authorized case at execution time. Existing persisted history requires a separate retention decision.
- The browser invalidates pending data responses when the observed projection shrinks or evidence becomes unavailable and remounts the affected workspace UI to clear cached panels and drafts. Existing session and workspace selection use the same request boundary. Only the workspace role selection is persisted in session storage.

## Layer 4 dependencies

The Intake inspection and metadata path now shares a 60-second budget, including parser subprocess timeouts and scanner socket calls. TIFF inspection rejects additional image directories ahead of decoding. Existing tests cover the development-only static PDF path and database-backed original evidence checks. Reinspection also invalidates derived Triage, Clinical and QA fields in affected workspace projections, including linked rework where visible. Signed records and immutable originals are retained. The existing development-only original download has its own case and document permission checks and returns exact bytes; its browser-visible contents are governed by the synthetic-only operating boundary.

The application still requires production scanner deployment, parser isolation at the hosting boundary, and approved retention and disposal rules. The timeout is cooperative for bounded in-process reads and decompression.

## Settings and rollout

| Setting | Default | Effect |
| --- | --- | --- |
| `PRIVACY_MODEL_ORIGINS` | `[]` | Validated list of exact HTTPS origins. An empty list blocks all external model disclosure |
| `PRIVACY_REPORT_MAX_ROWS` | `1000` | Limit on report rows across exported sections |
| `PRIVACY_REPORT_MAX_BYTES` | `1048576` | Limit on serialized report size |

Layer 5 uses the existing permission store and adds no migrations or database files to the project. Existing grants gain neither export nor external disclosure by default. A rollout can independently revoke either grant, clear the destination list and keep local provider mode. Revert Layer 5 source changes as a unit if a code rollback is required. Preserve Layer 4 migration `20261201_0004` and the account schema version 2. Do not downgrade live storage or delete retained evidence as part of a source rollback. Live migrations, backups, archival and disposal require separately authorized procedures. No new package installation is required. The tracing guard uses the LangSmith dependency already installed with the LangChain stack.

## Source changes

- Privacy policy and model/export rules live in `backend/app/security/privacy*.py`. The document deadline lives in `backend/app/security/documents/budget.py`. Existing authorization, exception handling, document access, storage, parsing and scanning modules enforce those controls.
- API changes target `cases.py`, `intake.py`, `reports.py` and `workspace.py`. Configuration lives in `core/config.py` and `.env.example`. The intake, triage, clinical and QA services use the new data boundaries.
- Browser changes cover `WorkspaceContext.tsx`, `workspaceApi.ts`, `OperationalReportExport.tsx` and `DeliveryPage.tsx`. Regression coverage lives in `backend/tests/security/test_layer5_privacy.py`.

## Verification

| Check | Before | After |
| --- | --- | --- |
| Backend unittest discovery | 137 passed | 153 passed, including 16 new privacy and document dependency tests |
| Frontend workspace, Intake, and Sites | 17, 6, and 5 passed | 17, 6, and 5 passed |
| TypeScript | Passed | Passed |
| Frontend production build | Passed | Passed with a large-chunk warning |
| Focused Ruff `E9,F63,F7,F82` | Existing passing baseline | Passed across all modified and new Python files |
| Broader Ruff profile | Outside the original focused baseline | Passed on all new Layer 5 Python modules and tests |
| Disposable SQLite migration | Existing workspace revision `20261201_0004` and accounts schema 2 | Upgrade, downgrade and re-upgrade passed; account schema version 2 verified |
| Disposable Chromium | Layer 4 evidence available | 16 checks passed across the four roles and six Staff routes, including development switching, masking, CSV, Intake preview, revocation and stale response rejection |

Mocked HTTP tests inspect the primary model request payload and confirm that synthetic names, SSNs, filenames, unrelated fields and direct references are absent. A permitted clinical finding remains. Other tests verify rejected output, authority revocation before accepting a result, unapproved destinations, local mode, redaction, Staff visibility, scheduling contact, export grants, spreadsheet formula handling and ECR scope. All model calls in verification used mocks or local mode.

Chromium used a live disposable backend and Vite proxy. The stale-response check captured an authorized CSV from the live API, delayed its delivery using browser interception, revoked the ESR grant, and verified that the client discarded the delayed response after polling the new scope. An independent request exercised the live export-permission denial after removing the interception. Browser storage contained no case data.

Run the backend checks from the repository root with local provider mode and disposable database paths.

```bash
layer5_test_dir=$(mktemp -d)
APP_ENV=dev INTAKE_PROVIDER=local DOCUMENT_SCANNER=disabled DOCUMENT_LEGACY_SYNTHETIC=false \
  DATABASE_URL="sqlite:///$layer5_test_dir/workspace.sqlite3" \
  AUTH_DATABASE_PATH="$layer5_test_dir/accounts.sqlite3" \
  PYTHONPATH=backend backend/venv/bin/python -m unittest discover -s backend/tests -v
```

From `frontend`, run `npm run test:workspace`, `npm run test:intake`, `npm run test:sites`, `npx tsc --noEmit` and `npm run build`.

## Engineering alignment and remaining risks

[Layer 6 verification](SECURITY_LAYER_06.md) adds constrained model execution, output and citation validation, and independently enforceable disablement. L5-R01 indirect identifiers, L5-R02 trusted subprocess aggregate access and L5-R04 provider tenant and contractual approval remain open.

- Field projection, least privilege and data-purpose restrictions align with OWASP API3 and NIST SP 800-53 AC-3, AC-6, PT-2 and PT-3. The data inventory follows the confidentiality approach of NIST SP 800-122. [OWASP API3](https://api-security.owasp.org/editions/2023/en/0xa3-broken-object-property-level-authorization/), [NIST SP 800-53](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final), [NIST SP 800-122](https://csrc.nist.gov/pubs/sp/800/122/final).
- Sanitized event content supports AU-3, OWASP logging guidance and mitigation of CWE-532. Audit storage protection and retention under AU-9 and SI-12 depend on hosting, records policy and privileged access controls. [OWASP Logging Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).
- The trusted Node workflow writer still receives aggregate state for cross-stage commands. It runs with a reduced environment and controlled output. True state isolation, cross-database revocation atomicity and uniform privacy event coverage remain open.
- Browser eviction follows successful polling or a session response. Offline or suspended tabs, downloaded files, screenshots and previously displayed data cannot be recalled. Infrastructure and reverse-proxy logs, backups, encrypted storage, key custody and sealed audit archives depend on deployment controls.
- Pseudonymization and pattern matching do not establish that text is de-identified. Tenant and contractual authorization, outbound network controls, data residency, approved processing terms, regulatory applicability, certified retention schedules and legal holds still require separate decisions. The synthetic-only operating restrictions remain active.

The verified scope is the synthetic development workspace. These results support application engineering review and carry no claim of HIPAA, Privacy Act, FISMA, VA or ATO compliance.
