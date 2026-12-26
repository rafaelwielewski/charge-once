from time import monotonic
from uuid import UUID

from charge_once.domain.contracts import HealthBoard, PaymentRepository, Provider
from charge_once.domain.entities import AttemptStatus, Order, Payment
from charge_once.domain.errors import IdempotencyKeyReusedError, LeaseLostError
from charge_once.domain.routing import rank_providers


class CreatePaymentUsecase:
    def __init__(
        self,
        payments: PaymentRepository,
        providers: list[Provider],
        health: HealthBoard,
        budget_seconds: float,
        slow_after_seconds: float,
    ) -> None:
        self.__payments = payments
        self.__providers = {provider.name: provider for provider in providers}
        self.__health = health
        self.__budget_seconds = budget_seconds
        self.__slow_after_seconds = slow_after_seconds

    async def execute(self, idempotency_key: str, order: Order) -> Payment:
        payment, is_new = await self.__payments.create(idempotency_key, order)
        if payment.order != order:
            raise IdempotencyKeyReusedError
        if not is_new:
            return payment
        try:
            return await self.__route(payment)
        except LeaseLostError:
            return await self.__payments.get(payment.id)

    async def __route(self, payment: Payment) -> Payment:
        started_at = monotonic()
        names = list(self.__providers)
        for name in rank_providers(names, await self.__health.shares(names), payment.id):
            if monotonic() - started_at > self.__budget_seconds:
                break
            attempt = await self.__payments.open_attempt(payment, name)
            status = await self.__charge(self.__providers[name], attempt.id, payment.order)
            if status is AttemptStatus.OPEN:
                status = await self.__providers[name].settle(attempt.id, payment.order)
            if status is AttemptStatus.OPEN:
                # The money may have moved. The resolver finds out; another provider must not be tried.
                return await self.__payments.get(payment.id)
            payment = await self.__payments.close_attempt(payment, attempt, status)
            if payment.is_final:
                return payment
        return await self.__payments.fail(payment)

    async def __charge(self, provider: Provider, reference: UUID, order: Order) -> AttemptStatus:
        started_at = monotonic()
        status = await provider.charge(reference, order)
        seconds = monotonic() - started_at
        answered = status not in (AttemptStatus.OPEN, AttemptStatus.NOT_CHARGED)
        await self.__health.report(provider.name, answered and seconds < self.__slow_after_seconds, seconds)
        return status
