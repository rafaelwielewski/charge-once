from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class PaymentStatus(StrEnum):
    PROCESSING = 'processing'
    APPROVED = 'approved'
    DECLINED = 'declined'
    FAILED = 'failed'


class AttemptStatus(StrEnum):
    OPEN = 'open'
    APPROVED = 'approved'
    DECLINED = 'declined'
    NOT_CHARGED = 'not_charged'
    # Not charged either, but because of the order. The provider itself is fine.
    REFUSED = 'refused'


class Order(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount_cents: int
    currency: str
    card_token: str


class Attempt(BaseModel):
    # Also the reference the provider knows this charge by.
    id: UUID
    provider: str
    status: AttemptStatus


class Payment(BaseModel):
    id: UUID
    order: Order
    status: PaymentStatus
    # Grows every time someone else takes over the payment. Whoever holds an old number can no longer write.
    lease: int
    attempts: list[Attempt]

    @property
    def is_final(self) -> bool:
        return self.status is not PaymentStatus.PROCESSING

    @property
    def open_attempt(self) -> Attempt | None:
        return next((attempt for attempt in self.attempts if attempt.status is AttemptStatus.OPEN), None)
