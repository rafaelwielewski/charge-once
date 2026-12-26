import asyncio
from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import ValidationError

from charge_once.domain.entities import Order
from charge_once.domain.usecases.resolve_stale_payments import ResolveStalePaymentsUsecase
from charge_once.presentation import resolver
from charge_once.presentation.api import app, lifespan
from charge_once.presentation.container import open_container
from charge_once.presentation.settings import Settings
from charge_once.simulator import app as simulator
from charge_once.simulator.app import Mode

ORDER = {'amount_cents': 4990, 'currency': 'BRL', 'card_token': 'tok_visa'}
ATLAS = {'name': 'atlas', 'url': 'http://atlas', 'guarantees_cancel': True}
Charged = Callable[[], list[UUID]]


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with open_container(settings) as container:
        app.state.container = container
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://api') as client:
            yield client


async def pay(api: httpx.AsyncClient, key: str | None = None, **changes: object) -> httpx.Response:
    return await api.post('/payments', json=ORDER | changes, headers={'Idempotency-Key': key or str(uuid4())})


async def abandon_payments(pool: AsyncConnectionPool) -> None:
    """Makes every payment look as old as if the API had died while serving it."""
    async with pool.connection() as connection:
        await connection.execute('UPDATE payments SET check_after = now()')


def used(response: httpx.Response) -> list[tuple[str, str]]:
    return [(attempt['provider'], attempt['status']) for attempt in response.json()['attempts']]


async def test_a_simple_sale(api: httpx.AsyncClient, charged: Charged) -> None:
    response = await pay(api)

    assert response.status_code == 201
    assert response.json()['status'] == 'approved'
    assert 'card_token' not in response.text
    assert len(charged()) == 1
    assert (await api.get(f'/payments/{response.json()["id"]}')).json() == response.json()


async def test_a_slow_provider_cannot_charge_after_the_sale_moved_on(api: httpx.AsyncClient, charged: Charged) -> None:
    simulator.states['atlas'].mode = Mode.SLOW

    response = await pay(api)
    # Long enough for the abandoned charge to reach its end inside atlas.
    await asyncio.sleep(0.7)

    assert used(response) == [('atlas', 'not_charged'), ('boreal', 'approved')]
    assert len(charged()) == 1


async def test_a_charge_that_went_through_in_silence_is_kept(api: httpx.AsyncClient, charged: Charged) -> None:
    simulator.states['atlas'].mode = Mode.MUTE

    response = await pay(api)

    assert used(response) == [('atlas', 'approved')]
    assert len(charged()) == 1


async def test_a_provider_that_cannot_promise_a_cancel_keeps_the_payment(
    api: httpx.AsyncClient, settings: Settings, pool: AsyncConnectionPool, charged: Charged
) -> None:
    cobalt_first = settings.model_copy(update={'providers': settings.providers[::-1]})
    simulator.states['cobalt'].mode = Mode.SLOW

    async with open_container(cobalt_first) as container:
        app.state.container = container
        response = await pay(api)
        assert response.status_code == 202
        assert used(response) == [('cobalt', 'open')]

        simulator.states['cobalt'].mode = Mode.HEALTHY
        await abandon_payments(pool)
        await container.resolve_stale_payments.execute()

        assert used(await api.get(f'/payments/{response.json()["id"]}')) == [('cobalt', 'approved')]
    assert len(charged()) == 1


async def test_a_blackout_ends_with_every_payment_matching_the_providers(
    api: httpx.AsyncClient, settings: Settings, pool: AsyncConnectionPool, charged: Charged
) -> None:
    simulator.states['atlas'].mode = Mode.BLACKOUT
    during = await asyncio.gather(*(pay(api) for _ in range(30)))
    assert {response.status_code for response in during} == {202}
    assert (await api.get('/providers')).json()['atlas'] < 100

    simulator.states['atlas'].mode = Mode.HEALTHY
    after = await pay(api)

    await abandon_payments(pool)
    resolving = asyncio.create_task(resolver.run_forever(settings, pause_seconds=0.05))
    payments = []
    for response in [*during, after]:
        while (payment := (await api.get(f'/payments/{response.json()["id"]}')).json())['status'] == 'processing':  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        payments.append(payment)
    resolving.cancel()

    approved = [
        attempt['id'] for payment in payments for attempt in payment['attempts'] if attempt['status'] == 'approved'
    ]
    assert sorted(approved) == sorted(map(str, charged()))
    assert {payment['status'] for payment in payments} == {'approved', 'failed'}


async def test_a_hanging_provider_does_not_hold_the_sales_of_the_others(settings: Settings, charged: Charged) -> None:
    settings.connections_per_provider = 2
    simulator.states['atlas'].mode = Mode.BLACKOUT

    async with open_container(settings) as container:
        app.state.container = container
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://api') as api:
            responses = await asyncio.gather(*(pay(api) for _ in range(10)))

    outcomes = sorted(used(response)[-1] for response in responses)
    assert outcomes == [('atlas', 'open')] * 2 + [('boreal', 'approved')] * 8


async def test_the_resolver_survives_a_failed_round(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    rounds = []

    async def fail(self: object) -> None:
        rounds.append(1)
        raise ConnectionError('database is restarting')

    monkeypatch.setattr(ResolveStalePaymentsUsecase, 'execute', fail)

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await resolver.run_forever(settings, pause_seconds=0.01)

    assert len(rounds) > 1


async def test_a_declined_card_is_reported_as_declined(api: httpx.AsyncClient, charged: Charged) -> None:
    response = await pay(api, card_token='tok_declined')

    assert response.status_code == 201
    assert response.json()['status'] == 'declined'
    assert charged() == []


async def test_the_same_key_returns_the_same_payment(api: httpx.AsyncClient, charged: Charged) -> None:
    first, second = await pay(api, 'key'), await pay(api, 'key')
    other_amount = await pay(api, 'key', amount_cents=1)

    assert first.json() == second.json()
    assert other_amount.status_code == 422
    assert len(charged()) == 1


@pytest.mark.parametrize(
    'changes',
    [
        {'amount_cents': 0},
        {'amount_cents': 10.5},
        {'amount_cents': '10'},
        {'currency': 'reais'},
        {'card_token': '4111111111111111'},
    ],
)
async def test_bad_input_never_reaches_a_provider(
    api: httpx.AsyncClient, charged: Charged, changes: dict[str, object]
) -> None:
    assert (await pay(api, **changes)).status_code == 422
    assert charged() == []


@pytest.mark.parametrize('amount', ['NaN', '1e999', '"\\ud800"'])
async def test_values_json_cannot_carry_back_are_still_a_bad_request(api: httpx.AsyncClient, amount: str) -> None:
    body = f'{{"amount_cents": {amount}, "currency": "BRL", "card_token": "tok_visa"}}'

    response = await api.post('/payments', content=body, headers={'Idempotency-Key': 'key'})

    assert response.status_code == 422


async def test_a_card_number_sent_by_mistake_is_not_repeated(api: httpx.AsyncClient) -> None:
    assert '4111' not in (await pay(api, card_token='4111111111111111')).text


async def test_a_frozen_redis_barely_delays_a_sale(settings: Settings) -> None:
    async def accept_and_say_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    async with await asyncio.start_server(accept_and_say_nothing, '127.0.0.1', 0) as frozen:
        port = frozen.sockets[0].getsockname()[1]
        async with (
            open_container(settings.model_copy(update={'redis_url': f'redis://127.0.0.1:{port}'})) as container,
            asyncio.timeout(0.5),
        ):
            assert (await container.health.shares(['atlas'])) == {'atlas': 100}


def test_the_shipped_deadlines_leave_no_gap() -> None:
    settings = Settings(database_url='postgresql://db', redis_url='redis://redis', providers=[ATLAS])
    slowest_request = settings.budget_seconds + 2 * settings.provider_timeout_seconds

    assert slowest_request < settings.stale_after_seconds < 30
    assert settings.give_up_after_seconds < 24 * 3600


async def test_the_running_app_obeys_its_deadlines(settings: Settings, pool: AsyncConnectionPool) -> None:
    order = Order(**ORDER)
    async with open_container(settings) as container:
        await container.payments.create('being served', order)
        abandoned, _ = await container.payments.create('abandoned', order)
        forgotten, _ = await container.payments.create('forgotten by the provider', order)
        async with pool.connection() as connection:
            await connection.execute(
                'UPDATE payments SET check_after = now() WHERE id = ANY(%s)', ([abandoned.id, forgotten.id],)
            )
            await connection.execute(
                "UPDATE payments SET created_at = now() - interval '24 hours' WHERE id = %s", (forgotten.id,)
            )

        taken = await container.payments.take_over_stale(10)

    assert [payment.id for payment in taken] == [abandoned.id]


async def test_a_provider_that_answers_slowly_loses_sales(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(simulator, 'LATENCY_SECONDS', 0.23)

    responses = await asyncio.gather(*(pay(api) for _ in range(5)))

    assert {response.json()['status'] for response in responses} == {'approved'}
    assert (await api.get('/providers')).json()['atlas'] < 100


@pytest.mark.parametrize('providers', [[], [ATLAS, ATLAS]])
def test_a_provider_list_that_cannot_work_stops_the_app_from_starting(providers: list[dict[str, object]]) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url='postgresql://db', redis_url='redis://redis', providers=providers)


async def test_a_database_restart_costs_no_sale(api: httpx.AsyncClient, pool: AsyncConnectionPool) -> None:
    await asyncio.gather(*(pay(api) for _ in range(5)))
    async with pool.connection() as connection:
        await connection.execute(
            'SELECT pg_terminate_backend(pid) FROM pg_stat_activity '
            'WHERE datname = current_database() AND pid <> pg_backend_pid()'
        )

    assert [(await pay(api)).status_code for _ in range(5)] == [201] * 5


async def test_a_dead_database_is_reported_quickly(settings: Settings) -> None:
    async with open_container(settings.model_copy(update={'database_url': 'postgresql://127.0.0.1:1/db'})) as container:
        async with asyncio.timeout(5):
            with pytest.raises(PoolTimeout):
                await container.payments.get(uuid4())


async def test_an_unknown_payment_is_not_found(api: httpx.AsyncClient) -> None:
    assert (await api.get(f'/payments/{uuid4()}')).status_code == 404


async def test_the_app_starts_from_the_environment(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in settings.model_dump(mode='json', include={'database_url', 'redis_url'}).items():
        monkeypatch.setenv(f'CHARGE_ONCE_{name.upper()}', value)
    monkeypatch.setenv('CHARGE_ONCE_PROVIDERS', '[{"name": "atlas", "url": "http://atlas", "guarantees_cancel": true}]')

    async with lifespan(app):
        assert [provider.name for provider in app.state.container.settings.providers] == ['atlas']
