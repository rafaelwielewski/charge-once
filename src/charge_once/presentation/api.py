from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from charge_once.domain.entities import Attempt, Order, Payment, PaymentStatus
from charge_once.domain.errors import IdempotencyKeyReusedError
from charge_once.presentation.container import Container, open_container
from charge_once.presentation.settings import Settings


class PaymentRequest(BaseModel):
    amount_cents: Annotated[int, Field(gt=0, le=100_000_000, strict=True)]
    currency: Annotated[str, Field(pattern=r'^[A-Z]{3}$')]
    # A token from the checkout page. Card numbers do not match, so they never reach the database.
    card_token: Annotated[str, Field(pattern=r'^tok_[A-Za-z0-9_]{1,60}$')]


class PaymentResponse(BaseModel):
    id: UUID
    status: PaymentStatus
    amount_cents: int
    currency: str
    attempts: list[Attempt]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with open_container(Settings()) as container:
        app.state.container = container
        yield


app = FastAPI(title='charge-once', lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def explain_invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    # FastAPI repeats the rejected value, which could be a card number sent by mistake.
    return JSONResponse({'detail': [{'loc': item['loc'], 'msg': item['msg']} for item in error.errors()]}, 422)


@app.post('/payments', status_code=201, responses={202: {'description': 'Not known yet. Ask again later.'}})
async def create_payment(
    body: PaymentRequest,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=255)],
) -> PaymentResponse:
    try:
        payment = await _container(request).create_payment.execute(idempotency_key, Order(**body.model_dump()))
    except IdempotencyKeyReusedError:
        raise HTTPException(422, 'This Idempotency-Key was already used with other payment data.') from None
    if not payment.is_final:
        response.status_code = 202
    return _present(payment)


@app.get('/payments/{payment_id}')
async def get_payment(payment_id: UUID, request: Request) -> PaymentResponse:
    payment = await _container(request).payments.get(payment_id)
    if payment is None:
        raise HTTPException(404, 'Payment not found.')
    return _present(payment)


@app.get('/providers')
async def list_providers(request: Request) -> dict[str, int]:
    """Percentage of the payments each provider is receiving now."""
    container = _container(request)
    return await container.health.shares([provider.name for provider in container.settings.providers])


def _container(request: Request) -> Container:
    return request.app.state.container


def _present(payment: Payment) -> PaymentResponse:
    return PaymentResponse(**payment.model_dump(), **payment.order.model_dump(exclude={'card_token'}))
