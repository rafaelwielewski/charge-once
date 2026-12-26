class IdempotencyKeyReusedError(Exception):
    """The key already belongs to a payment with other data."""


class LeaseLostError(Exception):
    """Someone else took over this payment, or it has already ended."""
