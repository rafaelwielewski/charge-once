import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import pytest
import uvicorn
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis

from charge_once.domain.entities import AttemptStatus, Order
from charge_once.infrastructure import payment_repository
from charge_once.infrastructure.payment_repository import PostgresPaymentRepository
from charge_once.presentation.settings import Settings
from charge_once.simulator import app as simulator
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


@pytest.fixture
async def simulator_url(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """The simulator behind a real socket: a charge must keep running after the router hangs up."""
    monkeypatch.setattr(simulator, 'SLOW_SECONDS', 0.6)
    monkeypatch.setattr(simulator, 'HANG_SECONDS', 1)
    for name in simulator.states:
        simulator.states[name] = simulator.ProviderState()
    server = uvicorn.Server(uvicorn.Config(simulator.app, port=0, log_level='warning', timeout_graceful_shutdown=2))
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f'http://127.0.0.1:{port}'
    server.should_exit = True
    await serving


@pytest.fixture
def settings(simulator_url: str, pool: AsyncConnectionPool, redis: Redis) -> Settings:
    return Settings(
        database_url=DATABASE_URL,
        redis_url=REDIS_URL,
        providers=[
            {'name': name, 'url': f'{simulator_url}/{name}', 'guarantees_cancel': name != 'cobalt'}
            for name in simulator.states
        ],
        provider_timeout_seconds=0.3,
        slow_after_seconds=0.2,
        first_cooldown_seconds=0.3,
    )


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def charged() -> object:
    """Every reference that moved money, in any provider."""

    def list_charged() -> list[UUID]:
        return [
            reference
            for state in simulator.states.values()
            for reference, outcome in state.ledger.items()
            if outcome == AttemptStatus.APPROVED
        ]

    return list_charged
