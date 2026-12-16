from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from app.providers.schemas import CURRENCY_PATTERN, utc_now


class ExchangeRateUnavailableError(RuntimeError):
    """Raised when a timestamped exchange rate is missing for conversion."""


@dataclass(frozen=True)
class ExchangeRateQuote:
    """Timestamped exchange rate from an explicit source."""

    base_currency: str
    target_currency: str
    rate: Decimal
    source: str
    observed_at: datetime

    def __post_init__(self) -> None:
        base = str(self.base_currency).strip().upper()
        target = str(self.target_currency).strip().upper()
        if not CURRENCY_PATTERN.fullmatch(base):
            raise ValueError(f"Invalid base_currency: {self.base_currency!r}")
        if not CURRENCY_PATTERN.fullmatch(target):
            raise ValueError(f"Invalid target_currency: {self.target_currency!r}")
        object.__setattr__(self, "base_currency", base)
        object.__setattr__(self, "target_currency", target)

        rate_dec = Decimal(str(self.rate))
        if not rate_dec.is_finite() or rate_dec <= 0:
            raise ValueError("Exchange rate must be finite and positive")
        object.__setattr__(self, "rate", rate_dec)

        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("Exchange rate source is required")
        if self.observed_at.tzinfo is None:
            raise ValueError("Exchange rate observed_at must be timezone-aware UTC")


@dataclass(frozen=True)
class CurrencyConversionResult:
    """Converted amount retaining original values and rate provenance."""

    original_amount: Decimal
    original_currency: str
    converted_amount: Decimal
    converted_currency: str
    exchange_rate: Decimal
    exchange_rate_source: str
    exchange_rate_observed_at: datetime


def parse_exchange_rate_quotes(
    raw_quotes: list[Mapping[str, Any]],
) -> dict[tuple[str, str], ExchangeRateQuote]:
    """Parse caller/config-supplied exchange rate records into a lookup map."""
    quotes: dict[tuple[str, str], ExchangeRateQuote] = {}
    for item in raw_quotes:
        if not isinstance(item, Mapping):
            raise ValueError("Exchange rate entry must be a mapping")
        raw_obs = item.get("observed_at")
        if isinstance(raw_obs, datetime):
            observed_at = raw_obs
        elif isinstance(raw_obs, str):
            norm = raw_obs.strip()
            if norm.endswith("Z"):
                norm = norm[:-1] + "+00:00"
            observed_at = datetime.fromisoformat(norm)
        else:
            raise ValueError("Exchange rate observed_at must be an ISO timestamp or datetime")

        quote = ExchangeRateQuote(
            base_currency=str(item["base_currency"]),
            target_currency=str(item["target_currency"]),
            rate=Decimal(str(item["rate"])),
            source=str(item["source"]),
            observed_at=observed_at.astimezone(timezone.utc)
            if observed_at.tzinfo
            else observed_at,
        )
        quotes[(quote.base_currency, quote.target_currency)] = quote
    return quotes


def convert_amount(
    amount: Decimal | str | float | int,
    from_currency: str,
    to_currency: str,
    rate_lookup: Callable[[str, str], ExchangeRateQuote | None] | None = None,
) -> CurrencyConversionResult:
    """
    Convert ``amount`` from ``from_currency`` to ``to_currency`` using a
    sourced, timestamped exchange rate. Never uses hardcoded rates.
    """
    try:
        orig_dec = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary amount: {amount!r}") from exc

    if not orig_dec.is_finite() or orig_dec <= 0:
        raise ValueError("Monetary amount must be finite and positive")

    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    if not CURRENCY_PATTERN.fullmatch(src) or not CURRENCY_PATTERN.fullmatch(dst):
        raise ValueError(f"Invalid currency pair: {from_currency!r} -> {to_currency!r}")

    if src == dst:
        return CurrencyConversionResult(
            original_amount=orig_dec,
            original_currency=src,
            converted_amount=orig_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            converted_currency=dst,
            exchange_rate=Decimal("1"),
            exchange_rate_source="identity",
            exchange_rate_observed_at=utc_now(),
        )

    quote = rate_lookup(src, dst) if rate_lookup is not None else None
    if quote is None and rate_lookup is not None:
        # Support inverse quote if only dst->src was supplied
        inverse = rate_lookup(dst, src)
        if inverse is not None:
            inv_rate = Decimal("1") / inverse.rate
            quote = ExchangeRateQuote(
                base_currency=src,
                target_currency=dst,
                rate=inv_rate,
                source=f"{inverse.source} (inverse)",
                observed_at=inverse.observed_at,
            )

    if quote is None:
        raise ExchangeRateUnavailableError(
            f"No timestamped exchange rate available for {src} -> {dst}"
        )

    converted = (orig_dec * quote.rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return CurrencyConversionResult(
        original_amount=orig_dec,
        original_currency=src,
        converted_amount=converted,
        converted_currency=dst,
        exchange_rate=quote.rate,
        exchange_rate_source=quote.source,
        exchange_rate_observed_at=quote.observed_at.astimezone(timezone.utc),
    )
