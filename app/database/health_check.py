
from app.database.client import get_supabase_client


def check_database():
    try:
        supabase = get_supabase_client()

        response = (
            supabase
            .table("flight_routes")
            .select("id")
            .limit(1)
            .execute()
        )

        print("SUCCESS: Connected to Supabase!")
        print("flight_routes table is accessible.")
        print(f"Rows returned: {len(response.data)}")

    except Exception as error:
        print("DATABASE CONNECTION FAILED")
        print(f"Error: {error}")


if __name__ == "__main__":
    check_database()
