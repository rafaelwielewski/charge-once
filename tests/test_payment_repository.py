import asyncio

import pytest
from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

from charge_once.domain.contracts import PaymentRepository
from charge_once.domain.entities import AttemptStatus, Order, Payment, PaymentStatus
from charge_once.domain.errors import LeaseLostError
from charge_once.infrastructure.payment_repository import PostgresPaymentRepository


async def current(payments: PaymentRepository, order: Order) -> Payment:
    payment, _ = await payments.create('key', order)
    return payment


async def test_the_same_key_never_creates_a_second_payment(payments: PaymentRepository, order: Order) -> None:
    created = await asyncio.gather(*(payments.create('key', order) for _ in range(10)))

    assert len({payment.id for payment, _ in created}) == 1
    assert [is_new for _, is_new in created].count(True) == 1


@pytest.mark.parametrize(
    ('answer', 'expected'),
    [
        (AttemptStatus.APPROVED, PaymentStatus.APPROVED),
        (AttemptStatus.DECLINED, PaymentStatus.DECLINED),
        (AttemptStatus.NOT_CHARGED, PaymentStatus.PROCESSING),
        (AttemptStatus.REFUSED, PaymentStatus.PROCESSING),
    ],
)
async def test_only_an_answer_about_the_money_ends_the_payment(
    payments: PaymentRepository, order: Order, answer: AttemptStatus, expected: PaymentStatus
) -> None:
    payment = await current(payments, order)
    attempt = await payments.open_attempt(payment, 'atlas')

    payment = await payments.close_attempt(payment, attempt, answer)

    assert payment.status is expected
    assert payment.open_attempt is None


async def test_another_provider_may_try_after_proof_that_the_first_did_not_charge(
    payments: PaymentRepository, order: Order
) -> None:
    payment = await current(payments, order)
    first = await payments.open_attempt(payment, 'atlas')
    await payments.close_attempt(payment, first, AttemptStatus.NOT_CHARGED)

    await payments.open_attempt(payment, 'boreal')

    assert [(attempt.provider, attempt.status) for attempt in (await payments.get(payment.id)).attempts] == [
        ('atlas', AttemptStatus.NOT_CHARGED),
        ('boreal', AttemptStatus.OPEN),
    ]


async def test_a_payment_being_checked_is_not_taken_twice(payments: PaymentRepository, order: Order) -> None:
    await payments.create('key', order)

    first, second = await asyncio.gather(payments.take_over_stale(10), payments.take_over_stale(10))

    assert len(first) + len(second) == 1


async def test_a_write_waits_for_a_takeover_and_then_gives_up(
    payments: PaymentRepository, pool: AsyncConnectionPool, order: Order
) -> None:
    payment = await current(payments, order)
    async with pool.connection() as takeover:
        await takeover.execute('UPDATE payments SET lease = lease + 1 WHERE id = %s', (payment.id,))
        writing = asyncio.create_task(payments.open_attempt(payment, 'atlas'))
        await asyncio.sleep(0.1)

    with pytest.raises(LeaseLostError):
        await writing


async def test_a_takeover_skips_a_payment_being_written(
    payments: PaymentRepository, pool: AsyncConnectionPool, order: Order
) -> None:
    payment = await current(payments, order)
    async with pool.connection() as writer, asyncio.timeout(1):
        await writer.execute('SELECT 1 FROM payments WHERE id = %s FOR UPDATE', (payment.id,))

        assert await payments.take_over_stale(10) == []


async def test_a_payment_nobody_can_settle_is_checked_less_and_less_often(
    payments: PaymentRepository, pool: AsyncConnectionPool, order: Order
) -> None:
    await payments.create('key', order)
    waits = []
    for _ in range(8):
        async with pool.connection() as connection:
            await connection.execute('UPDATE payments SET check_after = now()')
        await payments.take_over_stale(10)
        async with pool.connection() as connection:
            found = await connection.execute('SELECT extract(epoch FROM check_after - now()) FROM payments')
            waits.append(float((await found.fetchone())[0]))

    assert waits == pytest.approx([5, 10, 20, 40, 80, 160, 300, 300], abs=1)


async def test_a_payment_still_being_served_is_left_alone(pool: AsyncConnectionPool, order: Order) -> None:
    payments = PostgresPaymentRepository(pool, stale_after_seconds=15, give_up_after_seconds=3600)
    await payments.create('key', order)

    assert await payments.take_over_stale(10) == []


async def test_a_very_old_payment_is_left_for_a_person(pool: AsyncConnectionPool, order: Order) -> None:
    payments = PostgresPaymentRepository(pool, stale_after_seconds=0, give_up_after_seconds=3600)
    await payments.create('key', order)
    async with pool.connection() as connection:
        await connection.execute("UPDATE payments SET created_at = now() - interval '2 hours'")

    assert await payments.take_over_stale(10) == []


@pytest.mark.parametrize('first', [AttemptStatus.OPEN, AttemptStatus.APPROVED])
async def test_the_database_itself_refuses_a_second_charge(
    payments: PaymentRepository, pool: AsyncConnectionPool, order: Order, first: AttemptStatus
) -> None:
    payment = await current(payments, order)
    attempt = await payments.open_attempt(payment, 'atlas')
    async with pool.connection() as connection:
        await connection.execute('UPDATE attempts SET status = %s WHERE id = %s', (first, attempt.id))

    with pytest.raises(UniqueViolation):
        await payments.open_attempt(payment, 'boreal')


async def test_nothing_can_be_written_to_a_finished_payment(payments: PaymentRepository, order: Order) -> None:
    payment = await current(payments, order)
    await payments.fail(payment)

    with pytest.raises(LeaseLostError):
        await payments.open_attempt(payment, 'atlas')
