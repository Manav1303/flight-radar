import csv
import math
import re
from pathlib import Path
from typing import Any, Iterator

REQUIRED_COLUMNS = {
    "id", "ident", "type", "name",
    "latitude_deg", "longitude_deg", "elevation_ft",
    "continent", "iso_country", "iso_region", "municipality",
    "scheduled_service", "icao_code", "iata_code",
    "gps_code", "local_code", "home_link",
    "wikipedia_link", "keywords",
}

PATTERNS = {
    "iata_code": re.compile(r"^[A-Z]{3}$"),
    "icao_code": re.compile(r"^[A-Z0-9]{4}$"),
    "iso_country": re.compile(r"^[A-Z]{2}$"),
}

BATCH_SIZE = 500


class AirportImportValidationError(ValueError):
    pass


def nullable(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def normalize_row(row: dict[str, str]) -> dict[str, Any]:
    """Convert one OurAirports CSV row to the Supabase schema."""
    latitude = float(row["latitude_deg"])
    longitude = float(row["longitude_deg"])

    elevation_text = nullable(row["elevation_ft"])
    elevation = int(elevation_text) if elevation_text else None

    return {
        "source_record_id": int(row["id"]),
        "ident": row["ident"].strip(),
        "airport_type": row["type"].strip(),
        "name": row["name"].strip(),
        "latitude": latitude,
        "longitude": longitude,
        "elevation_ft": elevation,
        "continent": nullable(row["continent"]),
        "country_code": nullable(row["iso_country"]),
        "iso_region": nullable(row["iso_region"]),
        "municipality": nullable(row["municipality"]),
        "scheduled_service": row["scheduled_service"].strip().lower() == "yes",
        "icao_code": nullable(row["icao_code"]),
        "iata_code": nullable(row["iata_code"]),
        "gps_code": nullable(row["gps_code"]),
        "local_code": nullable(row["local_code"]),
        "home_link": nullable(row["home_link"]),
        "wikipedia_link": nullable(row["wikipedia_link"]),
        "keywords": nullable(row["keywords"]),
    }


def validate_csv(path: str | Path) -> dict[str, int]:
    """Validate the complete CSV before any database writes."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Airport CSV not found: {path}")

    counts: dict[str, int] = {"total": 0}
    seen_ids: set[str] = set()
    seen_idents: set[str] = set()
    seen_iata: set[str] = set()
    errors: list[str] = []

    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)

        if not reader.fieldnames:
            raise AirportImportValidationError("CSV has no header row.")

        missing_columns = REQUIRED_COLUMNS - set(reader.fieldnames)
        if missing_columns:
            raise AirportImportValidationError(
                f"CSV is missing columns: {sorted(missing_columns)}"
            )

        for row_number, row in enumerate(reader, start=2):
            counts["total"] += 1

            def error(message: str) -> None:
                if len(errors) < 20:
                    errors.append(f"Row {row_number}: {message}")

            source_id = (row.get("id") or "").strip()
            ident = (row.get("ident") or "").strip()
            name = (row.get("name") or "").strip()
            airport_type = (row.get("type") or "").strip()

            if not source_id.isdigit():
                error("invalid source ID")
            elif source_id in seen_ids:
                error(f"duplicate source ID {source_id}")
            else:
                seen_ids.add(source_id)

            if not ident:
                error("missing ident")
            elif ident in seen_idents:
                error(f"duplicate ident {ident}")
            else:
                seen_idents.add(ident)

            if not name:
                error("missing airport name")
            if not airport_type:
                error("missing airport type")

            for field, low, high in (
                ("latitude_deg", -90, 90),
                ("longitude_deg", -180, 180),
            ):
                try:
                    value = float(row[field])
                    if not math.isfinite(value) or not low <= value <= high:
                        error(f"invalid {field}")
                except (ValueError, TypeError):
                    error(f"invalid {field}")

            service = (row.get("scheduled_service") or "").strip().lower()
            if service not in {"yes", "no"}:
                error("scheduled_service must be yes or no")

            for field, pattern in PATTERNS.items():
                value = (row.get(field) or "").strip()
                if value and not pattern.fullmatch(value):
                    error(f"invalid {field}: {value}")

            iata = (row.get("iata_code") or "").strip()
            if iata:
                if iata in seen_iata:
                    error(f"duplicate IATA code {iata}")
                seen_iata.add(iata)

            elevation = nullable(row.get("elevation_ft"))
            if elevation:
                try:
                    int(elevation)
                except ValueError:
                    error("invalid elevation_ft")

    if errors:
        preview = "\n".join(errors)
        raise AirportImportValidationError(
            f"CSV validation failed. First errors:\n{preview}"
        )

    if counts["total"] == 0:
        raise AirportImportValidationError("CSV contains no data rows.")

    return counts


def iter_batches(
    path: str | Path,
    batch_size: int = BATCH_SIZE,
) -> Iterator[list[dict[str, Any]]]:
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    with Path(path).open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        batch: list[dict[str, Any]] = []

        for row in reader:
            batch.append(normalize_row(row))
            if len(batch) == batch_size:
                yield batch
                batch = []

        if batch:
            yield batch


def import_airports(
    path: str | Path,
    supabase: Any,
    batch_size: int = BATCH_SIZE,
) -> dict[str, int]:
    """Validate first, then upsert batches using the stable source ID."""
    validation = validate_csv(path)
    imported = 0
    batches = 0

    for batch in iter_batches(path, batch_size):
        (
            supabase.table("airports")
            .upsert(batch, on_conflict="source_record_id")
            .execute()
        )
        imported += len(batch)
        batches += 1
        print(f"Uploaded {imported}/{validation['total']} airport records")

    return {
        "total": validation["total"],
        "imported": imported,
        "batches": batches,
    }
