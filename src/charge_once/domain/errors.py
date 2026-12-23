class LeaseLostError(Exception):
    """Someone else took over this payment, or it has already ended."""
