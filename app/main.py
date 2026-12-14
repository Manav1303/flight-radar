from app.config import settings
from app.services.scan_engine import run_dry_scan


def main():
    print("=" * 40)
    print(f"  {settings.app_name}")
    print("=" * 40)
    print(f"Environment: {settings.app_env}")
    print("Application configuration loaded.")

    print("\nStarting safe dry scan...")

    result = run_dry_scan()

    print(f"Scan status: {result['status']}")
    print(f"Active routes checked: {result['routes_checked']}")
    print("No provider API requests were made.")
    print("\nFlight Radar is ready for development.")


if __name__ == "__main__":
    main()
