# MDE-NG AI security policy matrix

All outbound operations require an effective Staff principal with `ai:review`, `document:read`, `privacy:model:disclose`, the functional permission below, a current organization membership and an active ESR grant. A linked original requires its own authority. Uploads must also satisfy the operation’s existing examiner or QA independence rules. Local deterministic work uses the existing functional workflow authority.

| Operation | Stage, trigger and additional permission | Input and allowed evidence | Output and permitted write |
| --- | --- | --- | --- |
| `intake.extract_document` | Intake outbox, `document:upload` | Approved original, bounded extracted page text | `ReviewSuggestion` with a real page reference. Derived classification only |
| `intake.review_documents` | Intake review, `document:review` | Current case status, approved excerpts and exception facts | `StageReview` with three cited points. Pending advisory with review ID and evidence fingerprint |
| `workspace.review_stage` | Selected open work item, existing stage-read or action permission | Case-only operation-selected excerpts. Any evidence is currently approved and eligible | `StageReview`. Response only |
| `triage.prepare_dossier` | Triage API and outbox, `triage:prepare` | Relevant approved contention excerpts, deterministic structured facts and relationships | `CaseMedicalSummary` with current-batch citations for each contention. Advisory dossier text |
| `clinical.review_dbq` | DBQ upload and validation, `clinical:edit` | Assigned DBQ, uploaded text and approved case-linked diagnostic summaries | `ExtractedDBQFields` and `ValidationAndReviewSchema`. Evidence-grounded editable values and advisory alerts or review |
| `clinical.review_diagnostic` | Diagnostic upload, `diagnostic:manage` | Approved diagnostic context and its same-case DBQs | `ValidationAndReviewSchema`. Editable drafts and advisory alerts |
| `qa.audit_report` | QA API and outbox, `qa:review` | Exact locked DBQ revision, deterministic scorecard and approved case-linked evidence | `QAAuditLLMResult`. Advisory findings, evidence coverage and audit status |

| Operation | Input characters per call | Max provider output tokens per call | Max POSTs per execution | Deadline in seconds |
| --- | ---: | ---: | ---: | ---: |
| Intake extraction | 18,000 | 1,000 | 4 | 80 |
| Intake review | 35,000 | 1,200 | 5 | 85 |
| Generic stage review | 35,000 | 1,200 | 5 | 85 |
| Triage | 100,000 | 3,500 | 20 | 180 |
| Clinical DBQ or diagnostic | 25,000 | 1,600 | 8 | 120 |
| QA | 100,000 | 1,200 | 24 | 180 |

Lower environment caps apply. One execution shares its budget across primary, fallback, retry and native-response compatibility attempts. The gateway caps provider envelopes at 256 KiB and limits the accepted JSON response using its operation's output budget. Character limits bound context conservatively and are not provider token accounting. All four graphs enforce a recursion limit of 12 per invocation. Layer 4 parser budgets still apply. Existing authenticated API rate limits also apply. Four outbound executions can run by default per process, with one per actor and one per ESR.

| Provider and tool policy | Enforcement |
| --- | --- |
| Primary Azure | Static server endpoint and deployment, exact HTTPS origin allowlist, default local provider mode, no redirects or inherited proxies |
| Secondary | Same live authority, permissions, evidence policy, origin, deadline and output checks. One exactly named schema-return function can supply JSON arguments. No executable tools |
| Retry and fallback | At most one retry per provider attempt sequence, subject to the shared operation cap. Network errors, deadlines at the provider, throttling or eligible status failures use the existing circuit policy. Policy denials and rejected output stop routing |
| Local mode and kill switches | `AI_ENABLED` and `AI_EXTERNAL_MODELS_ENABLED` disable model-backed work. `INTAKE_PROVIDER=local` and an empty `PRIVACY_MODEL_ORIGINS` prohibit network disclosure. Test-only upload attestation remains local even if the scanner returns clean |
| Human workflow actions | AI has no tool permissions and cannot issue workflow commands. Existing staff actions, clinical assignment/attestation, QA independence and package eligibility remain authoritative |
