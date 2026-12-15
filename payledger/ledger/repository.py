"""SQL for the ledger. Posting is idempotent through journal_entries.idempotency_key."""

from __future__ import annotations

from sqlalchemy import Connection, bindparam, text

from payledger.ledger.entries import JournalEntry


def entry_exists(conn: Connection, idempotency_key: str) -> bool:
    return (
        conn.execute(text("SELECT 1 FROM journal_entries WHERE idempotency_key = :k"), {"k": idempotency_key}).first()
        is not None
    )


def post(conn: Connection, entry: JournalEntry) -> bool:
    """Write an entry. Returns False if an entry with the same key already exists."""
    entry_id = conn.execute(
        text(
            """
            INSERT INTO journal_entries (idempotency_key, payment_id, description)
            VALUES (:key, :pid, :description)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id
            """
        ),
        {"key": entry.idempotency_key, "pid": entry.payment_id, "description": entry.description},
    ).scalar_one_or_none()
    if entry_id is None:
        return False

    # All lines in ONE statement so the database's balance trigger sees the whole entry.
    values = ", ".join(f"(:e, :a{i}, :d{i}, :m{i})" for i in range(len(entry.lines)))
    params: dict[str, object] = {"e": entry_id}
    for i, line in enumerate(entry.lines):
        params |= {f"a{i}": line.account.value, f"d{i}": line.direction.value, f"m{i}": line.amount}
    conn.execute(
        text(f"INSERT INTO journal_lines (entry_id, account_code, direction, amount) VALUES {values}"),
        params,
    )
    return True


def trial_balance(conn: Connection) -> list[dict]:
    rows = conn.execute(
        text(
            """
            SELECT a.code AS account, a.type, a.normal_side,
                   COALESCE(SUM(CASE WHEN l.direction = 'debit'  THEN l.amount END), 0) AS debits,
                   COALESCE(SUM(CASE WHEN l.direction = 'credit' THEN l.amount END), 0) AS credits
              FROM accounts a
              LEFT JOIN journal_lines l ON l.account_code = a.code
             GROUP BY a.code, a.type, a.normal_side
             ORDER BY a.code
            """
        )
    ).mappings()
    result = []
    for row in rows:
        debits, credits = int(row["debits"]), int(row["credits"])
        balance = debits - credits if row["normal_side"] == "debit" else credits - debits
        result.append({**dict(row), "debits": debits, "credits": credits, "balance": balance})
    return result


def account_balance_for_payments(conn: Connection, account: str, payment_ids: list[str]) -> dict[str, int]:
    """Signed (debit - credit) balance of one account, per payment."""
    stmt = text(
        """
        SELECT e.payment_id,
               SUM(CASE WHEN l.direction = 'debit' THEN l.amount ELSE -l.amount END) AS net
          FROM journal_lines l
          JOIN journal_entries e ON e.id = l.entry_id
         WHERE l.account_code = :account AND e.payment_id IN :pids
         GROUP BY e.payment_id
        """
    ).bindparams(bindparam("pids", expanding=True))
    rows = conn.execute(stmt, {"account": account, "pids": payment_ids})
    return {pid: int(net) for pid, net in rows}
