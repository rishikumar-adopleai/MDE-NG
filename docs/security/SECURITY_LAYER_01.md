# Security Layer 1 — API and Request Security

## Baseline and scope

FastAPI already enforced authenticated workspace access through development SQLite sessions and production HS256 JWTs. Development passwords used salted scrypt verifiers. Opaque session tokens were stored as hashes with expiration and revocation. Session cookies used HttpOnly and SameSite Strict, with Secure on HTTPS. The production JWT dependency checked signature, issuer, audience and expiration. Existing endpoint dependencies and workspace command rules enforced roles. CORS allowed one configured frontend origin and an API middleware set `Cache-Control: no-store`.

The original origin check accepted `Sec-Fetch-Site: same-origin` immediately and otherwise used the request host as part of the origin allowlist. There was no session-bound CSRF token, centralized host gate, request budget, correlation ID, or redacted validation error envelope. FastAPI could consume JSON and multipart bodies ahead of dependencies, and default validation errors could include submitted values. Swagger, ReDoc, and the schema were exposed in both application modes. The 2 MiB exchange XML guard existed. A 5 MiB document constant was present, although the active multipart routes did not apply it consistently to direct uploads.

Layer 1 leaves the account and workspace database schemas, clinical decisions, production workflow restrictions, and background job behavior intact. The development lifespan still starts the Intake worker, which runs job work in a thread and polls on an approximately one-second idle interval. The Vite proxy forwards `/api` to the backend with the original browser Host. The Sites worker serves static assets and SPA routes. The React client still uses a 25-second general timeout and longer timeouts for multipart and selected AI calls. This layer adds no request-duration timeout.

## Request processing order

1. The HTTP server parses transport framing. For requests that reach the application, the outer ASGI security middleware generates a UUID, creates request-local state, matches an application-owned route template, and identifies the immediate peer.
2. The middleware validates a single Host against `TRUSTED_HOSTS`. It uses forward-proxy metadata only if the immediate peer matches `TRUSTED_PROXIES`. It derives the client hop from right to left, takes a single `http` or `https` protocol value, and ignores `X-Forwarded-Host`.
3. Explicit CORS handles preflights. The outer middleware bounds and rate-limits API preflight requests first and rejects ambiguous or untrusted origins. Normal API requests pass through the security dispatcher behind CORS so eligible callers receive CORS headers on API error responses.
4. The dispatcher validates declared body framing, enforces origin rules and the client ceiling, then verifies credentials through the existing authentication code. Verified identity is reused by the FastAPI dependency. The dispatcher applies account, polling, mutation, upload and AI quotas as appropriate and requires CSRF on development cookie-flow mutations. Login checks the normalized account quota after JSON validation and before scrypt.
5. FastAPI receives a bounded ASGI body stream. A request with a declared body that is too large is rejected before the parser. Each ASGI body message is counted before delivery to the parser. Routes without a body parameter discard the bounded stream before running. Multipart stream failures release partially opened files through Starlette's cleanup path. The middleware preserves the size error when FastAPI converts a parser exception into a generic bad-request response.
6. Routing, validation, existing role checks, idempotency, and business handling proceed. Development workspace and case GETs can return an empty workspace without persisting an initial snapshot.
7. The response receives `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a restrictive Permissions Policy, and the appropriate CSP. API responses use `Cache-Control: no-store`. Verified HTTPS on approved non-loopback hosts gets HSTS. Development documentation has a separate CSP for its UI assets. Errors retain their HTTP status and compatible `detail` shape.

## Endpoint inventory

Paths in this table are relative to `/api` unless they start at the application root.

| Access | Methods and endpoints |
| --- | --- |
| Public in both modes | `GET /` at the application root, `GET /api/health`, `GET /api/runtime` |
| Public development setup | `GET /auth/csrf`. `POST /auth/login`, `POST /auth/signup`, and `POST /auth/logout` require CSRF. Logout revokes the session if present. The entire auth router is unavailable in production. |
| Development documentation | Root-level `GET /docs`, `/docs/oauth2-redirect`, `/redoc`, and `/openapi.json` when `DEV_API_DOCS=true`. Production omits these routes and the root documentation link. |
| Authenticated workspace and cases | `GET /workspace`, `/workspace/work-items/{work_id}`, `/workspace/source-records`, `/cases`, and `/cases/{esr_id}`. `POST /workspace/commands` uses the existing command-role and idempotency rules. `POST /workspace/ai-review` retains the development and provider gates. |
| Intake and evidence | `GET /intake/exam-management/examples`. `POST /intake/esrs`, `/intake/esrs/inspect`, `/intake/exam-management/esrs`, `/intake/exam-management/examples/{scenario_id}`, `/intake/esrs/{esr_id}/documents`, `/intake/esrs/{esr_id}/documents/{document_id}/retry`, and `/intake/esrs/{esr_id}/document-review`. `PUT /intake/esrs/{esr_id}/document-review/decision`. Existing Intake or administrator access rules apply. |
| Triage, Scheduling, Clinical, and QA actions | `POST /triage/esrs/{esr_id}/prepare`, `/scheduling/match`, `/scheduling/match-coordinated`, `/clinical/{dbq_id}/upload-dbq`, `/clinical/{order_id}/upload-diagnostic`, `/clinical/{dbq_id}/validate-and-draft`, and `/qa/reviews/{review_id}/audit`. Existing stage roles and development restrictions apply. |
| Protected placeholders | The routes in [`backend/app/api/stages.py`](../../backend/app/api/stages.py) remain behind authentication and return their existing 501 response for authorized callers. This includes the stage-specific standalone API, VA exchange, audit, metrics, notifications, event-stream, and demo endpoints defined there. |

The production aggregate workspace and case API retain their administrator requirement. This layer introduces no case-level authorization redesign.

## Configuration and thresholds

Set JSON arrays in the environment or `backend/.env`, using [the example](../../backend/.env.example). Explicit `TRUSTED_HOSTS` replaces the development defaults. The defaults are `localhost`, `127.0.0.1`, `[::1]`, `terminal.local`, and `mdeng-ai.adople.in`, matching the current Vite hosts and local direct connections. `TRUSTED_ORIGINS` replaces the default origin list when nonempty. `FRONTEND_ORIGIN` remains included. The default list covers local Vite and API URLs and the existing approved Vite hosts. Add the exact scheme, host, and non-default port when using a different frontend URL.

`TRUSTED_PROXIES` defaults to `[]`. Set it to exact addresses or controlled CIDRs for the immediate proxies that overwrite or append forwarding metadata correctly. Launch Uvicorn with `--no-proxy-headers` so the ASGI scope retains the immediate peer and transport scheme. The Docker command uses this setting. `--no-access-log` avoids raw URL logging. The app also disables Uvicorn's built-in access logger. Custom hosting must apply equivalent transport and log configuration.

Production requires explicit hosts, HTTPS frontend origins, and positive `HSTS_MAX_AGE` (default `31536000`). Host and origin wildcards, catch-all trusted proxy networks, and HTTP production origins are rejected. The existing PostgreSQL and JWT configuration checks remain in effect. The HSTS header has no `includeSubDomains` or preload directive. `DEV_API_DOCS` defaults to true in development and cannot enable production documentation.

| Body budget | Variable | Default |
| --- | --- | ---: |
| Authentication | `AUTH_BODY_LIMIT_BYTES` | 16 KiB |
| General API | `API_BODY_LIMIT_BYTES` | 2 MiB |
| Clinical multipart request | `CLINICAL_UPLOAD_LIMIT_BYTES` | 8 MiB |
| Intake batch multipart request | `INTAKE_UPLOAD_LIMIT_BYTES` | 32 MiB |

These are request totals including multipart overhead. The bundled synthetic fixture directory is under 400 KiB and its largest file is about 121 KiB. The direct file caps are 5 MiB per document and 2 MiB per XML. The exchange parser retains its existing XML cap. Archive expansion remains a separate document-security concern.

| Request budget | Key | Variable | Default |
| --- | --- | --- | ---: |
| General API | Verified actor or anonymous client IP | `API_RATE_PER_MINUTE` | 180/min |
| Pre-authentication ceiling | Trusted client IP | `CLIENT_RATE_PER_MINUTE` | 1,200/min |
| Health checks | Trusted client IP, independent of API traffic | `HEALTH_RATE_PER_MINUTE` | 120/min |
| Workspace polling | Verified actor | `WORKSPACE_POLL_RATE_PER_MINUTE` | 120/min |
| Login | HMAC of normalized account identifier | `LOGIN_ACCOUNT_RATE_PER_MINUTE` | 5/min |
| Login abuse ceiling | Trusted client IP | `LOGIN_CLIENT_RATE_PER_MINUTE` | 25/min |
| Signup | Trusted client IP | `SIGNUP_RATE_PER_10_MINUTES` | 5/10 min |
| Uploads | Verified actor | `UPLOAD_RATE_PER_MINUTE` | 10/min |
| AI-triggering operations | Verified actor | `AI_RATE_PER_MINUTE` | 10/min |
| Mutations | Verified actor | `MUTATION_RATE_PER_MINUTE` | 60/min |

The normal frontend polls every two seconds, or about 30 requests/minute. Verified actors behind the same IP have separate general and polling buckets. CSRF token requests with verified sessions use the actor's API quota. Pre-login CSRF token requests use the anonymous quota. The higher IP ceilings leave shared-network room while bounding repeated credential checks and account rotation. The same account quota applies to known and unknown identifiers. Limits return `429` with `Retry-After` in whole seconds. `RATE_BUCKET_CAPACITY` defaults to 4,096 active identities per policy. Expired entries are pruned on traffic. New identities in a saturated policy wait for existing entries to expire. An idempotent replay still consumes HTTP budgets and returns the existing result without repeating the AI work.

## CSRF and operational logging

Development clients fetch `GET /api/auth/csrf` with the browser's cookie jar and include the returned `csrfToken` as `X-CSRF-Token` for writes. The endpoint returns a server-signed token tied to a same-site, HttpOnly nonce and the current session token, or the pre-login nonce if there is no session. Login, signup, and logout change the session binding. The React client requests a fresh token for each write and shares concurrent token requests. `Idempotency-Key` and `If-Match` remain available through the proxy and CORS.

The backend compares an explicit `Origin`, or the origin of `Referer` if present, with the configured allowlist. A claimed `Sec-Fetch-Site: same-origin` never overrides that decision. If both origin headers are missing, development writes still require the cookie and signed token. An explicit cross-site fetch classification without origin evidence is rejected. Bearer-only production clients use the existing authenticated request path without a cookie CSRF token.

The `mde_ng.request_security` logger emits JSON with UTC timestamp, generated request ID, event, method, route template, status, severity, reason, and a pseudonymous verified actor ID when available. It covers host, origin, CSRF, framing, payload, rate, authentication, authorization, validation, and server-error events. Event records omit body data, raw URLs, account identifiers, medical details, credentials, and exception strings. Multipart parser diagnostics emitted during requests are replaced with a generic message and the request ID. Only audited workflow messages are returned as public HTTP errors. Validation errors retain an array of generic messages and coarse locations, or the existing auth error string. Use normal Python log routing to collect the events. Upstream access and proxy logging need equivalent redaction.

## Files

| Change | Files |
| --- | --- |
| New request-security package | `backend/app/security/{__init__,middleware,policy,request_context,request_limits,rate_limiter,errors}.py` |
| New backend regressions | `backend/tests/security/{__init__,test_request_security}.py` |
| New implementation report | `docs/security/SECURITY_LAYER_01.md` |
| App, security configuration and API | `backend/app/main.py`, `backend/app/core/{config,security}.py`, `backend/app/api/{auth,cases,intake,stages,workspace}.py` |
| Account normalization, public business errors and log redaction | `backend/app/agents/intake/parser.py`, `backend/app/services/{accounts,clinical_pipeline,intake_store,node_runtime,qa_pipeline,qa_rules,scheduling,stage_ai,triage,triage_pipeline,workspace_store}.py`, `frontend/server/workspace.mjs`, `frontend/src/services/workflowService.ts` |
| Browser and hosting | `frontend/src/data/repositories/workspaceApi.ts`, `frontend/vite.config.mjs`, `frontend/worker/index.js`, `frontend/tests/sites-worker.test.mjs` |
| Environment and startup instructions | `backend/.env.example`, `backend/Dockerfile`, `backend/README.md`, `README.md` |
| Baseline failure fixes | `backend/app/services/reference_store.py`, `backend/tests/{scheduling_fixtures,test_coordinated_scheduling,test_stage3_scenarios,test_reference_store,test_stage2_resilience}.py` |

## Verification

Tests used synthetic fixtures and temporary SQLite files. AI calls in the security tests were mocked, and other test runs used offline settings. No production workflows or credentials were exercised.

| Check | Baseline | Post-change |
| --- | --- | --- |
| Backend unittest discovery | 41 passed, 4 failed | 76 passed, 0 failed |
| Security suite included in discovery | — | 31 passed |
| Frontend workspace | 17 passed | 17 passed |
| Frontend Intake | 6 passed | 6 passed |
| Frontend Sites | 4 passed | 5 passed |
| Frontend build and TypeScript | Passed | Passed |
| Ruff | 1,468 findings across the backend | Focused checks passed. Repository-wide legacy lint findings remain. |

The four baseline failures were resolved. `test_coordinated_matching_and_atomic_hold` and `test_scenario_1_multi_specialty_coordinated_visit` now use a self-contained SQLite scheduling fixture with three eligible, non-overlapping exams. The atomic hold test checks slot rollback on conflict. `test_missing_library_is_unavailable` verifies the reference store returns HTTP 503 for a missing table or an empty library. `test_circuit_breaker_recovers_after_cooldown_and_secondary_uses_native_tools` keeps provider availability mocked through its assertions and uses a controlled clock to verify the open, half-open, and closed states.

The new suite covers trusted hosts and proxies, correlation under concurrency, response headers, direct and streamed request limits, multipart cleanup on rejection or disconnect, client and actor quotas, cooldown and capacity, shared-network behavior, origin and CSRF handling, development sign-in and sign-out, production JWT and docs restrictions, safe errors and logs, workspace polling, Intake and Clinical uploads, mocked AI, idempotency, and rejected requests without workflow or model side effects.

Chromium verified sign-in and sign-out through real Vite and Uvicorn instances using a seeded temporary workspace. All six stage pages rendered, and the browser received separate document and API CSPs without a document policy violation.

The second validation added four regressions. Duplicate Origin headers caused preflight to fail. Signed-in users received separate CSRF quotas on a shared network. Successful Intake inspection and oversized-document rejection left a fresh workspace database unchanged. Malformed multipart logs contained only the generic diagnostic and request ID.

Disposable Uvicorn instances also passed direct HTTP and TLS checks. These covered host and forwarding-header policy, duplicate-origin rejection, streamed body limits, the development cookie lifecycle, HSTS for approved hosts, the loopback exemption, and production JWT admission and documentation restrictions. These production-mode checks used synthetic claims and exercised no PostgreSQL connection.

To run backend discovery from the repository root using a Python environment with `backend/requirements.txt` installed:

```bash
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
APP_ENV=dev INTAKE_PROVIDER=local \
  AZURE_OPENAI_API_KEY= AZURE_OPENAI_ENDPOINT= AZURE_OPENAI_DEPLOYMENT= \
  SECONDARY_LLM_URL= SECONDARY_LLM_API_KEY= \
  DATABASE_URL="sqlite:///$test_dir/workspace.sqlite3" \
  AUTH_DATABASE_PATH="$test_dir/accounts.sqlite3" PYTHONPATH=backend \
  python -m unittest discover -s backend/tests -v
```

Use `-s backend/tests/security` for the security suite alone. Run the frontend checks from `frontend/`:

```bash
npm run test:workspace
npm run test:intake
npm run build
npm run test:sites
node_modules/.bin/tsc --noEmit
```

For local verification, start the API with `python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 9090 --no-proxy-headers --no-access-log`, then run `npm --prefix frontend run dev`. With a synthetic account, sign in through Vite. Check that `/api/runtime` returns a request ID and `Cache-Control: no-store`, and that an authenticated write without `X-CSRF-Token` returns 403. The sign-in and authenticated writes through the browser obtain their tokens automatically.

## Limitations, hosting handoff, and rollback

- The rate limiter and CSRF signing key are process-local and reset on restart. An in-memory limiter is suitable only for the current single-process development deployment. A shared rate-limit backend and coordinated CSRF signing would be needed before multi-process use.
- Account throttling limits online guessing and can temporarily block attempts for a targeted account. Client ceilings can affect crowded NATs. The limits require observation with representative traffic before changing thresholds.
- Development signup retains its existing conflict response for duplicate addresses. Login returns the same failure and applies the same quota regardless of whether an account exists.
- HTTP servers can reject invalid protocol framing before the request reaches ASGI. Those responses may lack application-generated request IDs and headers. Connection concurrency, slow uploads, and total resource use across workers require ingress controls.
- The Vite development CSP permits inline tooling scripts and WebSocket connections for hot reload. The Sites worker uses a separate document CSP that permits same-origin scripts and inline styles used by React. Apply the Sites document policy at any production host serving `dist/client` directly. Configure the actual API origin in the document `connect-src` only if the production frontend and API use separate origins. The API policy should remain restrictive.
- Archive expansion controls, document scanning, distributed enforcement, case-level authorization, and tamper-evident clinical auditing fall outside Layer 1. Local tests exercise the production JWT and docs policy with test doubles and do not establish PostgreSQL deployment or VA authorization.
- Roll back by reverting the Layer 1 change set together in the backend and frontend, rebuilding the frontend, and restarting both services. Keep the database files in place. There is no database migration to reverse. Keep Uvicorn's forwarded-header rewriting and raw access logging disabled unless the restored deployment has an equivalent reviewed configuration.

## Control traceability

These mappings identify related controls for future assessment. [OWASP API Security Top 10 (2023)](https://api-security.owasp.org/editions/2023/en/0x00-header/) · [NIST SP 800-53 Rev. 5](https://doi.org/10.6028/NIST.SP.800-53r5)

| Layer 1 topic | OWASP API Security Top 10 (2023) | Related NIST SP 800-53 families and controls |
| --- | --- | --- |
| Existing identity verification, signed CSRF and login throttling | API2 Broken Authentication, API6 Unrestricted Access to Sensitive Business Flows | IA Identification and Authentication (IA-2, IA-5), AC Access Control (AC-7) |
| Preserve authenticated role gates and production restrictions | API5 Broken Function Level Authorization | AC Access Control (AC-3, AC-6) |
| Streaming body bounds and rate enforcement | API4 Unrestricted Resource Consumption | SC System and Communications Protection (SC-5), SI System and Information Integrity (SI-10) |
| Trusted host and origin, proxy configuration, response headers, and safe errors | API8 Security Misconfiguration | CM Configuration Management (CM-6), SC System and Communications Protection (SC-7, SC-8), SI System and Information Integrity (SI-11) |
| Development-only documentation and route inventory | API9 Improper Inventory Management | CM Configuration Management (CM-8) |
| Correlated and redacted operational events | API8 Security Misconfiguration | AU Audit and Accountability (AU-2, AU-3, AU-12) |
