import asyncio
import logging

from charge_once.domain.contracts import PaymentRepository, Provider
from charge_once.domain.entities import AttemptStatus, Payment
from charge_once.domain.errors import LeaseLostError

logger = logging.getLogger(__name__)

BATCH_SIZE = 50


class ResolveStalePaymentsUsecase:
    """Finds out how abandoned payments ended.

    It never opens an attempt: by now the customer has left, and a payment that did not go through
    should fail instead of being charged somewhere else behind their back.
    """

    def __init__(self, payments: PaymentRepository, providers: list[Provider]) -> None:
        self.__payments = payments
        self.__providers = {provider.name: provider for provider in providers}

    async def execute(self) -> None:
        stale = await self.__payments.take_over_stale(BATCH_SIZE)
        results = await asyncio.gather(*map(self.__resolve, stale), return_exceptions=True)
        for payment, result in zip(stale, results, strict=True):
            if isinstance(result, Exception) and not isinstance(result, LeaseLostError):
                logger.error('payment %s could not be resolved', payment.id, exc_info=result)

    async def __resolve(self, payment: Payment) -> None:
        attempt = payment.open_attempt
        if attempt:
            status = await self.__providers[attempt.provider].settle(attempt.id, payment.order)
            if status is AttemptStatus.OPEN:
                return
            payment = await self.__payments.close_attempt(payment, attempt, status)
        if not payment.is_final:
            await self.__payments.fail(payment)
