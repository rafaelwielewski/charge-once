import logging
from pathlib import Path

from redis.asyncio import Redis
from redis.exceptions import RedisError

from charge_once.domain.contracts import HealthBoard

logger = logging.getLogger(__name__)

REPORT_OUTCOME = Path(__file__).with_name('report_outcome.lua').read_text()


class RedisHealthBoard(HealthBoard):
    """What every instance has learned about the providers.

    All of it can be lost. Without Redis, payments go on in the preferred order.
    """

    def __init__(self, redis: Redis, first_cooldown_seconds: float) -> None:
        self.__redis = redis
        self.__report_outcome = redis.register_script(REPORT_OUTCOME)
        self.__first_cooldown_ms = int(first_cooldown_seconds * 1000)

    async def shares(self, providers: list[str]) -> dict[str, int]:
        try:
            async with self.__redis.pipeline(transaction=False) as pipeline:
                for name in providers:
                    pipeline.exists(f'health:{name}:cut-off')
                    pipeline.hget(f'health:{name}', 'share')
                replies = await pipeline.execute()
        except RedisError as error:
            logger.warning('health unavailable, using the preferred order: %s', error)
            return dict.fromkeys(providers, 100)
        return {
            name: 0 if cut_off else int(share or 100)
            for name, cut_off, share in zip(providers, replies[::2], replies[1::2], strict=True)
        }

    async def report(self, provider: str, healthy: bool, seconds: float) -> None:
        try:
            await self.__report_outcome(
                keys=[f'health:{provider}', f'health:{provider}:recent', f'health:{provider}:cut-off'],
                args=[int(healthy), int(seconds * 1000), self.__first_cooldown_ms],
            )
        except RedisError as error:
            logger.warning('health of %s not recorded: %s', provider, error)
