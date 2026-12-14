
from supabase import Client, create_client

from app.config import settings


def get_supabase_client() -> Client:
    if not settings.supabase_url:
        raise RuntimeError("SUPABASE_URL is missing from .env")

    if not settings.supabase_service_role_key:
        raise RuntimeError("Supabase Secret key is missing from .env")

    return create_client(
        settings.supabase_url,
        settings.supabase_service_role_key,
    )
