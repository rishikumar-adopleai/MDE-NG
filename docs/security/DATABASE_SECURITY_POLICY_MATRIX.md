# Database security policy matrix

## PostgreSQL roles and data ownership

The following assignments describe the disposable PostgreSQL privilege bootstrap and the intended production separation. The running development application still uses its two SQLite stores. Account and deployment operator privileges remain separate from application roles.

| Database role | Allowed operations | Ownership and limits |
| --- | --- | --- |
| Migration owner | Schema changes and controlled data migrations | Owns workspace schema objects. Separate, time-limited operator credentials. Can bypass the evidence RLS policy as owner. |
| `mde8b_runtime` | Explicit reads on workspace tables required by the current application | Owns no objects. No evidence originals, schema changes, RLS bypass, role administration, or workspace writes. The existing production workflow restrictions still apply. |
| `mde8b_document_reader` | Select evidence originals under transaction-local ESR, organization and actor context | No objects owned. Policy requires active Staff organization membership and an active grant matching the case. Missing or revoked context yields no rows. |
| Application Staff, Admin, VA and Claimant | Existing application permissions and case projections | The four app roles never receive direct database credentials. The access rules for each role continue to apply at API and publication boundaries. |
| Recovery operator | Read designated backup inputs and restore into an isolated environment | Separate operator authorization and writable destination. No routine runtime credential may restore or change managed backup contents. |

| Data area | Owner and access boundary |
| --- | --- |
| Accounts, sessions, authenticators and permissions | Separate account store. Account service only. No authorization keys in a workspace export. |
| Organizations, memberships and ESR grants | Workspace owner owns the schema. Access service verifies the current actor and matching structure. Active duplicates and cross-organization references are rejected by migration 0005. |
| Workspace aggregate, workflows, jobs and references | Workspace owner owns the schema. Runtime reads entries according to its assigned database grants. API checks and filtered projections govern user access. The snapshot remains aggregate data. |
| Original evidence | Separate authorizations for original intake, scanner status and protected reads. Original content, hash, uploader and provenance cannot be changed or deleted by ordinary writes. |
| Signed DBQs, QA decisions, delivery artifacts and audit history | Existing workflow rules and signed bindings protect history inside the workspace snapshot. They do not give PostgreSQL a relational privilege boundary for individual JSON entries. |

## Transactions and enforcement

| Operation | Boundary |
| --- | --- |
| Case or evidence persistence | Parent organization and case scope precede dependent grants and originals. Snapshot, existing idempotency record and corresponding writes use one workspace transaction where implemented by the workflow service. |
| Workspace updates | Revision compare-and-swap and existing action replay checks. Serialization failures are eligible for bounded retries only for explicitly database-only units of work. External calls are excluded from automatic DB retry. |
| Job claims | PostgreSQL row lock with skip-locked semantics and a conditional update. SQLite conditional update. Commit the claim before processing. |
| Job publication | Acquire the same live lease fence before snapshot, metadata, processing history or job status changes. Reject reclaimed lease holders and recheck the existing case authorization gate. |
| Model calls | The provider guard opens a separate read scope for live authorization. Background QA releases its read session before model processing and reacquires a short publication transaction. |
| Evidence RLS | Transaction-local actor, organization and ESR settings. Require matching scope in both permissive and restrictive policies. Rollback on pool return clears unfinished work. A caller with arbitrary reader SQL can set its own context, so this boundary assumes a trusted application caller. |
| Production connection | Explicit PostgreSQL host and full certificate and hostname validation. Bounded connect, statement, lock, idle-transaction and pool wait settings. SQL bind parameters suppressed in SQLAlchemy diagnostics. |
| SQLite recovery | Database pair must be quiesced. Copy each via SQLite backup API into a new owner-only directory, then verify integrity, ownership references, signed links and logical equality. Encrypt storage through the environment before retaining protected data. |

See [database inventory](DATABASE_INVENTORY.md), [PostgreSQL target](POSTGRESQL_TARGET_ARCHITECTURE.md) and [migration and recovery](DATABASE_MIGRATION_AND_RECOVERY.md).
