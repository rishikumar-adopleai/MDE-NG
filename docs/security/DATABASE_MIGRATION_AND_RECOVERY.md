# Database migration and recovery

## Preflight and synthetic rehearsal

Record the code revision, Alembic revision, approved runtime and migration identities, required files, and both database locations. Stop workspace writes, intake and QA workers, and account changes before cross-store backup. Verify the files are the intended isolated synthetic pair. Keep account data with the corresponding workspace backup because numeric or opaque identities can appear in both stores.

Run the following from the project root against disposable databases:

```bash
PYTHONPATH=backend backend/venv/bin/python -m scripts.database_recovery \
  "$synthetic_workspace" "$synthetic_accounts" --quiesced-synthetic
PYTHONPATH=backend backend/venv/bin/python -m scripts.database_recovery \
  "$synthetic_workspace" "$synthetic_accounts" --quiesced-synthetic \
  --destination "$new_synthetic_backup_directory"
```

The command checks SQLite integrity and foreign keys, original evidence byte counts, digests and scope, signed references and full logical equality after copying. It refuses missing sources and existing destination directories. Quiescence is an operator precondition. Separate SQLite database backups do not constitute a shared transaction. Keep reports in protected storage. The SQLite copies are not encrypted by this utility.

Apply Alembic through the backend configuration pointed at the disposable workspace. Run `alembic current` before changing the revision. Upgrade first on a restored copy. Revision `20261202_0005` validates the original evidence schema, organization and ESR ownership consistency, and duplicate active memberships and grants. Reconcile a failed check against the authoritative source with reviewed, backed-up instructions. Avoid rewriting signed evidence to make it pass.

## PostgreSQL rehearsal and cutover

Provision a dedicated empty PostgreSQL database with a trusted TLS chain and separate migration and reader logins. Follow the [disposable PostgreSQL runbook](../../backend/scripts/postgresql/README.md). Use a migration identity for schema setup, source import and privilege bootstrap. Run the workspace import without `--execute` first to validate the SQLite source. Set `MDE8B_POSTGRES_OWNER_URL` to a certificate-verified loopback test database named `mde8b_test_*` when rehearsing. Re-run with `--execute` only after reviewing preflight results.

```bash
PYTHONPATH=backend backend/venv/bin/python -m scripts.postgresql.import_workspace \
  "$synthetic_workspace" --quiesced-synthetic
PYTHONPATH=backend backend/venv/bin/python -m scripts.postgresql.import_workspace \
  "$synthetic_workspace" --quiesced-synthetic --execute
```

The importer uses a single target transaction and verifies imported row counts. Its trusted synthetic source may contain opaque aggregate data that must be reconciled to independently verified source state before production migration. The account database is excluded. Account identifiers, credential state, grants and active sessions need a separate migration design. The current rehearsal tools do not enable write-capable PostgreSQL workflows or import protected production data.

Prior to any eventual cutover, verify source-to-target identity and case references, canonical revision, originals and hashes, signed history, idempotency, chronology, role denials, RLS, backups and scheduling races. Rehearse access revocation and recovery with representative fixtures. Stage a read-only comparison and a rollback decision point before routing users. Archive the source and migration reports under approved access controls.

## Rollback

Keep the application offline and retain the preflight backups. For a reversible schema rehearsal, run `alembic downgrade 20261201_0004` against the verified copy and recheck integrity. This removes the new constraints and triggers. Prefer restoring the matching protected workspace and account backup pair into fresh paths for operational rollback. Verify revisions, row counts, originals and signed references before repointing the matching application version. Do not mix accounts and workspace copies from different recovery points. Revoke superseded sessions through the existing authentication service before reopening traffic when required by the deployment plan.

Recovery of a failed PostgreSQL rehearsal is performed on its isolated test database. A production failback after writes requires reconciliation of changes since cutover and explicit operational approval. Encrypted database and backup storage, key custody, production role provisioning, a common authorization transaction boundary, PostgreSQL physical recovery and live concurrency checks remain deployment prerequisites.
