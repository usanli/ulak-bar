CREATE TABLE users (id int);

create or replace view active_users as select 1;

Create Unique Index idx_users on users (id);

CREATE TABLE IF NOT EXISTS public.audit (id int);

CREATE FUNCTION add_one(x int) RETURNS int AS $$ SELECT x + 1 $$ LANGUAGE sql;

CREATE PROCEDURE cleanup() AS $$ $$;

-- create table commented (id int);
