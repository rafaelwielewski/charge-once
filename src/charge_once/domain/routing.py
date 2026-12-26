from uuid import UUID


def rank_providers(preference: list[str], shares: dict[str, int], payment_id: UUID) -> list[str]:
    draw = payment_id.int % 100
    chosen = [name for name in preference if draw < shares[name]]
    # Past its share a recovering provider gets no new sales, but it is still better than losing one.
    recovering = [name for name in preference if 0 < shares[name] <= draw]
    # With every provider cut off, the health data is more likely wrong than useful, and refusing
    # every sale is the worst possible answer.
    return chosen + recovering or preference
