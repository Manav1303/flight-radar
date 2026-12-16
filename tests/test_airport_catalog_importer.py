import csv

import pytest

from app.services.airport_catalog_importer import (
    AirportImportValidationError,
    iter_batches,
    normalize_row,
    validate_csv,
)


COLUMNS = [
    "id", "ident", "type", "name",
    "latitude_deg", "longitude_deg", "elevation_ft",
    "continent", "iso_country", "iso_region", "municipality",
    "scheduled_service", "icao_code", "iata_code",
    "gps_code", "local_code", "home_link",
    "wikipedia_link", "keywords",
]


def make_row(source_id="1", iata="AAA"):
    return {
        "id": source_id,
        "ident": f"TEST{source_id}",
        "type": "large_airport",
        "name": "Test Airport",
        "latitude_deg": "22.3",
        "longitude_deg": "73.2",
        "elevation_ft": "100",
        "continent": "AS",
        "iso_country": "IN",
        "iso_region": "IN-GJ",
        "municipality": "Vadodara",
        "scheduled_service": "yes",
        "icao_code": "VABB",
        "iata_code": iata,
        "gps_code": "",
        "local_code": "",
        "home_link": "",
        "wikipedia_link": "",
        "keywords": "",
    }


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_normalize_row_maps_source_fields():
    result = normalize_row(make_row())

    assert result["source_record_id"] == 1
    assert result["country_code"] == "IN"
    assert result["scheduled_service"] is True
    assert result["latitude"] == 22.3
    assert result["elevation_ft"] == 100
    assert result["iata_code"] == "AAA"
    assert result["gps_code"] is None


def test_validate_csv_accepts_valid_records(tmp_path):
    path = tmp_path / "airports.csv"
    write_csv(path, [make_row(), make_row("2", "BBB")])

    result = validate_csv(path)

    assert result["total"] == 2


def test_validate_csv_rejects_duplicate_source_id(tmp_path):
    path = tmp_path / "airports.csv"
    write_csv(path, [make_row(), make_row()])

    with pytest.raises(AirportImportValidationError, match="duplicate source ID"):
        validate_csv(path)


def test_validate_csv_rejects_duplicate_iata(tmp_path):
    path = tmp_path / "airports.csv"
    write_csv(path, [make_row("1", "AAA"), make_row("2", "AAA")])

    with pytest.raises(AirportImportValidationError, match="duplicate IATA code"):
        validate_csv(path)


def test_iter_batches_splits_records(tmp_path):
    path = tmp_path / "airports.csv"
    write_csv(
        path,
        [
            make_row("1", "AAA"),
            make_row("2", "BBB"),
            make_row("3", "CCC"),
        ],
    )

    batches = list(iter_batches(path, batch_size=2))

    assert [len(batch) for batch in batches] == [2, 1]
    assert batches[0][0]["source_record_id"] == 1


def test_iter_batches_rejects_zero_batch_size(tmp_path):
    path = tmp_path / "airports.csv"
    write_csv(path, [make_row()])

    with pytest.raises(ValueError, match="batch_size"):
        list(iter_batches(path, batch_size=0))
