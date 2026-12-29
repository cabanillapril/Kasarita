-- Kasarita study core: subjects -> tasks -> study sessions -> XP.
-- Run after supabase_schema.sql. Safe to run more than once. Back up first.
begin;

create table if not exists public.subjects (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references auth.users(id) on delete cascade,
    name text not null check (char_length(btrim(name)) between 1 and 60),
    archived_at timestamptz,               -- archive subjects, don't delete them
    created_at timestamptz not null default now(),
    unique (id, user_id)
);
create unique index if not exists subjects_user_name_key
    on public.subjects (user_id, lower(btrim(name)));

alter table public.tasks add column if not exists notes text not null default '';
alter table public.tasks add column if not exists subject_id uuid;
create unique index if not exists tasks_id_user_key on public.tasks (id, user_id);

-- Composite key: a task can only point to its owner's subject.
alter table public.tasks drop constraint if exists tasks_subject_fk;
alter table public.tasks add constraint tasks_subject_fk
    foreign key (subject_id, user_id) references public.subjects (id, user_id);

-- Keeps subject_id filled while the app still sends the subject as text.
create or replace function public.link_task_subject() returns trigger
language plpgsql security definer set search_path = '' as $$
declare wanted text := left(coalesce(nullif(btrim(new.subject), ''), 'General'), 60);
begin
    if new.user_id is null then return new; end if;
    if new.subject_id is null
       or (tg_op = 'UPDATE' and new.subject is distinct from old.subject
           and new.subject_id is not distinct from old.subject_id) then
        insert into public.subjects (user_id, name) values (new.user_id, wanted)
            on conflict do nothing;
        select id into new.subject_id from public.subjects
            where user_id = new.user_id and lower(btrim(name)) = lower(wanted);
    end if;
    return new;
end $$;
drop trigger if exists tasks_link_subject on public.tasks;
create trigger tasks_link_subject before insert or update on public.tasks
    for each row execute function public.link_task_subject();

-- Backfill existing tasks (the trigger does the linking).
update public.tasks set subject = subject where subject_id is null and user_id is not null;

create table if not exists public.study_sessions (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references auth.users(id) on delete cascade,
    subject_id uuid not null,
    task_id text,
    started_at timestamptz not null default now(),
    ended_at timestamptz,
    minutes integer check (minutes between 1 and 240),   -- active time, pauses excluded
    source text not null default 'web' check (source in ('web', 'voice', 'device')),
    check ((ended_at is null) = (minutes is null)),
    check (ended_at > started_at),
    check (minutes * 60 <= extract(epoch from (ended_at - started_at)) + 60),
    foreign key (subject_id, user_id) references public.subjects (id, user_id),
    foreign key (task_id, user_id) references public.tasks (id, user_id)
        on delete set null (task_id)
);
create unique index if not exists one_open_session_per_user
    on public.study_sessions (user_id) where ended_at is null;
create index if not exists study_sessions_user_time
    on public.study_sessions (user_id, started_at desc);

create table if not exists public.xp_events (
    id bigint generated always as identity primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    source_type text not null check (source_type in ('task', 'session')),
    source_id text not null,
    amount integer not null check (amount > 0),
    created_at timestamptz not null default now(),
    unique (user_id, source_type, source_id)     -- XP is paid once
);

create or replace function public.award_task_xp() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
    if new.user_id is not null and new.status = 'completed' then
        insert into public.xp_events (user_id, source_type, source_id, amount)
        values (new.user_id, 'task', new.id, 10) on conflict do nothing;
    end if;
    return new;
end $$;
drop trigger if exists tasks_award_xp on public.tasks;
create trigger tasks_award_xp after insert or update of status on public.tasks
    for each row execute function public.award_task_xp();

create or replace function public.award_session_xp() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
    if new.ended_at is not null then
        insert into public.xp_events (user_id, source_type, source_id, amount)
        values (new.user_id, 'session', new.id::text, 25 + new.minutes / 2)
        on conflict do nothing;
    end if;
    return new;
end $$;
drop trigger if exists sessions_award_xp on public.study_sessions;
create trigger sessions_award_xp after insert or update of ended_at on public.study_sessions
    for each row execute function public.award_session_xp();

alter table public.subjects enable row level security;
alter table public.study_sessions enable row level security;
alter table public.xp_events enable row level security;

drop policy if exists "users own subjects" on public.subjects;
create policy "users own subjects" on public.subjects for all
    using (auth.uid() = user_id) with check (auth.uid() = user_id);
-- Read only for users; only the backend writes these.
drop policy if exists "users read sessions" on public.study_sessions;
create policy "users read sessions" on public.study_sessions for select using (auth.uid() = user_id);
drop policy if exists "users read xp" on public.xp_events;
create policy "users read xp" on public.xp_events for select using (auth.uid() = user_id);

commit;
