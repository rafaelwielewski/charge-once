import asyncio

import pytest
from redis.asyncio import Redis

from charge_once.infrastructure.redis_health_board import RedisHealthBoard

COOLDOWN = 0.15


@pytest.fixture
def board(redis: Redis) -> RedisHealthBoard:
    return RedisHealthBoard(redis, COOLDOWN)


async def report(board: RedisHealthBoard, *outcomes: bool, seconds: float = 0) -> None:
    for healthy in outcomes:
        await board.report('atlas', healthy, seconds)


async def share(board: RedisHealthBoard) -> int:
    return (await board.shares(['atlas']))['atlas']


async def test_a_provider_nobody_used_gets_everything(board: RedisHealthBoard) -> None:
    assert await share(board) == 100


async def test_a_few_failures_are_not_an_outage(board: RedisHealthBoard) -> None:
    await report(board, False, False, False, False)

    assert await share(board) == 100


async def test_half_of_the_recent_charges_failing_cuts_the_provider(board: RedisHealthBoard) -> None:
    await report(board, True, True, True, False, False)
    assert await share(board) == 100

    await report(board, False)

    assert await share(board) == 0


async def test_every_instance_sees_the_cut(board: RedisHealthBoard, redis: Redis) -> None:
    await report(board, *[False] * 5)

    assert await share(RedisHealthBoard(redis, COOLDOWN)) == 0


async def test_only_the_last_twenty_outcomes_count(board: RedisHealthBoard) -> None:
    await report(board, *[True] * 200, *[False] * 10)

    assert await share(board) == 0


async def test_sales_come_back_little_by_little(board: RedisHealthBoard) -> None:
    await report(board, *[False] * 5)
    await asyncio.sleep(COOLDOWN + 0.05)

    shares = [await share(board)]
    while shares[-1] < 100:
        await report(board, *[True] * 5)
        shares.append(await share(board))

    assert shares == [10, 20, 40, 80, 100]


async def test_one_failure_while_recovering_cuts_for_twice_as_long(board: RedisHealthBoard) -> None:
    await report(board, *[False] * 5)
    await asyncio.sleep(COOLDOWN + 0.05)

    await report(board, True, False)

    await asyncio.sleep(COOLDOWN + 0.05)
    assert await share(board) == 0
    await asyncio.sleep(COOLDOWN)
    assert await share(board) == 10


async def test_a_late_timeout_from_the_outage_does_not_cut_again(board: RedisHealthBoard) -> None:
    await report(board, *[False] * 5)
    await asyncio.sleep(COOLDOWN + 0.05)

    await report(board, False, seconds=2)

    assert await share(board) == 10


async def test_failures_from_before_a_cut_are_forgotten(board: RedisHealthBoard, redis: Redis) -> None:
    await report(board, *[False] * 5)

    assert not await redis.exists('health:atlas:recent')


async def test_outcomes_are_forgotten_after_ten_minutes_of_silence(board: RedisHealthBoard, redis: Redis) -> None:
    await report(board, False)

    assert 599_000 < await redis.pttl('health:atlas:recent') <= 600_000


async def test_a_cut_never_lasts_more_than_a_minute(board: RedisHealthBoard, redis: Redis) -> None:
    await redis.hset('health:atlas', mapping={'share': 10, 'cooldown_ms': 50_000})

    await report(board, False)

    assert 59_000 < await redis.pttl('health:atlas:cut-off') <= 60_000


async def test_a_full_recovery_starts_the_cooldown_over(board: RedisHealthBoard, redis: Redis) -> None:
    await redis.hset('health:atlas', mapping={'share': 80, 'streak': 4, 'cooldown_ms': 50_000})
    await report(board, True)

    await report(board, *[False] * 5)

    assert 0 < await redis.pttl('health:atlas:cut-off') <= COOLDOWN * 1000


async def test_without_redis_every_provider_stays_available() -> None:
    async with Redis.from_url('redis://127.0.0.1:1', socket_connect_timeout=0.1) as nowhere:
        board = RedisHealthBoard(nowhere, COOLDOWN)

        await board.report('atlas', False, 0)

        assert await board.shares(['atlas', 'boreal']) == {'atlas': 100, 'boreal': 100}
