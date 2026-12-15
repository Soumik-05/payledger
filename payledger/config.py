"""Application settings, read once from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or unsafe."""


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    webhook_secret: str
    admin_token: str
    app_env: str = "development"
    signature_tolerance_seconds: int = 300
    retry_base_seconds: float = 1.0
    retry_cap_seconds: float = 300.0
    max_attempts: int = 8
    worker_poll_interval_seconds: float = 0.5
    worker_metrics_port: int = 9101
    log_level: str = "INFO"

    def validate(self) -> Settings:
        if self.app_env == "production":
            for name, value in (("WEBHOOK_SECRET", self.webhook_secret), ("ADMIN_TOKEN", self.admin_token)):
                if len(value) < 32 or value.startswith("dev-"):
                    raise ConfigError(f"{name} must be a strong secret (32+ chars) in production")
        if self.max_attempts < 1:
            raise ConfigError("MAX_ATTEMPTS must be >= 1")
        return self


def load_settings() -> Settings:
    return Settings(
        database_url=_env("DATABASE_URL"),
        webhook_secret=_env("WEBHOOK_SECRET"),
        admin_token=_env("ADMIN_TOKEN"),
        app_env=_env("APP_ENV", "development"),
        signature_tolerance_seconds=int(_env("SIGNATURE_TOLERANCE_SECONDS", "300")),
        retry_base_seconds=float(_env("RETRY_BASE_SECONDS", "1.0")),
        retry_cap_seconds=float(_env("RETRY_CAP_SECONDS", "300")),
        max_attempts=int(_env("MAX_ATTEMPTS", "8")),
        worker_poll_interval_seconds=float(_env("WORKER_POLL_INTERVAL_SECONDS", "0.5")),
        worker_metrics_port=int(_env("WORKER_METRICS_PORT", "9101")),
        log_level=_env("LOG_LEVEL", "INFO"),
    ).validate()


def database_url() -> str:
    """For CLIs that only touch the database (migrate, recon): no API secrets required."""
    return _env("DATABASE_URL")


def log_level() -> str:
    return _env("LOG_LEVEL", "INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
