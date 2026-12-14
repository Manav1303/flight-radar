create extension if not exists pgcrypto;

-- Routes monitored by Flight Radar.
create table if not exists public.flight_routes (
    id uuid primary key default gen_random_uuid(),
    origin_code text not null check (origin_code ~ '^[A-Z]{3}$'),
    destination_code text not null check (destination_code ~ '^[A-Z]{3}$'),
    active boolean not null default true,
    cabin text not null default 'ECONOMY',
    trip_type text not null default 'ROUND_TRIP'
        check (trip_type in ('ROUND_TRIP', 'ONE_WAY')),
    date_start date not null,
    date_end date not null,
    min_trip_days integer not null default 7,
    max_trip_days integer not null default 30,
    passengers integer not null default 1,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (date_end >= date_start),
    check (min_trip_days >= 1),
    check (max_trip_days >= min_trip_days),
    check (passengers >= 1)
);

create index if not exists flight_routes_active_idx
on public.flight_routes(active, origin_code, destination_code);


-- Records every scan execution.
create table if not exists public.scan_runs (
    id uuid primary key default gen_random_uuid(),
    started_at timestamptz not null default now(),
    finished_at timestamptz,
    status text not null default 'running'
        check (status in ('running', 'completed', 'failed')),
    routes_checked integer not null default 0,
    searches_performed integer not null default 0,
    fares_found integer not null default 0,
    error_message text,
    metadata jsonb not null default '{}'::jsonb,

    check (routes_checked >= 0),
    check (searches_performed >= 0),
    check (fares_found >= 0)
);

create index if not exists scan_runs_started_at_idx
on public.scan_runs(started_at desc);


-- Tracks provider request consumption.
create table if not exists public.provider_usage (
    id uuid primary key default gen_random_uuid(),
    provider text not null,
    endpoint text not null,
    period_start date not null,
    period_end date not null,
    request_count bigint not null default 0,
    request_limit integer,
    estimated_cost numeric(14,4) not null default 0,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),

    check (period_end >= period_start),
    check (request_count >= 0),
    check (request_limit is null or request_limit >= 0),
    check (estimated_cost >= 0),

    unique(provider, endpoint, period_start)
);


-- Stores each observed fare independently.
-- Repeated observations are intentional for price history.
create table if not exists public.fare_observations (
    id uuid primary key default gen_random_uuid(),
    scan_id uuid references public.scan_runs(id) on delete set null,
    route_id uuid references public.flight_routes(id) on delete set null,
    provider text not null,
    provider_offer_id text,
    origin_code text not null,
    destination_code text not null,
    departure_date date not null,
    return_date date,
    cabin text not null default 'ECONOMY',
    passengers integer not null default 1,
    total_price numeric(14,2) not null,
    currency char(3) not null,
    booking_url text,
    observed_at timestamptz not null default now(),
    raw_payload jsonb not null default '{}'::jsonb,

    check (total_price > 0),
    check (passengers >= 1),
    check (origin_code ~ '^[A-Z]{3}$'),
    check (destination_code ~ '^[A-Z]{3}$'),
    check (currency ~ '^[A-Z]{3}$')
);

create index if not exists fare_observations_route_date_idx
on public.fare_observations(route_id, departure_date, observed_at desc);

create index if not exists fare_observations_price_idx
on public.fare_observations(total_price, currency, observed_at desc);

create index if not exists fare_observations_observed_at_idx
on public.fare_observations(observed_at desc);


-- Atomically reserves one request.
-- NULL request_limit means unlimited.
-- A limit of zero means no requests are allowed.
create or replace function public.consume_provider_quota(
    p_provider text,
    p_endpoint text,
    p_period_start date,
    p_period_end date,
    p_request_limit integer default null,
    p_estimated_cost numeric default 0
)
returns boolean
language plpgsql
set search_path = public
as $$
declare
    v_allowed boolean := false;
begin
    if coalesce(trim(p_provider), '') = '' then
        raise exception 'Provider cannot be empty';
    end if;

    if coalesce(trim(p_endpoint), '') = '' then
        raise exception 'Endpoint cannot be empty';
    end if;

    if p_period_start is null
       or p_period_end is null
       or p_period_end < p_period_start then
        raise exception 'Invalid quota period';
    end if;

    if p_request_limit is not null and p_request_limit < 0 then
        raise exception 'Request limit cannot be negative';
    end if;

    if p_estimated_cost is null or p_estimated_cost < 0 then
        raise exception 'Estimated cost cannot be negative';
    end if;

    insert into public.provider_usage (
        provider,
        endpoint,
        period_start,
        period_end,
        request_count,
        request_limit,
        estimated_cost
    )
    values (
        p_provider,
        p_endpoint,
        p_period_start,
        p_period_end,
        0,
        p_request_limit,
        0
    )
    on conflict (provider, endpoint, period_start)
    do update set
        period_end = excluded.period_end,
        request_limit = excluded.request_limit,
        updated_at = now();

    update public.provider_usage
    set
        request_count = request_count + 1,
        estimated_cost = estimated_cost + p_estimated_cost,
        updated_at = now()
    where provider = p_provider
      and endpoint = p_endpoint
      and period_start = p_period_start
      and (
          request_limit is null
          or request_count < request_limit
      )
    returning true into v_allowed;

    return coalesce(v_allowed, false);
end;
$$;

revoke all on function public.consume_provider_quota(
    text, text, date, date, integer, numeric
) from public;

grant execute on function public.consume_provider_quota(
    text, text, date, date, integer, numeric
) to service_role;


-- Keep application tables inaccessible to ordinary client roles.
alter table public.flight_routes enable row level security;
alter table public.scan_runs enable row level security;
alter table public.provider_usage enable row level security;
alter table public.fare_observations enable row level security;

revoke all on public.flight_routes from anon, authenticated;
revoke all on public.scan_runs from anon, authenticated;
revoke all on public.provider_usage from anon, authenticated;
revoke all on public.fare_observations from anon, authenticated;

grant all on public.flight_routes to service_role;
grant all on public.scan_runs to service_role;
grant all on public.provider_usage to service_role;
grant all on public.fare_observations to service_role;
