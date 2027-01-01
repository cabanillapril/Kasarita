-- Persist whether a study session follows Pomodoro focus and break cycles.
begin;

alter table public.study_sessions
    add column if not exists pomodoro boolean not null default false;

commit;
