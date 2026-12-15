"""Webhook event schema shared by ingest, worker and simulator.

Amounts are integers in paise (1 INR = 100 paise).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class EventType(StrEnum):
    PAYMENT_AUTHORIZED = "payment.authorized"
    PAYMENT_CAPTURED = "payment.captured"
    PAYMENT_FAILED = "payment.failed"
    REFUND_PROCESSED = "refund.processed"


class PaymentData(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1, max_length=64)
    amount: int = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    fee: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _fee_below_amount(self) -> PaymentData:
        if self.fee >= self.amount:
            raise ValueError("fee must be less than amount")
        return self


class RefundData(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1, max_length=64)
    amount: int = Field(gt=0)


class WebhookEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1, max_length=128)
    type: EventType
    created_at: AwareDatetime
    payment: PaymentData
    refund: RefundData | None = None

    @model_validator(mode="after")
    def _refund_matches_type(self) -> WebhookEvent:
        is_refund = self.type == EventType.REFUND_PROCESSED
        if is_refund and self.refund is None:
            raise ValueError("refund.processed events must include a refund object")
        if not is_refund and self.refund is not None:
            raise ValueError("only refund.processed events may include a refund object")
        return self

    @property
    def occurred_at(self) -> datetime:
        return self.created_at
