-- Replace the temporary IATA-based airport schema.
-- The complete worldwide catalogue uses the OurAirports source ID.

-- Safe because both tables were verified to contain zero records.
drop table if exists public.airport_alternates;
drop table if exists public.airports;

create table public.airports (
    source_record_id bigint primary key,

    ident text not null unique,
    airport_type text not null,
    name text not null,

    latitude double precision not null
        check (latitude between -90 and 90),

    longitude double precision not null
        check (longitude between -180 and 180),

    elevation_ft integer,
    continent text,
    country_code text,
    iso_region text,
    municipality text,

    scheduled_service boolean not null,

    icao_code text,
    iata_code text,

    gps_code text,
    local_code text,

    home_link text,
    wikipedia_link text,
    keywords text,

    data_source text not null default 'OurAirports',
    imported_at timestamptz not null default now(),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (
        iata_code is null
        or iata_code ~ '^[A-Z]{3}$'
    ),

    check (
        icao_code is null
        or icao_code ~ '^[A-Z0-9]{4}$'
    ),

    check (
        country_code is null
        or country_code ~ '^[A-Z]{2}$'
    )
);

-- IATA is optional but must be unique when present.
create unique index airports_iata_unique_idx
on public.airports(iata_code)
where iata_code is not null;

create index airports_country_type_idx
on public.airports(country_code, airport_type);

create index airports_coordinates_idx
on public.airports(latitude, longitude);

create index airports_scheduled_service_idx
on public.airports(scheduled_service);

-- Alternate relationships reference the stable source ID,
-- not the optional IATA code.

create table public.airport_alternates (
    id uuid primary key default gen_random_uuid(),

    primary_airport_id bigint not null
        references public.airports(source_record_id)
        on delete cascade,

    alternate_airport_id bigint not null
        references public.airports(source_record_id)
        on delete cascade,

    distance_km numeric(8,2),

    discovery_method text not null
        check (
            discovery_method in ('manual', 'geographic', 'import')
        ),

    status text not null default 'pending'
        check (
            status in ('pending', 'approved', 'rejected')
        ),

    source text,
    notes text,

    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (primary_airport_id <> alternate_airport_id),
    check (distance_km is null or distance_km >= 0),

    unique(primary_airport_id, alternate_airport_id)
);

create index airport_alternates_primary_status_idx
on public.airport_alternates(primary_airport_id, status);

create index airport_alternates_alternate_idx
on public.airport_alternates(alternate_airport_id);

-- Restrict access to the service role.
alter table public.airports enable row level security;
alter table public.airport_alternates enable row level security;

revoke all on public.airports from anon, authenticated;
revoke all on public.airport_alternates from anon, authenticated;

grant all on public.airports to service_role;
grant all on public.airport_alternates to service_role;
