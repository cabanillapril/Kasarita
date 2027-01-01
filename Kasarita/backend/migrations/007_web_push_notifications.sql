-- Store browser push endpoints, account notification preferences, and delivery deduplication.
begin;

create table if not exists public.push_subscriptions (
    endpoint text primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    subscription jsonb not null,
    created_at timestamptz not null default now()
);

create table if not exists public.push_preferences (
    user_id uuid primary key references auth.users(id) on delete cascade,
    preferences jsonb not null default '{"enabled": true, "task": true, "reminder": true, "study": true, "reward": true}'::jsonb,
    updated_at timestamptz not null default now()
);

create table if not exists public.push_notification_deliveries (
    user_id uuid not null references auth.users(id) on delete cascade,
    notification_key text not null,
    created_at timestamptz not null default now(),
    primary key (user_id, notification_key)
);

alter table public.push_subscriptions enable row level security;
alter table public.push_preferences enable row level security;
alter table public.push_notification_deliveries enable row level security;

drop policy if exists "users own push subscriptions" on public.push_subscriptions;
drop policy if exists "users own push preferences" on public.push_preferences;
create policy "users own push subscriptions" on public.push_subscriptions
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own push preferences" on public.push_preferences
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

commit;
