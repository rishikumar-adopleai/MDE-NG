# Clinical workflow inventory

Layer 7 inventory for the MDE-NG synthetic workspace. The implementation baseline is `feature/ajay` at `0364158`.

## Principals and boundaries

The four primary roles are Staff, Admin, VA, and Claimant. Intake, triage, scheduling, clinician, QA, and delivery are Staff functional permissions. Effective Staff access requires the operation permission, active organization scope, and the applicable ESR assignments. Clinical writes additionally require a verified examiner account binding and an examination assigned to that examiner. QA independently checks the performer and signer identities. Development workspace switching still uses the existing restricted roles and grants.

FastAPI admits commands, verifies related records, and persists changes. SQLAlchemy owns the workspace snapshot, scheduling slots, originals, idempotency records, and outbox. React submits intent and renders the resulting state. The local Node runner computes selected workflow changes. Model outputs are advisory and enter through the existing Layer 6 provider and publication controls.

## Active API surface

Paths use the `/api` prefix. Read scope and mutation scope are checked separately.

| Surface | Existing routes and authority |
| --- | --- |
| Workspace and case reads | `GET /workspace`, `/workspace/work-items/{work_id}`, `/workspace/source-records`, `/cases`, `/cases/{esr_id}`. The general projection serves the permitted Staff, VA, and Claimant views. Staff work-item views enforce stage permissions and ESR scope. |
| Shared command dispatch | `POST /workspace/commands`. Development Staff execution with per-action policy and current revision. The policy matrix lists each supported command. |
| Stage advisory | `POST /workspace/ai-review`. Stage permission and AI permission plus case-scoped evidence and publication checks. |
| Intake | `POST /intake/esrs/inspect`, `/intake/esrs`, `/intake/exam-management/esrs`, `/intake/exam-management/examples/{scenario_id}`. `GET /intake/exam-management/examples`. Development intake permission and the existing synthetic/document admission rules apply. |
| Evidence | `POST /intake/esrs/{esr_id}/documents`, `/intake/esrs/{esr_id}/documents/{document_id}/retry`, `/intake/esrs/{esr_id}/documents/{document_id}/reinspect`, `/intake/esrs/{esr_id}/document-review`. `GET /intake/esrs/{esr_id}/documents/{document_id}/original`. `PUT /intake/esrs/{esr_id}/document-review/decision`. A decision is an authorized staff disposition of advisory output. |
| Triage preparation | `POST /triage/esrs/{esr_id}/prepare`. Case access, triage or clinician permission, and AI review permission apply. Human scope approval remains a separate command. |
| Scheduling match | `POST /scheduling/match`, `/scheduling/match-coordinated`. These return eligible resources and slots. A subsequent authorized hold reserves a slot. |
| Clinical documents and review | `POST /clinical/{dbq_id}/upload-dbq`, `/clinical/{order_id}/upload-diagnostic`, `/clinical/{dbq_id}/validate-and-draft`. Assigned examiner, valid case, and document policy apply. Upload or model assistance does not attest a report. |
| QA audit | `POST /qa/reviews/{review_id}/audit`. Scoped independent QA with AI review permission. Current report and evidence are checked before audit. Approval remains a separate human action. |
| Reporting and ECR | `GET /reports/daily-nightly-status`, `/reports/monthly-reconciliation`, `/reports/monthly-status-travel`, `/reports/examiner-status`, `/reports/turnaround`, `/reports/ecr-reconsiderations`. `POST /reports/ecr-reconsiderations`. Layer 3 scoped JSON, CSV, and ECR guards apply. |
| Production placeholders | `app/api/stages.py` declares the proposed Intake, Triage, Scheduling, Clinical, QA, delivery, AI, audit, metrics, notification, and demo routes. Its endpoints retain the existing 501 protection. In particular, `/reports/{report_id}/sign`, `/reports/{report_id}/approve`, and `/esrs/{esr_id}/package/transmit` have no operational handler. |

## Resource relationships and handoffs

| Stage | Relationship and workflow authority |
| --- | --- |
| Intake | Organization → ESR → Veteran relationship, contentions, source originals, exceptions, receipt and acknowledgement. Scoped originals and creator grants publish atomically through existing Intake services. |
| Medical Triage | ESR → contention → approved examination requirements. Current dossier and approved evidence digest constrain plan approval. Clarification and safety escalation use specific actions. |
| Scheduling | Approved requirement → held appointment and stored slot → outreach and confirmation → examination, DBQ drafts and diagnostic orders. Coordinated bookings share the case and reserve each slot within the same transaction. |
| Clinical Evaluation | Assigned examiner → exam → encounter, diagnostic orders and results → DBQ → version. Required fields and diagnostic readiness precede human attestation. |
| Internal QA | Exact report version → QA review → findings/checks → correction request if needed → new clinical version and sign-off. Package eligibility follows independent QA and live evidence checks. |
| Delivery | ESR and approved versions → results package → delivery events, local response or rework and reconciliation → closure. Technical rework can depend on both the linked and original ESR. |

## Supporting services and historical records

`app/services/intake_store.py`, `triage.py`, `triage_store.py`, `scheduling.py`, `clinical_pipeline.py`, `qa_rules.py`, `qa_pipeline.py` and `delivery_rules.py` own the existing domain rules. `frontend/server/workspace.mjs` and `frontend/src/services/workflowService.ts` provide development-only command execution and read views. Stage 6 operations, workspace revisions, originals, and outbox jobs use the existing SQLAlchemy models. The workspace migration head remains `20261201_0004`. See the [workflow integrity policy matrix](WORKFLOW_INTEGRITY_POLICY_MATRIX.md).
