-- Track formatted, dry-run, skipped, and sent deal alerts for
-- deduplication and delivery auditing.

create table if not exists public.alert_notifications (
    id uuid primary key default gen_random_uuid(),
    scan_id uuid references public.scan_runs(id) on delete set null,
    dedup_key text not null,
    channel text not null default 'telegram'
        check (channel in ('telegram')),
    origin_code text not null check (origin_code ~ '^[A-Z]{3}$'),
    destination_code text not null check (destination_code ~ '^[A-Z]{3}$'),
    departure_date date not null,
    return_date date,
    deal_tier text not null,
    total_price numeric(14,2) not null check (total_price > 0),
    currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
    converted_amount numeric(14,2),
    converted_currency char(3)
        check (converted_currency is null or converted_currency ~ '^[A-Z]{3}$'),
    provider text not null,
    booking_url text,
    status text not null
        check (status in ('dry_run', 'sent', 'failed', 'skipped')),
    message_text text not null,
    provider_message_id text,
    error_message text,
    created_at timestamptz not null default now(),
    sent_at timestamptz
);

create index if not exists alert_notifications_dedup_status_idx
on public.alert_notifications(dedup_key, status, created_at desc);

create index if not exists alert_notifications_scan_idx
on public.alert_notifications(scan_id);

-- Restrict access to the service role.
alter table public.alert_notifications enable row level security;

revoke all on public.alert_notifications from anon, authenticated;
grant all on public.alert_notifications to service_role;
