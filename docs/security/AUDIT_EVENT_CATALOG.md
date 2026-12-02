# Audit event catalog

The authoritative registry is `app/security/audit/schema.py`. The server supplies the UUID, UTC times, request correlation and effective actor. Case, organization, resource, revision and execution references are recorded only when applicable. Relevant operation codes are selected at server dispatch. Metadata accepts bounded counts, stable state codes, approved permission deltas and pseudonymous references. Free-form metadata is unsupported.

| Event | Severity and outcome | Audience and capture |
| --- | --- | --- |
| `authentication.session` | Info, success | Explicit security investigator. Account transaction for sign-in, issuance, expiry cleanup, logout and logout-all. |
| `authentication.denied` | Warning, denied | Explicit security investigator. Separate workspace observation for rejected or rate-limited sign-in with no guessed actor. |
| `administration.account` | Info, success | Explicit security investigator. Account transaction for creation, password change, role/status transition and registered permission deltas. |
| `administration.relationship` | Info, success | Operator stream. Owning workspace transaction for assignments, membership creation, VA scope and claimant or examiner bindings. |
| `authorization.denied`, `authorization.workspace` | Warning denial or info authorization | Security investigator. Separate deny observation or authorized workspace identity response. |
| `privacy.response_prepared`, `privacy.export_prepared` | Info, prepared | Case investigator for individually scoped records. Successful protected projection, download or operational report available for response. Aggregate events keep a scope digest, count and revision and are visible to an offline operator. |
| `privacy.denied` | Warning, denied | Security investigator when unscoped. Model input or output policy denial. |
| `document.changed`, `document.inspected`, `document.denied` | Info for committed or prepared, warning for denial | Case investigator sees scoped changes. Separate security investigation covers denials. Document metadata stays in its owning records. |
| `workflow.committed`, `scheduling.committed`, `clinical.committed`, `qa.committed` | Info, success | Case investigator. Existing workflow write, revision, idempotency and audit are committed together. Independent QA actions retain existing authority and checks. |
| `delivery.local_committed` | Info, success | Case investigator. Internal package, delivery and rework transactions. No external receipt assertion. |
| `workflow.denied` | Warning, denied | Security investigator. Classified command failure recorded separately. |
| `ai.observed`, `ai.denied` | Info observation or warning denial | Operator stream. Trusted execution stages, allowed destination class, fallback, policy and publication observations. No business approval inferred. |
| `database.failure`, `system.request_rejected` | Error or warning | Security investigator. Best-effort categorized request outcome outside a failed transaction. |
| `worker.job` | Info, observed | Operator stream. Lease claim and selected outcomes share the job transaction. Human initiator and executing worker differ. |
| `audit.search`, `audit.export` | Info, prepared | Security investigator for unscoped requests and offline operator for scoped requests. Required before returning results. |
| `audit.alert` | Warning, observed | Security investigator. Bounded local repeated-denial detection. |

Prohibited for all event types are medical narratives and values, names, email, SSNs, addresses, tokens, credentials, document bytes and filenames, provider URLs, serialized requests, AI prompts and output, and arbitrary exception strings.
