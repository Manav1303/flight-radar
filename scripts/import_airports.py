import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.database.client import get_supabase_client
from app.services.airport_catalog_importer import (
    AirportImportValidationError,
    BATCH_SIZE,
    import_airports,
    validate_csv,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import the global OurAirports catalogue into Supabase."
    )
    parser.add_argument(
        "--file",
        default="data/raw/ourairports_airports.csv",
        help="Path to the OurAirports CSV file.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually write records to Supabase. Without this flag, only validate.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help="Number of records per Supabase upsert batch.",
    )
    args = parser.parse_args()

    try:
        if args.batch_size < 1:
            raise ValueError("--batch-size must be at least 1")

        print(f"Validating: {args.file}")
        result = validate_csv(args.file)
        print(f"Validation passed: {result['total']} records")

        if not args.apply:
            batches = (result["total"] + args.batch_size - 1) // args.batch_size
            print("DRY RUN: no database writes performed.")
            print(f"Planned batches: {batches}")
            print("Run again with --apply to import into Supabase.")
            return 0

        if args.batch_size < 1:
            parser.error("--batch-size must be at least 1")

        print("Starting Supabase import...")
        summary = import_airports(
            args.file,
            get_supabase_client(),
            args.batch_size,
        )
        print("Import completed.")
        print(f"Records imported: {summary['imported']}")
        print(f"Batches uploaded: {summary['batches']}")
        return 0

    except (FileNotFoundError, AirportImportValidationError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"IMPORT FAILED: {exc}", file=sys.stderr)
        print(
            "Some earlier batches may already have succeeded. "
            "After resolving the error, rerun the import; it uses upserts."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
