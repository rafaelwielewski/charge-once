from uuid import UUID, uuid4

from charge_once.domain.routing import rank_providers

PREFERENCE = ['atlas', 'boreal', 'cobalt']


def test_healthy_providers_keep_the_preferred_order() -> None:
    assert rank_providers(PREFERENCE, dict.fromkeys(PREFERENCE, 100), uuid4()) == PREFERENCE


def test_a_recovering_provider_gets_only_its_share() -> None:
    shares = {'atlas': 10, 'boreal': 100, 'cobalt': 100}

    first_choices = [rank_providers(PREFERENCE, shares, UUID(int=number))[0] for number in range(1000)]

    assert first_choices.count('atlas') == 100
    assert first_choices.count('boreal') == 900


def test_a_sale_never_starts_at_a_dead_provider_while_others_recover() -> None:
    shares = {'atlas': 0, 'boreal': 10, 'cobalt': 10}

    assert rank_providers(PREFERENCE, shares, UUID(int=99)) == ['boreal', 'cobalt']


def test_a_recovering_provider_is_still_a_second_option() -> None:
    shares = {'atlas': 10, 'boreal': 10, 'cobalt': 100}

    assert rank_providers(PREFERENCE, shares, UUID(int=99)) == ['cobalt', 'atlas', 'boreal']


def test_health_is_ignored_when_it_would_refuse_every_sale() -> None:
    assert rank_providers(PREFERENCE, dict.fromkeys(PREFERENCE, 0), uuid4()) == PREFERENCE
