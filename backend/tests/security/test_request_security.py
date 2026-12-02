import asyncio
import json
import logging
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from jose import jwt
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from starlette import formparsers

from app.core.config import Settings, settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models import (CaseAccessGrant, CaseOrganization, ExaminerIdentityBinding,
                        IdempotencyRecord, Organization, OutboxJob, StaffOrganizationMembership,
                        Stage3Examiner, WorkspaceSnapshot)
from app.security.errors import SecurityRejection
from app.security.rate_limiter import RateLimiter
from app.services.accounts import (
    SESSION_COOKIE,
    create_account,
    create_session,
    initialize_accounts,
)
from app.services.intake_processing import MAX_FILE_BYTES
from app.services.workspace_store import WORKSPACE_ID, get_state

LOCAL = "http://localhost:5173"
PASSWORD = "a-synthetic-password"
EMAIL = "examiner@example.invalid"
EVENT_LOG = "mde_ng.request_security"


class SecurityHttpTests(unittest.TestCase):
    def setUp(self):
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)
        folder = Path(self.resources.enter_context(TemporaryDirectory()))
        self.resources.enter_context(
            patch.multiple(
                settings,
                app_env="dev",
                intake_provider="local",
                document_scanner="synthetic",
                frontend_origin=LOCAL,
                trusted_hosts=["localhost", "127.0.0.1", "::1", "approved.example.invalid"],
                trusted_origins=[
                    LOCAL,
                    "http://127.0.0.1:5173",
                    "https://approved.example.invalid",
                ],
                trusted_proxies=[],
                auth_database_path=folder / "accounts.sqlite3",
                auth_registration_mode="self-register",
                dev_api_docs=True,
            )
        )
        self.engine = create_engine(f"sqlite:///{folder / 'workspace.sqlite3'}")
        self.resources.callback(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        initialize_accounts()
        self.clock = 0.0
        self.actor = create_account(EMAIL, PASSWORD, role="intake")
        self.app = self.new_app()
        self.client = self.new_client(self.app)

    def new_app(self):
        app = create_app()
        app.state.request_limiter.clock = lambda: self.clock

        def test_db():
            with Session(self.engine) as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        return app

    def new_client(self, app, base_url=LOCAL, ip="127.0.0.1"):
        client = TestClient(app, base_url=base_url, client=(ip, 50001))
        self.addCleanup(client.close)
        return client

    def sign_in(self, client=None, actor=None):
        client = client or self.client
        client.cookies.set(SESSION_COOKIE, create_session(actor or self.actor, None))

    def assign_fixture(self, db, actor, esr_id):
        org = "fixture-org"
        db.add_all([
            Organization(organization_id=org, name="Fixture organization"),
            StaffOrganizationMembership(account_id=actor, organization_id=org),
            CaseOrganization(esr_id=esr_id, organization_id=org, assigned_by="fixture-admin"),
            CaseAccessGrant(account_id=actor, esr_id=esr_id, organization_id=org,
                            granted_by="fixture-admin"),
        ])

    def csrf_headers(self, client=None):
        client = client or self.client
        response = client.get("/api/auth/csrf")
        self.assertEqual(response.status_code, 200)
        return {"X-CSRF-Token": response.json()["csrfToken"]}

    def snapshot_counts(self):
        with Session(self.engine) as db:
            return tuple(
                db.scalar(select(func.count()).select_from(table))
                for table in (WorkspaceSnapshot, OutboxJob, IdempotencyRecord)
            )

    def assert_security_headers(self, response, *, api=True):
        self.assertEqual(UUID(response.headers["X-Request-ID"]).version, 4)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("camera=()", response.headers["Permissions-Policy"])
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        if api:
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_untrusted_host_is_rejected_and_logged_without_raw_values(self):
        with self.assertLogs(EVENT_LOG, level="WARNING") as logs:
            response = self.client.get(
                "/api/runtime?note=sensitive-query",
                headers={
                    "Host": "untrusted.example.invalid",
                    "X-Forwarded-Host": "localhost",
                },
            )
        self.assertEqual(response.status_code, 400)
        self.assert_security_headers(response)
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["event"], "invalid_host")
        self.assertEqual(event["route"], "/api/runtime")
        self.assertEqual(event["request_id"], response.headers["X-Request-ID"])
        self.assertNotIn("untrusted.example.invalid", logs.output[0])
        self.assertNotIn("sensitive-query", logs.output[0])

    def test_approved_hosts_and_headers(self):
        for url in (
            LOCAL,
            "http://127.0.0.1:9090",
            "http://[::1]:9090",
            "https://approved.example.invalid",
        ):
            with self.subTest(url=url):
                response = self.new_client(self.app, url).get("/api/runtime")
                self.assertEqual(response.status_code, 200)
                self.assert_security_headers(response)
                self.assertEqual(
                    "Strict-Transport-Security" in response.headers, url.startswith("https")
                )
        response = self.client.get(
            "/api/runtime", headers=[("Host", "localhost"), ("Host", "localhost")]
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(
            "Strict-Transport-Security",
            self.new_client(self.app, "https://localhost").get("/api/runtime").headers,
        )

    def test_request_id_is_unique_across_concurrent_requests(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(
                    lambda _: self.client.get(
                        "/api/runtime", headers={"X-Request-ID": "untrusted-id"}
                    ),
                    range(24),
                )
            )
        self.assertEqual(len({response.headers["X-Request-ID"] for response in responses}), 24)
        for response in responses:
            self.assert_security_headers(response)

    def test_spoofed_forwarded_headers_cannot_replace_host_scheme_or_rate_key(self):
        with patch.object(settings, "api_rate_per_minute", 2):
            client = self.new_client(self.new_app(), "http://approved.example.invalid")
            for index in range(3):
                response = client.get(
                    "/api/runtime",
                    headers={
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "other.invalid",
                        "X-Forwarded-For": f"203.0.113.{index + 1}",
                        "X-User-ID": str(index),
                    },
                )
                self.assertEqual(response.status_code, 200 if index < 2 else 429)
                self.assertNotIn("Strict-Transport-Security", response.headers)

    def test_explicit_proxy_may_forward_https_and_nearest_untrusted_client(self):
        with patch.multiple(settings, trusted_proxies=["192.0.2.10/32"], api_rate_per_minute=1):
            client = self.new_client(
                self.new_app(), "http://approved.example.invalid", ip="192.0.2.10"
            )
            headers = {"X-Forwarded-For": "203.0.113.1, 198.51.100.2", "X-Forwarded-Proto": "https"}
            response = client.get("/api/runtime", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn("Strict-Transport-Security", response.headers)
            headers["X-Forwarded-For"] = "203.0.113.9, 198.51.100.2"
            self.assertEqual(client.get("/api/runtime", headers=headers).status_code, 429)
            headers["X-Forwarded-For"] = "203.0.113.9, 198.51.100.3"
            self.assertEqual(client.get("/api/runtime", headers=headers).status_code, 200)

    def test_malformed_content_length_is_rejected(self):
        for headers in (
            [("Content-Length", "-1")],
            [("Content-Length", "0, 0")],
            [("Content-Length", "0"), ("Content-Length", "0")],
            [("Content-Length", "0"), ("Transfer-Encoding", "chunked")],
            [("Content-Length", "4")],
        ):
            with self.subTest(headers=headers):
                response = self.client.get("/api/runtime", headers=headers)
                self.assertEqual(response.status_code, 400)
                self.assert_security_headers(response)

    def test_oversized_json_and_multipart_rejected_before_workflow_or_ai(self):
        self.sign_in()
        headers = self.csrf_headers()
        with (
            patch.multiple(
                settings,
                api_body_limit_bytes=1024,
                clinical_upload_limit_bytes=1024,
                intake_upload_limit_bytes=1024,
            ),
            patch("app.api.workspace.generate_stage_review") as ai,
            patch("app.api.intake.intake_uploads") as unpack,
        ):
            for path, request in (
                ("/api/workspace/ai-review", {"json": {"entityId": "x" * 1100}}),
                ("/api/intake/esrs", {"files": {"file": ("fixture.txt", b"x" * 1100)}}),
                (
                    "/api/clinical/test-dbq/upload-dbq",
                    {"files": {"file": ("fixture.txt", b"x" * 1100)}},
                ),
                ("/api/auth/login", {"json": {"email": "x" * 17000}}),
            ):
                with self.subTest(path=path):
                    response = self.client.post(path, headers=headers, **request)
                    self.assertEqual(response.status_code, 413)
                    self.assert_security_headers(response)
            ai.assert_not_called()
            unpack.assert_not_called()
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_oversized_or_disconnected_streams_stop_before_handlers(self):
        self.sign_in()
        headers = self.csrf_headers()
        with patch.multiple(settings, intake_upload_limit_bytes=1024, api_body_limit_bytes=1024):
            response = self.client.post(
                "/api/workspace/ai-review",
                content=iter([b'{"x":"', b"y" * 1200, b'"}']),
                headers={**headers, "Content-Type": "application/json"},
            )
            self.assertEqual(response.status_code, 413)
            response = self.client.post(
                "/api/qa/reviews/fixture/audit", content=iter([b"x" * 1200]), headers=headers
            )
            self.assertEqual(response.status_code, 413)

            # Use raw ASGI messages to verify cleanup after a part has already been opened.
            part_headers = (
                b"--test\r\n"
                b'Content-Disposition: form-data; name="file"; filename="test.txt"\r\n\r\n'
            )
            first = part_headers + b"a" * 128
            headers = {
                **headers,
                "Host": "localhost",
                "Content-Type": "multipart/form-data; boundary=test",
                "Cookie": "; ".join(
                    f"{cookie.name}={cookie.value}" for cookie in self.client.cookies.jar
                ),
            }
            real_spool = formparsers.SpooledTemporaryFile
            files = []

            def track_file(*args, **kwargs):
                file = real_spool(*args, **kwargs)
                files.append(file)
                return file

            for terminal in (
                {"type": "http.disconnect"},
                {"type": "http.request", "body": b"x" * 1024},
            ):
                with self.subTest(terminal=terminal["type"]):
                    files.clear()
                    with patch.object(formparsers, "SpooledTemporaryFile", side_effect=track_file):
                        messages = self.send_raw(
                            "/api/intake/esrs",
                            headers,
                            [
                                {"type": "http.request", "body": first, "more_body": True},
                                terminal,
                            ],
                        )
                    self.assertTrue(files and all(file.closed for file in files))
                    if terminal["type"] == "http.disconnect":
                        self.assertEqual(messages, [])
                    else:
                        self.assertEqual(messages[0]["status"], 413)
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def send_raw(self, path, headers, chunks):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "root_path": "",
            "query_string": b"",
            "server": ("localhost", 9090),
            "client": ("127.0.0.1", 50200),
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        }
        received = iter(chunks)
        sent = []

        async def receive():
            return next(received, {"type": "http.disconnect"})

        async def send(message):
            sent.append(message)

        asyncio.run(self.app(scope, receive, send))
        return sent

    def test_login_limits_normalize_identifier_and_run_before_password_verification(self):
        token = self.csrf_headers()
        with patch("app.api.auth.authenticate", return_value=None) as authenticate:
            for account in (EMAIL, f" {EMAIL.upper()} ", EMAIL, EMAIL, EMAIL):
                response = self.client.post(
                    "/api/auth/login", headers=token, json={"email": account, "password": PASSWORD}
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {"detail": "Email or password is incorrect."})
            response = self.client.post(
                "/api/auth/login", headers=token, json={"email": EMAIL, "password": PASSWORD}
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "60")
            self.assert_security_headers(response)
            self.assertEqual(authenticate.call_count, 5)
            response = self.client.post(
                "/api/auth/login",
                headers=token,
                json={"email": "other@example.invalid", "password": PASSWORD},
            )
            self.assertEqual(response.status_code, 401)
            self.clock += 60
            response = self.client.post(
                "/api/auth/login", headers=token, json={"email": EMAIL, "password": PASSWORD}
            )
            self.assertEqual(response.status_code, 401)

    def test_general_limit_recovers_and_health_has_independent_budget(self):
        with patch.object(settings, "api_rate_per_minute", 2):
            client = self.new_client(self.new_app())
            self.assertEqual([client.get("/api/runtime").status_code for _ in range(2)], [200, 200])
            self.clock += 20.5
            response = client.get("/api/runtime")
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "40")
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.clock += 39.5
            self.assertEqual(client.get("/api/runtime").status_code, 200)

    def test_signup_has_separate_quota_before_database_or_hashing(self):
        with (
            patch.object(settings, "signup_rate_per_10_minutes", 1),
            patch("app.api.auth.create_account") as create,
        ):
            create.return_value = self.actor
            response = self.client.post(
                "/api/auth/signup",
                headers=self.csrf_headers(),
                json={"email": "new@example.invalid", "password": PASSWORD},
            )
            self.assertEqual(response.status_code, 201)
            response = self.client.post(
                "/api/auth/signup",
                headers=self.csrf_headers(),
                json={"email": "newer@example.invalid", "password": PASSWORD},
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "600")
            create.assert_called_once()

    def test_shared_network_and_two_second_workspace_polling(self):
        first = self.client
        second = self.new_client(self.app)
        self.sign_in(first)
        self.sign_in(second, create_account("second@example.invalid", PASSWORD))
        with patch.object(settings, "api_rate_per_minute", 40):
            for _ in range(30):
                self.assertEqual(first.get("/api/workspace").status_code, 200)
                self.assertEqual(second.get("/api/workspace").status_code, 200)
                self.clock += 2
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_signed_in_clients_share_no_csrf_quota_with_each_other(self):
        first = self.client
        second = self.new_client(self.app)
        self.sign_in(first)
        self.sign_in(second, create_account("coworker@example.invalid", PASSWORD))
        with patch.object(settings, "api_rate_per_minute", 2):
            for client in (first, second, first, second):
                self.assertEqual(client.get("/api/auth/csrf").status_code, 200)
            self.assertEqual(first.get("/api/auth/csrf").status_code, 429)
            anonymous = self.new_client(self.app)
            self.assertEqual(anonymous.get("/api/auth/csrf").status_code, 200)

    def test_preflight_rejects_an_ambiguous_origin(self):
        response = self.client.options(
            "/api/workspace/commands",
            headers=[
                ("Origin", LOCAL),
                ("Origin", "https://untrusted.example.invalid"),
                ("Access-Control-Request-Method", "POST"),
            ],
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        self.assert_security_headers(response)

    def test_explicitly_untrusted_origin_is_rejected_even_with_fetch_site(self):
        self.sign_in()
        headers = {
            **self.csrf_headers(),
            "Origin": "https://untrusted.example.invalid",
            "Sec-Fetch-Site": "same-origin",
        }
        with self.assertLogs(EVENT_LOG, level="WARNING") as logs:
            response = self.client.post("/api/clinical/sensitive-case/upload-dbq", headers=headers)
        self.assertEqual(response.status_code, 403)
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["event"], "unauthorized_origin")
        self.assertEqual(event["route"], "/api/clinical/{dbq_id}/upload-dbq")
        self.assertNotIn("sensitive-case", logs.output[0])
        self.assertEqual(
            self.client.get("/api/auth/csrf", headers={"Origin": "null"}).status_code, 403
        )

    def test_csrf_binds_token_to_nonce_and_current_session(self):
        pre_login = self.csrf_headers()
        self.sign_in()
        missing = self.client.post("/api/workspace/commands", json={})
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout", headers=pre_login).status_code, 403)
        different = self.new_client(self.app)
        self.sign_in(different)
        self.assertEqual(
            different.post("/api/auth/logout", headers=self.csrf_headers()).status_code, 403
        )
        local = {**self.csrf_headers(), "Referer": f"{LOCAL}/dashboard"}
        self.assertEqual(
            self.client.post("/api/workspace/commands", headers=local, json={}).status_code, 422
        )
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_login_signup_logout_and_preflight(self):
        login = {"email": EMAIL, "password": PASSWORD}
        signup = {"email": "new@example.invalid", "password": PASSWORD}
        for path, payload in (("login", login), ("signup", signup)):
            self.assertEqual(self.client.post(f"/api/auth/{path}", json=payload).status_code, 403)
        allowed = self.client.options(
            "/api/workspace/commands",
            headers={
                "Origin": LOCAL,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-csrf-token,idempotency-key,if-match",
            },
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.headers["Access-Control-Allow-Origin"], LOCAL)
        self.assert_security_headers(allowed)
        rejected = self.client.options(
            "/api/workspace/commands",
            headers={
                "Origin": "https://untrusted.example.invalid",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertNotIn("Access-Control-Allow-Origin", rejected.headers)
        self.assert_security_headers(rejected)
        for path, payload, status in (("signup", signup, 201), ("login", login, 200)):
            response = self.client.post(
                f"/api/auth/{path}", json=payload, headers={**self.csrf_headers(), "Origin": LOCAL}
            )
            self.assertEqual(response.status_code, status)
            self.assertIn("HttpOnly", response.headers["Set-Cookie"])
            self.assertIn("SameSite=strict", response.headers["Set-Cookie"])
            self.assertEqual(self.client.get("/api/workspace").status_code, 200)
            session = self.client.cookies[SESSION_COOKIE]
            self.assertEqual(
                self.client.post("/api/auth/logout", headers=self.csrf_headers()).status_code, 200
            )
            self.assertEqual(self.client.get("/api/workspace").status_code, 401)
            invalid = self.new_client(self.app)
            invalid.cookies.set(SESSION_COOKIE, session)
            self.assertEqual(invalid.get("/api/workspace").status_code, 401)

    def test_expected_and_unexpected_errors_are_sanitized_and_correlated(self):
        self.sign_in()
        headers = self.csrf_headers()
        secret = "do-not-expose-synthetic-payload"
        response = self.client.post(
            "/api/workspace/commands",
            headers={**headers, "Idempotency-Key": secret},
            json={"action": secret * 3, "args": [secret], "revision": secret},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIsInstance(response.json()["detail"], list)
        self.assertNotIn(secret, response.text)
        for error in response.json()["detail"]:
            self.assertEqual(set(error), {"loc", "msg", "type"})
        with (
            patch("app.api.health.text", side_effect=RuntimeError(secret)),
            self.assertLogs(EVENT_LOG, level="ERROR") as logs,
        ):
            response = self.client.get(f"/api/health?password={secret}", headers={"Origin": LOCAL})
        self.assertEqual(response.status_code, 500)
        self.assert_security_headers(response)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], LOCAL)
        self.assertNotIn(secret, response.text + " ".join(logs.output))
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["request_id"], response.headers["X-Request-ID"])
        with patch("app.api.health.text", side_effect=HTTPException(503, secret)):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(secret, response.text)

    def test_docs_enabled_only_in_development(self):
        for route in ("/docs", "/redoc", "/openapi.json"):
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200)
            self.assert_security_headers(response, api=False)
            if route != "/openapi.json":
                self.assertIn(
                    "https://cdn.jsdelivr.net", response.headers["Content-Security-Policy"]
                )
        for mode, dev_docs in (("prod", True), ("dev", False)):
            with (
                self.subTest(mode=mode),
                patch.multiple(settings, app_env=mode, dev_api_docs=dev_docs),
            ):
                client = self.new_client(self.new_app())
                for route in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
                    response = client.get(route)
                    self.assertEqual(response.status_code, 404)
                    self.assert_security_headers(response, api=False)
                self.assertNotIn("docs", client.get("/").json())

    def test_production_bearer_validation_and_role_restrictions(self):
        signing_key = "synthetic-only-signing-key-for-test-suite"
        with patch.multiple(
            settings,
            app_env="prod",
            jwt_issuer="https://issuer.example.invalid",
            jwt_secret=signing_key,
        ):
            client = self.new_client(self.new_app(), "https://approved.example.invalid")
            now = datetime.now(UTC)
            claims = {
                "name": "Synthetic actor",
                "sub": "synthetic-test-id",
                "role": "staff",
                "iss": settings.jwt_issuer,
                "aud": settings.jwt_audience,
                "exp": now + timedelta(minutes=5),
            }

            def bearer(changes=None, key=signing_key):
                return {
                    "Authorization": "Bearer "
                    + jwt.encode({**claims, **(changes or {})}, key, algorithm="HS256")
                }

            self.assertEqual(client.get("/api/workspace", headers=bearer()).status_code, 200)
            for changes in (
                {"aud": "invalid"},
                {"iss": "invalid"},
                {"exp": now - timedelta(seconds=1)},
            ):
                self.assertEqual(
                    client.get("/api/workspace", headers=bearer(changes)).status_code, 401
                )
            self.assertEqual(
                client.get("/api/workspace", headers=bearer(key="different-key")).status_code, 401
            )
            self.assertEqual(
                client.get("/api/workspace", headers=bearer({"role": "intake"})).status_code, 401
            )
            self.assertEqual(client.get("/api/auth/csrf").status_code, 404)
            response = client.post(
                "/api/workspace/commands",
                headers={**bearer(), "Idempotency-Key": str(uuid4())},
                json={"action": "saveDBQDraft", "args": [], "revision": 0},
            )
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_unauthorized_routes_and_role_checks_remain_protected(self):
        for path in (
            "/api/workspace",
            "/api/cases",
            "/api/intake/exam-management/examples",
            "/api/qa/queue",
        ):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.sign_in(actor=create_account("intake@example.invalid", PASSWORD, role="intake"))
        with patch("app.api.workspace.run_clinical_pipeline") as pipeline:
            response = self.client.post(
                "/api/clinical/dbq/upload-dbq",
                headers=self.csrf_headers(),
                files={"file": ("fixture.txt", b"synthetic")},
            )
            self.assertEqual(response.status_code, 403)
            pipeline.assert_not_called()
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_layer7_real_runner_clinical_signing_and_independent_qa(self):
        from security.test_layer7_workflow import fixture

        clinician = create_account("layer7-clinician@example.invalid", PASSWORD, role="clinician")
        reviewer = create_account("layer7-qa@example.invalid", PASSWORD, role="qa")
        self.sign_in(actor=clinician)
        qa_client = self.new_client(self.app, ip="127.0.0.2")
        self.sign_in(qa_client, reviewer)
        with Session(self.engine) as db:
            state = fixture()
            state["contentionsById"]["contention-a"]["evidenceDocumentIds"] = []
            self.assign_fixture(db, clinician, "case-a")
            db.add_all([
                StaffOrganizationMembership(account_id=reviewer, organization_id="fixture-org"),
                CaseAccessGrant(account_id=reviewer, esr_id="case-a", organization_id="fixture-org",
                                granted_by="fixture-admin"),
                Stage3Examiner(examiner_id="examiner", doctor_name="Synthetic Examiner"),
                ExaminerIdentityBinding(account_id=clinician, examiner_id="examiner", verified_by="fixture-admin"),
                WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=state),
            ])
            db.commit()

        clinician_csrf = self.csrf_headers()
        qa_csrf = self.csrf_headers(qa_client)

        def command(client, csrf, action, args, revision, key=None):
            return client.post("/api/workspace/commands", headers={
                **csrf, "Idempotency-Key": key or str(uuid4()), "If-Match": str(revision),
            }, json={"action": action, "args": args, "revision": revision})

        data = {"history": "Synthetic history", "findings": "Synthetic findings", "rationale": "Synthetic rationale"}
        saved = command(self.client, clinician_csrf, "saveDBQDraft", ["dbq-a", data], 0)
        self.assertEqual(saved.status_code, 200, saved.text)
        attestation = {"versionId": "version-a", "draftRevision": 2, "confirmed": True}
        sign_key = str(uuid4())
        with self.assertLogs("mde_ng.workflow_integrity", level="INFO") as event:
            signed = command(self.client, clinician_csrf, "completeClinicalReview", ["dbq-a", attestation], 1, sign_key)
        self.assertEqual(signed.status_code, 200, signed.text)
        self.assertIn(signed.headers["X-Request-ID"], event.output[0])
        self.assertNotIn("Synthetic history", event.output[0])
        review = signed.json()["value"]["entityId"]
        self.assertEqual(command(self.client, clinician_csrf, "completeClinicalReview",
                                 ["dbq-a", attestation], 1, sign_key).status_code, 200)
        self.assertEqual(command(self.client, clinician_csrf, "completeClinicalReview",
                                 ["dbq-a", attestation], 2, sign_key).status_code, 409)
        self.assertEqual(command(self.client, clinician_csrf, "saveDBQDraft", ["dbq-a", data], 1).status_code, 409)
        with Session(self.engine) as db:
            state = get_state(db)
            self.assertEqual(state["revision"], 2)
            self.assertEqual(state["dbqVersionsById"]["version-a"]["clinicalAttestation"]["actorId"], clinician)
        note = {"title": "Synthetic discrepancy", "sectionReference": "Examination",
                "severity": "blocking", "issueCategory": "evidence-consistency", "comment": "Check the source note."}
        found = command(qa_client, qa_csrf, "addQAFinding", [review, note], 2)
        self.assertEqual(found.status_code, 200, found.text)
        referred = command(qa_client, qa_csrf, "requestCorrection",
                           [found.json()["value"]["findingId"], "Address the synthetic discrepancy."], 3)
        self.assertEqual(referred.status_code, 200, referred.text)
        corrected = command(self.client, clinician_csrf, "resubmitCorrection", ["dbq-a", data], 4)
        self.assertEqual(corrected.status_code, 200, corrected.text)
        with Session(self.engine) as db:
            state = get_state(db)
            dbq = state["dbqsById"]["dbq-a"]
            new = state["dbqVersionsById"][dbq["currentVersionId"]]
            self.assertNotEqual(new["id"], "version-a")
            self.assertEqual(new["parentVersionId"], "version-a")
            self.assertNotIn("clinicalAttestation", new)
            self.assertEqual(dbq["signedVersionId"], "version-a")
        wrong = command(self.client, clinician_csrf, "completeClinicalReview", ["dbq-a", attestation], 5)
        self.assertEqual(wrong.status_code, 409, wrong.text)
        new_attestation = {"confirmed": True, "versionId": new["id"], "draftRevision": new["version"]}
        second = command(self.client, clinician_csrf, "completeClinicalReview", ["dbq-a", new_attestation], 5)
        self.assertEqual(second.status_code, 200, second.text)
        disposed = command(qa_client, qa_csrf, "resolveQAFinding",
                           [found.json()["value"]["findingId"], "Reviewed the new synthetic revision."], 6)
        self.assertEqual(disposed.status_code, 200, disposed.text)

    def test_valid_intake_multipart_and_idempotent_command(self):
        self.sign_in()
        csrf = self.csrf_headers()
        response = self.client.post(
            "/api/intake/esrs",
            headers=csrf,
            files=[
                ("files", ("fixture.txt", b"Synthetic record for a fictional case.")),
                ("files", ("additional.txt", b"Synthetic follow-up report.")),
            ],
            data={"name": "Fictional Case", "contentions": "Knee condition", "synthetic": "true"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        created = response.json()
        self.assertEqual(len(created["documentIds"]), 2)
        headers = {
            **csrf,
            "Idempotency-Key": str(uuid4()),
            "If-Match": str(created["state"]["revision"]),
        }
        payload = {
            "action": "updateDocumentCategory",
            "args": [created["documentId"], "service-treatment"],
            "revision": created["state"]["revision"],
        }
        first = self.client.post("/api/workspace/commands", headers=headers, json=payload)
        replay = self.client.post("/api/workspace/commands", headers=headers, json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(first.json()["state"]["revision"], replay.json()["state"]["revision"])
        self.assertEqual(self.snapshot_counts()[2], 1)
        payload["args"][1] = "laboratory"
        self.assertEqual(
            self.client.post("/api/workspace/commands", headers=headers, json=payload).status_code,
            409,
        )
        payload["args"][1] = "service-treatment"
        with Session(self.engine) as db:
            grant = db.scalar(select(CaseAccessGrant).where(CaseAccessGrant.esr_id == created["esrId"]))
            grant.active = False
            db.commit()
        denied = self.client.post("/api/workspace/commands", headers=headers, json=payload)
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.snapshot_counts()[2], 1)

    def test_valid_clinical_upload_and_document_size_cap(self):
        actor = create_account("clinical@example.invalid", PASSWORD, role="clinician")
        self.sign_in(actor=actor)
        with Session(self.engine) as db:
            snapshot = get_state(db)
            esr = "fixture-clinical-esr"
            snapshot["esrsById"][esr] = {"id": esr}
            snapshot["dbqsById"]["test-dbq"] = {"id": "test-dbq", "esrId": esr,
                                                "examinationId": "test-exam"}
            snapshot["examinationsById"]["test-exam"] = {
                "id": "test-exam", "esrId": esr, "examinerId": "fixture-examiner",
            }
            self.assign_fixture(db, actor, esr)
            db.add(Stage3Examiner(examiner_id="fixture-examiner", doctor_name="Fixture Examiner"))
            db.add(ExaminerIdentityBinding(account_id=actor, examiner_id="fixture-examiner",
                                           verified_by="fixture-admin"))
            row = db.get(WorkspaceSnapshot, WORKSPACE_ID)
            row.state = snapshot
            db.commit()
        headers = self.csrf_headers()
        path = "/api/clinical/test-dbq/upload-dbq"
        with patch(
            "app.api.workspace.run_clinical_pipeline",
            return_value={"parsed_dbq_pages": {1: "Synthetic"}},
        ) as pipeline:
            response = self.client.post(
                path, headers=headers, files={"file": ("report.txt", b"Synthetic DBQ")}
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(
                response.json()["state"]["dbqsById"]["test-dbq"]["uploadedDbqDocument"][
                    "pageCount"
                ],
                1,
            )
            response = self.client.post(
                path, headers=headers, files={"file": ("large.txt", b"x" * (MAX_FILE_BYTES + 1))}
            )
            self.assertEqual(response.status_code, 413)
            pipeline.assert_called_once()

    def test_intake_inspection_and_oversized_document_leave_no_snapshot(self):
        self.sign_in()
        headers = self.csrf_headers()
        path = "/api/intake/esrs/inspect"
        oversized = self.client.post(
            path,
            headers=headers,
            files={"file": ("large.txt", b"x" * (MAX_FILE_BYTES + 1))},
        )
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))
        accepted = self.client.post(
            path,
            headers=headers,
            files={"file": ("fixture.txt", b"Synthetic Intake report.")},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_multipart_parser_logging_is_redacted(self):
        self.sign_in()
        headers = {**self.csrf_headers(), "Content-Type": "multipart/form-data; boundary=fixture"}
        parser_logger = formparsers.multipart.MultipartParser.__module__
        with self.assertLogs(parser_logger, level="WARNING") as logs:
            response = self.client.post("/api/intake/esrs", headers=headers, content=b"invalid")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            logs.records[0].getMessage(),
            f"Multipart parser diagnostic. request_id={response.headers['X-Request-ID']}",
        )
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_ai_request_uses_verified_actor_and_is_rate_limited_before_model(self):
        actor = create_account("qa@example.invalid", PASSWORD, role="qa")
        self.sign_in(actor=actor)
        from app.services.workspace_store import empty_workspace
        with Session(self.engine) as db:
            state = empty_workspace()
            state["esrsById"]["synthetic-esr"] = {"id": "synthetic-esr"}
            self.assign_fixture(db, actor, "synthetic-esr")
            db.add(WorkspaceSnapshot(id=WORKSPACE_ID, state=state, revision=0))
            db.commit()
        headers = self.csrf_headers()
        with (
            patch.multiple(settings, intake_provider="azure-openai", ai_rate_per_minute=1),
            patch(
                "app.api.workspace.generate_stage_review",
                return_value={"summary": "Synthetic output"},
            ) as generate,
            self.assertLogs(EVENT_LOG, level=logging.WARNING) as logs,
        ):
            payload = {"entityId": "synthetic-esr", "stage": "Internal QA"}
            self.assertEqual(
                self.client.post(
                    "/api/workspace/ai-review", headers=headers, json=payload
                ).status_code,
                200,
            )
            denied = self.client.post("/api/workspace/ai-review", headers=headers, json=payload)
            self.assertEqual(denied.status_code, 429)
            generate.assert_called_once()
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["reason"], "rate_ai")
        self.assertIn("actor_id", event)
        self.assertNotEqual(event["actor_id"], actor)
        self.assertNotIn("synthetic-esr", logs.output[0])

    def test_rejected_workflow_ai_command_does_not_initialize_workspace(self):
        self.sign_in()
        headers = self.csrf_headers()
        with patch.object(settings, "ai_rate_per_minute", 1):
            initial = self.client.post(
                "/api/workspace/ai-review",
                headers=headers,
                json={"entityId": "fixture", "stage": "Internal QA"},
            )
            self.assertEqual(initial.status_code, 503)
            command = self.client.post(
                "/api/workspace/commands",
                headers={**headers, "Idempotency-Key": str(uuid4())},
                json={"action": "validateIntake", "args": ["fixture"], "revision": 0},
            )
            self.assertEqual(command.status_code, 429)
        self.assertEqual(self.snapshot_counts(), (0, 0, 0))

    def test_mutation_and_upload_budgets_apply_before_side_effects(self):
        self.sign_in()
        with patch.multiple(settings, upload_rate_per_minute=1, mutation_rate_per_minute=2):
            headers = self.csrf_headers()
            with patch("app.api.intake.intake_uploads", return_value=[]) as unpack:
                data = {"files": {"file": ("fixture.txt", b"Synthetic")}, "headers": headers}
                self.assertEqual(self.client.post("/api/intake/esrs", **data).status_code, 422)
                self.assertEqual(self.client.post("/api/intake/esrs", **data).status_code, 429)
                unpack.assert_called_once()
            self.assertEqual(
                self.client.post("/api/workspace/commands", headers=headers, json={}).status_code,
                422,
            )
            self.assertEqual(
                self.client.post("/api/workspace/commands", headers=headers, json={}).status_code,
                429,
            )


class RateLimiterTests(unittest.TestCase):
    def test_capacity_expires_and_saturation_does_not_evict_active_buckets(self):
        clock = Mock(return_value=15.0)
        limiter = RateLimiter(2, clock)
        limiter.check("api", "a", 2)
        limiter.check("api", "b", 2)
        with self.assertRaises(SecurityRejection) as failure:
            limiter.check("api", "c", 2)
        self.assertEqual(failure.exception.headers["Retry-After"], "60")
        limiter.check("api", "a", 2)
        with self.assertRaises(SecurityRejection):
            limiter.check("api", "a", 2)
        clock.return_value = 75.0
        limiter.check("api", "c", 2)
        self.assertEqual(list(limiter._buckets["api"]), ["c"])

    def test_concurrent_consumers_cannot_overshoot_quota(self):
        limiter = RateLimiter(2, lambda: 10.0)

        def consume(_):
            try:
                limiter.check("api", "same-user", 5)
            except SecurityRejection:
                return False
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(consume, range(40))), 5)

    def test_unsafe_production_settings_are_rejected_at_startup(self):
        production = dict(
            app_env="prod",
            intake_provider="local",
            database_url="postgresql://example.invalid/workspace",
            jwt_secret="synthetic-key-for-config-tests-only-12345",
            jwt_issuer="issuer",
            frontend_origin="https://approved.example.invalid",
            trusted_hosts=["approved.example.invalid"],
        )
        self.assertEqual(Settings(_env_file=None, **production).app_env, "prod")
        for invalid in (
            {"trusted_hosts": []},
            {"trusted_hosts": ["*"]},
            {"trusted_origins": ["*"]},
            {"trusted_proxies": ["0.0.0.0/0"]},
            {"hsts_max_age": 0},
            {"frontend_origin": LOCAL},
            {"auth_required": False},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                Settings(_env_file=None, **{**production, **invalid})
