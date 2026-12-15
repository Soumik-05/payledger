"""Generates realistic payment lifecycles plus the final state we expect PayLedger to reach."""

from __future__ import annotations

import itertools
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

FEE_BPS = 200  # 2% gateway fee, in basis points


@dataclass(frozen=True)
class ExpectedPayment:
    payment_id: str
    status: str
    amount: int
    captured_amount: int
    refunded_amount: int
    fee: int


@dataclass
class Scenario:
    events: list[dict]
    expected: dict[str, ExpectedPayment]

    def expected_json(self) -> dict:
        return {pid: asdict(p) for pid, p in self.expected.items()}

    def settlement_rows(self, *, mismatch_rate: float = 0.0, seed: int = 7) -> list[dict]:
        """What the gateway's settlement file would contain, optionally with injected errors."""
        rng = random.Random(seed)
        rows = []
        for i, p in enumerate(p for p in self.expected.values() if p.captured_amount > 0):
            row = {
                "payment_id": p.payment_id,
                "gross_amount": p.captured_amount,
                "fee": p.fee,
                "refunded_amount": p.refunded_amount,
                "net_amount": p.captured_amount - p.fee - p.refunded_amount,
                "utr": f"UTR{i // 500:06d}",  # one bank transfer per 500 payments
            }
            if rng.random() < mismatch_rate:
                row["fee"] += 100
                row["net_amount"] -= 100
            rows.append(row)
        return rows


def _event(event_id: str, etype: str, at: datetime, payment: dict, refund: dict | None = None) -> dict:
    body = {"id": event_id, "type": etype, "created_at": at.isoformat(), "payment": payment}
    if refund:
        body["refund"] = refund
    return body


def generate(n_payments: int, *, seed: int = 42, start: datetime | None = None) -> Scenario:
    rng = random.Random(seed)
    clock = start or datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    events: list[dict] = []
    expected: dict[str, ExpectedPayment] = {}

    for i in range(n_payments):
        pid = f"pay_{seed}_{i:07d}"
        amount = rng.randint(100, 5_000_00)  # Rs 1 to Rs 5,000, in paise
        fee = max(1, amount * FEE_BPS // 10_000)
        payment = {"id": pid, "amount": amount, "currency": "INR", "fee": fee}
        t = clock + timedelta(seconds=i)
        event_ids = (f"evt_{pid}_{k}" for k in itertools.count(1))

        roll = rng.random()
        if roll < 0.15:  # failed payment (sometimes after authorization)
            if rng.random() < 0.5:
                events.append(_event(next(event_ids), "payment.authorized", t, payment))
            events.append(_event(next(event_ids), "payment.failed", t + timedelta(seconds=2), payment))
            expected[pid] = ExpectedPayment(pid, "failed", amount, 0, 0, 0)
            continue

        events.append(_event(next(event_ids), "payment.authorized", t, payment))
        events.append(_event(next(event_ids), "payment.captured", t + timedelta(seconds=1), payment))
        refunded, status = 0, "captured"

        if roll > 0.95:  # full refund
            events.append(
                _event(
                    next(event_ids),
                    "refund.processed",
                    t + timedelta(minutes=5),
                    payment,
                    {"id": f"rfnd_{pid}_1", "amount": amount},
                )
            )
            refunded, status = amount, "refunded"
        elif roll > 0.80 and amount >= 200:  # one or two partial refunds
            first = amount // 4
            events.append(
                _event(
                    next(event_ids),
                    "refund.processed",
                    t + timedelta(minutes=5),
                    payment,
                    {"id": f"rfnd_{pid}_1", "amount": first},
                )
            )
            refunded, status = first, "partially_refunded"
            if rng.random() < 0.3:
                second = amount // 4
                events.append(
                    _event(
                        next(event_ids),
                        "refund.processed",
                        t + timedelta(minutes=9),
                        payment,
                        {"id": f"rfnd_{pid}_2", "amount": second},
                    )
                )
                refunded += second

        expected[pid] = ExpectedPayment(pid, status, amount, amount, refunded, fee)

    return Scenario(events, expected)
