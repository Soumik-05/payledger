"""Chaos simulator CLI.

  # 1) send messy traffic to a running API and record what should happen
  python -m simulator send --url http://localhost:8000/webhooks/gateway --payments 5000

  # 2) once workers have drained the queue, check the result
  python -m simulator verify --expected out/expected.json

Requires WEBHOOK_SECRET (send) and DATABASE_URL (verify) in the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
from pathlib import Path

from simulator.chaos import ChaosConfig, build_deliveries
from simulator.scenario import generate
from simulator.sender import send_all


def cmd_send(args: argparse.Namespace) -> int:
    secret = os.environ["WEBHOOK_SECRET"]
    scenario = generate(args.payments, seed=args.seed)
    chaos = ChaosConfig(
        duplicate_rate=args.dup_rate,
        reorder_window=args.reorder_window,
        bad_signature_rate=args.bad_sig_rate,
        seed=args.seed,
    )
    deliveries = build_deliveries(scenario.events, chaos)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "expected.json").write_text(json.dumps(scenario.expected_json()), encoding="utf-8")
    with (args.out / "settlement.csv").open("w", newline="", encoding="utf-8") as f:
        rows = scenario.settlement_rows(mismatch_rate=args.settlement_mismatch_rate, seed=args.seed)
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["payment_id"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"payments={args.payments} unique_events={len(scenario.events)} deliveries={len(deliveries)}")
    stats = asyncio.run(send_all(args.url, secret, deliveries, args.concurrency))
    summary = stats.summary()
    (args.out / "send_stats.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if stats.errors == 0 else 1


def cmd_verify(args: argparse.Namespace) -> int:
    from payledger.db import make_engine
    from simulator.verify import verify

    expected = json.loads(args.expected.read_text(encoding="utf-8"))
    engine = make_engine(os.environ["DATABASE_URL"], pool_size=1, max_overflow=0)
    result = verify(engine, expected)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simulator")
    sub = parser.add_subparsers(dest="command", required=True)

    send = sub.add_parser("send", help="send chaotic webhook traffic")
    send.add_argument("--url", default="http://localhost:8000/webhooks/gateway")
    send.add_argument("--payments", type=int, default=1000)
    send.add_argument("--dup-rate", type=float, default=0.2)
    send.add_argument("--reorder-window", type=int, default=50)
    send.add_argument("--bad-sig-rate", type=float, default=0.02)
    send.add_argument("--settlement-mismatch-rate", type=float, default=0.0)
    send.add_argument("--concurrency", type=int, default=32)
    send.add_argument("--seed", type=int, default=42)
    send.add_argument("--out", type=Path, default=Path("out"))
    send.set_defaults(func=cmd_send)

    ver = sub.add_parser("verify", help="check final state against expectations")
    ver.add_argument("--expected", type=Path, default=Path("out/expected.json"))
    ver.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
