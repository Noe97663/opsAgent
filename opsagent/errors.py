"""Shared exception types."""

from __future__ import annotations


class BrokerError(Exception):
    """Base class for action-broker refusals."""


class NotAllowlisted(BrokerError):
    """Action type is not on the domain allowlist."""


class NotAuthorized(BrokerError):
    """Commit refused: no auto-approve envelope and no valid approval record."""


class RateLimitError(Exception):
    """Raised by an outbound tool/gateway to signal a 429 / rate limit.

    ``retry_after`` is honoured by the broker's backoff (seconds).
    """

    def __init__(self, message: str = "rate limited", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
