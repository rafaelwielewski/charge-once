"""One incident, three ways to fail over, and an audit of every charge in the providers' own ledgers.

Every order is paid three times at the same moment, once by each strategy, so all of them face the same outage.
"""

import asyncio
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

import httpx

APIS = ['http://127.0.0.1:18411', 'http://127.0.0.1:18412']
SIMULATOR = 'http://127.0.0.1:18413'
PROVIDERS = ['atlas', 'boreal', 'cobalt']
ORDER = {'amount_cents': 4990, 'currency': 'BRL', 'card_token': 'tok_visa'}
UNLIMITED = httpx.Limits(max_connections=None, max_keepalive_connections=20)

ORDERS_PER_SECOND = 30
DURATION_SECONDS = 60
SCRIPT = {
    5: ('atlas goes dark: half the charges get in, nothing answers', 'blackout'),
    6: ('kill -9 on api-1, with charges in flight', 'kill'),
    15: ('atlas answers again, but slow: it charges after 4 s, callers wait 2 s', 'slow'),
    25: ('atlas is healthy again, api-1 restarts', 'healthy'),
}


@dataclass
class Results:
    seconds: list[float] = field(default_factory=list)
    payments: list[dict] = field(default_factory=list)
    on_timeout: list[list[str]] = field(default_factory=list)
    on_not_found: list[list[str]] = field(default_factory=list)
    sales: Counter = field(default_factory=Counter)


async def pay_with_charge_once(client: httpx.AsyncClient, number: int) -> dict:
    headers = {'Idempotency-Key': str(uuid4())}
    for attempt in range(20):
        try:
            # A dead instance is not a problem for the caller: same key, other instance.
            response = await client.post(f'{APIS[(number + attempt) % 2]}/payments', json=ORDER, headers=headers)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError:
            await asyncio.sleep(0.1)
    raise RuntimeError('no instance answered')


async def switch_on_timeout(client: httpx.AsyncClient) -> list[str]:
    references = []
    for provider in PROVIDERS:
        references.append(str(uuid4()))
        try:
            await client.post(f'{SIMULATOR}/{provider}/charges', json={'reference': references[-1], **ORDER}, timeout=2)
            break
        except httpx.HTTPError:
            continue
    return references


async def switch_on_not_found(client: httpx.AsyncClient) -> list[str]:
    references = []
    for provider in PROVIDERS:
        references.append(str(uuid4()))
        try:
            await client.post(f'{SIMULATOR}/{provider}/charges', json={'reference': references[-1], **ORDER}, timeout=2)
            break
        except httpx.HTTPError:
            pass
        try:
            found = await client.get(f'{SIMULATOR}/{provider}/charges/{references[-1]}', timeout=2)
        except httpx.HTTPError:
            break  # Still in doubt: leave it pending, as a careful team would.
        if found.status_code != 404:
            break
    return references


async def pay_everywhere(client: httpx.AsyncClient, number: int, results: Results) -> None:
    async def timed() -> None:
        started_at = monotonic()
        payment = await pay_with_charge_once(client, number)
        results.seconds.append(monotonic() - started_at)
        results.payments.append(payment)
        results.sales[payment['attempts'][-1]['provider'] if payment['status'] == 'approved' else 'pending'] += 1

    _, on_timeout, on_not_found = await asyncio.gather(timed(), switch_on_timeout(client), switch_on_not_found(client))
    results.on_timeout.append(on_timeout)
    results.on_not_found.append(on_not_found)


async def run_script(client: httpx.AsyncClient) -> None:
    started_at = monotonic()
    for second, (text, action) in SCRIPT.items():
        await asyncio.sleep(max(0, started_at + second - monotonic()))
        print(f'{second:>4}s  >> {text}', flush=True)
        if action == 'kill':
            await compose('kill', '-s', 'KILL', 'api-1')
            continue
        await client.put(f'{SIMULATOR}/atlas/mode/{action}')
        if action == 'healthy':
            await compose('start', 'api-1')


async def compose(*arguments: str) -> None:
    await asyncio.to_thread(subprocess.run, ['docker', 'compose', *arguments], check=True, capture_output=True)


async def report_progress(client: httpx.AsyncClient, results: Results) -> None:
    print('  time   atlas  boreal  cobalt  pending   share of new sales atlas may take')
    for second in range(5, DURATION_SECONDS + 1, 5):
        await asyncio.sleep(5)
        sales, results.sales = results.sales, Counter()
        share = (await client.get(f'{APIS[1]}/providers')).json()['atlas']
        counts = '  '.join(f'{sales[name]:>6}' for name in [*PROVIDERS, 'pending'])
        print(f'{second:>4}s  {counts}   {share}%', flush=True)


async def wait_until_final(client: httpx.AsyncClient, payments: list[dict]) -> list[dict]:
    final = []
    for payment in payments:
        while payment['status'] == 'processing':
            payment = (await client.get(f'{APIS[1]}/payments/{payment["id"]}')).json()
            await asyncio.sleep(0.01)
        final.append(payment)
    return final


async def main() -> None:
    async with httpx.AsyncClient(timeout=20, limits=UNLIMITED) as client:
        results = Results()
        background = [
            asyncio.create_task(run_script(client)),
            asyncio.create_task(report_progress(client, results)),
        ]
        started_at = monotonic()
        orders = []
        for number in range(ORDERS_PER_SECOND * DURATION_SECONDS):
            await asyncio.sleep(max(0, started_at + number / ORDERS_PER_SECOND - monotonic()))
            orders.append(asyncio.create_task(pay_everywhere(client, number, results)))
        await asyncio.gather(*orders, *background)

        pending = sum(payment['status'] == 'processing' for payment in results.payments)
        payments = await wait_until_final(client, results.payments)

        charged = set()
        for provider in PROVIDERS:
            ledger = (await client.get(f'{SIMULATOR}/{provider}/ledger')).json()
            charged |= {reference for reference, outcome in ledger.items() if outcome == 'approved'}

    print(f'\n{len(payments)} orders, each paid by three strategies through the same incident')
    print('                                     charged twice')
    print(f'switch on timeout                    {count_double(results.on_timeout, charged):>13}')
    print(f'look it up, switch if not found      {count_double(results.on_not_found, charged):>13}')
    references = [[attempt['id'] for attempt in payment['attempts']] for payment in payments]
    print(f'charge-once                          {count_double(references, charged):>13}')

    statuses = Counter(payment['status'] for payment in payments)
    wrong = sum(
        sum(attempt['id'] in charged for attempt in payment['attempts']) != (payment['status'] == 'approved')
        for payment in payments
    )
    seconds = sorted(results.seconds)
    print(f'\ncharge-once: {statuses["approved"]} approved, {statuses["failed"]} failed')
    print(f'answered "processing" at first, settled later by the resolver: {pending}')
    print(
        f'answer time: median {seconds[len(seconds) // 2] * 1000:.0f} ms, p99 {seconds[len(seconds) * 99 // 100]:.1f} s'
    )
    print(f'payments that disagree with the provider ledgers: {wrong}')
    raise SystemExit(1 if wrong or count_double(references, charged) else 0)


def count_double(orders: list[list[str]], charged: set[str]) -> int:
    return sum(sum(reference in charged for reference in references) > 1 for references in orders)


if __name__ == '__main__':
    asyncio.run(main())
