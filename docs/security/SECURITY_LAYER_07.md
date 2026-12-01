# MDE-NG Security Layer 7

December 1, 2026 · Development implementation on `feature/ajay`

## Summary and starting state

Layer 7 hardens the development workflow command boundary, scheduling transactions, clinical revision and evidence binding, independent QA, rework, and local delivery. It preserves Staff, Admin, VA, and Claimant as the four primary roles and uses the existing functional permissions, case grants, account bindings, and Stage 1–6 business services.

The starting commit was `0364158`. The working tree already had a local `.gitignore` change. Layer 7 did not edit that file or change the existing account or workspace databases. Verification used temporary SQLite databases, synthetic files, and local or mocked providers.

The [clinical workflow inventory](CLINICAL_WORKFLOW_INVENTORY.md), [threat model](CLINICAL_WORKFLOW_THREAT_MODEL.md), and [integrity policy matrix](WORKFLOW_INTEGRITY_POLICY_MATRIX.md) cover active and placeholder endpoints, transition ownership, approval dependencies, and permissible command writes.

## Implementation and confirmed defects

| Area | Confirmed issue or change | Result |
| --- | --- | --- |
| Command schema and scope | Positional commands previously inspected arbitrary strings in intent to derive a case. A free-text value could be treated as a target. Some unsupported actions were exposed in dispatch. | Typed schema for each registered command, strict nested objects and bounded inputs, type-specific case resolution, and same-case checks for compound operations. Removed unavailable direct reschedule dispatch. The existing cancel and new-hold flow remains available. |
| Intake and Triage | Identifiers in unrelated fields could participate in authorization. Slot release could revisit an earlier cancellation. | Intake keeps its acknowledgement, document and exception rules. Triage keeps existing dossier/evidence gates and supersession. Slot release applies only to a newly cancelled active booking and verifies its stored identity. |
| Scheduling | A supplied slot could be reserved using a different examiner, facility or interval. Offset-bearing timestamps were compared lexicographically. Repeated or mismatched releases could affect a newer booking. | Bind hold and confirmation to actual roster slot rows. Compare UTC intervals. Recheck eligibility at confirmation. Use conditional transitions and verify ownership on release. Reject cross-case coordinated holds and block scheduling cancellation of a signed examination. |
| Clinical protection and provenance | An identifier could link to an examination from another ESR. Editing and correction needed actor attribution and a pinned source revision. | Verify examination ownership and the assigned examiner. Record draft author or editor and parent revision. Document-derived drafts and human entries have separate provenance. AI suggestions do not create an attestation. |
| Attestation and locked versions | The report version identifier alone did not preserve report/evidence context. The rework assessor cloned a previous clinician attestation onto a new report. | Verify persisted revision, required fields, encounter and diagnostics before attestation. Store versioned canonical SHA-256 evidence binding and verified actor/examiner on the locked revision. The QA-first rework view now identifies a prior report reference. Clinical correction creates a new revision that must be explicitly attested. |
| QA and corrections | Some finding actions did not share the independence check, and a finding could remain actionable after its revision changed. | Apply independence checks to QA findings and dispositions. Verify QA review, finding, DBQ and current version relationships. An earlier finding can be resolved after resubmission only through an explicit matching correction. Retain a versioned QA approval history on newly approved reviews. |
| Approval dependencies | A queued QA worker could perform model work before checking that its expected revision still matched. | Recheck the revision, evidence digest, evidence access and clinical binding before worker execution and before result publication. Existing Layer 6 checks also enforce provider admission and publication. |
| Delivery and closure | Reliance on live QA/evidence dependencies must survive earlier preparation and subsequent changes. | New clinical attestations are verified at package validation, preparation, internal transmission, contention upload/RAP, and closure when the operation uses an approved report. Existing Stage 6 approval, manifest, reconciliation, and duplicate-operation rules apply. |
| Concurrency and replay | Idempotency lacked the evaluated revision and scoped permission context. The UI automatically rebased on 409. | Idempotency includes actor, effective role and grants, typed arguments, revision and case scope. The server commits a conditional snapshot update with domain effects. The browser refreshes without automatic retransmission and discards results after an identity transition. |
| Node subprocess | The prior boundary checked existing foreign records but not new records, some unrelated properties, or historical report mutation. | Per-command map and selected field/result allowlists, owner checks for creates/updates, immutable versions/history, and explicit linked rework constraints. The process enforces bounded input and output, captures only a bounded diagnostic sample, and retains the 30-second deadline and sanitized process environment. |
| Security events | A successful transition lacked a structured correlation record. | Commit events store request ID, verified opaque actor/case references, effective role, allowed action, and revisions. Denials integrate with the request security logger. These records omit command arguments and clinical content. |

## Compatibility, migration, and rollback

The Layer 7 metadata is additive within the existing workspace snapshot JSON. It includes `clinicalAttestation`, revision parent and provenance fields, rework references, and QA approval history. Layer 7 adds no SQL or account migration, dependency, or configuration flag. Existing workspace head stays `20261201_0004` and account schema stays version 2. SQLite upgrade to head, downgrade to `20261130_0003`, and re-upgrade passed on a disposable database. Account migration regressions ran in the backend suite.

Historical reports retain existing sign-off records. Layer 7 does not reconstruct missing actor or evidence metadata. Where a legacy report lacks the new binding, the existing exact-version QA and delivery checks still apply. Old assessor-created rework clones with a recognized inherited sign-off require a fresh clinician attestation for downstream use. Old command fingerprints conflict upon reuse because the original revision and effective role cannot be proven.

For upgrade or rollback, stop backend writes and take protected SQLite backups using the SQLite backup API for the configured workspace and account databases. Preserve a matching copy of the source. Deploy or roll back the Layer 7 source as a unit and rebuild the frontend. The existing schema remains compatible, and additive metadata should remain stored. Restore a database backup only as an authorized recovery step after reconciling newer records. Downgrading the earlier Layer 4 schema removes its document-original table and is unnecessary for a Layer 7 rollback.

## Verification evidence

| Check | Starting baseline | Layer 7 |
| --- | --- | --- |
| Full backend regression suite | 173 passed | 181 passed, including the 173 existing tests |
| Focused Layer 7 suite | — | 8 passed, including the real Node clinical API exercise |
| Frontend workspace | 17 passed | 17 passed |
| Frontend Intake | 6 passed | 6 passed |
| Sites worker | 5 passed | 5 passed |
| TypeScript | Passed | Passed |
| Production frontend build | Passed | Passed with the existing Vite bundle-size advisory |
| Focused Ruff | — | E9, F63, F7 and F82 passed on every modified/new Python file |
| Configured Ruff on new Python code and tests | — | Passed |
| Disposable workspace migration | — | Upgrade, downgrade and re-upgrade passed |

| Scenario | Actual verification |
| --- | --- |
| Standard examination | Existing backend Intake, Triage, Stage 3 booking and confirmation, Clinical, QA and Stage 6 cases, plus frontend package and workflow regressions. Chromium opened each stage against the disposable backend. Verification used separate tests across stage boundaries. |
| Clinical correction | Real HTTP and Node execution covered draft save, explicit attestation, idempotent sign replay, stale rejection, independent QA finding and correction request, new revision ancestry, second attestation, and linked finding disposition. Existing frontend tests exercised subsequent QA reapproval and package eligibility. |
| Evidence changed | Real Node signed a synthetic report. Changing its pinned hash blocked reuse while preserving the signed version. Existing document regressions exercised original integrity and revocation. |
| Concurrent operations | Two SQLite sessions attempted the same snapshot revision. Exactly one write committed. Existing Stage 3 tests verify duplicate requirements, overlap and coordinated cancellation. Chromium confirmed that a live 409 refreshed without a repeated POST. |
| AI unavailable | Chromium verified `aiEnabled: false` and opened all six stages. Backend and frontend regressions retain deterministic validation, independent approval, and manual fallback. External calls in tests used mocked transports. |

To reproduce backend verification from the repository root:

```bash
layer7_test_dir=$(mktemp -d)
APP_ENV=dev INTAKE_PROVIDER=local DOCUMENT_SCANNER=disabled \
  DOCUMENT_LEGACY_SYNTHETIC=false \
  DATABASE_URL="sqlite:///$layer7_test_dir/workspace.sqlite3" \
  AUTH_DATABASE_PATH="$layer7_test_dir/accounts.sqlite3" PYTHONPATH=backend \
  backend/venv/bin/python -m unittest discover -s backend/tests -v
```

Run `npm run test:workspace`, `npm run test:intake`, `npm run test:sites`, `npx tsc --noEmit` using the installed TypeScript, and `npm run build` from `frontend`. For a browser run, start Vite against a disposable development backend, use an explicitly trusted frontend origin and synthetic Staff fixture account, set `INTAKE_PROVIDER=local` and `AI_ENABLED=false`, open six stage deep links, and verify that a concurrent revision conflict sends one command and refreshes the view.

## Security risk register and acceptance

| Finding | Current disposition |
| --- | --- |
| F-06 Revocation and persistence race | Workspace CAS, booking writes and command replay are covered. Cross-store permission revocation atomicity remains open. |
| F-07 QA independence and attribution | The review, finding, correction and approval boundary now enforce independence and new approval history. Legacy attribution gaps remain historical. |
| F-10 Command schema enforcement | Explicit strict schemas cover the registered development dispatcher. Existing dedicated endpoint contracts remain separately governed. |
| F-11 Node subprocess exposure | Command-specific write sets and bounded process I/O mitigate improper persistence. The shared snapshot and OS-level process isolation remain open concerns. |
| F-13 Authorization decision events | Correlated command commits and workflow-denial metadata improve coverage. Full event-specific audit history across every service and tamper-evident retention remain open. |
| L4-R07 Stale derived evidence | New sign-offs and downstream QA/delivery gates revalidate evidence. Existing case-wide inspection can hold other actions on the same ESR pending remediation. Some legacy artifacts lack a clinical binding. |
| Layer 6 grounding and approval | Mandatory human attestation and QA remain enforced. Semantic clinical grounding, model output quality, and authoritative contract validation remain independent requirements. |

Development acceptance evidence covers the implemented controls. A single browser case was not driven through every lifecycle mutation, and PostgreSQL concurrency and live VA integrations were not exercised. Clinical attestations here are local workflow records. The approved VA RFP, ExamManagement IEPD and DBQ-CMT IEPD were unavailable for independent contract validation. The [threat model](CLINICAL_WORKFLOW_THREAT_MODEL.md) links the MITRE CWE and OWASP engineering references.

## Changed files

- New workflow policy modules in `backend/app/security/workflow/` cover command schemas, clinical bindings, runner write validation and process I/O.
- Backend integration covers `app/api/workspace.py`, `app/security/authorization.py`, `app/security/middleware.py`, and the Intake, QA, Scheduling and workspace services.
- Frontend integration covers `server/workspace.mjs`, the workspace context, shared models and workflow service, and the QA page.
- Regression additions are in `backend/tests/security/test_layer7_workflow.py` and `backend/tests/security/test_request_security.py`. The four Layer 7 documents are under `docs/security/`.
