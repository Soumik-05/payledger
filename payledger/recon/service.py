"""Daily reconciliation: does the gateway's settlement file agree with our books?

Pure logic only. Each settlement row says how much the gateway paid us for one payment.
We expect: net = captured - fee - refunded.

Gateways settle on T+1/T+2, so only captures made before the cut-off are expected in a file.
A later capture that is absent is NOT_YET_DUE (not an error); one that is present is still matched.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path


class ReconStatus(StrEnum):
    MATCHED = "matched"
    MISMATCH = "mismatch"
    MISSING_IN_SETTLEMENT = "missing_in_settlement"  # we captured it, gateway didn't pay
    UNKNOWN_IN_LEDGER = "unknown_in_ledger"  # gateway paid for something we never saw
    DUPLICATE_IN_SETTLEMENT = "duplicate_in_settlement"
    NOT_YET_DUE = "not_yet_due"  # captured after the cut-off and not in this file: fine


@dataclass(frozen=True)
class SettlementRow:
    payment_id: str
    gross_amount: int
    fee: int
    refunded_amount: int
    net_amount: int
    utr: str  # bank transfer reference


@dataclass(frozen=True)
class ExpectedPayment:
    payment_id: str
    captured_amount: int
    fee: int
    refunded_amount: int
    captured_at: datetime | None = None

    @property
    def net_amount(self) -> int:
        return self.captured_amount - self.fee - self.refunded_amount


@dataclass(frozen=True)
class ReconLine:
    payment_id: str
    status: ReconStatus
    differences: str = ""
    utr: str = ""
    net_amount: int = 0


@dataclass
class ReconReport:
    lines: list[ReconLine] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        result = {status.value: 0 for status in ReconStatus}
        for line in self.lines:
            result[line.status.value] += 1
        return result

    def matched(self) -> list[ReconLine]:
        return [line for line in self.lines if line.status is ReconStatus.MATCHED]

    def write_csv(self, path: Path) -> None:
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["payment_id", "status", "differences", "utr", "net_amount"])
            for line in sorted(self.lines, key=lambda x: (x.status.value, x.payment_id)):
                writer.writerow([line.payment_id, line.status.value, line.differences, line.utr, line.net_amount])


def _compare(expected: ExpectedPayment, row: SettlementRow) -> str:
    diffs = []
    for name, ours, theirs in (
        ("gross", expected.captured_amount, row.gross_amount),
        ("fee", expected.fee, row.fee),
        ("refunded", expected.refunded_amount, row.refunded_amount),
        ("net", expected.net_amount, row.net_amount),
    ):
        if ours != theirs:
            diffs.append(f"{name}: ours={ours} gateway={theirs}")
    if row.gross_amount - row.fee - row.refunded_amount != row.net_amount:
        diffs.append("gateway row is internally inconsistent")
    return "; ".join(diffs)


def reconcile(
    expected: Iterable[ExpectedPayment],
    settlement: Iterable[SettlementRow],
    *,
    captured_before: datetime | None = None,
) -> ReconReport:
    ours = {p.payment_id: p for p in expected}
    report = ReconReport()
    seen: set[str] = set()

    for row in settlement:
        if row.payment_id in seen:
            report.lines.append(ReconLine(row.payment_id, ReconStatus.DUPLICATE_IN_SETTLEMENT, utr=row.utr))
            continue
        seen.add(row.payment_id)

        mine = ours.get(row.payment_id)
        if mine is None:
            report.lines.append(ReconLine(row.payment_id, ReconStatus.UNKNOWN_IN_LEDGER, utr=row.utr))
            continue
        diffs = _compare(mine, row)
        status = ReconStatus.MISMATCH if diffs else ReconStatus.MATCHED
        report.lines.append(ReconLine(row.payment_id, status, diffs, row.utr, row.net_amount))

    for pid in sorted(set(ours) - seen):
        captured_at = ours[pid].captured_at
        due = captured_before is None or captured_at is None or captured_at < captured_before
        report.lines.append(ReconLine(pid, ReconStatus.MISSING_IN_SETTLEMENT if due else ReconStatus.NOT_YET_DUE))
    return report


def read_settlement_csv(path: Path) -> list[SettlementRow]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            SettlementRow(
                payment_id=r["payment_id"],
                gross_amount=int(r["gross_amount"]),
                fee=int(r["fee"]),
                refunded_amount=int(r["refunded_amount"]),
                net_amount=int(r["net_amount"]),
                utr=r["utr"],
            )
            for r in csv.DictReader(f)
        ]
