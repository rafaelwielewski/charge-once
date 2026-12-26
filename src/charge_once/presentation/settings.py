from typing import Annotated

from pydantic import BaseModel, Field, PostgresDsn, RedisDsn, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettings(BaseModel):
    name: str
    url: str
    # True only if the provider promises, in writing, that a cancelled reference is never charged later,
    # even when the cancellation arrives before the charge.
    guarantees_cancel: bool


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='CHARGE_ONCE_')

    database_url: PostgresDsn
    redis_url: RedisDsn
    # In order of preference.
    providers: Annotated[list[ProviderSettings], Field(min_length=1)]

    provider_timeout_seconds: float = 2
    connections_per_provider: int = 100
    slow_after_seconds: float = 1
    budget_seconds: float = 5
    # Providers forget idempotency keys (Stripe after 24 hours). Past that, repeating a charge is a new charge,
    # so the payment is left for a person.
    give_up_after_seconds: float = 23 * 3600
    first_cooldown_seconds: float = 5

    @field_validator('providers')
    @classmethod
    def names_are_unique(cls, providers: list[ProviderSettings]) -> list[ProviderSettings]:
        if len({provider.name for provider in providers}) < len(providers):
            raise ValueError('two providers have the same name')
        return providers

    @property
    def stale_after_seconds(self) -> float:
        """Past the slowest request: the budget, one last charge with its settle, and some slack for Postgres."""
        return self.budget_seconds + 2 * self.provider_timeout_seconds + 5
