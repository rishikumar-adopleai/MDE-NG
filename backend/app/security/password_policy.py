from functools import lru_cache
from hashlib import scrypt, sha256
from hmac import compare_digest
from importlib.resources import files
from secrets import token_bytes
from threading import BoundedSemaphore

CURRENT_PASSWORD_VERSION = 1
PASSWORD_INPUT_LIMIT = 128
_PARALLELISM = {0: 1, CURRENT_PASSWORD_VERSION: 3}
_HASH_SLOTS = BoundedSemaphore(4)
_DUMMY_SALT = token_bytes(16)
_DUMMY_HASH = token_bytes(64)


class PasswordPolicyError(ValueError):
    pass


@lru_cache(maxsize=1)
def _blocked_digests() -> frozenset[str]:
    source = files("app.security").joinpath("password_blocklist.sha256")
    return frozenset(source.read_text(encoding="ascii").splitlines())


def password_bytes(password: str) -> bytes | None:
    if not 1 <= len(password) <= PASSWORD_INPUT_LIMIT:
        return None
    try:
        return password.encode("utf-8")
    except UnicodeEncodeError:
        return None


def validate_new_password(password: str, minimum: int, maximum: int, email: str) -> bytes:
    raw = password_bytes(password)
    if raw is None or not minimum <= len(password) <= maximum:
        raise PasswordPolicyError(f"Use a password between {minimum} and {maximum} characters.")
    candidate = password.casefold()
    if (
        candidate in {email, email.partition("@")[0]}
        or sha256(candidate.encode()).hexdigest() in _blocked_digests()
    ):
        raise PasswordPolicyError(
            "Choose a different password. This one is commonly used or expected."
        )
    return raw


def _derive(password: bytes, salt: bytes, parallelism: int) -> bytes:
    with _HASH_SLOTS:
        return scrypt(password, salt=salt, n=2**15, r=8, p=parallelism, maxmem=64 * 1024**2)


def new_verifier(password: bytes) -> tuple[bytes, bytes]:
    salt = token_bytes(16)
    return salt, _derive(password, salt, _PARALLELISM[CURRENT_PASSWORD_VERSION])


def verify_password(password: bytes, version: object, salt: object, verifier: object) -> bool:
    if (
        type(version) is not int
        or version not in _PARALLELISM
        or not isinstance(salt, bytes)
        or len(salt) != 16
        or not isinstance(verifier, bytes)
        or len(verifier) != 64
    ):
        compare_digest(
            _derive(password, _DUMMY_SALT, _PARALLELISM[CURRENT_PASSWORD_VERSION]), _DUMMY_HASH
        )
        return False
    matched = compare_digest(_derive(password, salt, _PARALLELISM[version]), verifier)
    if version == 0 and not matched:
        _derive(password, _DUMMY_SALT, 2)
    return matched
