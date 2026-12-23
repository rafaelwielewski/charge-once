from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from charge_once.domain.contracts import PaymentRepository
from charge_once.domain.entities import Attempt, AttemptStatus, Order, Payment, PaymentStatus
from charge_once.domain.errors import LeaseLostError

FINAL_STATUS = {
    AttemptStatus.APPROVED: PaymentStatus.APPROVED,
    AttemptStatus.DECLINED: PaymentStatus.DECLINED,
}


class PostgresPaymentRepository(PaymentRepository):
    def __init__(self, pool: AsyncConnectionPool, stale_after_seconds: float, give_up_after_seconds: float) -> None:
        self.__pool = pool
        self.__stale_after_seconds = stale_after_seconds
        self.__give_up_after_seconds = give_up_after_seconds

    async def create(self, idempotency_key: str, order: Order) -> tuple[Payment, bool]:
        async with self.__pool.connection() as connection:
            created = await connection.execute(
                """
                INSERT INTO payments (id, idempotency_key, amount_cents, currency, card_token, check_after)
                VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s))
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (
                    uuid4(),
                    idempotency_key,
                    order.amount_cents,
                    order.currency,
                    order.card_token,
                    self.__stale_after_seconds,
                ),
            )
            found = await connection.execute('SELECT id FROM payments WHERE idempotency_key = %s', (idempotency_key,))
            (payment_id,) = await found.fetchone()
            return await self.__load(connection, payment_id), created.rowcount == 1

    async def get(self, payment_id: UUID) -> Payment | None:
        async with self.__pool.connection() as connection:
            return await self.__load(connection, payment_id)

    async def open_attempt(self, payment: Payment, provider: str) -> Attempt:
        attempt = Attempt(id=uuid4(), provider=provider, status=AttemptStatus.OPEN)
        async with self.__owned(payment) as connection:
            await connection.execute(
                'INSERT INTO attempts (id, payment_id, provider) VALUES (%s, %s, %s)',
                (attempt.id, payment.id, provider),
            )
        return attempt

    async def close_attempt(self, payment: Payment, attempt: Attempt, status: AttemptStatus) -> Payment:
        async with self.__owned(payment) as connection:
            await connection.execute(
                "UPDATE attempts SET status = %s WHERE id = %s AND status = 'open'", (status, attempt.id)
            )
            if status in FINAL_STATUS:
                await self.__end(connection, payment, FINAL_STATUS[status])
            return await self.__load(connection, payment.id)

    async def fail(self, payment: Payment) -> Payment:
        async with self.__owned(payment) as connection:
            await self.__end(connection, payment, PaymentStatus.FAILED)
            return await self.__load(connection, payment.id)

    async def take_over_stale(self, limit: int) -> list[Payment]:
        async with self.__pool.connection() as connection:
            taken = await connection.execute(
                """
                UPDATE payments
                SET lease = lease + 1,
                    check_after = now() + least(5 * 2 ^ least(lease, 10), 300) * interval '1 second'
                WHERE id IN (
                    SELECT id FROM payments
                    WHERE status = 'processing'
                      AND check_after <= now()
                      AND created_at > now() - make_interval(secs => %s)
                    ORDER BY check_after
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id
                """,
                (self.__give_up_after_seconds, limit),
            )
            return [await self.__load(connection, payment_id) for (payment_id,) in await taken.fetchall()]

    @asynccontextmanager
    async def __owned(self, payment: Payment) -> AsyncIterator[AsyncConnection]:
        async with self.__pool.connection() as connection:
            owned = await connection.execute(
                "SELECT 1 FROM payments WHERE id = %s AND lease = %s AND status = 'processing' FOR UPDATE",
                (payment.id, payment.lease),
            )
            if await owned.fetchone() is None:
                raise LeaseLostError
            yield connection

    @staticmethod
    async def __end(connection: AsyncConnection, payment: Payment, status: PaymentStatus) -> None:
        await connection.execute('UPDATE payments SET status = %s WHERE id = %s', (status, payment.id))

    @staticmethod
    async def __load(connection: AsyncConnection, payment_id: UUID) -> Payment | None:
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute('SELECT * FROM payments WHERE id = %s', (payment_id,))
            row = await cursor.fetchone()
            if row is None:
                return None
            await cursor.execute(
                'SELECT id, provider, status FROM attempts WHERE payment_id = %s ORDER BY opened_at', (payment_id,)
            )
            return Payment(**row, order=Order(**row), attempts=await cursor.fetchall())
