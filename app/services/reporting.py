from collections.abc import Mapping
from html import escape
from typing import Any


def render_scan_markdown_report(
    scan_summary: Mapping[str, Any],
    *,
    deals: list[Mapping[str, Any]] | None = None,
    analytics: list[Mapping[str, Any]] | None = None,
) -> str:
    """Render a clean Markdown operational and deal summary report."""
    lines = [
        f"# Flight Radar Scan Report (`{scan_summary.get('scan_id', 'n/a')}`)",
        "",
        f"- **Status:** {scan_summary.get('status', 'unknown')} ({scan_summary.get('mode', 'dry_run')})",
        f"- **Routes Checked:** {scan_summary.get('routes_checked', 0)}",
        f"- **Searches Performed:** {scan_summary.get('searches_performed', 0)}",
        f"- **Fares Found:** {scan_summary.get('fares_found', 0)}",
    ]

    quality = scan_summary.get("quality") or {}
    if isinstance(quality, Mapping) and quality:
        lines.append(f"- **Quality Health:** {quality.get('overall_status', 'unknown')}")

    if deals:
        lines.extend(
            [
                "",
                "## Qualified Deals",
                "",
                "| Route | Dates | Price | Stops | Provider | Tier |",
                "|---|---|---:|---:|---|---|",
            ]
        )
        for d in deals:
            route = f"{d.get('origin_code')} -> {d.get('destination_code')}"
            dates = (
                f"{d.get('departure_date')} / {d.get('return_date')}"
                if d.get("return_date")
                else str(d.get("departure_date"))
            )
            price = f"{d.get('converted_amount', d.get('total_price'))} {d.get('converted_currency', d.get('currency'))}"
            lines.append(
                f"| {route} | {dates} | {price} | {d.get('total_stops', 0)} | {d.get('provider')} | {d.get('deal_tier', 'n/a')} |"
            )

    if analytics:
        lines.extend(
            [
                "",
                "## Historical Price Analytics",
                "",
                "| Route | Samples | Min | Median | Trend | Best Provider | Best Month |",
                "|---|---:|---:|---:|---|---|---|",
            ]
        )
        for item in analytics:
            lines.append(
                f"| {item.get('origin_code')} -> {item.get('destination_code')} | "
                f"{item.get('sample_count')} | {item.get('min_price')} | "
                f"{item.get('median_price')} | {item.get('trend_direction')} | "
                f"{item.get('best_provider')} | {item.get('best_departure_month')} |"
            )

    return "\n".join(lines)


def render_scan_html_dashboard(
    scan_summary: Mapping[str, Any],
    *,
    deals: list[Mapping[str, Any]] | None = None,
    analytics: list[Mapping[str, Any]] | None = None,
) -> str:
    """Render an escaped static HTML dashboard summary for operator review."""
    scan_id = escape(str(scan_summary.get("scan_id", "n/a")))
    status = escape(str(scan_summary.get("status", "unknown")))
    mode = escape(str(scan_summary.get("mode", "dry_run")))
    quality = scan_summary.get("quality") or {}
    health = escape(str(quality.get("overall_status", "unknown")))

    deal_rows = []
    for d in deals or []:
        deal_rows.append(
            "<tr>"
            f"<td>{escape(str(d.get('origin_code')))} &rarr; {escape(str(d.get('destination_code')))}</td>"
            f"<td>{escape(str(d.get('departure_date')))} / {escape(str(d.get('return_date') or 'One-way'))}</td>"
            f"<td>{escape(str(d.get('converted_amount', d.get('total_price'))))} {escape(str(d.get('converted_currency', d.get('currency'))))}</td>"
            f"<td>{escape(str(d.get('total_stops', 0)))}</td>"
            f"<td>{escape(str(d.get('provider')))}</td>"
            f"<td>{escape(str(d.get('deal_tier', 'n/a')))}</td>"
            "</tr>"
        )

    analytics_rows = []
    for item in analytics or []:
        analytics_rows.append(
            "<tr>"
            f"<td>{escape(str(item.get('origin_code')))} &rarr; {escape(str(item.get('destination_code')))}</td>"
            f"<td>{escape(str(item.get('sample_count')))}</td>"
            f"<td>{escape(str(item.get('min_price')))}</td>"
            f"<td>{escape(str(item.get('median_price')))}</td>"
            f"<td>{escape(str(item.get('trend_direction')))}</td>"
            f"<td>{escape(str(item.get('best_provider')))}</td>"
            "</tr>"
        )

    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Flight Radar Dashboard</title></head><body>"
        f"<h1>Flight Radar Dashboard ({scan_id})</h1>"
        f"<p>Status: <strong>{status}</strong> | Mode: {mode} | Health: {health}</p>"
        "<h2>Deals</h2>"
        "<table><thead><tr><th>Route</th><th>Dates</th><th>Price</th><th>Stops</th><th>Provider</th><th>Tier</th></tr></thead>"
        f"<tbody>{''.join(deal_rows)}</tbody></table>"
        "<h2>Historical Analytics</h2>"
        "<table><thead><tr><th>Route</th><th>Samples</th><th>Min</th><th>Median</th><th>Trend</th><th>Best Provider</th></tr></thead>"
        f"<tbody>{''.join(analytics_rows)}</tbody></table>"
        "</body></html>"
    )
