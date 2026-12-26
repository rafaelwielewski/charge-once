from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis

from charge_once.domain.entities import Order
from charge_once.infrastructure import payment_repository
from charge_once.infrastructure.payment_repository import PostgresPaymentRepository
from tests.fakes import FakeHealthBoard, FakeProvider

DATABASE_URL = 'postgresql://charge_once:charge_once@127.0.0.1:55441/charge_once_test'
REDIS_URL = 'redis://127.0.0.1:56391/1'
SCHEMA = Path(payment_repository.__file__).with_name('schema.sql')


@pytest.fixture(scope='session')
def database() -> Iterator[None]:
    with psycopg.connect(DATABASE_URL.replace('charge_once_test', 'charge_once'), autocommit=True) as admin:
        admin.execute('DROP DATABASE IF EXISTS charge_once_test WITH (FORCE)')
        admin.execute('CREATE DATABASE charge_once_test')
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute(SCHEMA.read_text())
        yield
        admin.execute('DROP DATABASE charge_once_test WITH (FORCE)')


@pytest.fixture
async def pool(database: None) -> AsyncIterator[AsyncConnectionPool]:
    async with AsyncConnectionPool(DATABASE_URL, min_size=1, max_size=10, open=False) as pool:
        async with pool.connection() as connection:
            await connection.execute('TRUNCATE payments, attempts')
        yield pool


@pytest.fixture
def payments(pool: AsyncConnectionPool) -> PostgresPaymentRepository:
    return PostgresPaymentRepository(pool, stale_after_seconds=0, give_up_after_seconds=3600)


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    async with Redis.from_url(REDIS_URL) as redis:
        await redis.flushdb()
        yield redis


@pytest.fixture
def atlas() -> FakeProvider:
    return FakeProvider('atlas')


@pytest.fixture
def boreal() -> FakeProvider:
    return FakeProvider('boreal')


@pytest.fixture
def health() -> FakeHealthBoard:
    return FakeHealthBoard()


@pytest.fixture
def order() -> Order:
    return Order(amount_cents=4990, currency='BRL', card_token='tok_visa')
