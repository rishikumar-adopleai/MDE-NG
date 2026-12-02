# Database inventory

Inventory at `e37459d` on `feature/ajay`, with Layer 8B changes called out separately. The working databases were left untouched. This inventory is based on the source, schema migrations, and disposable databases.

## Physical stores

| Store | Engine and lifecycle | Classification and protection |
| --- | --- | --- |
| Workspace | Configured SQLite file in development. PostgreSQL with psycopg is the production connection target. SQLAlchemy owns sessions. Alembic owns deployed workspace schema changes. Development bootstrap creates missing base tables. | Sensitive clinical, authorization and operational data. Back up with the account store and reference material. Protect files, dumps and snapshots. Encryption at rest, backup encryption and retention remain infrastructure and governance decisions. |
| Accounts | Separate SQLite file in development, with schema `user_version=2`. The account service uses bound SQL, enables foreign keys and uses `BEGIN IMMEDIATE` for permission changes, session creation and revocation. | Identity, password verifiers and session hashes. Restrict access independently of workspace data. Back up account verifiers and records. Invalidate sessions on real cutover or restoring historical identity state. |
| Reference library | `reference_files` in the workspace contains source bytes keyed by repository-relative catalog path. Local bundled reference files supplement synthetic development workflows. | Reference material. Preserve catalog version, content and its source. Treat operational bundles as restricted until classified. |
| Extracted/source artifacts | Original file bytes reside in `security_document_originals`. Parsed sections, facts, previews and attachment references are separate workspace records. | Potential PHI and PII. Originals and derived records both require approved retention, access and encryption policies. |

The API releases each request session. Services open additional short sessions when they need separate snapshots or worker processing. Under local development, background jobs share the workspace engine and pool. Production authentication uses bearer JWTs and does not use development cookie sessions to enable workflow writes.

## Workspace tables

All tables listed here are in SQLite `main` or the current PostgreSQL `public` schema. The [policy matrix](DATABASE_SECURITY_POLICY_MATRIX.md) describes migration-specific constraints. Index names below describe the business access paths, including primary keys and the Layer 8B active assignment indexes. PostgreSQL proposed service privileges and RLS are separate from application checks.

| Table | Key and indexes | Owner, classification and persistence |
| --- | --- | --- |
| `workspace_snapshots` | `id`. Compare-and-swap predicate includes `revision`. | Authoritative aggregate. Sensitive clinical and operational state. Authorized projections, workflow commands, intake and workers read/write it. Existing operations commit state and related rows together. |
| `reference_files` | `path` | Reference store with bound reads by path. Reference import or approved maintenance writes. |
| `security_organizations` | `organization_id` | Organization identity and activation. Admin maintains it. |
| `security_case_organizations` | `esr_id`, organization index, PostgreSQL unique ESR/organization parent key | Authoritative assignment of an ESR to an organization. Staff access checks and rework follow this mapping. No FK into embedded ESR JSON. |
| `security_staff_organizations` | `id`, actor/active and individual actor/organization indexes, one active row per actor/organization after 8B | Membership parent for Staff access. Admin grants and Intake creator assignment write records. |
| `security_case_grants` | `id`, actor/ESR/active and org/ESR/active indexes, one active row per actor/ESR after 8B | Authoritative case authorization. Preserves inactive history. Composite ownership enforced by the new migration. |
| `security_va_organization_scopes` | `id`, account and organization indexes, one active row per actor/organization after 8B | Admin-issued read scope for the VA projection. |
| `security_claimant_bindings` | `account_id`, unique/indexed `veteran_record_id` | Admin-verified relationship for the restricted Claimant projection. Staff access remains ESR-based even when Veteran identifiers are shared. |
| `security_examiner_bindings` | `account_id`, unique/indexed `examiner_id` | Admin-verified examiner link. Application validates binding and roster eligibility. Roster loading remains separate. |
| `security_document_originals` | `document_id`, ESR index, composite case/organization FK or equivalent SQLite trigger after 8B | Sensitive original bytes, digest and inspection state. Intake and clinical upload create rows with scoped ownership. Reinspection updates inspection metadata. |
| `stage3_facilities` | `facility_id`, roster lookup indexes | Operational facility directory. Directory seeding and scheduling matching use the normalized copy. |
| `stage3_examiners` | `examiner_id`, roster lookup indexes | Operational roster and credentials. Scheduling and verified examiner checks read it. |
| `stage3_time_slots` | `slot_id`, facility/modality/status and examiner/start indexes | Authoritative slot availability. Booking conditionally updates the slot together with an aggregate revision. |
| `clinical_facts` | `fact_id`, ESR/document lookup | Sensitive derived evidence imported by Stage 2, with an aggregate projection used by workflow logic. |
| `triage_dossiers` | `esr_id` | Sensitive Stage 2 normalized result for the case. Application logic updates normalized and aggregate views together. |
| `contention_summaries` | `contention_id`, ESR index | Stage 2 derived clinical summary. The aggregate contention records remain authoritative for workflow status. |
| `triage_jobs`, `evidence_versions`, `processing_audit` | `job_id`, `esr_id`, and `id` respectively. Job ESR/status and audit ESR/time indexes. | Processing status, evidence version and diagnostic metadata. Worker and Stage 2 services maintain them. |
| `outbox_jobs` | `id`; task/status/created fields select work | Outbox metadata with case and actor references in payload. Claims and completion use conditional ownership. Old payloads can contain source artifacts and need equivalent backup protection. |
| `stage5_qa_audit_jobs` | `job_id`, review/status index | QA processing state. Outbox lease fences its updates. It is separate from the clinician and QA decisions in the aggregate. |
| `stage6_delivery_operations` | `operation_id`, unique operation kind/idempotency key | Duplicate delivery guard scoped by business operation. Committed with the stage mutation. |
| `idempotency_records` | `key` | Operation replay fingerprint and projected result. Commit with mutation. Replay follows current application authorization and aggregate projection. |
| `audit_events` | `id`, unique `sequence` | Operational workflow and security metadata. Some legacy details are sensitive. Preserve alongside meaningful state and restrict operator/report access. |

The account database holds `accounts(id)` with unique email, `account_permissions(account_id, permission)`, and `sessions(token_hash)` with account foreign keys and account/activity indexes. The source is `backend/app/services/accounts.py`. Runtime sessions hold hashed tokens and session lifetime metadata. There is no database FK joining the account and workspace files.

## JSON-only or duplicated information

The aggregate holds Veteran profiles, ESRs and contention records, examination requirements, appointments/bookings, encounters, DBQs and immutable-at-application-level revisions, diagnostic orders/results, QA reviews/findings, corrections, rework links, delivery and reconciliation history, insights, communications and operational work items. Appointments carry the slot identity persisted in `stage3_time_slots`. The JSON record is authoritative for current appointment workflow status. The slot row is authoritative for reservation capacity.

Original document bytes and inspection state are canonical in the relational original store. JSON evidence cards hold links, classification and extracted material. Opening a source verifies identifier, current ownership, scan state, size and digest. QA/triage normalized material is a derived copy. Active report decisions follow the current aggregate revision and evidence binding. Generated queues are derived from those records. Administrative permissions and grants are authoritative in their respective stores. Approval history embedded in JSON remains writable by a database owner or a runtime with direct snapshot UPDATE capability.

All sensitive stores depend on reviewed retention, encryption and backup policy. This layer adds no retention or encryption policy.
