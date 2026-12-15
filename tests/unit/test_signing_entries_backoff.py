import random

import pytest
from pydantic import ValidationError

from payledger import signing
from payledger.events import WebhookEvent
from payledger.ledger.entries import (
    Account,
    Direction,
    JournalEntry,
    Line,
    UnbalancedEntryError,
    capture_entry,
    refund_entry,
    settlement_entry,
)
from payledger.outbox.backoff import retry_delay_seconds
from tests.factories import event_dict

# --- signatures -------------------------------------------------------------------------


def test_valid_signature_passes():
    body = b'{"a":1}'
    sig = signing.sign("s3cret", 1_000, body)
    signing.verify("s3cret", body, sig, "1000", tolerance_seconds=300, now=1_100)


@pytest.mark.parametrize(
    ("secret", "body", "ts_header", "now"),
    [
        ("wrong", b'{"a":1}', "1000", 1_000),  # wrong secret
        ("s3cret", b'{"a":2}', "1000", 1_000),  # body tampered
        ("s3cret", b'{"a":1}', "1000", 2_000),  # replay: too old
        ("s3cret", b'{"a":1}', "abc", 1_000),  # garbage timestamp
    ],
)
def test_bad_signatures_rejected(secret, body, ts_header, now):
    sig = signing.sign(secret, 1_000, b'{"a":1}')
    with pytest.raises(signing.SignatureError):
        signing.verify("s3cret", body, sig, ts_header, tolerance_seconds=300, now=now)


def test_missing_headers_rejected():
    with pytest.raises(signing.SignatureError):
        signing.verify("s3cret", b"{}", None, None, tolerance_seconds=300)


# --- event schema -----------------------------------------------------------------------


def test_refund_event_requires_refund_object():
    bad = event_dict("refund.processed")
    del bad["refund"]
    with pytest.raises(ValidationError):
        WebhookEvent.model_validate(bad)


def test_fee_must_be_below_amount():
    with pytest.raises(ValidationError):
        WebhookEvent.model_validate(event_dict("payment.captured", amount=100, fee=100))


def test_naive_timestamp_rejected():
    bad = event_dict("payment.captured")
    bad["created_at"] = "2026-12-01T10:00:00"
    with pytest.raises(ValidationError):
        WebhookEvent.model_validate(bad)


# --- journal entries --------------------------------------------------------------------


def _totals(entry: JournalEntry) -> tuple[int, int]:
    d = sum(line.amount for line in entry.lines if line.direction is Direction.DEBIT)
    c = sum(line.amount for line in entry.lines if line.direction is Direction.CREDIT)
    return d, c


@pytest.mark.parametrize(
    "entry",
    [capture_entry("p", 10_000, 200), refund_entry("p", "r", 2_500), settlement_entry("p", "UTR1", 9_800)],
)
def test_builders_produce_balanced_entries(entry):
    debits, credits = _totals(entry)
    assert debits == credits > 0


def test_zero_fee_capture_drops_zero_line():
    entry = capture_entry("p", 10_000, 0)
    assert len(entry.lines) == 2


def test_unbalanced_entry_refused():
    with pytest.raises(UnbalancedEntryError):
        JournalEntry(
            "k",
            "bad",
            None,
            (Line(Account.BANK, Direction.DEBIT, 100), Line(Account.SALES_REVENUE, Direction.CREDIT, 99)),
        )


# --- backoff ----------------------------------------------------------------------------


def test_backoff_grows_and_is_capped():
    rng = random.Random(0)
    for attempt in range(1, 20):
        delay = retry_delay_seconds(attempt, base=1, cap=60, rng=rng)
        assert 0 <= delay <= min(60, 2 ** (attempt - 1))


def test_backoff_rejects_attempt_zero():
    with pytest.raises(ValueError):
        retry_delay_seconds(0, base=1, cap=60)
