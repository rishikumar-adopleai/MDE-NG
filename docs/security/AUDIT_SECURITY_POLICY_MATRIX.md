# Audit security policy matrix

| Operation | Access or capture | Failure policy |
| --- | --- | --- |
| Account mutations and session issue/revocation | Existing account policy. Required append in the commissioned SQLite account transaction. | Roll back if the authoritative local ledger fails. Place the service in an operator-controlled containment state if emergency revocation cannot commit. |
| Workspace relationships, documents, scheduling and protected workflows | Existing role, scope, evidence, workflow and idempotency checks. Required append in the commissioned workspace transaction. | Roll back both the operation and its success event. Preserve denials separately when storage is available. |
| Case, source and workspace disclosure | Existing projection authorization. Required record of prepared response for covered routes. Routine polls with a protected scope record one bounded scope digest, count and revision per response. Empty workspace projections do not record medical disclosure. | Do not disclose covered protected responses if a commissioned audit append fails. Prepared response does not establish receipt or reading. |
| Security and account search | Primary Staff with explicit `audit:read:security`. Date and type restricted to supported streams and access purpose. | No authorized result without a committed investigation record. Admin, switched Admin, VA, and Claimant have no audit access through their role. |
| Clinical audit search | Primary Staff with `audit:read:clinical`, `clinical:read`, `case:read` and live ESR plus organization assignment. | Refuse unauthorized or nonexistent case through the same access response. |
| Investigation export | Holds current search permission and `audit:export`. Only JSON output, up to 100 events and 256 KiB. Fixed schema, private no-store, server filename and content digest. | Reject unauthorized scope, unregistered search metadata, or oversized response. |
| Integrity verification | Offline operator on a read-only copy. Compare the expected sequence and digest to independent evidence when available. | Report a fixed failure and retain the copy for investigation. No repair or hash replacement. |
| Alerts | 10 recorded authentication, authorization or AI denials in five minutes per workspace stream and rule. Deduplicate within the window. | No automatic lockout. Treat an alert as a triage signal. |
| Retention, disposal and checkpoints | Approved records, backup, legal-hold and hosting policies. | No automatic purge, overwrite or retention default. Separately authorize archival and storage access. |

Ledger enforcement in SQLite applies after explicit commissioning for existing stores. Existing unstamped development files remain legacy. New disposable databases are initialized with the ledger. The application audit API requires an available workspace ledger. PostgreSQL privileges and deployment prerequisites remain unverified.
