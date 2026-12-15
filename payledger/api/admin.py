"""Internal admin endpoints for operators. Protected by a bearer token."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from payledger.ledger import invariants
from payledger.ledger import repository as ledger_repo
from payledger.outbox import repository as outbox_repo
from payledger.payments import repository as payments_repo


def require_admin(request: Request, authorization: str | None = Header(default=None)) -> None:
    expected = f"Bearer {request.app.state.settings.admin_token}"
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="admin token required")


router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/payments/{payment_id}")
def get_payment(payment_id: str, request: Request) -> dict:
    with request.app.state.engine.connect() as conn:
        payment = payments_repo.get(conn, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="payment not found")
    return payment


@router.get("/ledger/trial-balance")
def trial_balance(request: Request) -> dict:
    with request.app.state.engine.connect() as conn:
        accounts = ledger_repo.trial_balance(conn)
    return {
        "accounts": accounts,
        "total_debits": sum(a["debits"] for a in accounts),
        "total_credits": sum(a["credits"] for a in accounts),
    }


@router.get("/ledger/invariants")
def check_invariants(request: Request) -> dict:
    with request.app.state.engine.connect() as conn:
        return invariants.check(conn).as_dict()


@router.get("/outbox")
def outbox_counts(request: Request) -> dict:
    with request.app.state.engine.connect() as conn:
        return outbox_repo.counts(conn)


@router.get("/dlq")
def list_dead_letters(request: Request, limit: int = 50) -> list[dict]:
    with request.app.state.engine.connect() as conn:
        return outbox_repo.list_dead(conn, min(max(limit, 1), 500))


@router.post("/dlq/{outbox_id}/replay")
def replay_dead_letter(outbox_id: int, request: Request) -> dict:
    with request.app.state.engine.begin() as conn:
        if not outbox_repo.replay_dead(conn, outbox_id):
            raise HTTPException(status_code=404, detail="no dead job with that id")
    return {"status": "requeued", "outbox_id": str(outbox_id)}
