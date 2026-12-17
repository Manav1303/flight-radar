from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.alerts.telegram import (
    TelegramAlertError,
    TelegramClient,
    build_alert_dedup_key,
    format_telegram_deal_message,
)
from app.database.alerts import AlertRepository


class AlertAgent(BaseAgent):
    """
    Formats, deduplicates, tracks, and delivers deal alerts via Telegram.

    Contract:
    - Name: ``alert``
    - Consumes: ``alert_request.deals`` or upstream
      ``context.data["transit"]["feasible_deals"]`` (or ``deal.qualified_deals``)
    - Safety gates: refuses unvalidated or unqualified deals; keeps ``dry_run=True``
      by default
    - Side effects: persists notification records to ``alert_notifications``
      when ``persist_records`` is enabled; calls Telegram only when
      ``dry_run=False`` and ``TelegramClient.live_enabled=True``
    - Events emitted: ``alert.formatted``, ``alert.sent``, ``alert.dry_run``,
      ``alert.skipped``, ``alert.failed``
    """

    name = "alert"

    def __init__(
        self,
        telegram_client: TelegramClient | None = None,
        alert_repository: AlertRepository | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.telegram_client = telegram_client or TelegramClient()
        self.alert_repository = alert_repository
        self.event_bus = event_bus

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(AgentEvent(event_type, self.name, payload))

    def _fail(self, scan_id: str, message: str) -> AgentResult:
        self._publish(
            "alert.failed",
            {"scan_id": scan_id, "error": message},
        )
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.FAILED,
            error=message,
        )

    def _extract_deals(
        self,
        context: AgentContext,
        request: Mapping[str, Any],
    ) -> tuple[list[Any] | None, bool]:
        if "deals" in request:
            deals = request["deals"]
            dry_run = bool(request.get("dry_run", True))
            return (deals if isinstance(deals, list) else None), dry_run

        upstream_transit = context.data.get("transit")
        if isinstance(upstream_transit, Mapping) and "feasible_deals" in upstream_transit:
            deals = upstream_transit["feasible_deals"]
            upstream_dry = bool(upstream_transit.get("dry_run", False))
            if not isinstance(deals, list):
                return None, upstream_dry
            if isinstance(context.data.get("deal"), Mapping):
                deals = [
                    d
                    for d in deals
                    if isinstance(d, Mapping) and d.get("qualified") is True
                ]
            return deals, upstream_dry

        upstream_deal = context.data.get("deal")
        if isinstance(upstream_deal, Mapping) and "qualified_deals" in upstream_deal:
            deals = upstream_deal["qualified_deals"]
            upstream_dry = bool(upstream_deal.get("dry_run", False))
            return (deals if isinstance(deals, list) else None), upstream_dry

        return None, True

    def _persist_record(
        self,
        *,
        persist_records: bool,
        scan_id: str,
        deal: Mapping[str, Any],
        dedup_key: str,
        status: str,
        message_text: str,
        provider_message_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        if not persist_records or self.alert_repository is None:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        self.alert_repository.record_alert(
            {
                "scan_id": scan_id,
                "dedup_key": dedup_key,
                "channel": "telegram",
                "origin_code": deal["origin_code"],
                "destination_code": deal["destination_code"],
                "departure_date": deal["departure_date"],
                "return_date": deal.get("return_date"),
                "deal_tier": str(deal.get("deal_tier", "opportunity")),
                "total_price": float(deal.get("original_amount", deal["total_price"])),
                "currency": str(deal.get("original_currency", deal["currency"])),
                "converted_amount": deal.get("converted_amount"),
                "converted_currency": deal.get("converted_currency"),
                "provider": str(deal["provider"]),
                "booking_url": deal.get("booking_url"),
                "status": status,
                "message_text": message_text,
                "provider_message_id": provider_message_id,
                "error_message": error_message,
                "created_at": now_iso,
                "sent_at": now_iso if status == "sent" else None,
            }
        )

    def run(self, context: AgentContext) -> AgentResult:
        raw_request = context.data.get("alert_request", {})
        if raw_request is not None and not isinstance(raw_request, Mapping):
            return self._fail(
                context.scan_id,
                "alert_request must be a mapping when provided",
            )
        request = raw_request or {}

        deals, upstream_dry = self._extract_deals(context, request)
        if deals is None:
            return self._fail(
                context.scan_id,
                "Missing deals in alert_request, upstream transit, or deal output",
            )

        dry_run = bool(request.get("dry_run", True))
        if upstream_dry and not deals:
            dry_run = True

        cooldown_hours = int(request.get("cooldown_hours", 24))
        max_alerts = request.get("max_alerts", 5)
        if max_alerts is not None and (
            isinstance(max_alerts, bool) or not isinstance(max_alerts, int) or max_alerts < 1
        ):
            return self._fail(
                context.scan_id,
                "max_alerts must be a positive integer when provided",
            )

        persist_records = bool(
            request.get("persist_records", self.alert_repository is not None)
        )
        check_history = bool(
            request.get("check_history", self.alert_repository is not None)
        )

        # Validate safety gates across all incoming deals before sending any alert
        for deal in deals:
            if not isinstance(deal, Mapping):
                return self._fail(context.scan_id, "Deal entry must be a mapping")
            if deal.get("validation_status") != "valid":
                return self._fail(
                    context.scan_id,
                    "AlertAgent refuses unvalidated deals (validation_status != 'valid')",
                )
            if deal.get("qualified") is not True:
                return self._fail(
                    context.scan_id,
                    "AlertAgent refuses unqualified offers (qualified != True)",
                )
            transit = deal.get("transit_assessment")
            if isinstance(transit, Mapping) and transit.get("transit_feasible") is False:
                return self._fail(
                    context.scan_id,
                    "AlertAgent refuses transit-infeasible itineraries",
                )

        alerts_output: list[dict[str, Any]] = []
        skipped_duplicates: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        sent_count = 0
        dry_run_count = 0
        failed_count = 0

        for deal in deals:
            if max_alerts is not None and len(alerts_output) >= max_alerts:
                break

            dedup_key = build_alert_dedup_key(deal)
            is_duplicate = dedup_key in seen_keys or (
                check_history
                and self.alert_repository is not None
                and self.alert_repository.has_recent_alert(
                    dedup_key, cooldown_hours=cooldown_hours
                )
            )
            if is_duplicate:
                skipped_entry = {
                    "dedup_key": dedup_key,
                    "origin_code": deal["origin_code"],
                    "destination_code": deal["destination_code"],
                    "reason": "duplicate_within_cooldown",
                }
                skipped_duplicates.append(skipped_entry)
                self._publish(
                    "alert.skipped",
                    {"scan_id": context.scan_id, **skipped_entry},
                )
                continue

            seen_keys.add(dedup_key)
            message_text = format_telegram_deal_message(deal)
            self._publish(
                "alert.formatted",
                {
                    "scan_id": context.scan_id,
                    "dedup_key": dedup_key,
                    "origin_code": deal["origin_code"],
                    "destination_code": deal["destination_code"],
                },
            )

            try:
                send_res = self.telegram_client.send_message(
                    message_text,
                    dry_run=dry_run,
                )
                self._persist_record(
                    persist_records=persist_records,
                    scan_id=context.scan_id,
                    deal=deal,
                    dedup_key=dedup_key,
                    status=send_res.status,
                    message_text=message_text,
                    provider_message_id=send_res.message_id,
                )
                if send_res.dry_run:
                    dry_run_count += 1
                    self._publish(
                        "alert.dry_run",
                        {
                            "scan_id": context.scan_id,
                            "dedup_key": dedup_key,
                            "origin_code": deal["origin_code"],
                            "destination_code": deal["destination_code"],
                        },
                    )
                else:
                    sent_count += 1
                    self._publish(
                        "alert.sent",
                        {
                            "scan_id": context.scan_id,
                            "dedup_key": dedup_key,
                            "message_id": send_res.message_id,
                            "origin_code": deal["origin_code"],
                            "destination_code": deal["destination_code"],
                        },
                    )

                alerts_output.append(
                    {
                        "dedup_key": dedup_key,
                        "origin_code": deal["origin_code"],
                        "destination_code": deal["destination_code"],
                        "deal_tier": deal.get("deal_tier"),
                        "status": send_res.status,
                        "message_text": message_text,
                        "provider_message_id": send_res.message_id,
                        "error": None,
                    }
                )
            except (TelegramAlertError, Exception) as exc:
                failed_count += 1
                err_msg = str(exc)
                self._persist_record(
                    persist_records=persist_records,
                    scan_id=context.scan_id,
                    deal=deal,
                    dedup_key=dedup_key,
                    status="failed",
                    message_text=message_text,
                    error_message=err_msg,
                )
                alerts_output.append(
                    {
                        "dedup_key": dedup_key,
                        "origin_code": deal["origin_code"],
                        "destination_code": deal["destination_code"],
                        "deal_tier": deal.get("deal_tier"),
                        "status": "failed",
                        "message_text": message_text,
                        "provider_message_id": None,
                        "error": err_msg,
                    }
                )

        if not dry_run and alerts_output and sent_count == 0 and failed_count > 0:
            return self._fail(
                context.scan_id,
                f"All Telegram alert deliveries failed: {alerts_output[0]['error']}",
            )

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data={
                "dry_run": dry_run,
                "alerts": alerts_output,
                "skipped_duplicates": skipped_duplicates,
                "summary": {
                    "total_candidates": len(deals),
                    "formatted_count": len(alerts_output),
                    "sent_count": sent_count,
                    "dry_run_count": dry_run_count,
                    "skipped_duplicate_count": len(skipped_duplicates),
                    "failed_count": failed_count,
                },
            },
        )
