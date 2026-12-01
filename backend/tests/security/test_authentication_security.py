import base64
import hashlib
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from jose import jwt
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, settings
from app.main import create_app
from app.provision_account import backup_accounts
from app.security.password_policy import CURRENT_PASSWORD_VERSION
from app.security.policy import CSRF_COOKIE
from app.services.accounts import (
    SESSION_COOKIE,
    AccountMigrationRequired,
    create_account,
    initialize_accounts,
)

LOCAL = "http://localhost:5173"
APPROVED = "https://approved.example.invalid"
EMAIL = "synthetic-examiner@example.invalid"
PASSWORD = "wheat window echo olive clouds"
REPLACEMENT = "parchment lantern glacier patterns"
SIGNING_KEY = SecretStr(bytes(range(32)).hex())
EVENT_LOG = "mde_ng.request_security"


class LocalAuthenticationTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.folder = Path(resources.enter_context(TemporaryDirectory()))
        self.db_path = self.folder / "accounts.sqlite3"
        self.now = 1_800_000_000
        resources.enter_context(patch("app.services.accounts.time", lambda: self.now))
        resources.enter_context(patch("app.security.policy.time", lambda: self.now))
        resources.enter_context(
            patch.multiple(
                settings,
                app_env="dev",
                auth_database_path=self.db_path,
                auth_registration_mode="admin-provisioned",
                auth_password_min_length=15,
                auth_password_max_length=128,
                auth_session_idle_timeout_seconds=120,
                auth_session_absolute_timeout_seconds=300,
                auth_session_activity_update_seconds=30,
                auth_max_active_sessions=3,
                auth_csrf_signing_secret=None,
                auth_allow_ephemeral_csrf=True,
                auth_csrf_token_ttl_seconds=60,
                trusted_hosts=["localhost", "127.0.0.1", "approved.example.invalid"],
                trusted_origins=[LOCAL, APPROVED],
                trusted_proxies=[],
            )
        )
        self.app = create_app()
        self.app.state.request_limiter.clock = lambda: self.now
        self.client = self.new_client()

    def new_client(self, *, app=None, url=LOCAL, ip="127.0.0.1"):
        client = TestClient(app or self.app, base_url=url, client=(ip, 49731))
        self.addCleanup(client.close)
        return client

    def rows(self, query, parameters=()):
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute(query, parameters).fetchall()

    def csrf(self, client):
        response = client.get("/api/auth/csrf")
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-CSRF-Token": response.json()["csrfToken"]}

    def credentials(self, client, action="login", email=EMAIL, password=PASSWORD, **fields):
        return client.post(
            f"/api/auth/{action}",
            headers=self.csrf(client),
            json={"email": email, "password": password, **fields},
        )

    def protected(self, client):
        return client.get("/api/auth/me")

    def assert_login(self, client, email=EMAIL, password=PASSWORD):
        response = self.credentials(client, email=email, password=password)
        self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
        token = client.cookies.get(SESSION_COOKIE)
        self.assertEqual(len(base64.urlsafe_b64decode(token + "=")), 32)
        return token

    def test_legacy_migration_preserves_accounts_and_upgrades_verifier_on_sign_in(self):
        legacy_password = "legacy password"
        salt = bytes(range(16))
        verifier = hashlib.scrypt(
            legacy_password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2
        )
        account_id = str(uuid4())
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.executescript("""
                CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                    password_salt BLOB NOT NULL, password_hash BLOB NOT NULL, role TEXT NOT NULL);
                CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL
                    REFERENCES accounts(id), expires_at INTEGER NOT NULL);
            """)
            db.execute(
                "INSERT INTO accounts VALUES (?, ?, ?, ?, ?)",
                (account_id, EMAIL, salt, verifier, "clinician"),
            )
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?)", ("digest", account_id, self.now + 900)
            )
        before = self.db_path.read_bytes()
        with self.assertRaises(AccountMigrationRequired):
            initialize_accounts()
        self.assertEqual(self.credentials(self.client).status_code, 503)
        self.assertEqual(before, self.db_path.read_bytes())
        backup = self.folder / "legacy.sqlite3"
        backup_accounts(backup)
        with self.assertRaises(FileExistsError):
            backup_accounts(backup)
        initialize_accounts(migrate_legacy=True)
        initialize_accounts(migrate_legacy=True)
        with closing(sqlite3.connect(backup)) as original:
            self.assertEqual(original.execute("SELECT COUNT(*) FROM sessions").fetchone(), (1,))
        self.assertEqual(
            self.rows("SELECT id, email, role, password_hash, password_version FROM accounts"),
            [(account_id, EMAIL, "staff", verifier, 0)],
        )
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])
        self.assert_login(self.client, password=legacy_password)
        [(new_salt, new_verifier, version)] = self.rows(
            "SELECT password_salt, password_hash, password_version FROM accounts"
        )
        self.assertEqual(version, CURRENT_PASSWORD_VERSION)
        self.assertNotEqual((new_salt, new_verifier), (salt, verifier))

    def test_unique_salts_and_unicode_passphrase(self):
        initialize_accounts()
        phrase = "🪁" * 120 + " 雪峰"
        for email in (EMAIL, "second@example.invalid"):
            create_account(email, phrase)
        salts = self.rows("SELECT password_salt, password_hash FROM accounts")
        self.assertNotEqual(salts[0][0], salts[1][0])
        self.assertNotEqual(salts[0][1], salts[1][1])
        self.assert_login(self.client, password=phrase)

    def test_new_password_policy_and_oversized_password_before_hashing(self):
        initialize_accounts()
        with patch.object(settings, "auth_registration_mode", "self-register"):
            for password in ("short", "password123456789", "synthetic-examiner", "x" * 129):
                with (
                    self.subTest(password_size=len(password)),
                    patch("app.services.accounts.new_verifier") as hash_password,
                ):
                    self.assertEqual(
                        self.credentials(self.client, "signup", password=password).status_code, 422
                    )
                    hash_password.assert_not_called()
        with patch("app.api.auth.authenticate") as verify:
            self.assertEqual(self.credentials(self.client, password="x" * 129).status_code, 422)
            verify.assert_not_called()
        self.assertEqual(self.rows("SELECT * FROM accounts"), [])

    def test_unknown_incorrect_disabled_and_corrupt_verifiers_fail_generically(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        create_account("disabled@example.invalid", PASSWORD)
        create_account("corrupt@example.invalid", PASSWORD)
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("UPDATE accounts SET active = 0 WHERE email LIKE 'disabled%'")
            db.execute("UPDATE accounts SET password_hash = ? WHERE email LIKE 'corrupt%'", (b"x",))
        for email, password in (
            ("unknown@example.invalid", PASSWORD),
            (EMAIL, REPLACEMENT),
            ("disabled@example.invalid", PASSWORD),
            ("corrupt@example.invalid", PASSWORD),
        ):
            with self.subTest(email=email):
                response = self.credentials(self.client, email=email, password=password)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["detail"], "Email or password is incorrect.")
                self.assertNotIn("Set-Cookie", response.headers)
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_registration_is_disabled_by_default_and_cannot_assign_roles(self):
        initialize_accounts()
        self.assertFalse(self.client.get("/api/runtime").json()["authRegistrationEnabled"])
        self.assertEqual(self.credentials(self.client, "signup").status_code, 403)
        with patch.object(settings, "auth_registration_mode", "self-register"):
            self.assertEqual(self.credentials(self.client, "signup", role="admin").status_code, 422)
            self.assertEqual(self.credentials(self.client, "signup").status_code, 201)
            self.assertEqual(
                self.credentials(self.client, "signup", password=REPLACEMENT).status_code, 409
            )
        self.assertEqual(self.rows("SELECT role FROM accounts"), [("staff",)])
        self.assert_login(self.client)

    def test_simultaneous_signup_cannot_overwrite_existing_verifier(self):
        initialize_accounts()
        clients = [self.new_client(), self.new_client()]
        with (
            patch.object(settings, "auth_registration_mode", "self-register"),
            ThreadPoolExecutor(2) as pool,
        ):
            statuses = list(
                pool.map(lambda client: self.credentials(client, "signup").status_code, clients)
            )
        self.assertCountEqual(statuses, [201, 409])
        self.assertEqual(self.rows("SELECT email, role FROM accounts"), [(EMAIL, "staff")])
        self.assertEqual(len(self.rows("SELECT * FROM sessions")), 1)

    def test_login_never_adopts_supplied_token_and_persists_only_digest(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        supplied = "a" * 43
        self.client.cookies.set(SESSION_COOKIE, supplied, domain="localhost.local")
        first = self.assert_login(self.client)
        second = self.assert_login(self.client)
        self.assertEqual(len({supplied, first, second}), 3)
        self.assertEqual(
            self.rows("SELECT token_hash FROM sessions"),
            [(hashlib.sha256(second.encode()).hexdigest(),)],
        )
        for token in (supplied, first, "malformed"):
            client = self.new_client()
            client.cookies.set(SESSION_COOKIE, token)
            self.assertEqual(self.protected(client).status_code, 401)
        self.assertEqual(self.protected(self.client).status_code, 200)

    def test_passive_workspace_csrf_and_health_cannot_renew_idle_timeout(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD, role="staff")
        self.assert_login(self.client)
        created = self.now
        with (
            patch("app.api.workspace.get_state", return_value={}),
            patch("app.api.workspace._with_all_views", return_value={"revision": 0}),
        ):
            for offset in range(2, 120, 2):
                self.now = created + offset
                self.assertEqual(self.client.get("/api/workspace").status_code, 200)
            self.csrf(self.client)
            self.assertEqual(self.client.get("/api/health").status_code, 200)
            self.assertEqual(self.rows("SELECT last_activity_at FROM sessions"), [(created,)])
            self.now = created + 120
            self.assertEqual(self.client.get("/api/workspace").status_code, 401)
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_activity_is_throttled_and_absolute_expiry_is_never_extended(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        self.assert_login(self.client)
        created = self.now
        for offset, update in ((20, 0), (30, 30), (31, 30), (119, 119), (209, 209), (299, 299)):
            self.now = created + offset
            response = self.client.post("/api/auth/activity", headers=self.csrf(self.client))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                self.rows("SELECT last_activity_at, expires_at FROM sessions"),
                [(created + update, created + 300)],
            )
        self.now = created + 300
        self.assertEqual(self.protected(self.client).status_code, 401)

    def test_logout_revokes_and_removes_both_cookies(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        token = self.assert_login(self.client)
        cookie_jar = self.client.cookies
        csrf = self.csrf(self.client)
        nonce = cookie_jar.get(CSRF_COOKIE)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 403)
        response = self.client.post("/api/auth/logout", headers=csrf)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.headers.get_list("set-cookie")), 2)
        for deleted in response.headers.get_list("set-cookie"):
            self.assertIn("Max-Age=0", deleted)
            self.assertIn("Path=/", deleted)
            self.assertIn("HttpOnly", deleted)
            self.assertIn("SameSite=strict", deleted)
        self.assertIsNone(cookie_jar.get(SESSION_COOKIE))
        self.assertIsNone(cookie_jar.get(CSRF_COOKIE))
        replay = self.new_client()
        replay.cookies.update({SESSION_COOKIE: token, CSRF_COOKIE: nonce})
        self.assertEqual(self.protected(replay).status_code, 401)
        self.assertEqual(
            replay.post(
                "/api/auth/login", headers=csrf, json={"email": EMAIL, "password": PASSWORD}
            ).status_code,
            403,
        )

    def test_password_change_requires_proof_and_revokes_all_sessions(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        other = self.new_client()
        self.assert_login(self.client)
        self.assert_login(other)
        path = "/api/auth/password"
        data = {"currentPassword": PASSWORD, "newPassword": REPLACEMENT}
        self.assertEqual(self.client.post(path, json=data).status_code, 403)
        self.assertEqual(
            self.client.post(
                path, headers=self.csrf(self.client), json={**data, "currentPassword": REPLACEMENT}
            ).status_code,
            401,
        )
        self.assertEqual(self.protected(other).status_code, 200)
        self.now += 1
        response = self.client.post(path, headers=self.csrf(self.client), json=data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])
        self.assertEqual(self.protected(other).status_code, 401)
        self.assertEqual(self.credentials(self.client).status_code, 401)
        self.assert_login(self.client, password=REPLACEMENT)
        self.assertEqual(
            self.rows("SELECT password_changed_at, last_authenticated_at FROM accounts"),
            [(self.now, self.now)],
        )

    def test_disable_reactivate_and_role_change_require_admin_and_revoke_sessions(self):
        initialize_accounts()
        admin_email = "administrator@example.invalid"
        admin_id = create_account(admin_email, PASSWORD, role="admin")
        target = create_account(EMAIL, PASSWORD, role="clinician")
        admin = self.new_client()
        self.assert_login(admin, admin_email)
        self.assert_login(self.client)
        path = f"/api/auth/accounts/{target}"
        self.assertEqual(
            self.client.patch(
                path, headers=self.csrf(self.client), json={"active": False}
            ).status_code,
            403,
        )
        self.assertEqual(
            admin.patch(
                f"/api/auth/accounts/{admin_id}", headers=self.csrf(admin), json={"role": "staff"}
            ).status_code,
            403,
        )
        self.assertEqual(
            admin.patch(path, headers=self.csrf(admin), json={"active": False}).status_code, 200
        )
        self.assertEqual(self.protected(self.client).status_code, 401)
        self.assertEqual(self.credentials(self.client).status_code, 401)
        self.assertEqual(
            admin.patch(path, headers=self.csrf(admin), json={"active": True}).status_code, 200
        )
        self.assert_login(self.client)
        self.assertEqual(
            admin.patch(path, headers=self.csrf(admin), json={"role": "claimant"}).status_code, 200
        )
        self.assertEqual(self.protected(self.client).status_code, 401)
        self.assertEqual(
            self.rows("SELECT role, active FROM accounts WHERE id = ?", (target,)), [("claimant", 1)]
        )
        self.assert_login(self.client)
        self.assertEqual(self.protected(admin).status_code, 200)

    def test_concurrent_logins_enforce_limit_and_logout_all_is_account_scoped(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        other_email = "other@example.invalid"
        create_account(other_email, PASSWORD)
        other = self.new_client()
        self.assert_login(other, other_email)
        older = self.new_client()
        self.assert_login(older)
        clients = [self.new_client() for _ in range(5)]
        with (
            patch.object(settings, "login_account_rate_per_minute", 10),
            ThreadPoolExecutor(5) as pool,
        ):
            tokens = list(pool.map(self.assert_login, clients))
        self.assertEqual(len(set(tokens)), 5)
        self.assertEqual(self.protected(older).status_code, 401)
        active = [client for client in clients if self.protected(client).status_code == 200]
        self.assertEqual(len(active), 3)
        response = active[0].post("/api/auth/logout-all", headers=self.csrf(active[0]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([self.protected(client).status_code for client in active], [401, 401, 401])
        self.assertEqual(self.protected(other).status_code, 200)
        self.assertEqual(len(self.rows("SELECT * FROM sessions")), 1)

    def test_cookie_security_and_spoofed_forwarded_headers(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        http = self.credentials(self.client)
        cookie = http.headers["set-cookie"]
        for attribute in ("HttpOnly", "SameSite=strict", "Path=/", "Max-Age=300"):
            self.assertIn(attribute, cookie)
        self.assertNotIn("Domain=", cookie)
        self.assertNotIn("Secure", cookie)
        forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "127.0.0.1"}
        remote = self.new_client(url=APPROVED.replace("https", "http"), ip="192.0.2.10")
        local_host = self.new_client(ip="192.0.2.10")
        self.assertEqual(remote.get("/api/auth/csrf", headers=forwarded).status_code, 403)
        self.assertEqual(local_host.get("/api/auth/csrf", headers=forwarded).status_code, 403)
        https = self.new_client(url=APPROVED, ip="192.0.2.10")
        self.assertEqual(https.get("/api/auth/csrf").status_code, 503)
        with patch.object(settings, "auth_csrf_signing_secret", SIGNING_KEY):
            self.assertEqual(self.credentials(https).status_code, 200)
            secure = [c for c in https.cookies.jar if c.name in {SESSION_COOKIE, CSRF_COOKIE}]
            self.assertEqual(len(secure), 2)
            self.assertTrue(all(c.secure and not c.domain_specified for c in secure))
            self.assertEqual(self.protected(https).status_code, 200)

    def test_csrf_modification_expiry_cross_session_and_secret_rotation(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        path = "/api/auth/activity"
        with patch.object(settings, "auth_csrf_signing_secret", SIGNING_KEY):
            pre_login = self.csrf(self.client)
            pre_login_nonce = self.client.cookies.get(CSRF_COOKIE)
            self.assert_login(self.client)
            self.assertNotEqual(self.client.cookies.get(CSRF_COOKIE), pre_login_nonce)
            self.assertEqual(
                self.client.post("/api/auth/login", headers=pre_login,
                                 json={"email": EMAIL, "password": PASSWORD}).status_code,
                403,
            )
            other = self.new_client()
            self.assert_login(other)
            headers = self.csrf(self.client)
            issued = headers["X-CSRF-Token"]
            tampered = {"X-CSRF-Token": issued[:-1] + ("a" if issued[-1] != "a" else "b")}
            self.assertEqual(self.client.post(path, headers=tampered).status_code, 403)
            self.assertEqual(other.post(path, headers=headers).status_code, 403)
            restarted = self.new_client(app=create_app())
            restarted.cookies.update(self.client.cookies)
            with patch("app.security.policy._EPHEMERAL_CSRF_KEY", b"r" * 32):
                self.assertEqual(restarted.post(path, headers=headers).status_code, 200)
            self.now += settings.auth_csrf_token_ttl_seconds
            self.assertEqual(restarted.post(path, headers=headers).status_code, 403)
            fresh = self.csrf(restarted)
            with patch.object(
                settings, "auth_csrf_signing_secret", SecretStr(bytes(range(32, 64)).hex())
            ):
                self.assertEqual(restarted.post(path, headers=fresh).status_code, 403)
                self.assertEqual(
                    restarted.post(path, headers=self.csrf(restarted)).status_code, 200
                )

    def test_authentication_events_do_not_disclose_secrets(self):
        initialize_accounts()
        create_account(EMAIL, PASSWORD)
        with self.assertLogs(EVENT_LOG, level="INFO") as log:
            denied = self.credentials(self.client, password=REPLACEMENT)
            token = self.assert_login(self.client)
            csrf = self.csrf(self.client)
            self.client.post("/api/auth/logout", headers=csrf)
        events = [json.loads(record.getMessage()) for record in log.records]
        failure = next(event for event in events if event.get("status") == 401)
        self.assertEqual(failure["request_id"], denied.headers["X-Request-ID"])
        self.assertTrue(
            {"authentication_succeeded", "session_created", "session_revoked"}.issubset(
                {event["event"] for event in events}
            )
        )
        for event in events:
            self.assertTrue(
                {"timestamp", "request_id", "event", "reason", "outcome", "severity"}.issubset(
                    event.keys()
                )
            )
            self.assertTrue(
                event.keys()
                <= {
                    "timestamp",
                    "request_id",
                    "event",
                    "reason",
                    "outcome",
                    "severity",
                    "actor_id",
                    "status",
                    "method",
                    "route",
                }
            )
        for secret in (
            EMAIL,
            PASSWORD,
            REPLACEMENT,
            token,
            csrf["X-CSRF-Token"],
            hashlib.sha256(token.encode()).hexdigest(),
        ):
            self.assertNotIn(secret, denied.text + "".join(log.output))


class ProductionAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.secret = "t4vV8fl2sPytQOCYe1BcSQ" * 2
        self.issuer = "https://issuer.example.invalid"
        config = patch.multiple(
            settings,
            app_env="prod",
            jwt_secret=self.secret,
            jwt_issuer=self.issuer,
            jwt_audience="mde-ng",
            auth_jwt_clock_skew_seconds=0,
            trusted_hosts=["approved.example.invalid"],
            trusted_origins=[APPROVED],
            trusted_proxies=[],
        )
        config.start()
        self.addCleanup(config.stop)
        self.app = create_app()
        self.client = TestClient(self.app, base_url=APPROVED, client=("192.0.2.12", 49999))
        self.addCleanup(self.client.close)
        now = 1_800_000_000
        self.now = now
        clock = patch("app.core.security.time", return_value=now)
        jose_clock = patch("jose.jwt.timegm", return_value=now)
        clock.start()
        jose_clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(jose_clock.stop)
        self.claims = dict(
            sub="synthetic-principal",
            name="Workspace operator",
            role="staff",
            iss=self.issuer,
            aud="mde-ng",
            exp=now + 120,
            iat=now,
            nbf=now - 2,
        )

    def token(self, claims=None, *, key=None, algorithm="HS256"):
        return jwt.encode(
            self.claims if claims is None else claims, key or self.secret, algorithm=algorithm
        )

    def request(self, token):
        return self.client.get("/api/workspace", headers={"Authorization": f"Bearer {token}"})

    def test_production_accepts_valid_jwt_and_rejects_development_auth(self):
        with patch("app.api.workspace.get_state", return_value={"revision": 0}) as store:
            result = self.request(self.token())
            self.assertEqual((result.status_code, result.json()), (200, {"revision": 0}))
            self.assertEqual(
                self.request(self.token({**self.claims, "role": "intake"})).status_code, 401
            )
            store.assert_called_once()
        self.client.cookies.set(SESSION_COOKIE, "a" * 43)
        self.assertEqual(self.client.get("/api/workspace").status_code, 401)
        for method, path in (
            ("GET", "csrf"),
            ("POST", "signup"),
            ("POST", "login"),
            ("POST", "activity"),
            ("POST", "logout"),
            ("POST", "password"),
            ("POST", "logout-all"),
            ("PATCH", f"accounts/{uuid4()}"),
        ):
            self.assertEqual(self.client.request(method, f"/api/auth/{path}").status_code, 404)
        with patch("app.api.workspace.get_state") as store:
            response = self.client.post(
                "/api/workspace/commands",
                headers={
                    "Authorization": f"Bearer {self.token()}",
                    "Idempotency-Key": str(uuid4()),
                },
                json={"action": "recordIntakeReceipt", "args": [], "revision": 0},
            )
            self.assertEqual(response.status_code, 403)
            store.assert_not_called()

    def test_jwt_malformed_ambiguous_algorithm_and_claims_are_rejected_without_echo(self):
        now = self.now
        valid = self.token()
        invalid_claims = (
            {"exp": now - 1},
            {"exp": str(now + 120)},
            {"iss": "https://wrong.example.invalid"},
            {"aud": "incorrect"},
            {"sub": ""},
            {"sub": "bad\nidentity"},
            {"sub": 42},
            {"name": []},
            {"role": ["admin"]},
            {"role": "root"},
            {"iat": now + 30},
            {"iat": True},
            {"iat": "1"},
            {"nbf": now + 30},
            {"nbf": None},
            {"nbf": now + 500},
        )
        tokens = [self.token({**self.claims, **claim}) for claim in invalid_claims]
        for name in ("exp", "iss", "aud", "sub", "name", "role"):
            tokens.append(self.token({k: v for k, v in self.claims.items() if k != name}))
        tokens += [self.token(key="unrelated-key"), self.token(algorithm="HS384"), "x.y.z"]
        unsigned = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
        tokens.append(f"{unsigned}.{valid.split('.')[1]}.")
        with self.assertLogs(EVENT_LOG, level="WARNING") as events:
            for token in tokens:
                response = self.request(token)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["detail"], "Invalid or expired token.")
                self.assertNotIn(token, response.text)
            duplicates = [("Authorization", f"Bearer {valid}")] * 2
            response = self.client.get("/api/workspace", headers=duplicates)
            self.assertEqual(response.status_code, 401)
        content = "".join(events.output)
        self.assertIn("jwt_rejected", content)
        self.assertNotIn(valid, content)
        self.assertNotIn(self.secret, content)
        self.assertNotIn(self.claims["sub"], content)
        self.assertTrue(all(token not in content for token in tokens))

    def test_clock_skew_is_bounded_and_configured_explicitly(self):
        token = self.token({**self.claims, "nbf": self.now + 30})
        self.assertEqual(self.request(token).status_code, 401)
        with (
            patch.object(settings, "auth_jwt_clock_skew_seconds", 45),
            patch("app.api.workspace.get_state", return_value={"revision": 0}),
        ):
            self.assertEqual(self.request(token).status_code, 200)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, app_env="dev", auth_jwt_clock_skew_seconds=121)


class AuthenticationConfigurationTests(unittest.TestCase):
    def test_unsafe_configuration_is_rejected(self):
        with patch.dict("os.environ", {}, clear=True):
            for invalid in (
                {"auth_csrf_signing_secret": "too short"},
                {"auth_csrf_signing_secret": "00" * 32},
                {
                    "auth_csrf_signing_secret": SIGNING_KEY,
                    "jwt_secret": SIGNING_KEY.get_secret_value(),
                },
                {"auth_allow_ephemeral_csrf": False},
                {"auth_max_active_sessions": 0},
                {"auth_session_absolute_timeout_seconds": 20},
                {
                    "auth_session_activity_update_seconds": 20,
                    "auth_session_idle_timeout_seconds": 20,
                },
                {"auth_password_min_length": 129},
                {"auth_csrf_token_ttl_seconds": 0},
                {"auth_database_path": "data/test.sqlite3",
                 "database_url": "sqlite:///data/test.sqlite3"},
            ):
                with self.subTest(fields=invalid.keys()), self.assertRaises(ValidationError):
                    Settings(_env_file=None, app_env="dev", **invalid)
            prod = dict(
                app_env="prod",
                database_url="postgresql+psycopg://localhost/synthetic",
                jwt_issuer="https://issuer.example.invalid",
                jwt_audience="mde-ng",
                trusted_hosts=["approved.example.invalid"],
                trusted_origins=[APPROVED],
                frontend_origin=APPROVED,
            )
            with self.assertRaises(ValidationError):
                Settings(
                    _env_file=None, **prod, jwt_secret="replace-me-with-a-managed-secret-1234567890"
                )
            with self.assertRaises(ValidationError):
                Settings(
                    _env_file=None,
                    **prod,
                    jwt_secret=SIGNING_KEY.get_secret_value(),
                    auth_registration_mode="self-register",
                )
