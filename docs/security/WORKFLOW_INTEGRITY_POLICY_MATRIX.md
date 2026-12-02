# Workflow integrity policy matrix

The API admits the following development Staff commands. Every case-bound command requires active organization membership and case authorization. The action registry, strict input adapters, and case resolvers are in `app/api/workspace.py` and `app/security/workflow/commands.py`. Expected argument members are listed in order. Brackets indicate optional arguments.

| Action | Permission | Typed inputs and owning records | Transition and permitted effects |
| --- | --- | --- | --- |
| `recordIntakeReceipt` | `intake:receive` | ESR, [receipt reference] | Initial receipt → server-recorded acknowledgement on the active ESR. |
| `reviewIntakeException` | `document:review` | Intake exception, disposition, note | Open/escalated exception → allowed disposition; relevant evidence and Intake status may update. |
| `completeDocumentProcessing` | `intake:validate` | ESR | Existing legacy completion path; document eligibility and intake metadata remain authoritative. |
| `validateIntake` | `intake:validate` | ESR | Acknowledged, cleared and eligible intake → ready for Triage plus queued preparation work. |
| `updateDocumentCategory` | `document:review` | Evidence or logical record, category, [section] | Reclassify an eligible source within its ESR and apply existing derived-state invalidation. |
| `saveTriageDraft` | `triage:edit` | Contention, examination plan | Save editable plan in active Triage; no Scheduling release. |
| `approveTriagePlan` | `triage:approve` | Contention, examination plan | Approved scope at current dossier/evidence versions → matching requirements and Scheduling work. |
| `requestTriageClarification`, `resumeTriageReview` | `triage:edit` | Contention, note | Active review ↔ clarification, with recorded rationale and response. |
| `authorizeTriageAce` | `clinical:attest` | Contention, rationale | Record authorized ACE review under existing eligibility rules. |
| `escalateDistressAlert` | `triage:approve` | Contention, note | Record human escalation on the contention's dossier. |
| `recordOutreach` | `appointment:manage` | ESR, appointment, channel, outcome, note, [details]. Legacy appointment-first four-argument form remains supported. | Authorized held appointment → contact history. |
| `holdAppointment` | `appointment:manage` | Requirement or list, examiner, stored slot | Approved requirements in one ESR and modality → one hold. Validates provider, facility, booked interval, and existing appointments. |
| `holdCoordinatedAppointments` | `appointment:manage` | List of requirement, examiner, slot objects | Approved requirements in one ESR → atomic holds for the coordinated package. |
| `confirmAppointment` | `appointment:confirm` | Appointment, [note] | Held and contacted → booked, after live roster, travel and requirement checks. Creates exam records. |
| `setSchedulingDistanceLimit` | `appointment:manage` | Integer miles | Existing Staff-only workspace setting. Uses the persisted policy as fallback to case-specific limits. |
| `recordAppointmentLogistics` | `appointment:manage` | Appointment, logistics fields | Record permitted logistics on the appointment. |
| `verifyVeteranLocation` | `appointment:manage` | ESR, city/state/postal code/coordinate fields | Update the linked scheduling profile after checking all ESR assignments that share it. |
| `cancelAppointment` | `appointment:manage` | Appointment, reason | Active booking → cancelled, atomically releasing its actual slot. Signed-report pathways use QA correction or authorized rework. |
| `returnClinicalToScheduling` | `clinical:edit` | Exam or DBQ, [reason] | Assigned clinician returns an eligible unsigned examination and releases its actual slot. |
| `saveDBQDraft` | `clinical:edit` | DBQ, bounded scalar form values | Editable draft → revised draft with human attribution. Correction may open a new revision. |
| `validateDBQ` | `clinical:edit` | DBQ | Check form and supporting evidence; no sign-off. |
| `recordExamEncounter` | `clinical:edit` | DBQ, note | Confirmed appointment → completed encounter. |
| `reviewDiagnostic` | `clinical:read` | Diagnostic order | Review existing required result and record clinician review status. |
| `recordDiagnosticResult` | `diagnostic:manage` | Order, summary, source reference, [source flag] | Create a result linked to the order and examination. Existing signed-report locks apply. |
| `recordDiagnosticException` | `diagnostic:manage` | Order, reason, note | Document a supported diagnostic exception. |
| `completeClinicalReview` | `clinical:attest`, `ai:review` | DBQ, exact version ID, draft revision and explicit confirmation object | Persisted admissible draft → immutable attested revision and queued QA. Actor and examiner derive from authenticated records. |
| `requestCorrection` | `qa:review` | Finding, note | Current finding links to the review and DBQ. Return for correction and preserve the earlier report reference. |
| `addQAFinding` | `qa:finding:create` | Review, bounded category, severity, title, section and comment object | Add a manual finding to the current version. |
| `resolveQAFinding` | `qa:finding:resolve` | Finding, note | Resolve a current finding or one explicitly linked to a resubmitted correction. Mandatory failed checks cannot be overridden by disposition. |
| `resubmitCorrection` | `clinical:edit` | DBQ, bounded scalar form values | Assigned clinician submits a correction draft. New sign-off is required before approval. |
| `runQAChecklist` | `qa:review` | QA review | Recompute deterministic checks on the current eligible report. |
| `approveQAReview` | `qa:approve` | QA review, [note], [manual AI confirmation flag] | Independent authorized approval requires the exact current signed report, applicable checks and disposition. Record the approval history and recalculate package eligibility. |
| `ensureResultsPackage` | `delivery:prepare` | ESR | Open or create the case package under the existing report eligibility rules. |
| `validateResultsPackage` | `delivery:validate` | Package | Recompute package eligibility and present blockers. |
| `prepareResultsPackage` | `delivery:prepare` | Package | Validated package with current approval and evidence → prepared locally with an evidence manifest. |
| `simulatePackageTransmission` | `delivery:submit` | Package | Prepared, current local package → internal review pending. |
| `recordSimulatedPackageResponse` | `delivery:submit` | Package, response type, note, [DBQ or contention] | Process a permitted local response. Report-fix and new-exam branches require the matching resource. |
| `recordSimulatedContentionCancellation` | `delivery:reconcile` | ESR, same-case contention, reason | Existing local disposition, linked operations and delivery status. |
| `uploadContentionDocuments`, `sendContentionRap` | `delivery:submit` | Package, same-case contention IDs, [simulate failure] | Existing local contention operation with revision and manifest gates. Success and retry behavior stay separate. |
| `createReconciliationTask`, `recordDeliveryReview` | `delivery:reconcile` | Package, note | Add a local follow-up or staff review event. |
| `completeReconciliationTask` | `delivery:reconcile` | Pending reconciliation event, note | Append a resolution event. Prior delivery events stay intact. |
| `createLinkedReworkESR` | `delivery:reconcile` | Original ESR, affected contention IDs, category and instructions; optional previous package and request key | Create a single child with explicit lineage, organization/grant, and unique local rework operation. |
| `assessReworkESR` | `delivery:reconcile` | Rework ESR and validated decision object | Authorized local routing to prior report reference, additional scheduling, technical delivery, or clarification. |
| `updateReworkRootCause` | `delivery:reconcile` | Rework analytics record and permitted fields | Update existing analytics fields for that rework ESR. |
| `closeESR` | `delivery:reconcile` | ESR, closure note | Existing terminal contention and reconciliation rules produce closure and append history. |
| `decideInsight` | `ai:review` | Non-document advisory ID, disposition | Record an advisory decision. Intake document advice uses its dedicated endpoint. |

`rescheduleAppointment` and `reviewContention` are unavailable through the backend command registry. Scheduling retains its supported cancellation and new-hold path. Per-case state transitions are evaluated per examination, DBQ, appointment and contention. A single ESR can have active work at different stages.

## Approval dependencies

| Approval | Required dependencies | Change handling |
| --- | --- | --- |
| Intake handoff | Current authorized ESR, acknowledgement, exception disposition and document eligibility | Exact command revision and live inspection precede advancement. |
| Triage approval | Active contention and appropriate plan, current dossier and evidence digest | Existing triage invalidation supersedes affected approvals and requirements. Only newly cancelled active bookings may release a slot during a triage command. |
| Appointment confirmation | Valid hold, linked approved scope, current slot availability, roster, travel and outreach requirements | Revalidate at confirmation. A mismatched or taken slot returns conflict. |
| Clinical sign-off | Exact current DBQ version and draft revision, assigned examiner, case links, validated form, eligible encounter and diagnostics, evidence manifest | Store a canonical SHA-256 binding on newly attested revisions. Evidence changes prevent relying on the affected revision. A corrected report needs fresh attestation. |
| QA approval | Independent actor, exact currently signed revision, current clinical binding and QA evidence digest, applicable checks and corrections | New approval history entries identify the report revision, reviewer and rules. Preserve the prior histories. Reject stale review inputs. |
| Package validation and preparation | Approved current DBQs and diagnostics, supporting evidence, applicable disposition and reconciliation rules | Prepare against a manifest. Compare security manifests before internal transmission and contention RAP. Existing delivery rules retain exact revision references. |

## Subprocess and concurrency policy

`app/security/workflow/mutations.py` lists the Node collection allowlist per command and selected field and result policies. Writes to originals, organizations, permission maps and examiner identities are outside the runner write set. New resources must belong to an authorized case. New rework must have the authorized original and Veteran relationship. Signed DBQ versions and historical activities and delivery events are immutable at this boundary. Only derived work items may be removed. FastAPI commits a conditional snapshot update, scoped side effects, and the idempotency result together.

Authenticated actor, effective role, permissions, typed arguments, revision and case scope bind command idempotency. Exact replay after continued authorization returns the prior result without another transition. Changed intent or a stale comparison fails. The client refreshes after conflict and leaves the choice to submit again with the operator.
