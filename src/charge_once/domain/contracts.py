from abc import ABC, abstractmethod
from uuid import UUID

from charge_once.domain.entities import Attempt, AttemptStatus, Order, Payment


class Provider(ABC):
    name: str

    @abstractmethod
    async def charge(self, reference: UUID, order: Order) -> AttemptStatus:
        """Charges the card. OPEN means nobody knows: the money may have moved, or may still move."""

    @abstractmethod
    async def settle(self, reference: UUID, order: Order) -> AttemptStatus:
        """Forces an end to a charge left OPEN.

        NOT_CHARGED is a promise about the future too: this reference will never be charged.
        """


class PaymentRepository(ABC):
    @abstractmethod
    async def create(self, idempotency_key: str, order: Order) -> tuple[Payment, bool]:
        """Returns the payment that owns the key, and whether it was created now."""

    @abstractmethod
    async def get(self, payment_id: UUID) -> Payment | None: ...

    @abstractmethod
    async def open_attempt(self, payment: Payment, provider: str) -> Attempt: ...

    @abstractmethod
    async def close_attempt(self, payment: Payment, attempt: Attempt, status: AttemptStatus) -> Payment: ...

    @abstractmethod
    async def fail(self, payment: Payment) -> Payment: ...

    @abstractmethod
    async def take_over_stale(self, limit: int) -> list[Payment]:
        """Takes payments whose owner went silent, so that only the caller can write to them."""
