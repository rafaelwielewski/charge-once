import asyncio
from collections.abc import Callable
from uuid import uuid4

import httpx
import pytest

from charge_once.domain.entities import AttemptStatus, Order
from charge_once.infrastructure.http_provider import HttpProvider

APPROVED, DECLINED, NOT_CHARGED, OPEN = (
    AttemptStatus.APPROVED,
    AttemptStatus.DECLINED,
    AttemptStatus.NOT_CHARGED,
    AttemptStatus.OPEN,
)
Handler = Callable[[httpx.Request], httpx.Response]


def provider(handler: Handler, guarantees_cancel: bool = True) -> HttpProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return HttpProvider('atlas', 'http://atlas', guarantees_cancel, client, timeout_seconds=0.05)


def answering(status_code: int, **content: object) -> Handler:
    return lambda request: httpx.Response(status_code, **content)


def raising(error: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


async def hanging(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(5)


@pytest.mark.parametrize(
    ('handler', 'expected'),
    [
        (answering(200, json={'status': 'approved'}), APPROVED),
        (answering(200, json={'status': 'declined'}), DECLINED),
        (answering(429), NOT_CHARGED),
        (answering(401), NOT_CHARGED),
        (answering(400), AttemptStatus.REFUSED),
        (answering(403), NOT_CHARGED),
        (answering(404), NOT_CHARGED),
        (answering(422), AttemptStatus.REFUSED),
        (raising(httpx.ConnectError('refused')), NOT_CHARGED),
        (raising(httpx.ConnectTimeout('no route')), NOT_CHARGED),
        (raising(httpx.PoolTimeout('no free connection')), NOT_CHARGED),
        (raising(httpx.ReadTimeout('silence')), OPEN),
        (raising(httpx.ReadError('reset')), OPEN),
        (raising(httpx.WriteError('reset')), OPEN),
        (raising(httpx.WriteTimeout('stuck')), OPEN),
        (raising(httpx.RemoteProtocolError('dropped')), OPEN),
        (hanging, OPEN),
        (answering(402), OPEN),
        (answering(408), OPEN),
        (answering(409), OPEN),
        (answering(500), OPEN),
        (answering(502), OPEN),
        (answering(503), OPEN),
        (answering(504), OPEN),
        (answering(200, text='<html>'), OPEN),
        (answering(200, json=['approved']), OPEN),
        (answering(200, json={'status': 'in_review'}), OPEN),
        (answering(200, json={}), OPEN),
    ],
)
async def test_charge_only_says_not_charged_when_it_is_sure(
    handler: Handler, expected: AttemptStatus, order: Order
) -> None:
    assert await provider(handler).charge(uuid4(), order) is expected


async def test_settle_cancels_the_same_reference(order: Order) -> None:
    requests = []

    def cancelled(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, json={'status': 'cancelled'})

    reference = uuid4()

    assert await provider(cancelled).settle(reference, order) is NOT_CHARGED
    assert requests == [f'/charges/{reference}/cancel']


async def test_settle_repeats_the_charge_when_cancelling_proves_nothing(order: Order) -> None:
    bodies = []

    def approved(request: httpx.Request) -> httpx.Response:
        bodies.append((request.url.path, request.read()))
        return httpx.Response(200, json={'status': 'approved'})

    reference = uuid4()
    cobalt = provider(approved, guarantees_cancel=False)

    assert await cobalt.charge(reference, order) is APPROVED
    assert await cobalt.settle(reference, order) is APPROVED
    assert bodies[0] == bodies[1]


@pytest.mark.parametrize('guarantees_cancel', [True, False])
@pytest.mark.parametrize(
    'handler',
    [answering(404), answering(409), answering(429), answering(500), raising(httpx.ConnectError('refused')), hanging],
)
async def test_a_refused_settle_says_nothing_about_the_first_charge(
    handler: Handler, guarantees_cancel: bool, order: Order
) -> None:
    assert await provider(handler, guarantees_cancel).settle(uuid4(), order) is OPEN
