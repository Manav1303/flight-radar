from dataclasses import dataclass
import math

EARTH_RADIUS_KM = 6371.0088


@dataclass(frozen=True)
class GeoBoundingBox:
    """Latitude/longitude bounding box in decimal degrees."""

    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float


def _validate_finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a numeric value")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite")
    return numeric


def validate_coordinates(latitude: float, longitude: float) -> tuple[float, float]:
    """Validate WGS84 decimal latitude and longitude."""
    lat = _validate_finite_float(latitude, "latitude")
    lon = _validate_finite_float(longitude, "longitude")

    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"latitude out of range [-90, 90]: {lat}")
    if not -180.0 <= lon <= 180.0:
        raise ValueError(f"longitude out of range [-180, 180]: {lon}")

    return lat, lon


def haversine_km(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    lat1_v, lon1_v = validate_coordinates(lat1, lon1)
    lat2_v, lon2_v = validate_coordinates(lat2, lon2)

    phi1 = math.radians(lat1_v)
    phi2 = math.radians(lat2_v)
    delta_phi = math.radians(lat2_v - lat1_v)
    delta_lambda = math.radians(lon2_v - lon1_v)

    sin_lat = math.sin(delta_phi / 2.0)
    sin_lon = math.sin(delta_lambda / 2.0)

    a = sin_lat * sin_lat + math.cos(phi1) * math.cos(phi2) * sin_lon * sin_lon
    clamped_a = min(1.0, max(0.0, a))
    central_angle = 2.0 * math.atan2(math.sqrt(clamped_a), math.sqrt(1.0 - clamped_a))

    return EARTH_RADIUS_KM * central_angle


def calculate_bounding_boxes(
    latitude: float,
    longitude: float,
    radius_km: float,
) -> list[GeoBoundingBox]:
    """
    Compute one or two bounding boxes covering ``radius_km`` around a point.

    Returns two boxes when the longitudinal span crosses the antimeridian
    (+/-180 degrees) so range filters remain valid in SQL/PostgREST queries.
    """
    lat, lon = validate_coordinates(latitude, longitude)
    radius = _validate_finite_float(radius_km, "radius_km")
    if radius < 0.0:
        raise ValueError(f"radius_km must be non-negative: {radius}")

    if radius == 0.0:
        return [GeoBoundingBox(min_lat=lat, max_lat=lat, min_lon=lon, max_lon=lon)]

    delta_lat = math.degrees(radius / EARTH_RADIUS_KM)
    min_lat = max(-90.0, lat - delta_lat)
    max_lat = min(90.0, lat + delta_lat)

    cos_lat = math.cos(math.radians(lat))
    if min_lat <= -90.0 or max_lat >= 90.0 or cos_lat <= 1e-9:
        return [
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=-180.0,
                max_lon=180.0,
            )
        ]

    delta_lon = math.degrees(radius / (EARTH_RADIUS_KM * cos_lat))
    if delta_lon >= 180.0:
        return [
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=-180.0,
                max_lon=180.0,
            )
        ]

    raw_min_lon = lon - delta_lon
    raw_max_lon = lon + delta_lon

    if raw_min_lon < -180.0:
        return [
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=-180.0,
                max_lon=raw_max_lon,
            ),
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=raw_min_lon + 360.0,
                max_lon=180.0,
            ),
        ]

    if raw_max_lon > 180.0:
        return [
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=raw_min_lon,
                max_lon=180.0,
            ),
            GeoBoundingBox(
                min_lat=min_lat,
                max_lat=max_lat,
                min_lon=-180.0,
                max_lon=raw_max_lon - 360.0,
            ),
        ]

    return [
        GeoBoundingBox(
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=raw_min_lon,
            max_lon=raw_max_lon,
        )
    ]
