from collections.abc import Callable
from uuid import UUID

from charge_once.domain.contracts import HealthBoard, Provider
from charge_once.domain.entities import AttemptStatus, Order

Script = AttemptStatus | BaseException | Callable[[], object]


class FakeProvider(Provider):
    """Answers what the test says, and remembers what it was asked."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.on_charge: Script = AttemptStatus.APPROVED
        self.on_settle: Script = AttemptStatus.NOT_CHARGED
        self.charged: list[UUID] = []
        self.settled: list[UUID] = []

    async def charge(self, reference: UUID, order: Order) -> AttemptStatus:
        self.charged.append(reference)
        return await self.__play(self.on_charge)

    async def settle(self, reference: UUID, order: Order) -> AttemptStatus:
        self.settled.append(reference)
        return await self.__play(self.on_settle)

    @staticmethod
    async def __play(script: Script) -> AttemptStatus:
        if isinstance(script, BaseException):
            raise script
        return await script() if callable(script) else script


class FakeHealthBoard(HealthBoard):
    def __init__(self) -> None:
        self.cut_off: set[str] = set()
        self.reports: list[tuple[str, bool]] = []

    async def shares(self, providers: list[str]) -> dict[str, int]:
        return {name: 0 if name in self.cut_off else 100 for name in providers}

    async def report(self, provider: str, healthy: bool, seconds: float) -> None:
        self.reports.append((provider, healthy))
