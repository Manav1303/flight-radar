from datetime import datetime, timezone

from app.database.client import get_supabase_client
from app.database.routes import get_active_routes


def run_dry_scan() -> dict:
    """
    Run a planning-only scan.

    Reads active routes and records the scan in Supabase.
    Does not contact flight providers or consume API quota.
    """
    supabase = get_supabase_client()
    started_at = datetime.now(timezone.utc).isoformat()

    scan = supabase.table("scan_runs").insert({
        "started_at": started_at,
        "status": "running",
        "routes_checked": 0,
        "searches_performed": 0,
        "fares_found": 0,
        "metadata": {"mode": "dry_run"},
    }).execute()

    if not scan.data:
        raise RuntimeError("Could not create scan record in Supabase")

    scan_id = scan.data[0]["id"]

    try:
        routes = get_active_routes()

        route_summary = [
            {
                "origin": route["origin_code"],
                "destination": route["destination_code"],
                "cabin": route["cabin"],
                "trip_type": route["trip_type"],
                "departure_window": {
                    "start": route["date_start"],
                    "end": route["date_end"],
                },
            }
            for route in routes
        ]

        finished_at = datetime.now(timezone.utc).isoformat()

        supabase.table("scan_runs").update({
            "finished_at": finished_at,
            "status": "completed",
            "routes_checked": len(routes),
            "searches_performed": 0,
            "fares_found": 0,
            "metadata": {
                "mode": "dry_run",
                "provider_calls_made": 0,
                "quota_consumed": 0,
                "routes": route_summary,
            },
        }).eq("id", scan_id).execute()

        return {
            "scan_id": scan_id,
            "status": "completed",
            "routes_checked": len(routes),
            "searches_performed": 0,
            "fares_found": 0,
            "routes": route_summary,
        }

    except Exception as error:
        supabase.table("scan_runs").update({
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "status": "failed",
            "error_message": str(error),
        }).eq("id", scan_id).execute()
        raise


if __name__ == "__main__":
    result = run_dry_scan()

    print("\nFLIGHT RADAR — DRY SCAN")
    print("=" * 40)
    print(f"Status: {result['status']}")
    print(f"Routes checked: {result['routes_checked']}")
    print(f"Searches performed: {result['searches_performed']}")
    print(f"Fares found: {result['fares_found']}")

    for route in result["routes"]:
        print(
            f"{route['origin']} -> {route['destination']} | "
            f"{route['departure_window']['start']} to "
            f"{route['departure_window']['end']}"
        )

    print("\nNo flight-provider API calls were made.")
