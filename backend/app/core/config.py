from __future__ import annotations

import re
from functools import lru_cache
from ipaddress import ip_address
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DNS_LABEL_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE)
_MINIMUM_DEVELOPMENT_SECRET_LENGTH = 32


def _validate_jwks_host(hostname: str) -> None:
    """Accept public generic OAuth/OIDC hosts without pinning the provider to Firebase."""

    normalized_host = hostname.rstrip(".").lower()
    if not normalized_host:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must include a hostname.")

    try:
        address = ip_address(normalized_host)
    except ValueError:
        address = None

    if address is not None:
        if not address.is_global:
            raise ValueError(
                "CODEXFORGE_JWT_JWKS_URL must not target a private, local, or reserved IP address."
            )
        return

    try:
        ascii_host = normalized_host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL has an invalid hostname.") from exc
    if "." not in ascii_host or len(ascii_host) > 253:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must use a fully qualified public hostname.")
    if all(character.isdigit() or character == "." for character in ascii_host):
        raise ValueError("CODEXFORGE_JWT_JWKS_URL has an invalid IP address.")
    if ascii_host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must not target a local hostname.")
    labels = ascii_host.split(".")
    if any(
        not label or len(label) > 63 or _DNS_LABEL_PATTERN.fullmatch(label) is None
        for label in labels
    ):
        raise ValueError("CODEXFORGE_JWT_JWKS_URL has an invalid hostname.")


def _validate_jwks_url(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or any(character.isspace() or ord(character) < 32 for character in value)
    ):
        raise ValueError(
            "CODEXFORGE_JWT_JWKS_URL must be an absolute HTTPS URL without whitespace."
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL has an invalid host or port.") from exc
    if parsed.scheme != "https" or not parsed.netloc or parsed.hostname is None:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must be an absolute HTTPS URL.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must not contain userinfo.")
    if "?" in value or "#" in value:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL must not contain a query or fragment.")
    if port is not None and not 1 <= port <= 65_535:
        raise ValueError("CODEXFORGE_JWT_JWKS_URL has an invalid port.")
    _validate_jwks_host(parsed.hostname)
    return value


class Settings(BaseSettings):
    """Runtime settings. Production credentials are injected by Secret Manager."""

    model_config = SettingsConfigDict(
        env_prefix="CODEXFORGE_",
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Literal["local", "development", "test", "staging", "production"] = "local"
    api_name: str = "CodexForge API"
    api_version: str = "0.1.0"
    database_url: str = "postgresql+asyncpg://codexforge:codexforge@localhost:5432/codexforge"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "codexforge"
    jwt_audience: str = "codexforge-api"
    jwt_jwks_url: str | None = None
    jwt_public_key: SecretStr | None = None
    jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=300)
    allow_dev_identity: bool = False
    dev_identity_secret: SecretStr | None = None
    rate_limit_requests: int = Field(default=120, ge=1, le=10_000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3_600)
    allow_in_memory_rate_limiter: bool = False
    cors_allowed_origins: list[str] = Field(default_factory=list)
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4o-mini"
    llm_provider: Literal["auto", "openai", "gemini"] = "auto"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3-flash-preview"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    safety_identifier_salt: SecretStr | None = None
    github_webhook_secret: SecretStr | None = None
    github_app_id: int | None = None
    github_private_key: SecretStr | None = None
    github_private_key_path: str | None = None
    queue_backend: Literal["inline", "redis", "cloud_tasks"] = "inline"
    redis_job_stream: str = "codexforge:jobs:stream"
    redis_job_group: str = "codexforge-workers"
    redis_job_dlq_stream: str = "codexforge:jobs:dlq"
    job_claim_idle_ms: int = Field(default=120_000, ge=5_000, le=900_000)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    enable_worker_receiver: bool = False
    cloud_tasks_queue_path: str | None = None
    cloud_tasks_worker_url: str | None = None
    task_invoker_email: str | None = None
    task_oidc_audience: str | None = None
    task_oidc_jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"
    check_runner_mode: Literal["static", "sandbox"] = "static"
    sandbox_runner_url: str | None = None
    sandbox_runner_shared_secret: SecretStr | None = None
    sandbox_timeout_seconds: int = Field(default=60, ge=5, le=300)
    sandbox_auto_repair_attempts: int = Field(default=1, ge=0, le=2)

    def get_github_private_key_pem(self) -> str | None:
        if self.github_private_key is not None:
            raw_key = self.github_private_key.get_secret_value().strip()
            if raw_key:
                return raw_key.replace("\\n", "\n")
        if self.github_private_key_path:
            from pathlib import Path

            key_path = Path(self.github_private_key_path)
            if not key_path.is_absolute():
                if not key_path.exists():
                    key_path = Path(__file__).resolve().parents[3] / self.github_private_key_path
            if key_path.is_file():
                return key_path.read_text(encoding="utf-8")
        return None

    @field_validator(
        "openai_api_key",
        "gemini_api_key",
        "sandbox_runner_shared_secret",
        mode="before",
    )
    @classmethod
    def empty_secret_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value

    @field_validator(
        "cloud_tasks_queue_path",
        "cloud_tasks_worker_url",
        "task_invoker_email",
        "task_oidc_audience",
        "sandbox_runner_url",
        mode="before",
    )
    @classmethod
    def empty_optional_string_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("jwt_jwks_url")
    @classmethod
    def validate_jwt_jwks_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _validate_jwks_url(value)

    @field_validator("task_oidc_jwks_url")
    @classmethod
    def validate_task_oidc_jwks_url(cls, value: str) -> str:
        return _validate_jwks_url(value)

    @field_validator("gemini_base_url")
    @classmethod
    def validate_gemini_base_url(cls, value: str) -> str:
        stripped = value.strip()
        parsed = urlsplit(stripped)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc:
            raise ValueError("CODEXFORGE_GEMINI_BASE_URL must be a valid HTTP(S) base URL.")
        return stripped

    @field_validator("sandbox_runner_url", "cloud_tasks_worker_url")
    @classmethod
    def validate_service_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc:
            raise ValueError("Configured service URL must use HTTP(S) with a hostname.")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_security_configuration(self) -> Settings:
        if self.allows_development_features and not self.cors_allowed_origins:
            self.cors_allowed_origins = [
                "http://localhost:5173",
                "http://localhost:4173",
            ]
        if "*" in self.cors_allowed_origins:
            raise ValueError(
                "CODEXFORGE_CORS_ALLOWED_ORIGINS must not contain '*' "
                "when credentials are enabled"
            )
        if self.environment in {"staging", "production"}:
            if self.jwt_public_key is None and self.jwt_jwks_url is None:
                raise ValueError(
                    "CODEXFORGE_JWT_PUBLIC_KEY or CODEXFORGE_JWT_JWKS_URL "
                    "is required outside local/test"
                )
            if self.allow_dev_identity:
                raise ValueError("CODEXFORGE_ALLOW_DEV_IDENTITY is forbidden outside local/test")
            if self.allow_in_memory_rate_limiter:
                raise ValueError("in-memory rate limiting is forbidden outside local/test")
            if not self.cors_allowed_origins:
                raise ValueError("CODEXFORGE_CORS_ALLOWED_ORIGINS is required outside local/test")
        if self.allow_dev_identity:
            if not self.allows_development_features:
                raise ValueError("development identity is only allowed in local/test")
            if self.dev_identity_secret is None or self.jwt_secret is None:
                raise ValueError(
                    "development identity requires CODEXFORGE_DEV_IDENTITY_SECRET "
                    "and CODEXFORGE_JWT_SECRET"
                )
            development_secrets = {
                "CODEXFORGE_DEV_IDENTITY_SECRET": self.dev_identity_secret.get_secret_value(),
                "CODEXFORGE_JWT_SECRET": self.jwt_secret.get_secret_value(),
            }
            for setting_name, secret_value in development_secrets.items():
                normalized_secret = secret_value.strip()
                if (
                    len(normalized_secret) < _MINIMUM_DEVELOPMENT_SECRET_LENGTH
                    or "replace-with" in normalized_secret.casefold()
                ):
                    raise ValueError(
                        f"{setting_name} must be a non-placeholder secret of at least "
                        f"{_MINIMUM_DEVELOPMENT_SECRET_LENGTH} characters when "
                        "development identity is enabled"
                    )
        if self.check_runner_mode == "sandbox" and self.sandbox_runner_url is None:
            raise ValueError(
                "CODEXFORGE_SANDBOX_RUNNER_URL is required when check_runner_mode is 'sandbox'."
            )
        if self.queue_backend == "cloud_tasks":
            if (
                self.cloud_tasks_queue_path is None
                or self.cloud_tasks_worker_url is None
                or self.task_invoker_email is None
            ):
                raise ValueError(
                    "CODEXFORGE_CLOUD_TASKS_QUEUE_PATH, CODEXFORGE_CLOUD_TASKS_WORKER_URL, and "
                    "CODEXFORGE_TASK_INVOKER_EMAIL are required when queue_backend is "
                    "'cloud_tasks'."
                )
        if self.enable_worker_receiver:
            if self.task_invoker_email is None or self.task_oidc_audience is None:
                raise ValueError(
                    "CODEXFORGE_TASK_INVOKER_EMAIL and CODEXFORGE_TASK_OIDC_AUDIENCE are "
                    "required when CODEXFORGE_ENABLE_WORKER_RECEIVER is enabled."
                )
        return self

    @property
    def is_local_or_test(self) -> bool:
        return self.environment in {"local", "development", "test"}

    @property
    def allows_development_features(self) -> bool:
        return self.environment in {"local", "development", "test"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
