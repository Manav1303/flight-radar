import math

import pytest

from app.services.airport_geo import (
    GeoBoundingBox,
    calculate_bounding_boxes,
    haversine_km,
    validate_coordinates,
)


def test_haversine_same_point_is_zero():
    assert haversine_km(43.6777, -79.6248, 43.6777, -79.6248) == 0.0


def test_haversine_yyz_to_ytz_distance():
    # Toronto Pearson (YYZ) to Billy Bishop Toronto City (YTZ) ~21 km
    distance = haversine_km(43.6777, -79.6248, 43.6275, -79.3962)
    assert 18.0 <= distance <= 23.0


def test_haversine_antimeridian_short_distance():
    # Points straddling +/-180 longitude should have short distance, not ~40,000 km
    distance = haversine_km(0.0, 179.9, 0.0, -179.9)
    assert 20.0 <= distance <= 25.0


def test_validate_coordinates_rejects_invalid_values():
    with pytest.raises(ValueError, match="latitude"):
        validate_coordinates(91.0, 0.0)
    with pytest.raises(ValueError, match="longitude"):
        validate_coordinates(0.0, -181.0)
    with pytest.raises(ValueError, match="finite"):
        validate_coordinates(math.nan, 0.0)
    with pytest.raises(TypeError):
        validate_coordinates(True, 0.0)


def test_bounding_box_normal_case():
    boxes = calculate_bounding_boxes(43.6777, -79.6248, 100.0)
    assert len(boxes) == 1
    box = boxes[0]
    assert isinstance(box, GeoBoundingBox)
    assert box.min_lat < 43.6777 < box.max_lat
    assert box.min_lon < -79.6248 < box.max_lon


def test_bounding_box_splits_across_positive_antimeridian():
    boxes = calculate_bounding_boxes(0.0, 179.5, 150.0)
    assert len(boxes) == 2
    assert boxes[0].max_lon == 180.0
    assert boxes[1].min_lon == -180.0
    assert boxes[0].min_lon > 170.0
    assert boxes[1].max_lon < -170.0


def test_bounding_box_splits_across_negative_antimeridian():
    boxes = calculate_bounding_boxes(0.0, -179.5, 150.0)
    assert len(boxes) == 2
    assert boxes[0].min_lon == -180.0
    assert boxes[1].max_lon == 180.0
    assert boxes[0].max_lon < -170.0
    assert boxes[1].min_lon > 170.0


def test_bounding_box_zero_radius_returns_point_box():
    boxes = calculate_bounding_boxes(28.5562, 77.1000, 0.0)
    assert boxes == [
        GeoBoundingBox(
            min_lat=28.5562,
            max_lat=28.5562,
            min_lon=77.1000,
            max_lon=77.1000,
        )
    ]


def test_bounding_box_rejects_negative_radius():
    with pytest.raises(ValueError, match="radius_km"):
        calculate_bounding_boxes(0.0, 0.0, -5.0)
