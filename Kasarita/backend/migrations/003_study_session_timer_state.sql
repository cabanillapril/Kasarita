-- Migration 003: persist timer targets and paused time so a session can resume after refresh.
begin;

alter table public.study_sessions
    add column if not exists duration_minutes integer not null default 25
        check (duration_minutes between 1 and 240);
alter table public.study_sessions
    add column if not exists paused_at timestamptz;
alter table public.study_sessions
    add column if not exists paused_seconds integer not null default 0
        check (paused_seconds >= 0);

create or replace function public.sync_subject_name_to_tasks() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
    update public.tasks
       set subject = new.name
     where subject_id = new.id
       and user_id = new.user_id;
    return new;
end $$;

drop trigger if exists subjects_sync_task_names on public.subjects;
create trigger subjects_sync_task_names
after update of name on public.subjects
for each row execute function public.sync_subject_name_to_tasks();

commit;
