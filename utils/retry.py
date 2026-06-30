"""
Retry with exponential backoff and jitter.

Wraps any callable with up to max_retries attempts.
On final failure, raises RetryExhaustedError so callers can record
status="failed" rows rather than silently skipping.
"""

import random
import time
import functools
from typing import TypeVar, Callable, Any

T = TypeVar("T")


class RetryExhaustedError(Exception):
    """All retry attempts exhausted."""

    def __init__(self, last_exception: Exception, attempts: int):
        self.last_exception = last_exception
        self.attempts = attempts
        super().__init__(
            f"Retry exhausted after {attempts} attempts: {last_exception}"
        )


def retry_with_backoff(
    fn: Callable[..., T] | None = None,
    *,
    max_retries: int = 4,
    base_delay: float = 2.0,
    retryable_exceptions: tuple[type[Exception], ...] = (Exception,),
) -> Callable[..., T]:
    """
    Decorator / wrapper for retry with exponential backoff + jitter.

    Usage as decorator:
        @retry_with_backoff
        def my_func(...): ...

        @retry_with_backoff(max_retries=3, base_delay=1.0)
        def my_func(...): ...

    Usage as direct call:
        result = retry_with_backoff(lambda: requests.get(url))
    """

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except retryable_exceptions as e:
                    last_exc = e
                    if attempt < max_retries:
                        delay = base_delay * (2**attempt) + random.uniform(0, 1)
                        time.sleep(delay)
            raise RetryExhaustedError(last_exc, max_retries + 1)  # type: ignore[arg-type]

        return wrapper

    if fn is not None:
        # Called as @retry_with_backoff (no parens) or retry_with_backoff(lambda: ...)
        return decorator(fn)
    return decorator  # type: ignore[return-value]
