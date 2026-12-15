from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from payledger.config import Settings
from payledger.db import make_engine
from payledger.migrate import apply_migrations
from payledger.worker.runner import RetryPolicy

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/payledger_test"
)
SECRET = "test-webhook-secret"
ADMIN_TOKEN = "test-admin-token"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url=TEST_DATABASE_URL,
        webhook_secret=SECRET,
        admin_token=ADMIN_TOKEN,
        retry_base_seconds=0.01,
        retry_cap_seconds=0.05,
        max_attempts=8,
        log_level="WARNING",
    )


@pytest.fixture
def policy(settings: Settings) -> RetryPolicy:
    return RetryPolicy.from_settings(settings)


@pytest.fixture
def engine(settings: Settings):
    """A clean, migrated database for every test."""
    eng = make_engine(settings.database_url, pool_size=10, max_overflow=10)
    try:
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
    except OperationalError as exc:  # pragma: no cover
        pytest.skip(f"PostgreSQL not reachable at TEST_DATABASE_URL: {exc.orig}")
    apply_migrations(eng)
    yield eng
    eng.dispose()
