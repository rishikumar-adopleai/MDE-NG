# MDE-NG application attack surface

Inventory taken from the current FastAPI registrations on December 2, 2026. Route templates omit case identifiers and request data. The inventory contains 56 implemented API route registrations. The separate stage router declares 49 placeholder routes that return HTTP 501 and are excluded from the implemented endpoint count.

| Boundary | Entry points and policy |
| --- | --- |
| Browser to API | Vite proxies relative API requests. Trusted host and origin checks, request limits, CSRF for cookie mutations, verified session identity, and request correlation apply at the API. |
| Accounts and workspace roles | Login, CSRF bootstrap, and permitted development signup have independent limits. Account access and grants use authentication and permission checks. Admin workspace switching uses a development-only verified role context. |
| Staff, VA, and Claimant views | Staff scopes use permissions and ESR assignments. VA projections use organization grants. Claimant projections use verified identity bindings. Preview and delivery UI state remain projections of server-side scope. |
| Evidence and reporting | Multipart validation and scanner policy precede parsing. Original bytes and reports require case scope. Report CSV uses cell escaping. Audit queries require the distinct audit capability as well as applicable case scope. |
| Python to Node subprocess | Argument-based execution of checked-in workflows with bounded I/O. Command allowlists, validated payloads, selected case projections, and differential checks constrain state updates. |
| Background processing | Job leases and revalidation at publication boundaries protect against stale work. AI provider modes, destination policy, disclosure and output validation create separate decision points. |
| Persistence | Separate account and workspace stores with SQLite fallback in development. PostgreSQL role and enforcement behavior is environment-specific. Audit query and commissioning are separate privileges. Recovery and verification commands are local administrative entry points. |
| Build and trust dependencies | Vite development and static frontend delivery, remote authentication trust roots, externally configured AI providers, the document scanner and container runtime each have independent settings and deployment prerequisites. |

The application root and API health and runtime information are public. OpenAPI and UI documentation depend on development settings. Clinical actions use the implemented workspace routes below rather than the stage placeholders.

| Method | Route | Router | Registration |
| --- | --- | --- | --- |
| GET | /api/audit/events | audit.py | Active |
| GET | /api/audit/export | audit.py | Active |
| GET | /api/auth/csrf | auth.py | Active |
| POST | /api/auth/signup | auth.py | Active |
| POST | /api/auth/login | auth.py | Active |
| POST | /api/auth/activity | auth.py | Active |
| POST | /api/auth/logout | auth.py | Active |
| POST | /api/auth/logout-all | auth.py | Active |
| POST | /api/auth/password | auth.py | Active |
| PATCH | /api/auth/accounts/{account_id} | auth.py | Active |
| PUT | /api/auth/accounts/{account_id}/permissions | auth.py | Active |
| GET | /api/auth/me | auth.py | Active |
| GET | /api/auth/workspace-overview | auth.py | Active |
| POST | /api/auth/organizations | auth.py | Active |
| PUT | /api/auth/cases/{esr_id}/grant | auth.py | Active |
| DELETE | /api/auth/cases/{esr_id}/grant/{account_id} | auth.py | Active |
| PUT | /api/auth/accounts/{account_id}/va-scope | auth.py | Active |
| DELETE | /api/auth/accounts/{account_id}/va-scope/{organization_id} | auth.py | Active |
| PUT | /api/auth/accounts/{account_id}/claimant-binding | auth.py | Active |
| DELETE | /api/auth/accounts/{account_id}/claimant-binding | auth.py | Active |
| PUT | /api/auth/accounts/{account_id}/examiner-binding | auth.py | Active |
| DELETE | /api/auth/accounts/{account_id}/examiner-binding | auth.py | Active |
| GET | /api/cases | cases.py | Active |
| GET | /api/cases/{esr_id} | cases.py | Active |
| GET | /api/health | health.py | Active |
| POST | /api/intake/esrs/{esr_id}/document-review | intake.py | Active |
| PUT | /api/intake/esrs/{esr_id}/document-review/decision | intake.py | Active |
| POST | /api/intake/esrs/inspect | intake.py | Active |
| POST | /api/intake/esrs | intake.py | Active |
| GET | /api/intake/exam-management/examples | intake.py | Active |
| POST | /api/intake/exam-management/examples/{scenario_id} | intake.py | Active |
| POST | /api/intake/exam-management/esrs | intake.py | Active |
| POST | /api/intake/esrs/{esr_id}/documents | intake.py | Active |
| POST | /api/intake/esrs/{esr_id}/documents/{document_id}/retry | intake.py | Active |
| GET | /api/intake/esrs/{esr_id}/documents/{document_id}/original | intake.py | Active |
| POST | /api/intake/esrs/{esr_id}/documents/{document_id}/reinspect | intake.py | Active |
| GET | /api/reports/daily-nightly-status | reports.py | Active |
| GET | /api/reports/monthly-reconciliation | reports.py | Active |
| GET | /api/reports/monthly-status-travel | reports.py | Active |
| GET | /api/reports/examiner-status | reports.py | Active |
| GET | /api/reports/turnaround | reports.py | Active |
| POST | /api/reports/ecr-reconsiderations | reports.py | Active |
| GET | /api/reports/ecr-reconsiderations | reports.py | Active |
| GET | /api/runtime | workspace.py | Active |
| GET | /api/workspace | workspace.py | Active |
| GET | /api/workspace/work-items/{work_id} | workspace.py | Active |
| GET | /api/workspace/source-records | workspace.py | Active |
| POST | /api/workspace/ai-review | workspace.py | Active |
| POST | /api/workspace/commands | workspace.py | Active |
| POST | /api/scheduling/match | workspace.py | Active |
| POST | /api/scheduling/match-coordinated | workspace.py | Active |
| POST | /api/triage/esrs/{esr_id}/prepare | workspace.py | Active |
| POST | /api/clinical/{dbq_id}/upload-dbq | workspace.py | Active |
| POST | /api/clinical/{order_id}/upload-diagnostic | workspace.py | Active |
| POST | /api/clinical/{dbq_id}/validate-and-draft | workspace.py | Active |
| POST | /api/qa/reviews/{review_id}/audit | workspace.py | Active |
