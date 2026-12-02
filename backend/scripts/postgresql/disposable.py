"""Validate an explicit disposable PostgreSQL URL without opening a connection."""

from sqlalchemy import make_url

_TEST_HOSTS = {"localhost", "127.0.0.1", "::1"}


def disposable_url(raw: str):
    url = make_url(raw)
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg"}
        or url.host not in _TEST_HOSTS
        or not (url.database or "").startswith("mde8b_test_")
        or set(url.query) - {"sslmode", "sslrootcert"}
        or url.query.get("sslmode", "verify-full") != "verify-full"
    ):
        raise ValueError("An explicit disposable PostgreSQL URL with verified TLS is required.")
    return url.set(drivername="postgresql+psycopg").update_query_dict({"sslmode": "verify-full"})
