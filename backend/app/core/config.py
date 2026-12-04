from functools import lru_cache
from ipaddress import ip_network
from pathlib import Path
from re import fullmatch
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.security.authentication_events import auth_event
from app.security.policy import canonical_host, canonical_origin

BACKEND_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = BACKEND_ROOT / "data"
DEFAULT_SECRET = "development-only-change-this-secret"


def backend_path(path: Path) -> Path:
    path = path.expanduser()
    return path if path.is_absolute() else BACKEND_ROOT / path


class Settings(BaseSettings):
    app_name: str = "MDE-NG API"
    app_env: Literal["dev", "prod"] = "dev"
    database_url: str = Field(default="", repr=False)
    db_pool_size: int = Field(default=5, ge=1, le=30)
    db_max_overflow: int = Field(default=5, ge=0, le=30)
    db_pool_timeout_seconds: int = Field(default=5, ge=1, le=60)
    db_pool_recycle_seconds: int = Field(default=900, ge=60, le=3600)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=30)
    db_statement_timeout_ms: int = Field(default=15000, ge=500, le=120000)
    db_lock_timeout_ms: int = Field(default=3000, ge=100, le=30000)
    db_idle_transaction_timeout_ms: int = Field(default=30000, ge=1000, le=120000)
    db_migration_statement_timeout_ms: int = Field(default=120000, ge=1000, le=1800000)
    intake_provider: Literal[
        "local", "azure-openai", "openai-compatible", "secondary", "llm",
    ] = "local"
    ai_enabled: bool = True
    ai_external_models_enabled: bool = True
    ai_execution_timeout_seconds: int = Field(180, ge=1, le=180)
    ai_max_model_calls: int = Field(24, ge=1, le=24)
    ai_max_concurrent: int = Field(4, ge=1, le=16)
    document_scanner: Literal["disabled", "synthetic", "clamd"] = "disabled"
    document_legacy_synthetic: bool = False
    document_clamd_socket: Path | None = None
    document_scan_timeout_seconds: int = Field(default=10, ge=1, le=30)
    document_max_signature_age_hours: int = Field(default=48, ge=1, le=168)
    privacy_model_origins: list[str] = Field(default_factory=list, max_length=12)
    privacy_report_max_rows: int = Field(default=1_000, ge=1, le=10_000)
    privacy_report_max_bytes: int = Field(default=1024**2, ge=1024, le=8 * 1024**2)
    azure_openai_endpoint: str = Field(
        default="",
        validation_alias=AliasChoices("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_BASE_URL"),
    )
    azure_openai_deployment: str = Field(
        default="",
        validation_alias=AliasChoices("AZURE_OPENAI_DEPLOYMENT", "AZURE_OPENAI_CHAT_DEPLOYMENT"),
    )
    azure_openai_api_key: SecretStr | None = None
    secondary_llm_url: str = Field(
        default="",
        validation_alias=AliasChoices("SECONDARY_LLM_URL", "LLM_API_URL"),
    )
    secondary_llm_model: str = Field(
        default="",
        validation_alias=AliasChoices("SECONDARY_LLM_MODEL", "LLM_API_MODEL"),
    )
    secondary_llm_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SECONDARY_LLM_API_KEY", "LLM_API_KEY"),
    )
    node_binary: str = ""
    jwt_secret: str = Field(default=DEFAULT_SECRET, repr=False)
    jwt_issuer: str = ""
    jwt_audience: str = "mde-ng"
    auth_database_path: Path = DATA_ROOT / "mde-ng-accounts.sqlite3"
    session_minutes: int = Field(default=480, ge=1, le=1440)
    auth_registration_mode: Literal["disabled", "admin-provisioned", "self-register"] = (
        "admin-provisioned"
    )
    auth_password_min_length: int = Field(default=15, ge=15, le=128)
    auth_password_max_length: int = Field(default=128, ge=64, le=128)
    auth_session_idle_timeout_seconds: int = Field(default=1800, ge=1, le=86_400)
    auth_session_absolute_timeout_seconds: int | None = Field(default=None, ge=1, le=86_400)
    auth_session_activity_update_seconds: int = Field(default=60, ge=1, le=300)
    auth_max_active_sessions: int = Field(default=3, ge=1, le=10)
    auth_csrf_signing_secret: SecretStr | None = None
    auth_allow_ephemeral_csrf: bool = True
    auth_allow_dev_docker_http: bool = False
    auth_csrf_token_ttl_seconds: int = Field(default=300, ge=15, le=900)
    auth_jwt_clock_skew_seconds: int = Field(default=0, ge=0, le=120)
    frontend_origin: str = "http://localhost:5173"
    auth_required: bool | None = None
    trusted_hosts: list[str] = Field(default_factory=list)
    trusted_origins: list[str] = Field(default_factory=list)
    trusted_proxies: list[str] = Field(default_factory=list, max_length=32)
    auth_body_limit_bytes: int = Field(default=16 * 1024, ge=1024, le=64 * 1024)
    api_body_limit_bytes: int = Field(default=2 * 1024**2, ge=1024, le=8 * 1024**2)
    clinical_upload_limit_bytes: int = Field(default=8 * 1024**2, ge=1024, le=32 * 1024**2)
    intake_upload_limit_bytes: int = Field(default=51 * 1024**2, ge=1024, le=64 * 1024**2)
    api_rate_per_minute: int = Field(default=180, ge=1, le=10_000)
    client_rate_per_minute: int = Field(default=1200, ge=1, le=10_000)
    health_rate_per_minute: int = Field(default=120, ge=1, le=10_000)
    workspace_poll_rate_per_minute: int = Field(default=120, ge=1, le=10_000)
    login_account_rate_per_minute: int = Field(default=5, ge=1, le=100)
    login_client_rate_per_minute: int = Field(default=25, ge=1, le=1000)
    signup_rate_per_10_minutes: int = Field(default=5, ge=1, le=100)
    upload_rate_per_minute: int = Field(default=10, ge=1, le=1000)
    ai_rate_per_minute: int = Field(default=10, ge=1, le=1000)
    mutation_rate_per_minute: int = Field(default=60, ge=1, le=1000)
    rate_bucket_capacity: int = Field(default=4096, ge=1, le=16_384)
    hsts_max_age: int = Field(default=31_536_000, ge=0, le=63_072_000)
    dev_api_docs: bool = True

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    @field_validator("app_env", mode="before")
    @classmethod
    def normalize_mode(cls, value: str) -> str:
        return {"development": "dev", "production": "prod"}.get(value, value)

    @property
    def session_lifetime_seconds(self) -> int:
        return self.auth_session_absolute_timeout_seconds or self.session_minutes * 60

    @property
    def csrf_signing_key(self) -> bytes | None:
        secret = self.auth_csrf_signing_secret
        return bytes.fromhex(secret.get_secret_value()) if secret is not None else None

    @property
    def has_azure_openai_config(self) -> bool:
        return bool(
            self.azure_openai_endpoint.strip()
            and self.azure_openai_deployment.strip()
            and self.azure_openai_api_key
            and self.azure_openai_api_key.get_secret_value().strip()
        )

    @property
    def has_secondary_llm_config(self) -> bool:
        return bool(
            self.secondary_llm_url.strip()
            and self.secondary_llm_model.strip()
            and self.secondary_llm_api_key
            and self.secondary_llm_api_key.get_secret_value().strip()
        )

    @property
    def external_llm_enabled(self) -> bool:
        return self.ai_enabled and self.intake_provider != "local"

    @model_validator(mode="after")
    def configure_authentication(self):
        if self.auth_allow_dev_docker_http and self.app_env != "dev":
            raise ValueError("AUTH_ALLOW_DEV_DOCKER_HTTP is restricted to development mode.")
        if self.auth_password_min_length > self.auth_password_max_length:
            raise ValueError("The minimum password length cannot exceed the maximum.")
        if not (
            self.auth_session_activity_update_seconds
            < self.auth_session_idle_timeout_seconds
            <= self.session_lifetime_seconds
        ):
            raise ValueError(
                "Session activity interval must be below idle timeout and idle at most absolute."
            )
        if self.auth_csrf_signing_secret is not None:
            secret = self.auth_csrf_signing_secret.get_secret_value()
            if not fullmatch(r"[0-9a-fA-F]{64}", secret) or len(set(bytes.fromhex(secret))) < 16:
                raise ValueError("Set AUTH_CSRF_SIGNING_SECRET to 32 random bytes encoded as hex.")
            if secret.casefold() == self.jwt_secret.casefold():
                raise ValueError("CSRF and JWT require separate signing secrets.")
        elif self.app_env == "dev" and not self.auth_allow_ephemeral_csrf:
            raise ValueError("Set a dedicated CSRF secret when ephemeral keys are disabled.")
        if self.app_env == "prod":
            if self.auth_registration_mode == "self-register":
                raise ValueError("Self-registration is unavailable in production.")
            key = self.jwt_secret
            if (key != key.strip() or len(key.encode()) < 32 or len(set(key)) < 12
                    or any(marker in key.casefold() for marker in (
                        "change-this", "change-me", "changeme", "replace-me", "placeholder",
                        "your-secret", "default-secret", "example-secret",
                    ))):
                raise ValueError("Production requires a strong dedicated JWT_SECRET.")
        return self

    @field_validator("privacy_model_origins")
    @classmethod
    def model_origins(cls, values: list[str]) -> list[str]:
        allowed = []
        for value in values:
            origin = canonical_origin(value)
            if origin is None or not origin.startswith("https://"):
                raise ValueError("Model origins must be explicit HTTPS origins.")
            allowed.append(origin)
        return list(dict.fromkeys(allowed))

    @model_validator(mode="after")
    def configure_request_security(self):
        if self.app_env == "prod" and (
            self.document_scanner == "synthetic" or self.document_legacy_synthetic
        ):
            raise ValueError("Synthetic document eligibility is restricted to development.")
        if self.document_scanner == "clamd" and (
            self.document_clamd_socket is None or not self.document_clamd_socket.is_absolute()
        ):
            raise ValueError("The document scanner requires an absolute local socket path.")
        if self.app_env == "prod" and (not self.trusted_hosts or self.hsts_max_age == 0):
            raise ValueError("Production requires explicit hosts and a positive HSTS max age.")
        hosts = self.trusted_hosts or [
            "localhost",
            "127.0.0.1",
            "[::1]",
            "terminal.local",
            "mdeng-ai.adople.in",
        ]
        self.trusted_hosts = list(
            dict.fromkeys(canonical_host(host, allow_port=False) for host in hosts)
        )
        local_origins = [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://[::1]:5173",
            "http://localhost:9090",
            "http://127.0.0.1:9090",
            "http://[::1]:9090",
            "http://terminal.local:5173",
            "https://mdeng-ai.adople.in",
        ]
        origins = self.trusted_origins or (local_origins if self.app_env == "dev" else [])
        self.frontend_origin = canonical_origin(self.frontend_origin)
        self.trusted_origins = list(
            dict.fromkeys([self.frontend_origin, *(canonical_origin(origin) for origin in origins)])
        )
        if self.app_env == "prod" and any(
            not origin.startswith("https://") for origin in self.trusted_origins
        ):
            raise ValueError("Production trusted origins must use HTTPS.")
        proxies = [ip_network(proxy) for proxy in self.trusted_proxies]
        if any(proxy.prefixlen == 0 for proxy in proxies):
            raise ValueError("Trusted proxies must specify individual IPs or explicit networks.")
        self.trusted_proxies = list(dict.fromkeys(str(proxy) for proxy in proxies))
        return self

    @model_validator(mode="after")
    def configure_storage(self):
        if self.intake_provider == "azure-openai":
            endpoint = urlsplit(self.azure_openai_endpoint)
            allowed = (
                ".openai.azure.com",
                ".cognitiveservices.azure.com",
                ".services.ai.azure.com",
            )
            base_path = endpoint.path.rstrip("/")
            project_path = (
                endpoint.hostname
                and endpoint.hostname.endswith(".services.ai.azure.com")
                and fullmatch(r"/api/projects/[A-Za-z0-9_-]+/openai/v1", base_path)
            )
            if (
                not endpoint.hostname
                or not endpoint.hostname.endswith(allowed)
                or endpoint.scheme != "https"
                or endpoint.username
                or endpoint.password
                or endpoint.port not in (None, 443)
                or (base_path not in ("", "/openai/v1") and not project_path)
                or endpoint.query
                or endpoint.fragment
            ):
                raise ValueError(
                    "Set AZURE_OPENAI_ENDPOINT to an approved Azure OpenAI HTTPS resource URL."
                )
            if (
                not self.azure_openai_deployment.strip()
                or not self.azure_openai_api_key
                or not self.azure_openai_api_key.get_secret_value().strip()
            ):
                raise ValueError("Azure OpenAI Intake requires a deployment and API key.")
            if self.app_env != "dev":
                raise ValueError(
                    "The Azure OpenAI Intake adapter is enabled for synthetic development only."
                )
        elif self.intake_provider != "local":
            if self.app_env != "dev":
                raise ValueError("External Intake providers are enabled for synthetic development only.")
            endpoint = urlsplit(self.secondary_llm_url.strip())
            if (
                endpoint.scheme != "https"
                or not endpoint.hostname
                or endpoint.username
                or endpoint.password
                or endpoint.query
                or endpoint.fragment
                or endpoint.port not in (None, 443)
                or not self.has_secondary_llm_config
            ):
                raise ValueError("Set an HTTPS secondary model URL, model, and API key.")
        if self.app_env == "dev":
            self.database_url = self.database_url or f"sqlite:///{DATA_ROOT / 'mde-ng-dev.sqlite3'}"
            try:
                url = make_url(self.database_url)
            except (ArgumentError, ValueError, TypeError):
                raise ValueError("Invalid workspace database configuration.") from None
            if url.get_backend_name() != "sqlite":
                raise ValueError("Development mode requires a SQLite DATABASE_URL.")
            database = url.database
            # SQLite memory and file URI modes have their own path semantics.
            if (
                database
                and database != ":memory:"
                and not (
                    database.startswith("file:")
                    and url.query.get("uri", "").lower() in {"true", "yes", "1", "on"}
                )
            ):
                self.database_url = url.set(
                    database=str(backend_path(Path(database)))
                ).render_as_string(hide_password=False)
            self.auth_database_path = backend_path(self.auth_database_path)
            if (
                database
                and database != ":memory:"
                and not database.startswith("file:")
                and backend_path(Path(database)).resolve() == self.auth_database_path.resolve()
            ):
                raise ValueError("Configure separate workspace and account databases.")
            self.auth_required = True
        else:
            if not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
                raise ValueError("Prod mode requires an explicit PostgreSQL DATABASE_URL.")
            if self.auth_required is False:
                raise ValueError("Prod mode requires authentication.")
            if (
                not self.jwt_issuer
                or self.jwt_secret == DEFAULT_SECRET
                or len(self.jwt_secret) < 32
            ):
                raise ValueError("Prod mode requires JWT_ISSUER and a dedicated JWT_SECRET.")
            self.auth_required = True
            try:
                url = make_url(self.database_url)
            except (ArgumentError, ValueError, TypeError):
                raise ValueError("Invalid PostgreSQL connection configuration.") from None
            if (
                not url.host or not url.database
                or set(url.query) - {"sslmode", "sslrootcert"}
                or url.query.get("sslmode", "verify-full") != "verify-full"
                or not isinstance(url.query.get("sslrootcert", ""), str)
            ):
                raise ValueError("PostgreSQL requires an explicit host and verified TLS.")
            self.database_url = url.set(drivername="postgresql+psycopg").render_as_string(
                hide_password=False
            )
        return self


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError:
        auth_event("authentication_configuration_error", "invalid_configuration", outcome="failure")
        raise


settings = get_settings()
