# Production security readiness

**Decision — Not ready due to outstanding blockers.**

Synthetic tests verified implemented request controls, role boundaries, scoped evidence and reports, selected workflow invariants, transactional audit rollback and SQLite recovery. PostgreSQL, scanner availability, infrastructure identity, external model trust and release evidence remain separate acceptance gates.

| Blocker | Required evidence |
| --- | --- |
| Dependency advisory coverage | The patched npm lockfile returned zero findings. Python and container advisory results and verification against the deployed artifact remain required. |
| PostgreSQL | Approved disposable database with exercised migration, privilege separation, TLS, persistence constraints, concurrent writes, least-privilege audit roles, recovery and corruption-detection procedures. |
| Cryptographic dependency | Deferred Layer 8A design and successful control tests for protected storage, key lifecycle and externally anchored audit checkpoints. |
| Identity and hosting | Approved identity provider and role mapping, session policy, reverse proxy, production transport and operational controls. Vite developer middleware stays outside the production boundary. |
| Malware scanning | Deployed scanner with a verified health check, fault behavior, isolation and version management. |
| Workflow and audit | One continuous synthetic case is verified. Complete adverse-case lifecycle evidence, retain documented residual cross-database revocation risk and verify coverage of mandatory externalized disclosures. |
| Independent assessment | Authorized independent assessment with remediation retests and the applicable contractual security requirements from authoritative sources. |

VA contractual controls and official approvals were unavailable for this assessment. [Layer 10 findings](SECURITY_VULNERABILITY_REGISTER.md)
