import time


def remaining_request_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Sandbox resource operation deadline exceeded")
    return min(remaining, 15.0)
