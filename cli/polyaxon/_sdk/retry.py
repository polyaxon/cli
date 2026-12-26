from contextlib import contextmanager
from contextvars import ContextVar
import math
import random
import time
from typing import Iterator, Optional

from urllib3 import Retry
from urllib3.exceptions import InvalidHeader, MaxRetryError


DEFAULT_RETRIES = 3
MAX_BACKOFF = 8
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
TRANSIENT_STATUSES = {429, 500, 502, 503, 504}

_deadline: ContextVar[float] = ContextVar("retry_deadline", default=math.inf)


@contextmanager
def retry_deadline(deadline: Optional[float]) -> Iterator[None]:
    """Requests made inside fail rather than wait for a retry past `deadline`, a
    `time.monotonic()` value."""
    token = _deadline.set(math.inf if deadline is None else deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


class RequestRetry(Retry):
    """The retries of an API request, for the sync and async clients."""

    # Before this retry; a connection error is retried at once
    delay: float = 0

    @classmethod
    def create(cls, retries: Optional[int]) -> "RequestRetry":
        return cls(
            total=DEFAULT_RETRIES if retries is None else retries,
            # Out of retries, the last response is raised as any API error
            raise_on_status=False,
        )

    def is_retry(self, method, status_code, has_retry_after=False):
        # A throttled request did nothing. After a server error, a write may be done.
        return status_code == 429 or (
            status_code in TRANSIENT_STATUSES and method in SAFE_METHODS
        )

    def increment(self, method=None, url=None, response=None, **kwargs):
        retry = super().increment(method, url, response=response, **kwargs)
        if response is not None and not response.get_redirect_location():
            retry.delay = retry._get_delay(response)
            if time.monotonic() + retry.delay > _deadline.get():
                raise MaxRetryError(kwargs.get("_pool"), url)
        return retry

    def _get_delay(self, response) -> float:
        """What the API asks for, plus a random backoff: clients throttled together
        don't come back together."""
        try:
            retry_after = self.get_retry_after(response) or 0
        except (InvalidHeader, ValueError):  # ValueError: a date out of range
            retry_after = 0
        backoff = min(MAX_BACKOFF, 2 ** (len(self.history) - 1))
        # Not the global generator: scripts seed it
        return retry_after + backoff * random.SystemRandom().uniform(0.5, 1)

    def sleep(self, response=None):
        time.sleep(self.delay)
