import argparse
from decimal import Decimal
import json
import logging
import sys

from app.config import settings
from app.services.cost_estimator import estimate_scan_cost
from app.services.scan_engine import run_agent_scan

logger = logging.getLogger("flight_radar.worker")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flight Radar bounded multi-agent scan worker."
    )
    parser.add_argument(
        "--mode",
        choices=("dry", "live"),
        default="dry",
        help="Execution mode. Defaults to 'dry' (no live provider calls).",
    )
    parser.add_argument(
        "--max-searches",
        type=int,
        default=settings.max_searches_per_scan,
        help="Maximum provider searches allowed in a single scan.",
    )
    parser.add_argument(
        "--scans-per-day",
        type=int,
        default=1,
        help="Planned daily schedule frequency for cost envelope calculation.",
    )
    parser.add_argument(
        "--allow-live-alerts",
        action="store_true",
        help="Enable live Telegram sends (also requires ENABLE_LIVE_ALERTS=true).",
    )
    parser.add_argument(
        "--estimate-only",
        action="store_true",
        help="Print projected monthly query/cost envelope and exit.",
    )
    parser.add_argument(
        "--origin",
        type=str,
        default=None,
        help="Optional 3-letter origin IATA code to override flight_routes.",
    )
    parser.add_argument(
        "--destination",
        type=str,
        default=None,
        help="Optional 3-letter destination IATA code to override flight_routes.",
    )
    parser.add_argument(
        "--departure-date",
        type=str,
        default="2027-02-10",
        help="Departure date (YYYY-MM-DD) when --origin and --destination are set.",
    )
    parser.add_argument(
        "--return-date",
        type=str,
        default="2027-02-24",
        help="Return date (YYYY-MM-DD) when --origin and --destination are set.",
    )
    parser.add_argument(
        "--max-price-inr",
        type=float,
        default=None,
        help="Optional opportunity price threshold in INR (strong threshold = 88%).",
    )
    return parser


def main(argv: list[str] | None = None, *, scan_runner=run_agent_scan) -> int:
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = build_parser().parse_args(argv)

    if args.max_searches < 1:
        print("ERROR: --max-searches must be at least 1", file=sys.stderr)
        return 1
    if args.scans_per_day < 1:
        print("ERROR: --scans-per-day must be at least 1", file=sys.stderr)
        return 1

    if args.estimate_only:
        envelope = estimate_scan_cost(
            searches_per_scan=args.max_searches,
            scans_per_day=args.scans_per_day,
            monthly_quota_limit=settings.ignav_monthly_limit,
            cost_per_search=Decimal(settings.estimated_cost_per_search),
        )
        print(json.dumps(envelope.to_dict(), indent=2))
        return 0

    live_requested = args.mode == "live"
    if live_requested and not settings.enable_live_providers:
        logger.warning(
            "Live mode requested but ENABLE_LIVE_PROVIDERS is false; running dry scan."
        )

    from datetime import date

    route_request = None
    if args.origin or args.destination:
        if not (args.origin and args.destination):
            print("ERROR: --origin and --destination must be provided together", file=sys.stderr)
            return 1
        dep_dt = date.fromisoformat(args.departure_date)
        ret_dt = date.fromisoformat(args.return_date)
        if ret_dt < dep_dt:
            print("ERROR: --return-date cannot be earlier than --departure-date", file=sys.stderr)
            return 1
        trip_days = max(1, (ret_dt - dep_dt).days)
        route_request = {
            "routes": [
                {
                    "origin_code": args.origin.strip().upper(),
                    "destination_code": args.destination.strip().upper(),
                    "active": True,
                    "cabin": "ECONOMY",
                    "trip_type": "ROUND_TRIP",
                    "date_start": args.departure_date,
                    "date_end": args.return_date,
                    "min_trip_days": trip_days,
                    "max_trip_days": trip_days,
                    "passengers": 1,
                }
            ]
        }

    deal_request = None
    if args.max_price_inr is not None:
        if args.max_price_inr <= 0:
            print("ERROR: --max-price-inr must be positive", file=sys.stderr)
            return 1
        deal_request = {
            "thresholds": {
                "target_currency": "INR",
                "strong_threshold": round(args.max_price_inr * 0.88, 2),
                "opportunity_threshold": args.max_price_inr,
            }
        }

    scan_kwargs: dict = {
        "live_providers": live_requested,
        "live_alerts": args.allow_live_alerts,
        "max_searches_per_scan": args.max_searches,
        "scans_per_day": args.scans_per_day,
    }
    if route_request is not None:
        scan_kwargs["route_request"] = route_request
    if deal_request is not None:
        scan_kwargs["deal_request"] = deal_request

    result = scan_runner(**scan_kwargs)

    logger.info(
        "scan_finished scan_id=%s status=%s routes=%s searches=%s fares=%s",
        result.get("scan_id"),
        result.get("status"),
        result.get("routes_checked", 0),
        result.get("searches_performed", 0),
        result.get("fares_found", 0),
    )

    if result.get("status") == "failed":
        print(
            f"SCAN FAILED (scan_id={result.get('scan_id')}): {result.get('error')}",
            file=sys.stderr,
        )
        return 1

    print(
        f"Scan status: {result.get('status')} | "
        f"scan_id={result.get('scan_id', result.get('active_scan_id'))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
