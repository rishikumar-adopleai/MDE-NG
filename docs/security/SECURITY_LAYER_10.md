# MDE-NG Security Layer 10

Assessment date **December 2, 2026**. Starting branch `feature/ajay`, commit `e37459d`, with existing uncommitted Layers 8B and 9 and other feature work. The baseline was the current working tree before the Layer 10 changes.

**Application decision — Conditionally accepted for synthetic development.** A continuous live case closed with AI disabled. Broader adverse lifecycle, concurrency and scan evidence remain open. **Production decision — Not ready due to outstanding blockers.** See the [production assessment](PRODUCTION_SECURITY_READINESS.md).

## Scope and methods

The assessment combined existing regression tests, additional defensive integration tests, source review, sealed temporary SQLite fixtures, a four-role Chromium run, targeted package advisory checks, bounded polling, and read-only verification of both commissioned audit chains. See the [authorized scope](SECURITY_TESTING_SCOPE.md), [active endpoints and boundaries](APPLICATION_ATTACK_SURFACE.md), and [internal security assessment](PENETRATION_TEST_REPORT.md).

## Baseline and retest

| Gate | Baseline | Retest |
| --- | --- | --- |
| Python backend | 204 passed | 208 passed, including four new tests |
| Workspace frontend | 17 passed | 17 passed |
| Intake frontend | 6 passed | 6 passed |
| Sites frontend | 5 passed | 5 passed |
| TypeScript and production build | Passed | Passed |
| Focused Ruff and Git whitespace | — | Passed |
| PostgreSQL suites | — | Two suites skipped, no approved disposable environment |

An initial run of the new runner applied a development origin to production settings fixtures. Removing that runner override restored the fixtures' intended environment-specific defaults, and the full retest passed. See [sanitized gate results](evidence/layer10/regression-results.json).

## Static, dependency and secret checks

Ruff 0.17.6 executed the focused correctness rules and a separate security ruleset over backend application, scripts and migrations. The security ruleset reported 26 candidate signals in the baseline, including three XML parser flags, 12 SQL-construction flags, three subprocess flags, three hardcoded-secret heuristics, two SHA-1 flags and three exception handling flags. Reviewed flags and residual risks are in the [vulnerability register](SECURITY_VULNERABILITY_REGISTER.md). Broader SAST tools and Python vulnerability advisory tooling were unavailable. The installed Python dependency consistency check passed.

The dependency inventory records 77 installed Python distributions, 140 baseline Node lock entries, and two base image references. npm 11.20.0 reported five high and one moderate affected packages in the baseline. The Vite patch update and five compatible transitive fixes reduced the advisory retest to zero findings. A clean disposable install passed the 28 frontend tests, TypeScript and production build. No dependencies were added and no image scan was available. [Advisory evidence](evidence/layer10/npm-advisory-summary.json) · [Baseline dependency inventory](evidence/layer10/dependency-inventory.json)

Sanitized working-tree and Git-history signatures were reviewed with a bounded tag-free text scan. A working-tree match was synthetic test data. Eight historical blob matches require ownership and provenance review. No secret values were recorded, and historical validity was outside the test boundary. [Sanitized secret results](evidence/layer10/secret-scan-summary.json)

## Layers and remediation

Layers 1 through 9, the F-01 to F-13 baseline findings, methods, remaining limitations and control mapping are in the [verification matrix](SECURITY_CONTROL_VERIFICATION_MATRIX.md). The three directly remediated findings were signing-secret visibility in settings representation, missing prepared disclosure events in generic command responses and replay, and incorrect audit triggering on VA and Claimant portal response shapes. Verified application scope was preserved for all of these changes.

| File | Change |
| --- | --- |
| `backend/app/core/config.py` | Exclude JWT signing secret from settings representations. |
| `backend/app/api/workspace.py` and `backend/app/security/audit/capture.py` | Derive disclosure audit scope from the returned projection. Write command disclosure events in the workflow transaction and replay events before returning data. |
| `backend/tests/security/test_layer10_verification.py` | Test settings representation, runner isolation, command response and replay audit, and both scoped portal disclosures. |
| `backend/scripts/security_verify.py` | Run fixed local checks with temporary SQLite paths, sanitized gate output and no inherited provider credentials. |
| `frontend/package.json` and `frontend/package-lock.json` | Apply the tested compatible updates for the npm advisory findings. |
| `docs/security/` and `docs/security/evidence/layer10/` | Nine reports and sanitized evidence from the Layer 10 assessment. |

## Workflows, persistence and recovery

The live Chromium exercise covered four role sign-ins, scoped portals, authorized document download, committed scheduling and clinical draft, audit query and export, a development workspace switch and permission revocation. A separate live API exercise closed one fresh synthetic case from upload through reconciliation with AI disabled, including examiner attestation and independent QA approval. The evidence records the exact signed revision, linked source, delivery package and 29 case-associated audit events. Full live correction, evidence revocation and multi-examination scenarios remain open. [Browser and workflow results](END_TO_END_SECURITY_VALIDATION.md)

SQLite regression coverage verified concurrent audit ordering, single-winner workspace revisions, worker lease fencing, incompatible migration rollback, restore, audit tamper detection and permission/workflow rollback after ledger write failure. Browser-fixture audit commissioning was verified read-only for both streams. The checks verified 13 account and 26 workspace entries. Independently anchored checkpoint integrity, real PostgreSQL migration and concurrency, and complete revocation-to-publication atomicity remain open. [Migration and recovery](DATABASE_MIGRATION_AND_RECOVERY.md) · [Audit operations](AUDIT_OPERATIONS_RUNBOOK.md)

The bounded polling sample verified 36 disclosures and measured a p95 of 104 ms sequentially and 222 ms with three concurrent clients. The repeated full projection is a storage and throughput concern. Current disclosure auditing remains enabled. [Performance assessment](SECURITY_PERFORMANCE_ASSESSMENT.md)

## Reproduce the defensive regression gates

From the project root, use the existing Python virtual environment and frontend dependencies matching the updated lockfile. Use `npm ci` from `frontend/` to refresh a prior install.

```bash
backend/venv/bin/python backend/scripts/security_verify.py
```

The script creates owner-only temporary databases, sets local model mode, suppresses inherited credentials, runs the fixed backend and frontend gates, and prints sanitized results. Add `--backend-only` for the Python tests and available lint checks. Ruff must already be available on PATH. The PostgreSQL suites use a separate explicitly approved environment described in the [Layer 8B report](SECURITY_LAYER_08B.md).

## Standards traceability

The matrix maps observed controls to ASVS 5.0, the API Security Top 10 (2023), the GenAI LLM Top 10 (2026), NIST SP 800-53 and 800-53A Rev. 5 (release 5.2.0), AI RMF 1.0, and MITRE CWE. Methods reference SP 800-115, SSDF 1.1, and WSTG 4.2. [OWASP ASVS](https://asvs.owasp.org/) · [OWASP API Top 10](https://owasp.org/API-Security/editions/2023/en/0x11-t10/) · [OWASP LLM Top 10](https://owasp.github.io/www-project-top-10-for-large-language-model-applications/) · [NIST reference catalog](https://csrc.nist.gov/projects/cprt/catalog) · [MITRE CWE](https://cwe.mitre.org/) · [NIST SP 800-115](https://csrc.nist.gov/pubs/sp/800/115/final) · [NIST SSDF](https://csrc.nist.gov/pubs/sp/800/218/final) · [OWASP WSTG](https://wstg.owasp.org/)

Agentic guidance informs review of untrusted evidence, scoped model authority and human approval. Full tactic-level mapping and applicable VA contract control verification remain open. The evidence supports only the scoped synthetic-development decision. [OWASP Agentic Applications Top 10, 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/) · [MITRE ATLAS living knowledge base](https://atlas.mitre.org/)
