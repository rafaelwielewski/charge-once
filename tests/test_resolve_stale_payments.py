import asyncio

import pytest

from charge_once.domain.contracts import PaymentRepository
from charge_once.domain.entities import AttemptStatus, Order, Payment, PaymentStatus
from charge_once.domain.usecases.create_payment import CreatePaymentUsecase
from charge_once.domain.usecases.resolve_stale_payments import ResolveStalePaymentsUsecase
from tests.fakes import FakeHealthBoard, FakeProvider


@pytest.fixture
def create_payment(
    payments: PaymentRepository, atlas: FakeProvider, boreal: FakeProvider, health: FakeHealthBoard
) -> CreatePaymentUsecase:
    return CreatePaymentUsecase(payments, [atlas, boreal], health, budget_seconds=5, slow_after_seconds=1)


@pytest.fixture
def resolve(payments: PaymentRepository, atlas: FakeProvider, boreal: FakeProvider) -> ResolveStalePaymentsUsecase:
    return ResolveStalePaymentsUsecase(payments, [atlas, boreal])


async def current(payments: PaymentRepository, order: Order) -> Payment:
    payment, _ = await payments.create('key', order)
    return payment


@pytest.mark.parametrize(
    ('found', 'expected'),
    [
        (AttemptStatus.APPROVED, PaymentStatus.APPROVED),
        (AttemptStatus.DECLINED, PaymentStatus.DECLINED),
        (AttemptStatus.NOT_CHARGED, PaymentStatus.FAILED),
        (AttemptStatus.OPEN, PaymentStatus.PROCESSING),
    ],
)
async def test_api_killed_during_the_charge(
    create_payment: CreatePaymentUsecase,
    resolve: ResolveStalePaymentsUsecase,
    payments: PaymentRepository,
    atlas: FakeProvider,
    boreal: FakeProvider,
    order: Order,
    found: AttemptStatus,
    expected: PaymentStatus,
) -> None:
    atlas.on_charge = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await create_payment.execute('key', order)
    atlas.on_settle = found

    await resolve.execute()

    assert (await current(payments, order)).status is expected
    assert boreal.charged == []


async def test_api_killed_before_the_first_attempt(
    resolve: ResolveStalePaymentsUsecase, payments: PaymentRepository, atlas: FakeProvider, order: Order
) -> None:
    await payments.create('key', order)

    await resolve.execute()

    assert (await current(payments, order)).status is PaymentStatus.FAILED
    assert atlas.charged == atlas.settled == []


async def test_api_killed_between_two_providers(
    resolve: ResolveStalePaymentsUsecase,
    payments: PaymentRepository,
    atlas: FakeProvider,
    boreal: FakeProvider,
    order: Order,
) -> None:
    payment = await current(payments, order)
    attempt = await payments.open_attempt(payment, 'atlas')
    await payments.close_attempt(payment, attempt, AttemptStatus.NOT_CHARGED)

    await resolve.execute()

    assert (await current(payments, order)).status is PaymentStatus.FAILED
    assert atlas.settled == boreal.charged == []


async def test_an_api_back_from_a_long_pause_cannot_try_another_provider(
    create_payment: CreatePaymentUsecase,
    resolve: ResolveStalePaymentsUsecase,
    atlas: FakeProvider,
    boreal: FakeProvider,
    order: Order,
) -> None:
    async def refuse_after_being_replaced() -> AttemptStatus:
        await resolve.execute()
        return AttemptStatus.NOT_CHARGED

    # The resolver could not find out either, so the first charge may still have the money.
    atlas.on_charge = refuse_after_being_replaced
    atlas.on_settle = AttemptStatus.OPEN

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.PROCESSING
    assert payment.open_attempt.provider == 'atlas'
    assert boreal.charged == []


async def test_one_broken_payment_does_not_stop_the_others(
    resolve: ResolveStalePaymentsUsecase, payments: PaymentRepository, atlas: FakeProvider, order: Order
) -> None:
    broken, _ = await payments.create('broken', order)
    await payments.open_attempt(broken, 'atlas')
    await payments.create('key', order)
    atlas.on_settle = RuntimeError('unexpected')

    await resolve.execute()

    assert (await payments.get(broken.id)).status is PaymentStatus.PROCESSING
    assert (await current(payments, order)).status is PaymentStatus.FAILED
