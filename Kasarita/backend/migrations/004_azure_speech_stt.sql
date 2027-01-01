begin;

do $$
declare
    constraint_name text;
begin
    for constraint_name in
        select conname
          from pg_constraint
         where conrelid = 'public.user_preferences'::regclass
           and contype = 'c'
           and pg_get_constraintdef(oid) like '%stt_model%'
    loop
        execute format(
            'alter table public.user_preferences drop constraint %I',
            constraint_name
        );
    end loop;
end $$;

alter table public.user_preferences
    add constraint user_preferences_stt_model_check
    check (stt_model in ('azure', 'sherpa', 'small.en', 'base.en'));

update public.user_preferences
   set stt_model = 'azure',
       updated_at = now()
 where stt_model = 'sherpa';

commit;
