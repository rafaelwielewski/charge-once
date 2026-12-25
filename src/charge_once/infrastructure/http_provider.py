import asyncio
from uuid import UUID

import httpx

from charge_once.domain.contracts import Provider
from charge_once.domain.entities import AttemptStatus, Order

ANSWERS = {
    'approved': AttemptStatus.APPROVED,
    'declined': AttemptStatus.DECLINED,
    'cancelled': AttemptStatus.NOT_CHARGED,
}
# Turned away at the door, because of the order or of the provider. Every other error is a doubt: a 5xx may
# hide a charge that went through, and a 409 may mean that this reference is being charged right now.
ORDER_REFUSED = {400, 422}
PROVIDER_UNAVAILABLE = {401, 403, 404, 429}
NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class HttpProvider(Provider):
    def __init__(
        self, name: str, url: str, guarantees_cancel: bool, client: httpx.AsyncClient, timeout_seconds: float
    ) -> None:
        self.name = name
        self.__url = url
        self.__guarantees_cancel = guarantees_cancel
        self.__client = client
        self.__timeout_seconds = timeout_seconds

    async def charge(self, reference: UUID, order: Order) -> AttemptStatus:
        try:
            response = await self.__post('/charges', {'reference': str(reference), **order.model_dump()})
        except NEVER_SENT:
            return AttemptStatus.NOT_CHARGED
        except (httpx.HTTPError, TimeoutError):
            return AttemptStatus.OPEN
        if response.status_code in ORDER_REFUSED:
            return AttemptStatus.REFUSED
        if response.status_code in PROVIDER_UNAVAILABLE:
            return AttemptStatus.NOT_CHARGED
        return self.__read(response)

    async def settle(self, reference: UUID, order: Order) -> AttemptStatus:
        # Only an explicit answer about this reference counts. A refusal here refuses this request,
        # and says nothing about the charge that was sent before it.
        try:
            if self.__guarantees_cancel:
                return self.__read(await self.__post(f'/charges/{reference}/cancel', {}))
            return self.__read(await self.__post('/charges', {'reference': str(reference), **order.model_dump()}))
        except (httpx.HTTPError, TimeoutError):
            return AttemptStatus.OPEN

    async def __post(self, path: str, body: dict) -> httpx.Response:
        # httpx times each read, so a provider dripping bytes could hold a payment forever.
        async with asyncio.timeout(self.__timeout_seconds):
            return await self.__client.post(self.__url + path, json=body)

    @staticmethod
    def __read(response: httpx.Response) -> AttemptStatus:
        if not response.is_success:
            return AttemptStatus.OPEN
        try:
            return ANSWERS[response.json()['status']]
        except (ValueError, KeyError, TypeError):
            return AttemptStatus.OPEN
