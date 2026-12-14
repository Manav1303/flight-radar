from uuid import uuid4

from app.database.client import get_supabase_client
from app.database.quota import consume_quota


provider = "quota_test"
endpoint = f"self_test_{uuid4().hex}"

supabase = get_supabase_client()

try:
    first = consume_quota(provider, endpoint, request_limit=2)
    second = consume_quota(provider, endpoint, request_limit=2)
    third = consume_quota(provider, endpoint, request_limit=2)

    print("First request:", first)
    print("Second request:", second)
    print("Third request:", third)

    assert first is True
    assert second is True
    assert third is False

    print("SUCCESS: Quota limit enforced correctly.")

finally:
    supabase.table("provider_usage").delete().eq(
        "provider", provider
    ).eq("endpoint", endpoint).execute()
    print("Temporary test record cleaned up.")
