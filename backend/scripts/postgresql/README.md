# PostgreSQL Layer 8B verification

Use a dedicated disposable PostgreSQL database and a TLS certificate trusted by the test runner. Its database name must start with `mde8b_test_`, and the test URL must point to loopback. The URL goes in the environment and is never printed.

Use an administrative connection for migration and role bootstrap. Execute `security_roles.sql` against the disposable database after the migration. Create ephemeral login roles through the platform’s approved credential mechanism and grant each login exactly one group role. The migration operator must own the schema and objects. The runtime and evidence reader must have no other memberships, schema ownership, administrative attributes, or inherited permissions. Revoke unnecessary database-level privileges separately, particularly TEMPORARY and CONNECT from PUBLIC on a dedicated deployment database, then grant CONNECT only to approved login roles.

`mde8b_runtime` retains read access to the aggregate required by the existing API. It has no evidence table access. `mde8b_document_reader` is a standalone relational evidence boundary for verification and future integration. It receives no write privileges. Context set with transaction-local `set_config(name, value, true)` comes from verified identity and scope in a future application integration. A client with arbitrary SQL access as the reader can set these GUCs. RLS is therefore an additional isolation layer for trusted runtime code.

The migration owner can bypass RLS to manage backups and migrations. FORCE RLS is deferred until a writer and restoration policy are approved. Do not apply the bootstrap to a shared schema. Its PUBLIC revocations affect all objects in the public schema. See [target architecture](../../../docs/security/POSTGRESQL_TARGET_ARCHITECTURE.md).

After applying Alembic revision `20261202_0005` and the role bootstrap, store the three TLS connection URLs in `MDE8B_POSTGRES_OWNER_URL`, `MDE8B_POSTGRES_RUNTIME_URL` and `MDE8B_POSTGRES_EVIDENCE_URL`. All three must target the same database using distinct PostgreSQL logins. Run the tests from the repository root:

```bash
MDE8B_POSTGRES_DISPOSABLE=true PYTHONPATH=backend \
  backend/venv/bin/python -m unittest discover -s backend/tests/postgresql -v
```

Tests write synthetic records under unique identifiers and leave them in the disposable database. Discard the test database after the rehearsal through its approved provisioning mechanism.
