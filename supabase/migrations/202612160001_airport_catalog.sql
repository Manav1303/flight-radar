-- Canonical airport reference data.
-- IATA is the primary identifier because fare searches use IATA codes.

create table if not exists public.airports (
    iata_code text primary key
        check (iata_code ~ '^[A-Z]{3}$'),

    icao_code text
        check (
            icao_code is null
            or icao_code ~ '^[A-Z0-9]{4}$'
        ),

    name text not null,
    municipality text,
    country_code text
        check (
            country_code is null
            or country_code ~ '^[A-Z]{2}$'
        ),

    latitude double precision,
    longitude double precision,
    timezone text,

    active boolean not null default true,

    data_source text not null,
    source_updated_at timestamptz,
    imported_at timestamptz not null default now(),

    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (
        latitude is null
        or latitude between -90 and 90
    ),
    check (
        longitude is null
        or longitude between -180 and 180
    )
);

create index if not exists airports_country_active_idx
on public.airports(country_code, active);

create index if not exists airports_coordinates_idx
on public.airports(latitude, longitude);


-- Directional alternate relationships.
-- A candidate must be explicitly approved before route expansion.

create table if not exists public.airport_alternates (
    id uuid primary key default gen_random_uuid(),

    primary_airport_code text not null
        references public.airports(iata_code)
        on delete cascade,

    alternate_airport_code text not null
        references public.airports(iata_code)
        on delete cascade,

    distance_km numeric(8,2),

    discovery_method text not null
        check (
            discovery_method in (
                'manual',
                'geographic',
                'import'
            )
        ),

    status text not null default 'pending'
        check (
            status in (
                'pending',
                'approved',
                'rejected'
            )
        ),

    source text,
    notes text,

    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (primary_airport_code <> alternate_airport_code),
    check (distance_km is null or distance_km >= 0),

    unique(primary_airport_code, alternate_airport_code)
);

create index if not exists airport_alternates_primary_status_idx
on public.airport_alternates(
    primary_airport_code,
    status
);

create index if not exists airport_alternates_alternate_idx
on public.airport_alternates(alternate_airport_code);


-- Restrict access to the service role.
alter table public.airports enable row level security;
alter table public.airport_alternates enable row level security;

revoke all on public.airports from anon, authenticated;
revoke all on public.airport_alternates from anon, authenticated;

grant all on public.airports to service_role;
grant all on public.airport_alternates to service_role;
