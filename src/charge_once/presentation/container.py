from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

import httpx
from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from charge_once.domain.contracts import HealthBoard, PaymentRepository
from charge_once.domain.usecases.create_payment import CreatePaymentUsecase
from charge_once.domain.usecases.resolve_stale_payments import ResolveStalePaymentsUsecase
from charge_once.infrastructure.http_provider import HttpProvider
from charge_once.infrastructure.payment_repository import PostgresPaymentRepository
from charge_once.infrastructure.redis_health_board import RedisHealthBoard
from charge_once.presentation.settings import Settings


@dataclass(frozen=True)
class Container:
    settings: Settings
    payments: PaymentRepository
    health: HealthBoard
    create_payment: CreatePaymentUsecase
    resolve_stale_payments: ResolveStalePaymentsUsecase


def _build_pool(settings: Settings) -> AsyncConnectionPool:
    async def check(connection: AsyncConnection) -> None:
        try:
            await AsyncConnectionPool.check_connection(connection)
        except OperationalError:
            # Postgres restarted, so the idle ones are dead too. Left in the pool, each would cost a sale.
            await pool.check()
            raise

    pool = AsyncConnectionPool(str(settings.database_url), min_size=2, max_size=20, timeout=3, check=check, open=False)
    return pool


@asynccontextmanager
async def open_container(settings: Settings) -> AsyncIterator[Container]:
    redis = Redis.from_url(
        str(settings.redis_url),
        socket_timeout=0.2,
        socket_connect_timeout=0.2,
        retry=Retry(NoBackoff(), 0),
    )
    async with (
        _build_pool(settings) as pool,
        redis,
        AsyncExitStack() as clients,
    ):
        payments = PostgresPaymentRepository(pool, settings.stale_after_seconds, settings.give_up_after_seconds)
        health = RedisHealthBoard(redis, settings.first_cooldown_seconds)
        # One pool for each provider, so that one that hangs cannot use up the connections of the others.
        # With its own pool full, a charge is never sent and the sale moves on.
        timeout = settings.provider_timeout_seconds
        providers = [
            HttpProvider(
                **provider.model_dump(),
                client=await clients.enter_async_context(
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(timeout, connect=timeout / 4, pool=timeout / 4),
                        limits=httpx.Limits(max_connections=settings.connections_per_provider),
                    )
                ),
                timeout_seconds=timeout,
            )
            for provider in settings.providers
        ]
        yield Container(
            settings=settings,
            payments=payments,
            health=health,
            create_payment=CreatePaymentUsecase(
                payments, providers, health, settings.budget_seconds, settings.slow_after_seconds
            ),
            resolve_stale_payments=ResolveStalePaymentsUsecase(payments, providers),
        )
