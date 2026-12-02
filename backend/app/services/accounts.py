import hashlib
import os
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from time import time
from typing import Literal
from uuid import uuid4

from app.core.config import settings
from app.security.audit.schema import new_event
from app.security.audit.storage import append_account, install_account_ledger
from app.security.authentication_events import auth_event
from app.security.errors import PublicError
from app.security.password_policy import (
    CURRENT_PASSWORD_VERSION,
    new_verifier,
    password_bytes,
    validate_new_password,
    verify_password,
)
from app.security.roles import LEGACY_ROLE_PERMISSIONS, PRIMARY_ROLES, ROLE_DEFAULT_PERMISSIONS, UserRole

SESSION_COOKIE = "mde_session"
SCHEMA_VERSION = 2
AccountRole = Literal["va", "staff", "claimant", "admin"]
ACCOUNT_ROLES = PRIMARY_ROLES
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class AccountMigrationRequired(RuntimeError):
    pass


@dataclass(frozen=True)
class VerifiedAccount:
    id: str
    epoch: int


@contextmanager
def _connect(*, check_version: bool = True) -> Iterator[sqlite3.Connection]:
    try:
        # mode=rw prevents authentication requests from implicitly creating an empty database.
        uri = settings.auth_database_path.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if check_version and db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise PublicError(503, "The account database requires migration.")
            yield db
    except sqlite3.IntegrityError:
        raise
    except sqlite3.Error as exc:
        raise PublicError(503, "The account service is unavailable.") from exc


@contextmanager
def _write() -> Iterator[sqlite3.Connection]:
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()


def initialize_accounts(*, migrate_legacy: bool = False) -> None:
    path = settings.auth_database_path
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass

    with _connect(check_version=False) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version == 1:
            if not migrate_legacy:
                raise AccountMigrationRequired(
                    "Back up and explicitly migrate legacy account roles before sign-in."
                )
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS account_permissions (
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    permission TEXT NOT NULL,
                    granted_by TEXT,
                    granted_at INTEGER NOT NULL,
                    PRIMARY KEY (account_id, permission)
                )
            """)
            accounts = db.execute("SELECT id, role FROM accounts").fetchall()
            now = int(time())
            for account in accounts:
                legacy_role = account["role"]
                if legacy_role not in LEGACY_ROLE_PERMISSIONS:
                    raise AccountMigrationRequired("Unknown legacy role requires manual review.")
                primary_role = "admin" if legacy_role == "admin" else "staff"
                db.execute(
                    "UPDATE accounts SET role = ?, auth_epoch = auth_epoch + 1 WHERE id = ?",
                    (primary_role, account["id"]),
                )
                db.execute("DELETE FROM sessions WHERE account_id = ?", (account["id"],))
                db.executemany(
                    "INSERT INTO account_permissions (account_id, permission, granted_at) VALUES (?, ?, ?)",
                    [(account["id"], permission, now)
                     for permission in LEGACY_ROLE_PERMISSIONS[legacy_role]],
                )
            db.execute("PRAGMA user_version = 2")
            install_account_ledger(db)
            db.commit()
            return
        if version != 0:
            raise AccountMigrationRequired("Unsupported account database schema version.")
        tables = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if tables and not migrate_legacy:
            raise AccountMigrationRequired(
                "Back up and migrate the account database before sign-in."
            )
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
            return
        if not tables:
            db.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL, role TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id)
                    ON DELETE CASCADE, expires_at INTEGER NOT NULL
                )
            """)
        elif not {"accounts", "sessions"}.issubset(tables):
            raise AccountMigrationRequired("The account database schema is incomplete.")
        for column in (
            "password_version INTEGER NOT NULL DEFAULT 0",
            "active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))",
            "auth_epoch INTEGER NOT NULL DEFAULT 0",
            "created_at INTEGER",
            "password_changed_at INTEGER",
            "last_authenticated_at INTEGER",
        ):
            db.execute(f"ALTER TABLE accounts ADD COLUMN {column}")
        db.execute("ALTER TABLE sessions ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0")
        db.execute("ALTER TABLE sessions ADD COLUMN last_activity_at INTEGER NOT NULL DEFAULT 0")
        db.execute("DELETE FROM sessions")
        db.execute("CREATE INDEX sessions_by_account ON sessions(account_id, created_at)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS account_permissions (
                account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                permission TEXT NOT NULL,
                granted_by TEXT,
                granted_at INTEGER NOT NULL,
                PRIMARY KEY (account_id, permission)
            )
        """)
        # Databases created before the versioned account schema did not record
        # a user_version. Migrate their legacy stage roles explicitly with the
        # same least-privilege bundles as schema v1, and invalidate old sessions.
        if tables:
            accounts = db.execute("SELECT id, role FROM accounts").fetchall()
            now = int(time())
            for account in accounts:
                legacy_role = account["role"]
                if legacy_role not in LEGACY_ROLE_PERMISSIONS:
                    raise AccountMigrationRequired("Unknown legacy role requires manual review.")
                primary_role = "admin" if legacy_role == "admin" else "staff"
                db.execute(
                    "UPDATE accounts SET role = ?, auth_epoch = auth_epoch + 1 WHERE id = ?",
                    (primary_role, account["id"]),
                )
                db.executemany(
                    "INSERT INTO account_permissions (account_id, permission, granted_at) VALUES (?, ?, ?)",
                    [(account["id"], permission, now)
                     for permission in LEGACY_ROLE_PERMISSIONS[legacy_role]],
                )
        db.execute("PRAGMA user_version = 2")
        install_account_ledger(db)
        db.commit()


def preview_account_migration() -> dict[str, int]:
    """Read-only legacy role counts, with no email addresses or account IDs."""
    path = settings.auth_database_path.resolve()
    if not path.is_file():
        raise AccountMigrationRequired("The existing account database is unavailable.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            count = db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
            return {"schema_version": version, "accounts": count, "already_current": 1}
        if version not in {0, 1}:
            raise AccountMigrationRequired("Unsupported account database schema version.")
        columns = {row[1] for row in db.execute("PRAGMA table_info(accounts)")}
        if not {"id", "role"}.issubset(columns):
            raise AccountMigrationRequired("The account database schema is incomplete.")
        counts = db.execute("SELECT role, COUNT(*) FROM accounts GROUP BY role").fetchall()
        result: dict[str, int] = {"schema_version": version, "accounts": 0}
        for role, count in counts:
            if role not in LEGACY_ROLE_PERMISSIONS:
                raise AccountMigrationRequired("Unknown legacy role requires manual review.")
            target = "admin" if role == "admin" else "staff"
            result[f"{role}_to_{target}"] = int(count)
            result["accounts"] += int(count)
        return result


def account_identifier(email: str) -> str:
    return email.strip().lower()


def normalize_email(email: str) -> str:
    email = account_identifier(email)
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email):
        raise ValueError("Enter a valid email address.")
    return email


def _new_password(password: str, email: str) -> tuple[bytes, bytes]:
    raw = validate_new_password(
        password,
        settings.auth_password_min_length,
        settings.auth_password_max_length,
        email,
    )
    return new_verifier(raw)


def create_account(email: str, password: str, *, role: str = "staff") -> str:
    email = normalize_email(email)
    legacy_permissions = LEGACY_ROLE_PERMISSIONS.get(role)
    if role in LEGACY_ROLE_PERMISSIONS:
        role = "admin" if role == "admin" else "staff"
    if role not in ACCOUNT_ROLES:
        raise ValueError("Choose a supported account role.")
    salt, verifier = _new_password(password, email)
    account_id = str(uuid4())
    now = int(time())
    with _write() as db:
        db.execute(
            """INSERT INTO accounts (id, email, password_salt, password_hash, role,
                                     password_version, created_at, password_changed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (account_id, email, salt, verifier, role, CURRENT_PASSWORD_VERSION, now, now),
        )
        if legacy_permissions:
            db.executemany(
                "INSERT INTO account_permissions (account_id, permission, granted_at) VALUES (?, ?, ?)",
                [(account_id, permission, now) for permission in legacy_permissions],
            )
        else:
            role_defaults = ROLE_DEFAULT_PERMISSIONS.get(UserRole(role), frozenset())
            if role_defaults:
                db.executemany(
                    "INSERT INTO account_permissions (account_id, permission, granted_at) VALUES (?, ?, ?)",
                    [(account_id, permission, now) for permission in role_defaults],
                )
        append_account(db, new_event(
            "administration.account", "account_created", resource=account_id, resulting_state=role,
        ))
    auth_event("account_created", "account_provisioned", account_id)
    return account_id


def account_permissions(account_id: str) -> frozenset[str]:
    with _connect() as db:
        rows = db.execute(
            "SELECT permission FROM account_permissions WHERE account_id = ?",
            (account_id,),
        ).fetchall()
    return frozenset(row["permission"] for row in rows)


def account_role(account_id: str) -> str | None:
    with _connect() as db:
        row = db.execute(
            "SELECT role FROM accounts WHERE id = ? AND active = 1", (account_id,)
        ).fetchone()
    return row["role"] if row else None


def authorization_snapshot(account_id: str) -> tuple[str, frozenset[str]] | None:
    with _connect() as db:
        row = db.execute(
            "SELECT role FROM accounts WHERE id = ? AND active = 1", (account_id,)
        ).fetchone()
        if row is None:
            return None
        permissions = db.execute(
            "SELECT permission FROM account_permissions WHERE account_id = ?", (account_id,)
        ).fetchall()
    return row["role"], frozenset(record["permission"] for record in permissions)


def grant_account_permissions(token: str, target_id: str, permissions: set[str]) -> None:
    from app.security.roles import PERMISSIONS

    if not permissions.issubset(PERMISSIONS):
        raise PublicError(422, "Choose supported permissions.")
    with _write() as db:
        actor = _require_session(db, _token_digest(token), int(time()))
        if actor["role"] != "admin" or actor["id"] == target_id:
            raise PublicError(403, "Permission changes are not permitted.")
        target = db.execute(
            "SELECT role FROM accounts WHERE id = ? AND active = 1", (target_id,)
        ).fetchone()
        if target is None or target["role"] != "staff":
            raise PublicError(404, "Staff account not found.")
        previous = {row[0] for row in db.execute(
            "SELECT permission FROM account_permissions WHERE account_id = ?", (target_id,)
        )}
        db.execute("DELETE FROM account_permissions WHERE account_id = ?", (target_id,))
        now = int(time())
        db.executemany(
            "INSERT INTO account_permissions (account_id, permission, granted_by, granted_at) "
            "VALUES (?, ?, ?, ?)",
            [(target_id, item, actor["id"], now) for item in sorted(permissions)],
        )
        _invalidate_account_sessions(db, target_id)
        append_account(db, new_event(
            "administration.account", "permissions_replaced", actor=actor["id"], role="admin",
            resource=target_id, count=len(previous ^ permissions),
            permissions_granted=sorted(permissions - previous),
            permissions_revoked=sorted(previous - permissions),
        ))
    auth_event("staff_permissions_changed", "administrator_updated_permissions", actor["id"])


def _active(account: sqlite3.Row | None) -> bool:
    return account is not None and account["active"] == 1 and account["role"] in ACCOUNT_ROLES


def _verify(account: sqlite3.Row | None, password: bytes) -> bool:
    if not _active(account):
        return verify_password(password, None, None, None)
    return verify_password(
        password,
        account["password_version"],
        account["password_salt"],
        account["password_hash"],
    )


def authenticate(email: str, password: str) -> VerifiedAccount | None:
    raw = password_bytes(password)
    if raw is None:
        return None
    with _connect() as db:
        account = db.execute(
            "SELECT * FROM accounts WHERE email = ?",
            (account_identifier(email),),
        ).fetchone()
    if not _verify(account, raw):
        return None
    identity = VerifiedAccount(account["id"], account["auth_epoch"])
    if account["password_version"] != CURRENT_PASSWORD_VERSION:
        salt, verifier = new_verifier(raw)
        with _write() as db:
            db.execute(
                """UPDATE accounts SET password_salt = ?, password_hash = ?, password_version = ?
                   WHERE id = ? AND auth_epoch = ? AND active = 1 AND password_version = 0""",
                (salt, verifier, CURRENT_PASSWORD_VERSION, identity.id, identity.epoch),
            )
    return identity


def _token_digest(token: str | None) -> str | None:
    if token and _TOKEN.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()
    return None


def _idle_cutoff(now: int) -> int:
    return now - settings.auth_session_idle_timeout_seconds


def create_session(account_id: str, previous_token: str | None, *, expected_epoch: int = 0,
                   login: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    previous = _token_digest(previous_token)
    rotated = 0
    with _write() as db:
        now = int(time())
        account = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not _active(account) or account["auth_epoch"] != expected_epoch:
            raise PublicError(401, "Email or password is incorrect.")
        if previous:
            rotated = db.execute("DELETE FROM sessions WHERE token_hash = ?", (previous,)).rowcount
        db.execute(
            "DELETE FROM sessions WHERE account_id = ? "
            "AND (expires_at <= ? OR last_activity_at <= ?)",
            (account_id, now, _idle_cutoff(now)),
        )
        evicted = db.execute(
            """SELECT token_hash FROM sessions WHERE account_id = ?
               ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?""",
            (account_id, settings.auth_max_active_sessions - 1),
        ).fetchall()
        if evicted:
            db.executemany("DELETE FROM sessions WHERE token_hash = ?", evicted)
        db.execute(
            """INSERT INTO sessions (
                   token_hash, account_id, expires_at, created_at, last_activity_at)
               VALUES (?, ?, ?, ?, ?)""",
            (_token_digest(token), account_id, now + settings.session_lifetime_seconds, now, now),
        )
        db.execute("UPDATE accounts SET last_authenticated_at = ? WHERE id = ?", (now, account_id))
        append_account(db, new_event(
            "authentication.session", "login_succeeded" if login else "session_created",
            actor=account_id, role=account["role"], count=len(evicted) + rotated,
        ))
    if evicted:
        auth_event("session_limit_enforced", "oldest_session_revoked", account_id)
    if rotated:
        auth_event("session_revoked", "browser_session_rotated", account_id)
    auth_event("session_created", "fresh_session_issued", account_id)
    return token


def _session(db: sqlite3.Connection, digest: str | None) -> sqlite3.Row | None:
    if digest is None:
        return None
    return db.execute(
        """SELECT accounts.id, accounts.role, accounts.active, accounts.auth_epoch,
                  sessions.expires_at, sessions.last_activity_at
           FROM sessions JOIN accounts ON accounts.id = sessions.account_id
           WHERE sessions.token_hash = ?""",
        (digest,),
    ).fetchone()


def _expired(session: sqlite3.Row, now: int) -> bool:
    return session["expires_at"] <= now or session["last_activity_at"] <= _idle_cutoff(now)


def session_account(token: str) -> sqlite3.Row | None:
    digest = _token_digest(token)
    if digest is None:
        return None
    with _connect() as db:
        account = _session(db, digest)
    if not _active(account):
        return None
    now = int(time())
    if _expired(account, now):
        with _write() as db:
            expired = db.execute(
                "DELETE FROM sessions WHERE token_hash = ? "
                "AND (expires_at <= ? OR last_activity_at <= ?)",
                (digest, now, _idle_cutoff(now)),
            ).rowcount
            if expired:
                append_account(db, new_event(
                    "authentication.session", "session_expired", actor=account["id"],
                    role=account["role"], resulting_state="expired",
                ))
        if expired:
            reason = "absolute_timeout" if account["expires_at"] <= now else "idle_timeout"
            auth_event("session_expired", reason, account["id"], outcome="failure")
        return None
    return account


def _require_session(db: sqlite3.Connection, digest: str | None, now: int) -> sqlite3.Row:
    account = _session(db, digest)
    if not _active(account) or _expired(account, now):
        raise PublicError(401, "Sign in to continue.")
    return account


def record_session_activity(token: str, account_id: str) -> None:
    digest = _token_digest(token)
    with _write() as db:
        now = int(time())
        account = _require_session(db, digest, now)
        if account["id"] != account_id:
            raise PublicError(401, "Sign in to continue.")
        if account["last_activity_at"] <= now - settings.auth_session_activity_update_seconds:
            db.execute(
                "UPDATE sessions SET last_activity_at = ? WHERE token_hash = ?",
                (now, digest),
            )


def revoke_session(token: str, account_id: str) -> None:
    with _write() as db:
        changed = db.execute(
            "DELETE FROM sessions WHERE token_hash = ? AND account_id = ?",
            (_token_digest(token), account_id),
        ).rowcount
        if changed:
            append_account(db, new_event(
                "authentication.session", "logout", actor=account_id, resulting_state="revoked",
            ))
    if changed:
        auth_event("session_revoked", "current_session_logout", account_id)


def revoke_all_sessions(token: str) -> None:
    with _write() as db:
        actor = _require_session(db, _token_digest(token), int(time()))
        account_id = actor["id"]
        _invalidate_account_sessions(db, account_id)
        append_account(db, new_event(
            "authentication.session", "logout_all", actor=account_id, role=actor["role"],
        ))
    auth_event("all_sessions_revoked", "account_requested_logout", account_id)


def _invalidate_account_sessions(db: sqlite3.Connection, account_id: str) -> None:
    db.execute("UPDATE accounts SET auth_epoch = auth_epoch + 1 WHERE id = ?", (account_id,))
    db.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))


def change_password(token: str, current: str, replacement: str) -> None:
    digest = _token_digest(token)
    with _connect() as db:
        session = _require_session(db, digest, int(time()))
        account_id = session["id"]
        account = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    raw = password_bytes(current)
    if raw is None or not _verify(account, raw):
        raise PublicError(401, "Current password is incorrect.")
    salt, verifier = _new_password(replacement, account["email"])
    with _write() as db:
        now = int(time())
        current_session = _require_session(db, digest, now)
        if current_session["auth_epoch"] != account["auth_epoch"]:
            raise PublicError(401, "Sign in to continue.")
        db.execute(
            """UPDATE accounts SET password_salt = ?, password_hash = ?, password_version = ?,
                                   password_changed_at = ? WHERE id = ?""",
            (salt, verifier, CURRENT_PASSWORD_VERSION, now, account_id),
        )
        _invalidate_account_sessions(db, account_id)
        append_account(db, new_event(
            "administration.account", "password_changed", actor=account_id,
            role=current_session["role"], resulting_state="sessions_revoked",
        ))
    auth_event("password_changed", "current_password_verified", account_id)
    auth_event("all_sessions_revoked", "password_changed", account_id)


def update_account(token: str, target_id: str, *, active: bool | None, role: str | None) -> None:
    if role is not None and role not in ACCOUNT_ROLES:
        raise PublicError(422, "Choose a supported account role.")
    with _write() as db:
        actor = _require_session(db, _token_digest(token), int(time()))
        if actor["role"] != UserRole.ADMIN or actor["id"] == target_id:
            raise PublicError(403, "This account change is not permitted.")
        target = db.execute(
            "SELECT role, active FROM accounts WHERE id = ?", (target_id,)
        ).fetchone()
        if target is None:
            raise PublicError(404, "Account not found.")
        state_changed = active is not None and int(active) != target["active"]
        role_changed = role is not None and role != target["role"]
        if state_changed or role_changed:
            db.execute(
                "UPDATE accounts SET active = COALESCE(?, active), role = COALESCE(?, role) "
                "WHERE id = ?",
                (active, role, target_id),
            )
        if role_changed:
            db.execute("DELETE FROM account_permissions WHERE account_id = ?", (target_id,))
            defaults = ROLE_DEFAULT_PERMISSIONS.get(UserRole(role), frozenset())
            if defaults:
                db.executemany(
                    "INSERT INTO account_permissions (account_id, permission, granted_by, granted_at) VALUES (?, ?, ?, ?)",
                    [(target_id, permission, actor["id"], int(time())) for permission in defaults],
                )
            _invalidate_account_sessions(db, target_id)
        if state_changed:
            append_account(db, new_event(
                "administration.account", "account_status_changed", actor=actor["id"],
                role="admin", resource=target_id, previous_state="inactive" if active else "active",
                resulting_state="active" if active else "inactive",
            ))
        if role_changed:
            append_account(db, new_event(
                "administration.account", "account_role_changed", actor=actor["id"],
                role="admin", resource=target_id, previous_state=target["role"], resulting_state=role,
            ))
    if state_changed:
        event = "account_reactivated" if active else "account_disabled"
        auth_event(event, "administrator_updated_status", actor["id"])
    if role_changed:
        auth_event("account_role_changed", "administrator_updated_role", actor["id"])
    if state_changed or role_changed:
        auth_event("all_sessions_revoked", "account_security_state_changed", target_id)
