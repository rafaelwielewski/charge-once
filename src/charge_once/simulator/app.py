"""Three pretend payment providers, each with its own ledger, that can be told to misbehave."""

import asyncio
from enum import StrEnum
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

LATENCY_SECONDS = 0.03
SLOW_SECONDS = 4
HANG_SECONDS = 30


class Mode(StrEnum):
    HEALTHY = 'healthy'
    # Charges, but only after the caller has stopped waiting.
    SLOW = 'slow'
    # Charges and never says so. Cancellation still works.
    MUTE = 'mute'
    # Half the charges get through. Nothing answers, not even cancellation.
    BLACKOUT = 'blackout'


class ChargeRequest(BaseModel):
    reference: UUID
    amount_cents: int
    currency: str
    card_token: str


class ProviderState:
    def __init__(self) -> None:
        self.mode = Mode.HEALTHY
        self.ledger: dict[UUID, str] = {}

    async def charge(self, charge: ChargeRequest) -> str:
        mode = self.mode
        await asyncio.sleep(SLOW_SECONDS if mode is Mode.SLOW else LATENCY_SECONDS)
        reached = mode is not Mode.BLACKOUT or charge.reference.int % 2 == 0
        if reached:
            outcome = 'declined' if charge.card_token == 'tok_declined' else 'approved'
            # A reference seen before keeps its first outcome, and a cancelled one stays cancelled.
            self.ledger.setdefault(charge.reference, outcome)
        if mode in (Mode.MUTE, Mode.BLACKOUT):
            await asyncio.sleep(HANG_SECONDS)
        return self.ledger.get(charge.reference, 'lost')

    async def cancel(self, reference: UUID) -> str:
        await asyncio.sleep(HANG_SECONDS if self.mode is Mode.BLACKOUT else LATENCY_SECONDS)
        return self.ledger.setdefault(reference, 'cancelled')


app = FastAPI(title='provider simulator')
states = {name: ProviderState() for name in ('atlas', 'boreal', 'cobalt')}


@app.post('/{provider}/charges')
async def charge(provider: str, body: ChargeRequest) -> dict[str, str]:
    status = await states[provider].charge(body)
    if status == 'cancelled':
        raise HTTPException(409, 'This reference was cancelled.')
    return {'status': status}


@app.post('/{provider}/charges/{reference}/cancel')
async def cancel(provider: str, reference: UUID) -> dict[str, str]:
    return {'status': await states[provider].cancel(reference)}


# cobalt also cancels here, but the router is configured not to trust it.
@app.get('/{provider}/charges/{reference}')
async def find(provider: str, reference: UUID) -> dict[str, str]:
    await asyncio.sleep(HANG_SECONDS if states[provider].mode is Mode.BLACKOUT else LATENCY_SECONDS)
    if reference not in states[provider].ledger:
        raise HTTPException(404, 'No charge with this reference.')
    return {'status': states[provider].ledger[reference]}


@app.get('/{provider}/ledger')
async def ledger(provider: str) -> dict[UUID, str]:
    return states[provider].ledger


@app.put('/{provider}/mode/{mode}', status_code=204)
async def set_mode(provider: str, mode: Mode) -> None:
    states[provider].mode = mode
