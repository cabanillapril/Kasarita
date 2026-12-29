-- Migration 002: make XP awards user-scoped, source-idempotent, and server-owned.
begin;

alter table public.xp_events
    drop constraint if exists xp_events_amount_check;
alter table public.xp_events
    add constraint xp_events_amount_nonnegative check (amount >= 0);
alter table public.xp_events
    drop constraint if exists xp_events_source_type_check;
alter table public.xp_events
    add constraint xp_events_source_type_check
        check (source_type in ('task', 'session', 'quest', 'achievement', 'legacy'));

create table if not exists public.gamification_state (
    user_id uuid primary key references auth.users(id) on delete cascade,
    streak integer not null default 0 check (streak >= 0),
    last_study_date date,
    achievements jsonb not null default '[]'::jsonb
        check (jsonb_typeof(achievements) = 'array'),
    quests jsonb not null default '[]'::jsonb
        check (jsonb_typeof(quests) = 'array'),
    updated_at timestamptz not null default now()
);

alter table public.gamification_state enable row level security;
drop policy if exists "users read own gamification state" on public.gamification_state;
create policy "users read own gamification state"
    on public.gamification_state for select
    using (auth.uid() = user_id);

create table if not exists public.app_schema_migrations (
    migration_id text primary key,
    applied_at timestamptz not null default now()
);

do $migration$
begin
    if not exists (
        select 1 from public.app_schema_migrations
         where migration_id = '002_xp_sources'
    ) then
        -- Preserve the existing achievement and streak display while resetting
        -- quests to their new server-controlled daily/weekly periods.
        insert into public.gamification_state
            (user_id, streak, last_study_date, achievements, quests)
        select
            progress.user_id,
            greatest(
                0,
                case
                    when coalesce(progress.progress ->> 'streak', '') ~ '^\d+$'
                    then (progress.progress ->> 'streak')::integer
                    else 0
                end
            ),
            case
                when progress.progress ->> 'lastStudyDate' ~ '^\d{4}-\d{2}-\d{2}$'
                then (progress.progress ->> 'lastStudyDate')::date
                else null
            end,
            case
                when jsonb_typeof(progress.progress -> 'achievements') = 'array'
                then progress.progress -> 'achievements'
                else '[]'::jsonb
            end,
            '[]'::jsonb
        from public.study_progress as progress
        on conflict (user_id) do nothing;

        -- progress.xp already includes historical task, session, quest, and
        -- achievement rewards. Keep zero-value claims to prevent replay.
        update public.xp_events
           set amount = 0
         where source_type in ('task', 'session', 'quest', 'achievement');

        insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
        select tasks.user_id, 'task', tasks.id, 0, coalesce(tasks.created_at, now())
        from public.tasks as tasks
        where tasks.user_id is not null
          and tasks.status = 'completed'
        on conflict (user_id, source_type, source_id) do nothing;

        insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
        select sessions.user_id, 'session', sessions.id::text, 0, coalesce(sessions.ended_at, now())
        from public.study_sessions as sessions
        where sessions.ended_at is not null
        on conflict (user_id, source_type, source_id) do nothing;

        insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
        select
            state.user_id,
            'achievement',
            achievement ->> 'id',
            0,
            now()
        from public.gamification_state as state
        cross join lateral jsonb_array_elements(state.achievements) as achievement
        where coalesce((achievement ->> 'unlocked')::boolean, false)
          and nullif(achievement ->> 'id', '') is not null
        on conflict (user_id, source_type, source_id) do nothing;

        insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
        select
            progress.user_id,
            'legacy',
            'v1',
            (progress.progress ->> 'xp')::integer,
            now()
        from public.study_progress as progress
        where coalesce(progress.progress ->> 'xp', '') ~ '^\d+$'
          and (progress.progress ->> 'xp')::integer > 0
        on conflict (user_id, source_type, source_id) do nothing;

        insert into public.app_schema_migrations (migration_id, applied_at)
        values ('002_xp_sources', now());
    end if;
end
$migration$;

create index if not exists xp_events_user_created_at
    on public.xp_events (user_id, created_at desc);

create or replace function public.award_task_xp() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
    manila_day_start timestamptz;
    earned_today integer;
    award_amount integer;
begin
    if new.user_id is null or new.status <> 'completed' then
        return new;
    end if;

    perform pg_advisory_xact_lock(hashtext(new.user_id::text));
    if exists (
        select 1 from public.xp_events
         where user_id = new.user_id
           and source_type = 'task'
           and source_id = new.id
    ) then
        return new;
    end if;

    manila_day_start :=
        date_trunc('day', clock_timestamp() at time zone 'Asia/Manila')
        at time zone 'Asia/Manila';
    select coalesce(sum(amount), 0)::integer
      into earned_today
      from public.xp_events
     where user_id = new.user_id
       and source_type = 'task'
       and created_at >= manila_day_start;

    award_amount := least(10, greatest(0, 150 - earned_today));
    insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
    values (new.user_id, 'task', new.id, award_amount, clock_timestamp())
    on conflict (user_id, source_type, source_id) do nothing;
    return new;
end $$;

create or replace function public.award_session_xp() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
    active_seconds integer;
    award_amount integer;
begin
    if new.ended_at is null or old.ended_at is not null then
        return new;
    end if;

    active_seconds :=
        least(
            new.minutes * 60,
            greatest(0, floor(extract(epoch from (new.ended_at - new.started_at)))::integer
            - coalesce(nullif(to_jsonb(new) ->> 'paused_seconds', '')::integer, 0))
        );
    if active_seconds >= 600 then
        award_amount := 25 + floor(new.minutes / 2.0)::integer;
    else
        award_amount := 0;
    end if;

    insert into public.xp_events (user_id, source_type, source_id, amount, created_at)
    values (new.user_id, 'session', new.id::text, award_amount, new.ended_at)
    on conflict (user_id, source_type, source_id) do nothing;
    return new;
end $$;

drop trigger if exists tasks_award_xp on public.tasks;
create trigger tasks_award_xp
after insert or update of status on public.tasks
for each row execute function public.award_task_xp();

drop trigger if exists sessions_award_xp on public.study_sessions;
create trigger sessions_award_xp
after update of ended_at on public.study_sessions
for each row execute function public.award_session_xp();

commit;
