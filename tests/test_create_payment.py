import asyncio

import pytest

from charge_once.domain.contracts import PaymentRepository
from charge_once.domain.entities import AttemptStatus, Order, PaymentStatus
from charge_once.domain.errors import IdempotencyKeyReusedError
from charge_once.domain.usecases.create_payment import CreatePaymentUsecase
from tests.fakes import FakeHealthBoard, FakeProvider


@pytest.fixture
def create_payment(
    payments: PaymentRepository, atlas: FakeProvider, boreal: FakeProvider, health: FakeHealthBoard
) -> CreatePaymentUsecase:
    return CreatePaymentUsecase(payments, [atlas, boreal], health, budget_seconds=5, slow_after_seconds=0.05)


async def test_uses_the_preferred_provider(
    create_payment: CreatePaymentUsecase, boreal: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert [attempt.provider for attempt in payment.attempts] == ['atlas']
    assert boreal.charged == []
    assert health.reports == [('atlas', True)]


async def test_skips_a_provider_that_is_cut_off(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    health.cut_off = {'atlas'}

    payment = await create_payment.execute('key', order)

    assert payment.attempts[0].provider == 'boreal'
    assert atlas.charged == []


async def test_moves_on_when_the_provider_surely_did_not_charge(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    atlas.on_charge = AttemptStatus.NOT_CHARGED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert [(attempt.provider, attempt.status) for attempt in payment.attempts] == [
        ('atlas', AttemptStatus.NOT_CHARGED),
        ('boreal', AttemptStatus.APPROVED),
    ]
    assert atlas.settled == []
    assert health.reports == [('atlas', False), ('boreal', True)]


async def test_an_order_the_provider_refuses_does_not_count_against_it(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    atlas.on_charge = AttemptStatus.REFUSED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert payment.attempts[1].provider == 'boreal'
    assert health.reports == [('atlas', True), ('boreal', True)]


async def test_moves_on_after_a_silent_charge_is_confirmed_dead(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, boreal: FakeProvider, order: Order
) -> None:
    atlas.on_charge = AttemptStatus.OPEN
    atlas.on_settle = AttemptStatus.NOT_CHARGED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert atlas.settled == atlas.charged
    assert len(boreal.charged) == 1


async def test_keeps_a_silent_charge_that_turns_out_to_be_approved(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, boreal: FakeProvider, order: Order
) -> None:
    atlas.on_charge = AttemptStatus.OPEN
    atlas.on_settle = AttemptStatus.APPROVED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert boreal.charged == []


async def test_waits_instead_of_guessing_when_nobody_knows(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, boreal: FakeProvider, order: Order
) -> None:
    atlas.on_charge = AttemptStatus.OPEN
    atlas.on_settle = AttemptStatus.OPEN

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.PROCESSING
    assert payment.open_attempt.provider == 'atlas'
    assert boreal.charged == []


async def test_a_declined_card_is_a_final_answer(
    create_payment: CreatePaymentUsecase,
    atlas: FakeProvider,
    boreal: FakeProvider,
    health: FakeHealthBoard,
    order: Order,
) -> None:
    atlas.on_charge = AttemptStatus.DECLINED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.DECLINED
    assert boreal.charged == []
    assert health.reports == [('atlas', True)]


async def test_fails_when_no_provider_takes_the_charge(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, boreal: FakeProvider, order: Order
) -> None:
    atlas.on_charge = boreal.on_charge = AttemptStatus.NOT_CHARGED

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.FAILED


async def test_a_slow_approval_counts_against_the_provider(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    async def approve_slowly() -> AttemptStatus:
        await asyncio.sleep(0.1)
        return AttemptStatus.APPROVED

    atlas.on_charge = approve_slowly

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.APPROVED
    assert health.reports == [('atlas', False)]


async def test_stops_trying_when_the_budget_is_over(
    payments: PaymentRepository, atlas: FakeProvider, boreal: FakeProvider, health: FakeHealthBoard, order: Order
) -> None:
    async def refuse_slowly() -> AttemptStatus:
        await asyncio.sleep(0.05)
        return AttemptStatus.NOT_CHARGED

    atlas.on_charge = refuse_slowly
    create_payment = CreatePaymentUsecase(payments, [atlas, boreal], health, budget_seconds=0.02, slow_after_seconds=1)

    payment = await create_payment.execute('key', order)

    assert payment.status is PaymentStatus.FAILED
    assert boreal.charged == []


async def test_twenty_simultaneous_requests_with_one_key_charge_once(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, order: Order
) -> None:
    answers = await asyncio.gather(*(create_payment.execute('key', order) for _ in range(20)))

    assert len(atlas.charged) == 1
    assert len({payment.id for payment in answers}) == 1


async def test_a_key_cannot_be_reused_for_another_order(
    create_payment: CreatePaymentUsecase, atlas: FakeProvider, order: Order
) -> None:
    await create_payment.execute('key', order)

    with pytest.raises(IdempotencyKeyReusedError):
        await create_payment.execute('key', order.model_copy(update={'amount_cents': 1}))

    assert len(atlas.charged) == 1
