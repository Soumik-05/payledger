"""Tiny, safe migration runner: applies payledger/migrations/*.sql in order, exactly once.

An advisory lock makes it safe when several containers start at the same time.
Run with:  python -m payledger.migrate
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import Engine, text

from payledger.config import database_url, log_level
from payledger.db import make_engine
from payledger.observability.logging import configure_logging

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LOCK_ID = 74_2001  # arbitrary, constant advisory-lock id for this app

log = logging.getLogger(__name__)


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def apply_migrations(engine: Engine) -> list[str]:
    applied: list[str] = []
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _LOCK_ID})
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version TEXT PRIMARY KEY,"
                " applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
        )
        done = set(conn.execute(text("SELECT version FROM schema_migrations")).scalars())
        for path in migration_files():
            version = path.stem
            if version in done:
                continue
            log.info("applying migration", extra={"version": version})
            # Run through the raw driver with no parameters, so '%' in PL/pgSQL is left alone.
            conn.connection.driver_connection.execute(path.read_text(encoding="utf-8"))
            conn.execute(text("INSERT INTO schema_migrations (version) VALUES (:v)"), {"v": version})
            applied.append(version)
    return applied


def main() -> None:
    configure_logging(log_level())
    engine = make_engine(database_url(), pool_size=1, max_overflow=0)
    applied = apply_migrations(engine)
    log.info("migrations complete", extra={"applied": applied})


if __name__ == "__main__":
    main()
