# Audit operations runbook

## Commission and verify on disposable databases

Use fresh or restored synthetic copies and stop all writers before migration or backup. Preserve a verified matched workspace/account pair. Configure the backend to use those copy paths. Run Alembic through `20261202_0006` only on the disposable workspace. To add the account ledger to a supported schema v2 copy, use the explicit account command. It preserves accounts, permission rows and sessions.

```bash
PYTHONPATH=backend backend/venv/bin/python -m scripts.audit_setup "$audit_accounts" \
  --confirm-quiesced-synthetic
PYTHONPATH=backend backend/venv/bin/python -m scripts.audit_verify "$audit_workspace" \
  --stream workspace
PYTHONPATH=backend backend/venv/bin/python -m scripts.audit_verify "$audit_accounts" \
  --stream account
```

The verifier supports `--after`, `--predecessor`, `--through`, and the paired `--checkpoint-sequence` and `--checkpoint-digest` options. A positive starting sequence needs a trusted predecessor. Store expected checkpoint coordinates under independently authorized protection. Checkpoint creation, signing and external storage are outside this layer.

The workspace downgrade to the previous revision is designed for empty disposable ledgers. It refuses to remove a populated ledger. Preserve verified copies and their independently recorded heads before reverting application code or making an approved schema change. Do not silently restore older business records over newer audit history.

## Investigation and recovery

With a duly authorized primary Staff account, use `GET /api/audit/events?purpose=security-incident` to inspect security events. Add `scope=account` for permitted account events, or `scope=case&case_id=...` with clinical audit and a current assignment. Use the returned cursor as `before` with identical filters. Use `/api/audit/export` with separate permission for a bounded JSON evidence packet. No standalone audit UI is introduced.

Use `scripts.database_recovery` on the quiesced pair before and after restoration. It checks logical equality and verifies both commissioned ledgers. Audit writes are direct and transactional. The existing workflow outbox is retained as business data and does not act as a separate audit projection queue. Restore the matching stores and check pending job ownership and lease expiry under the Layer 8B procedures. Never repeat historical operations to fill an audit gap.

For an unavailable ledger, preserve failure diagnostics and identify the affected stream, storage health and migration state. Keep protected routes closed while commissioned audit recording is unavailable. For a compromised account that cannot be disabled because the owning account database cannot commit, contain at the approved service boundary, preserve incident evidence, restore local availability and perform the normal disablement operation. For a failing integrity check, retain the reported coordinates, compare independent checkpoints and copies, and work on an isolated evidence image. Do not regenerate the chain.

## PostgreSQL and monitoring preparation

Apply `backend/scripts/postgresql/audit_roles.sql` only to an approved disposable PostgreSQL database migrated to Layer 9. Use separate browser identities and database logins. Provide the owner, writer and investigator TLS URLs through `MDE9_POSTGRES_OWNER_URL`, `MDE9_POSTGRES_WRITER_URL` and `MDE9_POSTGRES_INVESTIGATOR_URL`. The test database uses the existing loopback and `mde8b_test_*` safeguards. Set `MDE9_POSTGRES_DISPOSABLE=true` to opt in, and run unittest discovery in `backend/tests/postgresql`. Independently verify database-native administrative logging, restricted credentials, concurrent writes and physical backup after provisioning. SQL bootstrap alone is preparation.

Monitor audit row count, serialized bytes, available disk space, write latency and the sanitized `audit_observation_unavailable` diagnostic. One foreground event per nonempty workspace poll can approach 43,200 observations per continuously polling session per day. Measure actual duty cycle before setting operator disk alerts and sizing independent recovery copies. Events are capped at 4 KiB of canonical values, with additional database and index overhead. Retention, legal holds, encrypted storage and disposal require approved policies.

Future SIEM collection should use the versioned envelope, approved HTTPS transport, separated read and delivery credentials, bounded pages, checkpointed last position, event ID deduplication, retries and alert review. Limit export to approved categories and fields and exclude clinical payloads. Inspect instrumented request headers, bodies and exceptions before enabling telemetry. No external transfer is configured here.
