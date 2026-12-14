from app.database.client import get_supabase_client


def get_active_routes() -> list[dict]:
    """Fetch all active flight routes from Supabase."""
    supabase = get_supabase_client()

    response = (
        supabase.table("flight_routes")
        .select("*")
        .eq("active", True)
        .order("destination_code")
        .execute()
    )

    return response.data or []
