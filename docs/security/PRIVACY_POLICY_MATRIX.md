# Layer 5 privacy policy matrix

## Roles and fields

| Audience | Released fields | Authorization and purpose |
| --- | --- | --- |
| Staff case reader | Assigned ESR reference, workflow status and claimant display identity | `case:read`, active organization membership and active ESR grant. A shared Veteran record never brings another ESR into scope |
| Staff scheduler | Location at city, state and postal-code level and authorized appointment records. Direct phone and email are limited to scheduling managers | `appointment:read` for scheduling details and `appointment:manage` for contact and outreach. Same case and organization conditions |
| Staff Intake and Triage | Document status, excerpts and relevant clinical analysis | `document:read` for evidence and `triage:prepare` for dossiers. Verified document relationship and current inspection approval are required |
| Staff Clinical and QA | Required DBQs, signed revisions, diagnostics and findings | `clinical:read` and applicable `qa:review`; attestation and approval remain subject to the existing examiner and independence checks |
| Staff Delivery | Package state, dispositions and scoped operational reporting | `delivery:prepare` or `delivery:reconcile` as required; separately granted `privacy:export` for explicit downloads |
| Admin | Accounts, memberships, grants and approved operational counts | Administrative permissions. A development Staff workspace selection uses the effective Staff policy and active assignments |
| VA | ESR reference, status, priority and submission or review timeline | Existing oversight permission and scoped organization |
| Claimant | Own examination status and approved appointment date, time, modality and status | Verified Veteran linkage and the existing own-record permissions |

Government identifiers, full dates of birth, residential street addresses, raw credentials and security secrets are withheld from these projections. There is no reveal operation. Backend account and session operations release only the fields required by their separate authentication contracts. Existing legacy role mappings keep their functional bundles. Administrators explicitly grant `privacy:export` and `privacy:model:disclose` to eligible Staff through the existing grant mechanism.

## API and export surfaces

| Surface | Policy |
| --- | --- |
| Workspace, cases and work items | Scope by current grants, apply collection and selected nested allowlists, then redact. Work-item details derive from a case-only projection |
| Intake preview, Clinical, QA and document operations | The operation-specific result is scoped to the selected case and authorized workflow. Original downloads retain Layer 4 integrity, case, disposition and security checks. Server-side display masking does not change authoritative values |
| Commands and idempotent replies | Keep command authorization. Rebuild the returned workspace projection on replay and sanitize cached command values before returning them |
| Daily status | ESR identifier, workflow status and service classification with scoped totals |
| Monthly travel | Appointment, ESR and practitioner identifiers, time, modality, travel distance, special transport flag and receipt status |
| Examiner report | Scoped examiner identifier, derived status, license and training validity, and recent activity indicator |
| Monthly reconciliation | Scoped contention disposition and time, and open rework ESR, linked references and route |
| Turnaround | Scoped ESR, clock and hold metrics, derived classifications and aggregate statistics. Explicit JSON download requires the export grant |
| ECR | Target rework ESR and scoped tracker fields; a single-case browser request returns records only for that ESR |

Report output is bounded by row count and serialized size. CSV serialization neutralizes spreadsheet formula prefixes. Contact details, direct names and free-text clinical narratives are excluded from the operational export column lists.

## Model input by purpose

| Purpose | Permitted input |
| --- | --- |
| Intake extraction and classification | Bounded page number and redacted excerpt |
| Generic workflow review | Pseudonymous source reference, pseudonymous source label, bounded purpose-selected excerpt |
| Clinical extraction and medical review | Pseudonymous reference and label, bounded approved clinical text, required findings and diagnostic summaries |
| Medical Triage | Pseudonymous contention and citation references, condition and requested form, bounded clinical facts, relationships and excerpts |
| Triage schema repair | Selected typed fields from the model candidate and a fixed schema diagnostic |
| QA clinical audit | Batch indices, permitted ESR and form metadata, scoped contentions, clinical fields from the locked revision, deterministic checks, and approved excerpts, facts and gaps |

Both transports require an explicit HTTPS destination and live permission, case and evidence authority. Local mode and synthetic or legacy-test eligibility prohibit disclosure. Model reference aliases are request-scoped, and recognized citation fields alone can resolve an alias to a known source. Redacted medical text remains confidential.
