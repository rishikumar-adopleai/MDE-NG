# Internal authorized application security assessment

On December 2, 2026, MDE-NG underwent an internal defensive assessment on a disposable synthetic fixture. Methods included source review, repository security regressions, controlled positive browser and API operations, scoped denied-access assertions, bounded local concurrency and read-only SQLite audit verification. Offensive exploitation and production endpoint testing were excluded.

Python 3.12.3, Node.js 26.13.1, npm 11.20.0, Git 2.43.0, Ruff 0.17.6, local Chromium and the public npm advisory registry supported the assessment. Dependency metadata was inventoried separately from advisory results. PostgreSQL and Python advisory scanning remain unverified. No independent assessment took place.

Three confirmed application findings were remediated. Settings representation previously included the JWT signing secret. Workspace command responses and scoped portals had separate audit recording gaps. Retests check settings output and successful disclosures, including replay, without adding request bodies or case contents to audit metadata.

The npm baseline reported five high and one moderate affected packages. Targeted compatible updates reduced the npm retest to zero findings. Incomplete audit coverage verification and environment-dependent production safeguards remain open. Historical credential pattern hits need ownership review. See the [finding register](SECURITY_VULNERABILITY_REGISTER.md), [test scope](SECURITY_TESTING_SCOPE.md) and [sanitized evidence](evidence/layer10/).
