create table if not exists public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    full_name text,
    created_at timestamptz not null default now()
);

create table if not exists public.chip_credentials (
    user_id uuid primary key references auth.users(id) on delete cascade,
    chip_uid text not null unique,
    created_at timestamptz not null default now(),
    last_used_at timestamptz
);

alter table public.chip_credentials
    add column if not exists chip_uid text;
alter table public.chip_credentials
    drop column if exists chip_hash;
create unique index if not exists chip_credentials_chip_uid_key
    on public.chip_credentials (chip_uid);

create table if not exists public.conversation_memory (
    id text primary key,
    user_id uuid references auth.users(id) on delete cascade,
    session_id text not null,
    role text not null,
    content text not null,
    created_at timestamptz not null
);

create table if not exists public.study_progress (
    user_id uuid primary key references auth.users(id) on delete cascade,
    progress jsonb not null default '{}'::jsonb,
    updated_at timestamptz not null default now()
);

alter table public.tasks add column if not exists user_id uuid references auth.users(id) on delete cascade;
alter table public.reminders add column if not exists user_id uuid references auth.users(id) on delete cascade;
alter table public.conversation_memory add column if not exists user_id uuid references auth.users(id) on delete cascade;

create table if not exists public.tasks (
    id text primary key,
    title text not null,
    subject text not null default 'General',
    due_date text,
    priority text not null default 'normal',
    status text not null default 'pending',
    created_at timestamptz not null
);

alter table public.tasks
    add column if not exists subject text not null default 'General';

create table if not exists public.reminders (
    id text primary key,
    title text not null,
    remind_at text,
    status text not null default 'pending',
    created_at timestamptz not null
);

alter table public.reminders
    add column if not exists status text not null default 'pending';

alter table public.tasks enable row level security;
alter table public.reminders enable row level security;
alter table public.profiles enable row level security;
alter table public.chip_credentials enable row level security;
alter table public.conversation_memory enable row level security;
alter table public.study_progress enable row level security;

drop policy if exists "users can read their profile" on public.profiles;
drop policy if exists "users can update their profile" on public.profiles;
drop policy if exists "users own tasks" on public.tasks;
drop policy if exists "users own reminders" on public.reminders;
drop policy if exists "users own memory" on public.conversation_memory;
drop policy if exists "users own progress" on public.study_progress;
create policy "users can read their profile" on public.profiles for select using (auth.uid() = id);
create policy "users can update their profile" on public.profiles for update using (auth.uid() = id);
create policy "users own tasks" on public.tasks for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own reminders" on public.reminders for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own memory" on public.conversation_memory for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own progress" on public.study_progress for all using (auth.uid() = user_id) with check (auth.uid() = user_id);