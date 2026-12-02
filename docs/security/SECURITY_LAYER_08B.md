# Security Layer 8B · Database security and persistence integrity

## Executive summary

This change hardens database connections, relational organization ownership, document originals, worker job publication and recovery in the MDE-NG development application. The tested SQLite path preserves the four application roles, six workflow stages, existing persistence contracts and working databases. PostgreSQL migration and restriction mechanisms are prepared. PostgreSQL acceptance is pending execution against an approved disposable instance.

The work started from `feature/ajay` at `e37459d` on December 2, 2026. The pre-existing working-tree edit in `.gitignore` was kept outside the Layer 8B changes. The verified baseline was 185 backend tests and 28 frontend tests. All verification used synthetic data, temporary databases and local or mocked model execution.

## Findings and controls

| Area | Finding and response |
| --- | --- |
| Storage and aggregate exposure | Development has separate workspace and account SQLite databases. The workspace stores cross-case state in a JSON snapshot, with relational job, evidence, authorization and scheduling tables. API projections remain the boundary for aggregate reads. For selected single-ESR clinical commands, the Node worker receives only case-scoped records plus referenced roster entries. Result merging rejects collisions with hidden record IDs. Linked and global commands still have broader input. |
| Query boundaries | Request-facing lookups and report filters use SQLAlchemy expressions or in-process allowlists and filtering. Existing authorized report projections are retained. SQL in schema and operator tooling uses fixed repository-owned identifiers and parameterized values. One added regression stores a reference path containing SQL punctuation and verifies literal matching. |
| Connection security | Production requires a PostgreSQL host and certificate/hostname verification with `sslmode=verify-full`. The URL permits only the documented TLS parameters. Database URLs are hidden from settings representations and validation output. SQL execution details and parameters do not enter public database error responses. |
| Connection lifetime | Defaults are pool size 5, overflow 5, wait 5 seconds, recycle 900 seconds, PostgreSQL connect 5 seconds, statement 15 seconds, lock 3 seconds and idle transaction 30 seconds. Rollback on return, pre-ping and bounded wait are configured. SQLite foreign-key enforcement is enabled for application and migration connections. See the example environment for variable names. |
| Role separation and RLS | Repository bootstrap specifies separate migration owner, read-only runtime and evidence reader. Relational evidence RLS requires explicit transaction-local actor, organization and ESR plus live grant and membership. The current FastAPI runtime does not use the specialized reader. It cannot supply row-level isolation inside aggregate JSON. |
| Relational integrity | Migration `20261202_0005` refuses incompatible original schemas and existing organization inconsistencies or duplicate active grants. It enforces organization references and ESR/organization pairs with PostgreSQL foreign keys and equivalent SQLite triggers for those relationships. It protects original bytes and provenance across update/delete and prevents SQLite same-ID replacement. Scanner result metadata remains writable. |
| Clinical and delivery history | Existing Layer 7 revision binding, immutable approved history, evidence digest checks, QA independence and idempotency remain in place. Signed record histories remain governed by the application because those entries share the aggregate snapshot. Older evidence and approvals retain their historical limits. |
| Transactions and scheduling | Workspace compare-and-swap, scheduling constraints and coordinated mutations remain the existing transaction boundaries. PostgreSQL deadlock and serialization errors have bounded database-only retry support. The retry helper is for explicitly safe units that open and end their own transaction. Route-level automatic replay is deliberately avoided for operations involving external work. No PostgreSQL scheduling race has been verified. |
| Worker leases | Two job claimants can no longer both acquire a successful claim. On PostgreSQL the claim uses row locking with skip-locked semantics. On SQLite it uses a conditional update. An expired claim receives a new lease identifier when reclaimed. Intake, triage and QA check lease ownership before persistence and existing access checks govern result publication. Background QA closes its read scope before model execution. |
| Direct model work | Clinical DBQ review and direct QA release their read transaction before model execution. Provider guards open short fresh transactions for scope checks. Diagnostic upload still has pending evidence writes while local processing runs. This path requires further transaction separation if developed into a disclosure-capable production workflow. |
| Cross-store revocation | The existing current-session, case ownership and approval rechecks continue. The workspace and account databases still cannot share a commit. A revocation after the final check and before a workspace commit remains possible. No cross-store atomicity is claimed. |
| Recovery and diagnostics | The reset script requires an explicit disposable path beneath the system temporary directory. Quiesced synthetic backup verifies both generated copies, record counts, ownership references, evidence hashes and signed version references. Correlated error responses report sanitized categories. Current audit events are not a tamper-evident audit store and concurrent PostgreSQL sequence allocation is unverified. |

For data classes, object inventory, ownership, trust boundaries and the operating procedure, see [database inventory](DATABASE_INVENTORY.md), [threat model](DATABASE_THREAT_MODEL.md), [PostgreSQL target](POSTGRESQL_TARGET_ARCHITECTURE.md), [policy matrix](DATABASE_SECURITY_POLICY_MATRIX.md) and [migration and recovery](DATABASE_MIGRATION_AND_RECOVERY.md).

## Verification

| Check | Baseline | Layer 8B |
| --- | --- | --- |
| Backend unittest discovery against isolated SQLite | 185 passed | 195 passed in 181.678 seconds. Zero failures or errors. |
| Frontend workspace, intake and Sites suites | 17 + 6 + 5 passed | 17 + 6 + 5 passed |
| TypeScript and production build | Passed | Passed. Vite reported a bundle-size advisory. |
| Focused Ruff and whitespace | Existing-service baseline lint outside this scope | Configured Ruff rules for new Python, focused error and undefined-name rules for all edited Python, and `git diff --check` passed. |
| Chromium with disposable Vite, API and Staff session | Not run | Staff sign-in, authenticated rendering of all six stages, local Intake review and saved acceptance passed. No external model origin was enabled. |
| PostgreSQL actual server integration | No disposable target | One integration class skipped. No tests were executed against a PostgreSQL server. |

The new tests cover TLS configuration and secret sanitization, pool limits, rollback on pool return, bounded transient-error retry, competing leases, stale and duplicate publication, scoped subprocess input and result merge, safe bound reference lookup, supported and incompatible schema migrations, backup and restoration to separate paths. The SQLite source-only import dry run passed against a disposable workspace at revision `20261202_0005`. Existing suites exercise stage workflow, case projections, authorization, signed history, prior AI guards and delivery idempotency. They do not prove every possible interleaving of revocation or scheduling transactions.

An intermediate regression run set the global AI switch to false, which disabled seven existing mocked AI checks. The final run used local provider mode, an enabled application AI switch, empty external provider credentials and the existing mocks. All seven checks passed without changing their assertions.

The prepared PostgreSQL class requires explicit owner, runtime and evidence logins on a disposable TLS database. It checks the applied schema revision, TLS connections, restricted runtime privileges, evidence RLS scope and pool reset, original immutability, competing job claims, and concurrent reservation and confirmation of one slot. The installed client tooling is SQLAlchemy 2.1.9 and psycopg 3.3.9. Server version, effective privileges, PostgreSQL scheduling, recovery and RLS remain unverified. See the [PostgreSQL verification runbook](../../backend/scripts/postgresql/README.md).

Run the backend suite from the repository root with temporary SQLite locations:

```bash
layer8b_dir=$(mktemp -d)
APP_ENV=dev INTAKE_PROVIDER=local AI_ENABLED=true \
  AZURE_OPENAI_API_KEY='' SECONDARY_LLM_API_KEY='' PRIVACY_MODEL_ORIGINS='[]' \
  DOCUMENT_SCANNER=disabled DOCUMENT_LEGACY_SYNTHETIC=false \
  DATABASE_URL="sqlite:///$layer8b_dir/workspace.sqlite3" \
  AUTH_DATABASE_PATH="$layer8b_dir/accounts.sqlite3" PYTHONPATH=backend \
  backend/venv/bin/python -m unittest discover -s backend/tests -v
PYTHONPATH=backend backend/venv/bin/python -m unittest discover -s backend/tests/postgresql -v
```

From `frontend/`, run `npm run test:workspace`, `npm run test:intake`, `npm run test:sites`, `npx tsc --noEmit` and `npm run build`.

## Files and dependencies

- Application changes are in `backend/app/core/{config,database}.py`, `backend/app/main.py`, `backend/app/api/{auth,intake,workspace}.py`, `backend/app/security/errors.py`, `backend/app/security/documents/access.py` and `backend/app/services/{intake_store,qa_pipeline}.py`.
- New application modules are `backend/app/services/job_leases.py` and `backend/app/security/workflow/scope.py`.
- Migration, configuration and operations changes are in `backend/migrations/env.py`, `backend/migrations/versions/20261202_0005_persistence_integrity.py`, `backend/.env.example`, `backend/scripts/reset_data.py`, the new `backend/scripts/database_recovery.py` and `backend/scripts/postgresql/`.
- Tests are in `backend/tests/security/test_layer8b_database.py` and `backend/tests/postgresql/`. Six database security documents were added under `docs/security/`. No frontend source changes or application dependencies were introduced.

## Reassessed risks

| Finding | Status and next evidence needed |
| --- | --- |
| F-01 · Aggregate workspace | Open. Existing projection protects API recipients. Relational per-case storage and runtime read privileges must replace exposure of the complete snapshot to the application database reader. |
| F-06 · Revocation and persistence | Partially mitigated by fresh authorization checks and job fencing. Shared transaction work remains. |
| F-11 · Node aggregate disclosure | Partially mitigated for selected clinical commands. Broader commands and the trusted runner remain in scope for further narrowing. |
| L5-R02 · Trusted subprocess state | Partially mitigated by narrower command serialization. Broader command paths and process trust still apply. |
| L5-R03 · Cross-database revocation | Open. Requires an updated authorization storage and transaction strategy. |
| L5-R08 · At-rest and backup encryption | Open. TLS and restricted local copy permissions do not provide storage encryption or managed key custody. |
| Layer 7 · PostgreSQL transactions and scheduling | Pending actual PostgreSQL tests of reservation, confirmation, overlap, cancellation and coordinated booking. |
| Legacy clinical approval binding | Open for older records. New constraints do not retroactively attest legacy approvals, evidence links or signatures. |

Remaining platform dependencies include an isolated PostgreSQL instance, trusted server certificates, owner and restricted database credentials, an approved account migration, authorized encryption and backup storage, PostgreSQL recovery exercises and production authorization boundary validation. Application-level verification and PostgreSQL acceptance are reported separately. For rollback use the tested SQLite downgrade to `20261201_0004` on a restored copy or restore the verified matching pair. See [recovery instructions](DATABASE_MIGRATION_AND_RECOVERY.md).

Controls support traceability to NIST SP 800-53 AC-3 and AC-6 for access, SC-8 for transport, SI-10 for input, CP-9 and CP-10 for recovery, and AU-3 and AU-9 for audit readiness. The role and scoped-read design relates to OWASP API1 and API5, database resource limits to API4, and query binding to the OWASP SQL injection prevention guidance. [NIST SP 800-53 Rev. 5](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final) · [OWASP API Security Top 10](https://owasp.org/API-Security/editions/2023/en/0x11-t10/) · [OWASP SQL Injection Prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html)
