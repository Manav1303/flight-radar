from abc import ABC, abstractmethod

from app.providers.schemas import ProviderSearchRequest, ProviderSearchResult


class ProviderError(RuntimeError):
    """Base error for provider adapter failures."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class ProviderDisabledError(ProviderError):
    """Raised when attempting a live call on a disabled provider adapter."""


class ProviderAuthError(ProviderError):
    """Raised when provider authentication fails."""


class ProviderTimeoutError(ProviderError):
    """Raised when provider requests time out after bounded retries."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class ProviderRateLimitError(ProviderError):
    """Raised when provider rate limits (HTTP 429) persist after retries."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.retry_after_seconds = retry_after_seconds


class ProviderResponseError(ProviderError):
    """Raised when provider returns an unexpected status or malformed payload."""


class QuotaExceededError(ProviderError):
    """Raised when no eligible provider has remaining quota for a task."""


class BaseProviderAdapter(ABC):
    """Abstract interface that every flight-data provider adapter must implement."""

    name: str

    @abstractmethod
    def search_fares(self, request: ProviderSearchRequest) -> ProviderSearchResult:
        """Execute a fare search and return normalized internal offers."""
