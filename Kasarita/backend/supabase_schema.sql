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

create table if not exists public.voice_notes (
    id text primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    transcript text not null,
    created_at timestamptz not null default now()
);

create table if not exists public.user_preferences (
    user_id uuid primary key references auth.users(id) on delete cascade,
    speaker_volume integer not null default 100 check (speaker_volume between 0 and 100),
    tts_voice text not null default 'en_US-hfc_female-medium.onnx',
    tts_rate text not null default 'normal'
        check (tts_rate in ('slow', 'normal', 'fast')),
    stt_provider text not null default 'local',
    stt_model text not null default 'base.en'
        check (stt_model in ('azure', 'small.en', 'base.en')),
    updated_at timestamptz not null default now()
);

alter table public.user_preferences
    add column if not exists tts_voice text not null default 'en_US-hfc_female-medium.onnx';
alter table public.user_preferences
    add column if not exists tts_rate text not null default 'normal'
        check (tts_rate in ('slow', 'normal', 'fast'));
alter table public.user_preferences
    add column if not exists stt_provider text not null default 'local';
alter table public.user_preferences
    add column if not exists stt_model text not null default 'base.en'
        check (stt_model in ('azure', 'small.en', 'base.en'));
alter table public.user_preferences
    alter column stt_model set default 'base.en';

create table if not exists public.tasks (
    id text primary key,
    title text not null,
    subject text not null default 'General',
    due_date text,
    priority text not null default 'medium'
        check (priority in ('low', 'medium', 'high')),
    status text not null default 'pending',
    created_at timestamptz not null,
    completed_on text
);

create table if not exists public.reminders (
    id text primary key,
    title text not null,
    remind_at text,
    status text not null default 'pending',
    created_at timestamptz not null
);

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

alter table public.tasks add column if not exists user_id uuid references auth.users(id) on delete cascade;
alter table public.reminders add column if not exists user_id uuid references auth.users(id) on delete cascade;
alter table public.conversation_memory add column if not exists user_id uuid references auth.users(id) on delete cascade;

alter table public.tasks
    add column if not exists subject text not null default 'General';
alter table public.tasks
    add column if not exists completed_on text;

update public.tasks
set priority = 'medium'
where lower(btrim(coalesce(priority, ''))) not in ('low', 'medium', 'high');

alter table public.tasks
    alter column priority set default 'medium';
alter table public.tasks
    drop constraint if exists tasks_priority_check;
alter table public.tasks
    add constraint tasks_priority_check
    check (priority in ('low', 'medium', 'high'));

alter table public.reminders
    add column if not exists status text not null default 'pending';

alter table public.tasks enable row level security;
alter table public.reminders enable row level security;
alter table public.profiles enable row level security;
alter table public.chip_credentials enable row level security;
alter table public.conversation_memory enable row level security;
alter table public.study_progress enable row level security;
alter table public.user_preferences enable row level security;
alter table public.voice_notes enable row level security;
alter table public.push_subscriptions enable row level security;
alter table public.push_preferences enable row level security;
alter table public.push_notification_deliveries enable row level security;

drop policy if exists "users can read their profile" on public.profiles;
drop policy if exists "users can update their profile" on public.profiles;
drop policy if exists "users own tasks" on public.tasks;
drop policy if exists "users own reminders" on public.reminders;
drop policy if exists "users own memory" on public.conversation_memory;
drop policy if exists "users own progress" on public.study_progress;
drop policy if exists "users own preferences" on public.user_preferences;
drop policy if exists "users own voice notes" on public.voice_notes;
drop policy if exists "users own push subscriptions" on public.push_subscriptions;
drop policy if exists "users own push preferences" on public.push_preferences;
create policy "users can read their profile" on public.profiles for select using (auth.uid() = id);
create policy "users can update their profile" on public.profiles for update using (auth.uid() = id);
create policy "users own tasks" on public.tasks for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own reminders" on public.reminders for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own memory" on public.conversation_memory for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own progress" on public.study_progress for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own preferences" on public.user_preferences for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own voice notes" on public.voice_notes for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own push subscriptions" on public.push_subscriptions for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "users own push preferences" on public.push_preferences for all using (auth.uid() = user_id) with check (auth.uid() = user_id);