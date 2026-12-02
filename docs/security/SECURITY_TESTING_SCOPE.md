# Security testing scope

Assessment date December 2, 2026. This is an internal defensive assessment of MDE-NG in the existing feature/ajay checkout. Authorized targets were repository source, available dependency metadata, disposable SQLite account and workspace stores, and the loopback-only application using those stores. The npm advisory lookup submitted dependency metadata to the public npm registry. External providers were replaced with fixture responses or local mode. Browser accounts, clinical records and evidence were synthetic.

The supported regression commands, scoped access checks, normal fixture workflows, source review and read-only audit verification were in scope. Exploit development, offensive automation, public-host probing, destructive tests, production VA endpoints, real model disclosure and external load testing were excluded. The repository's supplied databases and credentials were outside the test boundary. No PostgreSQL server, cloud infrastructure or security tool was installed.

Sanitized evidence is stored under [Layer 10 evidence](evidence/layer10/). Reports use route templates and aggregate counts. Transient browser and backup artifacts stayed in owner-only temporary storage.
