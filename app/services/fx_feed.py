from datetime import timedelta
from decimal import Decimal, InvalidOperation
import httpx

from app.providers.schemas import utc_now
from app.services.currency import ExchangeRateQuote


class ExchangeRateFeedError(RuntimeError):
    """Raised when an external exchange-rate feed request fails."""


class HttpExchangeRateProvider:
    """
    Isolated HTTP exchange-rate feed client (e.g., Frankfurter/ECB JSON API).

    Live HTTP calls remain disabled by default (``live_enabled=False``) and
    fetched quotes always preserve source identity and UTC observation time.
    """

    def __init__(
        self,
        *,
        base_url: str = "https://api.frankfurter.dev/v1/latest",
        source_name: str = "frankfurter_ecb",
        live_enabled: bool = False,
        cache_ttl_minutes: int = 360,
        timeout_seconds: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url
        self.source_name = source_name
        self.live_enabled = live_enabled
        self.cache_ttl_minutes = cache_ttl_minutes
        self.timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=True,
        )
        self._cache: dict[tuple[str, str], ExchangeRateQuote] = {}

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def get_rate(self, base_currency: str, target_currency: str) -> ExchangeRateQuote | None:
        base = base_currency.strip().upper()
        target = target_currency.strip().upper()
        now = utc_now()

        cached = self._cache.get((base, target))
        if cached is not None:
            if now - cached.observed_at <= timedelta(minutes=self.cache_ttl_minutes):
                return cached

        if not self.live_enabled:
            return None

        try:
            response = self._client.get(
                self.base_url,
                params={"from": base, "to": target},
                timeout=self.timeout_seconds,
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            raise ExchangeRateFeedError(
                f"FX feed request failed: {type(exc).__name__}"
            ) from None

        if response.status_code != 200:
            raise ExchangeRateFeedError(
                f"FX feed returned HTTP {response.status_code}"
            )

        try:
            payload = response.json()
            raw_rate = payload["rates"][target]
            quote = ExchangeRateQuote(
                base_currency=base,
                target_currency=target,
                rate=Decimal(str(raw_rate)),
                source=self.source_name,
                observed_at=now,
            )
        except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
            raise ExchangeRateFeedError(f"Malformed FX feed response: {exc}") from None

        self._cache[(base, target)] = quote
        return quote
