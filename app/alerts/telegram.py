from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from typing import Any

import httpx

from app.config import settings


class TelegramAlertError(RuntimeError):
    """Base error for Telegram notification failures."""


class TelegramDisabledError(TelegramAlertError):
    """Raised when attempting live Telegram delivery while disabled."""


class TelegramDeliveryError(TelegramAlertError):
    """Raised when Telegram Bot API returns an error or transport failure."""


@dataclass(frozen=True)
class TelegramSendResult:
    status: str  # "dry_run" | "sent"
    dry_run: bool
    message_text: str
    message_id: str | None = None


def build_alert_dedup_key(deal: Mapping[str, Any]) -> str:
    """
    Build a deterministic deduplication key for an evaluated deal.

    Includes itinerary identity, price/currency, and deal tier so unchanged
    deals are suppressed while meaningful price drops trigger fresh alerts.
    """
    itinerary = str(
        deal.get("itinerary_key")
        or f"{deal.get('origin_code')}>{deal.get('destination_code')}:"
        f"{deal.get('departure_date')}:{deal.get('return_date')}:"
        f"{deal.get('total_stops', 0)}"
    )
    price = str(deal.get("total_price_str") or deal.get("total_price") or "")
    currency = str(deal.get("currency") or "").upper()
    tier = str(deal.get("deal_tier") or "").lower()
    raw_key = f"{itinerary}|{price}|{currency}|{tier}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:32]


def format_telegram_deal_message(deal: Mapping[str, Any]) -> str:
    """
    Format a validated, evaluated deal into a concise Telegram message.

    Missing booking URLs are never invented.
    """
    tier = str(deal.get("deal_tier", "opportunity")).upper()
    origin = str(deal.get("origin_code", "???"))
    dest = str(deal.get("destination_code", "???"))
    dep_date = str(deal.get("departure_date", "?"))
    ret_date = deal.get("return_date")
    date_line = f"{dep_date} -> {ret_date}" if ret_date else f"{dep_date} (One-way)"

    orig_amount = deal.get("original_amount", deal.get("total_price"))
    orig_currency = str(deal.get("original_currency", deal.get("currency", "")))
    conv_amount = deal.get("converted_amount")
    conv_currency = deal.get("converted_currency")

    if (
        conv_amount is not None
        and conv_currency
        and str(conv_currency).upper() != orig_currency.upper()
    ):
        price_line = (
            f"{orig_amount:,.2f} {orig_currency} "
            f"(~{conv_amount:,.2f} {conv_currency} via {deal.get('exchange_rate_source', 'FX')})"
        )
    else:
        price_line = f"{float(orig_amount):,.2f} {orig_currency}"

    total_stops = int(deal.get("total_stops", 0))
    stops_label = "Nonstop" if total_stops == 0 else f"{total_stops} stop(s)"
    provider = str(deal.get("provider", "Unknown"))
    observed_at = str(deal.get("observed_at", ""))

    lines = [
        f"[{tier} DEAL] {origin} -> {dest}",
        f"Dates: {date_line}",
        f"Price: {price_line}",
        f"Stops: {stops_label} | Provider: {provider}",
        f"Observed (UTC): {observed_at}",
    ]

    transit = deal.get("transit_assessment")
    if isinstance(transit, Mapping):
        grade = str(transit.get("transit_grade", "")).upper()
        warnings = transit.get("warnings") or []
        if grade:
            lines.append(f"Transit: {grade} (score {transit.get('practicality_score')})")
        if warnings:
            lines.append(f"Transit note: {warnings[0]}")

    booking_url = deal.get("booking_url")
    if isinstance(booking_url, str) and booking_url.strip():
        lines.append(f"Booking link: {booking_url.strip()}")
    else:
        lines.append("Booking link: Not supplied by provider")

    return "\n".join(lines)


class TelegramClient:
    """
    Isolated Telegram Bot API client.

    Keeps live delivery disabled by default (``live_enabled=False``) and
    never exposes bot tokens in exception messages.
    """

    def __init__(
        self,
        *,
        bot_token: str | None = None,
        chat_id: str | None = None,
        live_enabled: bool = False,
        timeout_seconds: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.bot_token = (
            settings.telegram_bot_token if bot_token is None else bot_token
        ).strip()
        self.chat_id = (
            settings.telegram_chat_id if chat_id is None else chat_id
        ).strip()
        self.live_enabled = live_enabled
        self.timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def send_message(
        self,
        text: str,
        *,
        dry_run: bool = True,
    ) -> TelegramSendResult:
        if not text.strip():
            raise ValueError("Alert message text cannot be empty")

        if dry_run:
            return TelegramSendResult(
                status="dry_run",
                dry_run=True,
                message_text=text,
                message_id=None,
            )

        if not self.live_enabled:
            raise TelegramDisabledError(
                "Telegram live delivery is disabled; set live_enabled=True to send"
            )

        if not self.bot_token or not self.chat_id:
            raise TelegramDeliveryError(
                "Telegram bot_token and chat_id must be configured for live sends"
            )

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            response = self._client.post(
                url,
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
                timeout=self.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise TelegramDeliveryError(
                "Telegram sendMessage timed out"
            ) from None
        except httpx.HTTPError as exc:
            raise TelegramDeliveryError(
                f"Telegram sendMessage transport failed: {type(exc).__name__}"
            ) from None

        if response.status_code != 200:
            raise TelegramDeliveryError(
                f"Telegram API returned HTTP {response.status_code}"
            )

        try:
            payload = response.json()
        except ValueError:
            raise TelegramDeliveryError("Malformed JSON from Telegram API") from None

        if not isinstance(payload, Mapping) or not payload.get("ok"):
            raise TelegramDeliveryError("Telegram API rejected sendMessage request")

        result = payload.get("result") or {}
        message_id = (
            str(result["message_id"])
            if isinstance(result, Mapping) and result.get("message_id") is not None
            else None
        )
        return TelegramSendResult(
            status="sent",
            dry_run=False,
            message_text=text,
            message_id=message_id,
        )
