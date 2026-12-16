-- User route subscriptions and notification preferences.

create table if not exists public.user_subscriptions (
    id uuid primary key default gen_random_uuid(),
    subscriber_name text not null,
    channel text not null default 'telegram'
        check (channel in ('telegram')),
    destination_chat_id text,
    origin_code text check (origin_code is null or origin_code ~ '^[A-Z]{3}$'),
    destination_code text check (destination_code is null or destination_code ~ '^[A-Z]{3}$'),
    region_preset text,
    max_price_inr numeric(14,2) check (max_price_inr is null or max_price_inr > 0),
    preferred_cabin text not null default 'ECONOMY'
        check (preferred_cabin in ('ECONOMY', 'PREMIUM_ECONOMY', 'BUSINESS', 'FIRST')),
    max_stops integer check (max_stops is null or max_stops >= 0),
    active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists user_subscriptions_active_idx
on public.user_subscriptions(active, origin_code, destination_code);

alter table public.user_subscriptions enable row level security;

revoke all on public.user_subscriptions from anon, authenticated;
grant all on public.user_subscriptions to service_role;
