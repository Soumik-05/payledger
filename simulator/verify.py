"""Checks that the database reached exactly the expected final state and the books balance."""

from __future__ import annotations

from sqlalchemy import Engine, bindparam, text

from payledger.ledger import invariants


def verify(engine: Engine, expected: dict[str, dict]) -> dict:
    stmt = text(
        """
        SELECT payment_id, status, captured_amount, refunded_amount, fee
          FROM payments WHERE payment_id IN :pids
        """
    ).bindparams(bindparam("pids", expanding=True))

    with engine.connect() as conn:
        actual = {r["payment_id"]: dict(r) for r in conn.execute(stmt, {"pids": list(expected)}).mappings()}
        report = invariants.check(conn)
        dead = conn.execute(text("SELECT COUNT(*) FROM outbox WHERE status = 'dead'")).scalar_one()
        pending = conn.execute(text("SELECT COUNT(*) FROM outbox WHERE status = 'pending'")).scalar_one()

    wrong = []
    for pid, exp in expected.items():
        got = actual.get(pid)
        fields = ("status", "captured_amount", "refunded_amount", "fee")
        if got is None or any(got[f] != exp[f] for f in fields):
            wrong.append({"payment_id": pid, "expected": {f: exp[f] for f in fields}, "actual": got})

    return {
        "ok": not wrong and report.ok and dead == 0 and pending == 0,
        "payments_expected": len(expected),
        "payments_wrong": len(wrong),
        "examples_wrong": wrong[:5],
        "ledger": report.as_dict(),
        "dead_letters": dead,
        "pending": pending,
    }
