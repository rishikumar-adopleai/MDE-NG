# Security control verification matrix

“Verified” identifies the listed evidence in this synthetic environment. A deployment configuration check and a live PostgreSQL test are different evidence. The earlier layer reports hold individual control definitions and their detailed tests.

| Layer | Controls and method | Result and limitation | Traceability |
| --- | --- | --- | --- |
| [1 — API](SECURITY_LAYER_01.md) | Regression tests exercise host and origin validation, cookie CSRF, request IDs, response headers, request ceilings, rate limits and sanitized failures. | Verified on local ASGI. Reverse proxy ingress, distributed quotas and hosted transport remain unverified. | ASVS request handling, NIST SC-5 and SC-8 |
| [2 — Authentication](SECURITY_LAYER_02.md) | Test session expiry, revocation, cookie handling, password changes, role assignment and JWT validation. Chromium exercised four sign-ins and portal logout. | Verified for current fixtures. Enterprise issuer, key management and hosting integration remain unverified. | ASVS authentication and session management, NIST IA-2, IA-5 and AC-12 |
| [3 — Authorization](SECURITY_LAYER_03.md) | Check verified identity, permission and ESR scope, VA organization, claimant binding, examiner identity and independent QA checks. Browser checked workspace selection and revocation. Report and ECR regressions check scope. | Verified in tested paths. Shared-field edge cases, observation delays and cross-store atomicity remain limited. | OWASP API1 and API5, CWE-862, NIST AC-3 and AC-6 |
| [4 — Documents](SECURITY_LAYER_04.md) | Restrict uploads by content, signature, archive and parser policy. Test scanner states, original integrity, authorized download and rejection. | Verified with fixtures. Deployed scanner and storage isolation require infrastructure evidence. | ASVS file handling, NIST SI-3 and SI-10 |
| [5 — Privacy](SECURITY_LAYER_05.md) | Test data projection, privacy minimization, model disclosure and sensitive field/log filtering. Inspect sanitized reports and synthetic evidence only. | Partial. Field-by-field deployment disclosures, protected storage and retention authority remain open. | ASVS data protection, NIST PT-2 and SI-12 |
| [6 — AI](SECURITY_LAYER_06.md) | Local or mocked provider exercises origin and authority checks, untrusted content handling, schema validation, stale jobs and gated publication. | Verified for existing regressions and selected disclosure decisions. Broader adversarial coverage and approved live provider controls remain open. | OWASP LLM01, LLM02 and LLM05, NIST AI RMF Map and Measure |
| [7 — Workflow](SECURITY_LAYER_07.md) | Command envelope and scope, bounded Node worker, state transitions, revision conflicts, attestation, QA independence, package completeness and simulated rework. | Test fixtures pass. Continuous examination, correction, recovery and complete race matrix remain open. | CWE-362 and CWE-841, NIST AC-5 and SI-10 |
| [8B — Database](SECURITY_LAYER_08B.md) | Test explicit schema upgrade, original-byte recovery, bounded pooling/retries, fencing, restore and authorized report reads. | SQLite and configuration checks pass. Two opt-in PostgreSQL suites skipped because no disposable environment was approved. | NIST CP-9, CP-10 and SI-7 |
| [9 — Audit](SECURITY_LAYER_09.md) | Verify commissioned ledger order, write failure rollback, privacy of fields, scoped query/export, integrity checking, restore and concurrency. Add prepared records for scoped portal, command and replay responses. | Verified for covered operations. Durable emission during outages, additional direct responses and external checkpoints remain open. | NIST AU-2, AU-3, AU-9 and AU-12 |
| [10 — Regression](SECURITY_LAYER_10.md) | Isolated test runner, scoped browser flows, advisory inventory, source and secret signature review, sanitized evidence. | Regression gates pass. Advisory, lifecycle and deployment limitations are recorded separately. | NIST SP 800-115 and SP 800-218 |

## Layer 3 baseline remediation follow-up

| Finding | Layer 10 disposition |
| --- | --- |
| F-01 Workspace disclosure | Role-specific case projection and scoped portal read verified. Complete shared-Veteran field analysis remains open. |
| F-02 Case and action authorization | Case grants, functional permissions and examiner binding covered by isolates. |
| F-03 AI context authorization | Partial. Existing scoped excerpts and tool coverage pass. Dedicated model fields and relationships need broader tests. |
| F-04 Worker authorization | Publication revalidation and stale lease fencing verified. A cross-store race remains possible. |
| F-05 Local mode and model destinations | Local and mocked paths exercised. Production endpoints and procurement approvals unverified. |
| F-06 Revocation around persistence | Repeat checks remain. Separate stores preclude a single atomic revocation and business-write guarantee. |
| F-07 QA independence | Actor binding and separate signer/reviewer controls covered. Complete historical and nested attribution unverified. |
| F-08 Intake duplicate disclosure | Case presentation remains scoped. Generic duplicate response may reveal existence. |
| F-09 Browser isolation | Workspace switch and permission revocation tested. Hidden tabs and delayed responses require additional evidence. |
| F-10 Command schemas | Typed command inputs, scope and output checks pass for registered commands. Coverage of all business input combinations stays partial. |
| F-11 Subprocess scope | Selected clinical and workspace projections and returned state checks exercised. Trusted engine receives an aggregate representation in selected paths. |
| F-12 Hosting transport and cookies | Application checks pass locally. Proxy header and cookie behavior at production ingress remains unverified. |
| F-13 Decision audit | Added three prepared disclosure paths. Full resource/field and delivery observation coverage remains partial. |
