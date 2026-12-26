import asyncio
import logging

from charge_once.presentation.container import open_container
from charge_once.presentation.settings import Settings

logger = logging.getLogger(__name__)


async def run_forever(settings: Settings, pause_seconds: float = 1) -> None:
    async with open_container(settings) as container:
        while True:
            try:
                await container.resolve_stale_payments.execute()
            except Exception:
                logger.exception('resolver round failed, trying again')
            await asyncio.sleep(pause_seconds)


if __name__ == '__main__':
    logging.basicConfig()
    asyncio.run(run_forever(Settings()))
