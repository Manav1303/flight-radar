from dataclasses import dataclass

from app.services.route_planner import RouteConstraints


@dataclass(frozen=True)
class RegionPreset:
    """Geographic country/continent filter preset for route expansion."""

    name: str
    countries: frozenset[str]
    continents: frozenset[str]


REGION_PRESETS: dict[str, RegionPreset] = {
    "CANADA": RegionPreset(
        name="CANADA",
        countries=frozenset({"CA"}),
        continents=frozenset({"NA"}),
    ),
    "NORTH_AMERICA": RegionPreset(
        name="NORTH_AMERICA",
        countries=frozenset({"CA", "US", "MX"}),
        continents=frozenset({"NA"}),
    ),
    "INDIA": RegionPreset(
        name="INDIA",
        countries=frozenset({"IN"}),
        continents=frozenset({"AS"}),
    ),
    "GULF_MIDDLE_EAST": RegionPreset(
        name="GULF_MIDDLE_EAST",
        countries=frozenset({"AE", "SA", "QA", "OM", "BH", "KW"}),
        continents=frozenset({"AS"}),
    ),
    "EUROPE": RegionPreset(
        name="EUROPE",
        countries=frozenset(
            {
                "GB", "IE", "FR", "DE", "NL", "BE", "CH", "AT",
                "IT", "ES", "PT", "DK", "NO", "SE", "FI", "PL",
                "CZ", "GR", "HU", "RO",
            }
        ),
        continents=frozenset({"EU"}),
    ),
}


def get_region_preset(name: str) -> RegionPreset:
    key = name.strip().upper()
    if key not in REGION_PRESETS:
        raise ValueError(f"Unknown region preset: {name!r}")
    return REGION_PRESETS[key]


def build_regional_constraints(
    *,
    origin_region: str | None = None,
    destination_region: str | None = None,
    alternate_source: str = "approved_only",
    max_total_queries: int | None = None,
) -> RouteConstraints:
    """Create ``RouteConstraints`` scoped to named origin/destination regions."""
    origin_preset = get_region_preset(origin_region) if origin_region else None
    dest_preset = get_region_preset(destination_region) if destination_region else None

    return RouteConstraints(
        alternate_source=alternate_source,
        allowed_origin_countries=origin_preset.countries if origin_preset else None,
        allowed_origin_continents=origin_preset.continents if origin_preset else None,
        allowed_destination_countries=dest_preset.countries if dest_preset else None,
        allowed_destination_continents=dest_preset.continents if dest_preset else None,
        max_total_queries=max_total_queries,
    )
