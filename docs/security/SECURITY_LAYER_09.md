# Security Layer 9 · Audit, accountability and monitoring

## Summary and baseline

The application now has separate append-only account and workspace ledgers for covered operations. Mandatory capture shares the owning transaction in a commissioned store. Bounded investigation, JSON export, local alerts and offline verification provide an independent path to inspect the resulting history.

Work began on December 2, 2026 from `feature/ajay` at `e37459d` with existing uncommitted Layer 8B, practice AI and QA alignment changes. Those changes and both working databases were preserved. The actual starting backend baseline passed 197 tests. The frontend workspace, Intake and Sites suites contained 28 tests. No additional application dependencies or primary roles were introduced.

## Architecture and scope

| Area | Implementation and remaining coverage |
| --- | --- |
| Existing event sources | Structured console diagnostics, snapshot activities, legacy `audit_events`, Stage 2 processing audits and worker status remain operational records. Earlier history is not reconstructed as authoritative events. See the [event inventory](AUDIT_EVENT_INVENTORY.md). |
| Event data | Versioned strict envelopes, allowlisted categories and outcomes, UTC times, random event IDs and server-only attribution. Events can carry role, original role, organization, ESR, resource, revision, request and execution references, state changes and registered permission deltas. Opaque hashes of deterministic IDs are pseudonyms. |
| Account and session | Transactional creation, successful login and session issuance, expiry cleanup, logout/all logout, password changes and role/status or permission changes. Failed and rate-limited login observations avoid recording an unverified user or guessed account. Not every unsuccessful identity-administration path has operation-specific metadata. |
| Authorization and administration | Workspace organization creation, ESR grants and revoke, Staff membership creation, VA scope, identity binds, and switched workspace identity response. Case denial resolves to separate durable observation where request metadata supports classification. Historical access is never inferred. |
| Medical access and document security | Case lists, case detail, workspace scope, work item views, verified original download, previews, intake publication, reinspection and covered reports. Prepared responses mean an authorized response was assembled. Transfer completion and user reading are outside this signal. Some derived projections inside write responses and fine-grained field disclosures still lack dedicated entries. |
| Scheduling, clinical, QA and delivery | The command's audit event, revision and idempotency record commit with workspace changes. Clinical draft operations and signed references, independent QA decisions with version links and internal delivery/rework retain their existing business gates. Direct clinical and QA routes also append. The ledger does not duplicate clinical values, individual QA rule results or manifests. |
| Models | Existing Layer 6 execution codes supply versioned observations of permitted requests, policy denial, fallback and validated output. Input and output data stay outside the ledger. Human acceptance has its own workflow transaction. The observation stream can degrade independently of the authorized operation. |
| Worker and database | Claims and selected terminal publications record the initiating account and executing service separately. Lease fencing remains in force. Classified database failure is separately observed. No application event claims visibility into privileged database commands, all lease conflicts or all operational job state changes. |
| Failure and commit semantics | Covered mandatory events fail safely with their business transaction in commissioned stores. Existing idempotency replay does not duplicate the command success. Scope and payloads are validated before durable capture. Observers use independent bounded transactions, fixed diagnostics and no retry fan-out when storage fails. No cross-database atomicity or separate audit delivery outbox is claimed. |
| Append-only and chain integrity | Schema `20261202_0006` adds event and head tables. SQLite rejects UPDATE, DELETE and same-key replacement. Row locking through the head update coordinates committed order. Canonical JSON is sorted, compact ASCII and excludes nonfinite numbers. SHA-256 binds envelope version, stream, sequence, predecessor and event. An unkeyed chain does not provide confidentiality, signatures or protection from a privileged writer with access to recompute the chain. |
| Audit authorization and export | Primary Staff alone can qualify with the scoped grants. Case investigations use current ESR and organization authorization. Security and account views restrict types. Exports require separate permission, fixed JSON content, bounds, a private response and an unsigned digest manifest. A case-scoped export cannot enumerate other records through paging. No frontend view was added because no authorized investigation surface exists in the current design. |
| Monitoring and retention | Three deterministic five-minute denial rules with one alert per active rule window. No automatic account disablement or disposal. Operational storage monitoring and approved records-management rules remain deployment responsibilities. No external SIEM destination is configured. |
| Migration and recovery | Explicit upgrade on disposable workspace and account copies. The v2 account schema version remains compatible. Empty workspace rollback is verified. Populated ledger downgrade refuses to remove records. The existing SQLite recovery utility verifies both commissioned audit streams after copy. PostgreSQL targets have prepared privilege and importer scripts. |

Existing unstamped development files remain uncommissioned until their approved migration. The running workspace was not switched, and past events are not backfilled. For a commissioned SQLite store, missing or invalid audit storage follows the required failure policy. See the [event catalog](AUDIT_EVENT_CATALOG.md), [policy matrix](AUDIT_SECURITY_POLICY_MATRIX.md), [threat model](AUDIT_THREAT_MODEL.md) and [operations runbook](AUDIT_OPERATIONS_RUNBOOK.md).

## Verification

| Check | Baseline | Post-change |
| --- | --- | --- |
| Backend SQLite regressions | 197 passed | 204 passed in 109.511 seconds, including seven new audit tests. |
| Frontend workbench, Intake, Sites, TypeScript, production build | 28 passed and build checks passed | 17 workspace, 6 Intake and 5 Sites tests passed. TypeScript and production build passed. Vite reported the existing bundle-size advisory. |
| Workspace and account migrations | Workspace head `20261202_0005`, account schema v2 | Workspace `0005 → 0006`, read-only verification, empty downgrade and re-upgrade passed. A populated ledger refused downgrade and remained verifiable. Account ledger commissioning passed on a disposable v2 copy. |
| Integrity and backup | No authoritative ledger | Focused tests exercise concurrent allocation, append-only guards, tamper and expected-head mismatch, and backup/restore. |
| Ruff and patch whitespace | — | Focused checks on all edited Python and the broader configured profile on new Layer 9 Python and tests passed. |
| PostgreSQL | No approved PostgreSQL target | Both opt-in classes skipped. No database privilege, lock or persistence result from PostgreSQL is claimed. |

Run `PYTHONPATH=backend backend/venv/bin/python -m unittest discover -s backend/tests -v` with the isolated settings documented in the [Layer 8B verification report](SECURITY_LAYER_08B.md). Use a new pair of temporary SQLite file paths and local provider mode with external credentials empty. For independent audit tests use `PYTHONPATH=backend:backend/tests backend/venv/bin/python -m unittest security.test_layer9_audit -v` with the same environment. The browser run uses an isolated local API and synthetic account and case fixtures. No external clinical data or model calls were used.

Chromium verified Staff sign-in, rejected case access, authorized original retrieval, audit search and export, scheduling and clinical draft commits, Admin audit denial, workspace switching and permission revocation. Both persisted ledgers in the final browser fixture were verified independently, with 40 workspace and nine account records. The largest canonical payload was 1,542 bytes. The clinical fixture also exercised the expected denial before its examiner was bound to an active synthetic roster record.

## Files and risk register

New implementation is under `backend/app/security/audit/`, `backend/app/api/audit.py`, workspace migration `20261202_0006_audit_ledger.py`, and the `audit_setup.py` and `audit_verify.py` operator scripts. Integrations touch the existing authentication, case, Intake, report, workspace, middleware, model privacy, AI, account, worker, recovery and role modules. PostgreSQL role and test preparation is under `backend/scripts/postgresql/` and `backend/tests/postgresql/`. SQLite tests are in `backend/tests/security/test_layer9_audit.py`.

| Finding | Status |
| --- | --- |
| F-13 authorization and security decision coverage | Partially mitigated. Scoped approved reads, explicit audit access and classified denials are durable. Some routes and domain-specific reasons still use only operational diagnostics. |
| L5-R07 privacy decision uniformity | Partially mitigated. Covered medical read and export preparation, document access and model rejection are auditable. Field-level and transport completion coverage remains uneven. |
| Layer 6 execution accountability | Partially mitigated. Sanitized execution observations can persist. Complete durable observation delivery during storage failure remains open. |
| Layer 7 workflow accountability | Improved through owning transactions and references. Legacy provenance and standalone events for every gate remain open. |
| Layer 8B concurrent sequence allocation | Verified for the new SQLite ledger. Existing legacy history retains its allocator. PostgreSQL verification is pending. |
| Layer 8B audit recovery | Verified for supported synthetic SQLite copies. Production recovery, off-host protection and reconciled restore points remain external dependencies. |
| Layer 8A checkpoints and key management | Open. A read-only independently supplied checkpoint comparison exists. Provisioning and retained checkpoints remain outside this layer. |
| Cross-store revocation and encrypted backup | Open. Separate stores have independent transactions and chains. Approved encryption, retention, access and operational recovery are required. |

## Standards traceability and acceptance

Engineering traceability covers AU-2 and AU-12 through the event catalog and capture, AU-3 and AU-8 through typed metadata and UTC, AU-5 through failure behavior, AU-6 and AU-7 through local alert and export workflows, AU-9 and SI-7 through append guards and verification, and AC-3, AC-5 and AC-6 through current investigation scope. AU-4 and AU-11 depend on approved capacity and retention. AU-10 remains open. Structured serialization and omission controls address relevant CWE-117, CWE-223 and CWE-532 risks. [NIST SP 800-53 Rev. 5](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final) · [OWASP Logging Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)

Deployment sign-off requires explicit commissioning, completion of the coverage gaps above, and actual PostgreSQL privilege, concurrency and recovery evidence where applicable.
