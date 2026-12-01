# Security Layer 2 · Authentication and Session Security

## Architecture and threat model

MDE-NG uses FastAPI dependencies and Layer 1 request middleware to verify identity before protected operations. Development accounts and opaque sessions use a separate SQLite account store. Production accepts HS256 bearer tokens from a configured upstream issuer. The account store, development authentication router, and simulated workflow writes are unavailable in production. The [Layer 1 report](SECURITY_LAYER_01.md) documents the request admission order, origin rules, quotas, and workflow routes.

The previous account store already used unique email addresses, salted scrypt with dummy verification, fresh random tokens after login, session digests, strict HttpOnly cookies, revocation on logout, and an absolute session lifetime. Remaining gaps included public signup by default, a single unversioned password work factor, no account-wide revocation for sensitive changes, no idle deadline or session cap, an ephemeral-only CSRF key without token expiry, and inconsistent JWT claim typing and forwarding trust at the development proxy.

Layer 2 addresses guessing and login enumeration, unintended account creation, role injection, session theft or reuse, unattended workstations, CSRF, untrusted transport metadata, malformed bearer credentials, and secret exposure in logs. SQLite file access, the browser and device, trusted reverse proxies, and the production issuer remain security boundaries. The application assumes controlled use of synthetic data in development.

## Authentication and session flow

1. The browser loads the public runtime settings and requests a signed CSRF token for an unsafe development request. The nonce stays in an HttpOnly cookie. The token binds to that nonce and the verified session when one exists.
2. Layer 1 checks host, transport, origin, request size, and rate limits. Login also checks the normalized account bucket before scrypt. Unknown, disabled, corrupted, and wrong-password cases receive the same 401 detail. Dummy verification approximates the work for an existing account. There is no permanent account lockout.
3. After verification, a transaction rechecks current account state and a security revision. The service generates a fresh 256-bit token and stores its SHA-256 digest. The former browser token is revoked and the CSRF nonce is rotated. If the account is at its limit, the oldest active session is evicted. When creation times tie, insertion order decides.
4. Protected requests verify the session digest, current account status and role, and both server-side deadlines. The session moves from active to expired or revoked. Terminal tokens cannot authenticate again. A fresh login starts a new session and never extends a previous absolute deadline.
5. A visible workspace sends explicit CSRF-protected activity after trusted pointer or keyboard input and coalesces requests. The backend throttles timestamp writes. Two-second workspace polls, health checks, and CSRF token reads do not renew idle time. A protected 401 or successful sign-out discards workspace state, unmounts case views, and stops polling. Unsaved clinical drafts held in memory are cleared on session end. Save work using the existing workflow controls.

Session creation, activity, and invalidation use SQLite transactions with current-state checks. Login rechecks the security revision after password verification so an overlapping role change, disablement, or all-session revocation cannot issue a session based on the old state. Session validity does not depend on the user's IP staying the same.

## Passwords and account administration

- New passwords accept 15 to 128 Unicode code points by default, including spaces and long passphrases. The service compares the complete UTF-8 password and does not truncate it. It rejects passwords matching the normalized account identifier, email local part, or an offline common-password snapshot. There is no mandatory composition rule.
- Verifier version 1 uses scrypt with `N=32768`, `r=8`, and `p=3`, a fresh 16-byte salt, and a constant-time comparison. Four derivations may run concurrently per process. Each uses an approximately 32 MiB working set with OpenSSL's 64 MiB per-call allocation ceiling. Version 0 uses the previous `p=1` parameters and is upgraded after successful verification using a conditional update. A legacy mismatch runs additional dummy work. A weak legacy password remains usable until the account changes it.
- Five local measurements per case gave median times of 115 ms for legacy verification success before upgrade, 321 ms for legacy mismatch, 300 ms for current verification, and 300 ms for an unknown account. These are host measurements. Scheduler and storage variation still affect response times.
- The blocklist contains 10,902 deduplicated case-folded fingerprints for source entries of 15 to 128 code points. It uses a pinned offline SecLists snapshot. The upstream source SHA-256 is `424a3e03a17df0a2bc2b3ca749d81b04e79d59cb7aeec8876a5a3f308d0caf51`. The [source list](https://github.com/danielmiessler/SecLists/blob/16f750cd4548d4508bab061f474cda9a63da00f6/Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt) and the [bundled license](../../backend/app/security/PASSWORD_BLOCKLIST_LICENSE.txt) identify its provenance. The snapshot is a limited list of common credentials.
- `admin-provisioned` is the default. A local operator runs `python -m app.provision_account --role admin` with hidden prompts. The same command supports the existing staff roles. `disabled` closes both provisioning paths. `self-register` explicitly enables browser signup for the Intake role only and leaves the CLI available. The unique SQLite email constraint prevents overwrites. Duplicate self-registration returns 409, so that optional mode can reveal conflicts. It has no account lookup endpoint.
- An administrator can disable, reactivate, or change the role of another account. The service verifies current admin access inside the transaction and rejects self-administration. A role or status change increments the account's security revision and revokes all its sessions. Reactivation requires a new sign-in. An authenticated password change requires the current password, CSRF, and a separate rate-limit check. A successful change atomically updates the verifier and revokes all sessions. There is no public recovery endpoint.

### Development API

| Endpoint | Admission and effect |
| --- | --- |
| `GET /api/auth/csrf` | Local auth transport and origin policy. Returns a short-lived token for the current session or pre-login nonce. Clears an unusable session cookie. |
| `POST /api/auth/login` | Pre-login or session CSRF plus client and account quotas. Issues a new session. |
| `POST /api/auth/signup` | Same CSRF policy, signup quotas, and explicit self-registration mode. Creates an Intake account and session. |
| `POST /api/auth/activity` | Active authenticated session and CSRF. Updates idle activity when due. |
| `POST /api/auth/logout` | Active session and CSRF. Revokes the current token and removes both auth cookies. |
| `POST /api/auth/logout-all` | Active session and CSRF. Revokes every session belonging to the verified account. |
| `POST /api/auth/password` | Active session, CSRF, rate limit and current password. Changes the password and ends all sessions. |
| `PATCH /api/auth/accounts/{account_id}` | Active admin session and CSRF. Accepts `active` and/or `role` for another account. |

The existing public health and runtime routes remain available. The runtime response exposes limited development sign-in form settings. Production returns 404 for the development authentication endpoints and retains the existing authorization and workflow restrictions.

## Cookies, CSRF, and transport

`mde_session` and `mde_csrf_nonce` retain their names and `Path=/`. They are host-only, HttpOnly, SameSite Strict, and marked Secure over verified HTTPS. The server aligns the session cookie's maximum age with its absolute lifetime and deletes cookies with matching attributes. The client keeps CSRF responses in memory for pending requests. The session token stays in the cookie jar.

The CSRF signature binds a timestamp, nonce, and session to a domain-separated HMAC-SHA256. The server rejects modified, expired, duplicate, and mismatched tokens. A configured dedicated 32-byte hex key keeps valid tokens usable across service restarts within their normal lifetime. Changing the key invalidates existing CSRF tokens. The browser fetches a fresh token for future writes. Revoking a session invalidates its token binding. An ephemeral process key is allowed by default for loopback development only, where host and verified client both resolve to loopback.

The Vite development and preview proxy keeps the original Host and strips inbound forwarding headers. A direct non-loopback Vite connection cannot claim a loopback Host to obtain the plaintext exception. For approved remote HTTPS development, use a trusted ingress with an explicit host and origin. Route `/api` directly from that ingress to the backend if it terminates TLS. Set `TRUSTED_PROXIES` to the ingress's controlled source addresses and configure it to overwrite forwarded transport metadata. Provide a dedicated CSRF key. Launch Uvicorn with `--no-proxy-headers --no-access-log`. Local HTTP via Vite remains supported.

## Production bearer tokens

The API accepts one `Authorization: Bearer` credential. It verifies the signature with HS256, the exact configured issuer and audience, an integer expiration, a nonempty string subject and name, and an allowed role. Optional `iat` and `nbf` must be integer NumericDates before expiration and within the configured skew. The default skew is zero. The production secret must be distinct from the CSRF key, contain at least 32 bytes, and pass basic placeholder and variety checks. Generate it with a cryptographically secure source.

This is the contract enforced by the code and exercised with synthetic issuer tokens. A live upstream issuer and its claim mapping, key distribution, key rotation, token lifetime policy, and revocation behavior remain deployment dependencies. The app does not issue, refresh, or individually revoke production tokens. The existing production PostgreSQL read path and disabled write operations were left in place.

## Configuration

Set these values in the backend environment. See the [example](../../backend/.env.example). Production validation also retains the restrictions for PostgreSQL, trusted hosts and origins, HSTS, and authentication.

| Variable | Default and behavior |
| --- | --- |
| `AUTH_REGISTRATION_MODE` | `admin-provisioned`. Also accepts `disabled` and development-only `self-register`. |
| `AUTH_PASSWORD_MIN_LENGTH` | `15`. Cannot exceed the configured maximum. |
| `AUTH_PASSWORD_MAX_LENGTH` | `128`. Range 64 to 128 for new passwords. Login accepts up to 128 for legacy compatibility. |
| `AUTH_SESSION_IDLE_TIMEOUT_SECONDS` | `1800` (30 minutes). Server-enforced inactivity deadline. |
| `AUTH_SESSION_ABSOLUTE_TIMEOUT_SECONDS` | Unset. Uses `SESSION_MINUTES` with its existing default of 480 minutes if unset. |
| `AUTH_SESSION_ACTIVITY_UPDATE_SECONDS` | `60`. Must be shorter than idle, and idle must be at most absolute. |
| `AUTH_MAX_ACTIVE_SESSIONS` | `3`. Range 1 to 10. |
| `AUTH_CSRF_SIGNING_SECRET` | Unset for loopback only. Generate 32 random bytes with `openssl rand -hex 32` and store the value securely. Required for non-loopback HTTPS authentication. |
| `AUTH_ALLOW_EPHEMERAL_CSRF` | `true` for a verified loopback host and client. Setting it to false in development requires a configured key. |
| `AUTH_CSRF_TOKEN_TTL_SECONDS` | `300`. Range 15 to 900. |
| `AUTH_JWT_CLOCK_SKEW_SECONDS` | `0`. Range 0 to 120. |
| `AUTH_DATABASE_PATH` | `backend/data/mde-ng-accounts.sqlite3`. Relative paths start at `backend/`. Use a separate account database. |

Layer 1 API, signup, login, origin, body, idempotency, and workflow mutation controls remain in effect. Defaults include five login requests per normalized account per minute and 25 per verified client per minute, plus five signups per client per ten minutes. Password verification for changes uses a separate per-actor budget of five attempts per minute. Rate-limit state is process-local.

## Account database migration

The separate account database moves from SQLite `user_version=0` to `1`. The migration adds account activity state, password verifier version, security revision, and UTC provisioning, password-change, and last-authentication timestamps. Legacy dates remain unset when they cannot be reconstructed. Existing account IDs, email addresses, roles, salts, and verifiers are preserved. Sessions gain creation and activity timestamps and an account index. Migration invalidates legacy sessions so they can be recreated with the new expiry policy. Workspace records and the workspace schema are outside this migration.

Fresh account stores initialize automatically. The server leaves a legacy account database unchanged and reports a migration requirement before account access. The development worker starts after the account database is ready. The supplied account and workspace files retained their original sizes and modification times during implementation.

To migrate an existing account database, stop the backend and run the following from the repository root with the environment that normally starts the API. If the virtual environment is in `backend/venv`, replace `.venv/bin/python` with `backend/venv/bin/python`. Use a new private backup path and restart the backend afterward.

```bash
.venv/bin/python -m app.provision_account --migrate \
  --backup backend/data/mde-ng-accounts.pre-layer-02.sqlite3
```

The CLI takes a SQLite online backup into a new owner-only file before altering the configured account store. It refuses to overwrite an existing backup. Recheck `AUTH_DATABASE_PATH` if different files are used for testing and development. Have users sign in again after the service starts.

For rollback, stop the API and retain a secure backup of the current version 1 account store. Restore the matching pre-Layer 2 backend and frontend source and rebuild the frontend. Restore the version 0 backup into a separate private account file and configure the old application to use it. Delete old session rows from that restored copy before restarting to prevent old tokens from becoming active again. Changes made to accounts after migration may require manual reconciliation. Leave the workspace database in place.

## Operational security events

The existing `mde_ng.request_security` logger emits sanitized JSON events for sign-in outcomes, registration policy, provisioning, role and status changes, password changes, session creation, expiry, revocation and eviction, JWT rejection, and authentication configuration problems. Events use UTC, a request correlation ID when available, outcome and severity, and a process-pseudonymous actor ID when known. Request failures keep the Layer 1 method and route template. Credentials, verifiers, tokens, and case data are excluded. Collect the logs through existing process logging. Proxy and ingress access logs require equivalent redaction.

## Verification

| Check | Baseline | Layer 2 |
| --- | --- | --- |
| Backend unittest discovery | 76 passed | 96 passed, including 20 new Layer 2 tests |
| Standalone security suite | 31 passed | 51 passed |
| Frontend workspace, Intake, Sites | 17, 6, 5 passed | 17, 6, 5 passed |
| Frontend build and TypeScript | Passed | Passed |
| Focused Ruff | Passed | Passed for the security package, authentication code, settings, bootstrap, provisioning, and security tests |
| Chromium with real Vite and Uvicorn | Layer 1 sign-in, sign-out, stage pages | Passed sign-in failure and success, reload restoration, six stage pages, user activity, idle expiry, workspace teardown, cessation of polling, no automatic login retry, CSRF, and sign-out |
| Direct disposable HTTP and TLS | Layer 1 policy checks | Passed trust-boundary and forwarding checks, CSRF, secure cookie issue and deletion, HSTS, and production JWT admission and write restrictions |

The automated backend cases cover credentials and migration, concurrent signup and session caps, separate idle and absolute expiration, logout and revocation scope, role and account changes, verified HTTPS and spoofed forwarding, CSRF across expiry and rekeying, strict JWT admission, configuration validation, and redacted security events. The original Layer 1 suite still covers request limits, origin validation, rate limits, and idempotency. Its signup fixture explicitly enables the optional development signup mode. Chromium used a synthetic workspace and a short server idle timeout so normal workspace polls crossed the expiry deadline. The Vite proxy also rejected a non-loopback socket presenting a loopback Host on the local test network. The interactive CLI was verified with hidden input, an isolated legacy schema, and an owner-only SQLite backup.

Run the backend suites in an isolated environment from the repository root:

```bash
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
export APP_ENV=dev INTAKE_PROVIDER=local
export AZURE_OPENAI_API_KEY= AZURE_OPENAI_ENDPOINT= AZURE_OPENAI_DEPLOYMENT=
export SECONDARY_LLM_URL= SECONDARY_LLM_API_KEY=
export DATABASE_URL="sqlite:///$test_dir/workspace.sqlite3"
export AUTH_DATABASE_PATH="$test_dir/accounts.sqlite3" PYTHONPATH=backend
python -m unittest discover -s backend/tests -v
python -m unittest discover -s backend/tests/security -v
```

From `frontend/`, run:

```bash
npm run test:workspace
npm run test:intake
npm run test:sites
npm run build
node_modules/.bin/tsc --noEmit
```

For the browser test, start Uvicorn and Vite against an isolated, seeded development workspace. Use `AUTH_SESSION_IDLE_TIMEOUT_SECONDS=14` and `AUTH_SESSION_ACTIVITY_UPDATE_SECONDS=1`, then provision a synthetic administrator with the CLI. Configure `FRONTEND_ORIGIN` to the exact Vite URL. Install a compatible Playwright and Chromium in a test environment and run the tracked script from the repository root.

```bash
export MDE_BROWSER_ORIGIN=http://localhost:5173
export PLAYWRIGHT_MODULE=/absolute/path/to/node_modules/playwright/index.mjs
export MDE_TEST_EMAIL=browser-fixture@example.invalid
read -rs MDE_TEST_PASSWORD
export MDE_TEST_PASSWORD
node frontend/tests/session-security.browser.mjs
unset MDE_TEST_PASSWORD
```

Set `CHROMIUM_BINARY` only if using a separately installed browser. Production checks use synthetic JWTs and a test-double read dependency, plus a live TLS instance that exercises admission and disabled writes without accessing PostgreSQL. Verification used temporary databases, offline providers, and synthetic records. Repository-wide Ruff still reports pre-existing findings outside the focused authentication checks.

## Changed files

- New backend controls in `backend/app/security/password_policy.py` and `authentication_events.py`, with the packaged blocklist and license in the same directory.
- Backend integration in `backend/app/core/config.py`, `core/security.py`, `services/accounts.py`, `api/auth.py`, `api/workspace.py`, `security/middleware.py`, `security/policy.py`, `main.py`, and `provision_account.py`. Packaging and operator defaults are in `backend/pyproject.toml` and `backend/.env.example`.
- Frontend integration in `frontend/src/context/DemoSignIn.tsx`, `context/WorkspaceContext.tsx`, `data/repositories/workspaceApi.ts`, `App.tsx`, `WorkspaceNavigation.tsx`, and `frontend/vite.config.mjs`.
- Regression coverage in `backend/tests/security/test_authentication_security.py`, the existing `test_request_security.py` fixture, and `frontend/tests/session-security.browser.mjs`. Operator guidance is in the root and backend READMEs and this report.

## Remaining dependencies and risks

- Local passwords are intended for the controlled development workspace. Workforce federation, phishing-resistant MFA, secure account recovery, and managed workstation and presence assurance require separately approved integrations.
- A stolen active cookie may be used until revocation or expiry. Authenticated in-flight work already admitted may finish after administrative revocation. Subsequent requests revalidate server-side.
- Local blocklist coverage is finite. Verification timing can vary with storage and machine load. The rate limiter and ephemeral keys are process-local. Multi-instance operation needs shared enforcement and managed key lifecycle.
- The production edge must terminate TLS, apply the documented header trust policy, and manage issuer key distribution, expiry, and revocation. No real PostgreSQL deployment or live issuer was verified.
- Operational logs remain ordinary application logs. Durable audit protection, retention policy, and account or case authorization redesign are later layers.

## Control traceability

| Implemented evidence | Reference mapping |
| --- | --- |
| Generic login failure, rate limits, scrypt and blocklist, strict bearer verification | OWASP API2 Broken Authentication. NIST SP 800-53 IA-2 and IA-5. NIST SP 800-63B authenticator management and verifier guidance. |
| Admin provisioning and transactional lifecycle operations under verified roles | OWASP API5 Broken Function Level Authorization. NIST SP 800-53 AC-2 and AC-3. |
| Idle and absolute deadlines, session rotation, scoped revocation and CSRF | OWASP API2. NIST SP 800-53 AC-12 and SC-23. NIST SP 800-63B session management guidance. |
| Sanitized request-correlated security events | NIST SP 800-53 AU-2, AU-3, and AU-12. |

Traceability describes implemented controls and test evidence. No independent federal authentication assurance level or authorization has been established. [OWASP API Security Top 10](https://owasp.org/API-Security/editions/2023/en/0x11-t10/), [NIST SP 800-53 Rev. 5](https://doi.org/10.6028/NIST.SP.800-53r5), [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)
