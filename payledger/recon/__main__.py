"""Reconciliation CLI.

  python -m payledger.recon --settlement settlement.csv --out recon_report.csv \
      [--captured-before 2026-12-16T00:00:00+05:30] [--post]

--captured-before is the settlement cut-off: captures after it may legitimately be absent.

--post writes settlement journal entries for matched rows (money moves to the bank account).
Exit code 1 when anything did not match, so a scheduler can alert on it.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from payledger.config import database_url, log_level
from payledger.db import make_engine
from payledger.observability.logging import configure_logging
from payledger.recon import repository
from payledger.recon.service import read_settlement_csv, reconcile

log = logging.getLogger(__name__)


def _aware_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("include a timezone, e.g. 2026-12-16T00:00:00+05:30")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile a gateway settlement file against the ledger")
    parser.add_argument("--settlement", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("recon_report.csv"))
    parser.add_argument(
        "--captured-before",
        type=_aware_datetime,
        default=None,
        help="cut-off (ISO 8601 with timezone); later captures absent from the file are not errors",
    )
    parser.add_argument("--post", action="store_true", help="post settlement entries for matched rows")
    args = parser.parse_args(argv)

    configure_logging(log_level())
    engine = make_engine(database_url(), pool_size=1, max_overflow=0)

    rows = read_settlement_csv(args.settlement)
    with engine.begin() as conn:
        expected = repository.load_unsettled_captures(conn)
        report = reconcile(expected, rows, captured_before=args.captured_before)
        posted = repository.post_settlements(conn, report.matched()) if args.post else 0

    report.write_csv(args.out)
    summary = report.summary()
    print(json.dumps({"summary": summary, "settlement_entries_posted": posted, "report": str(args.out)}, indent=2))
    ok_statuses = {"matched", "not_yet_due"}
    clean = all(n == 0 for status, n in summary.items() if status not in ok_statuses)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
