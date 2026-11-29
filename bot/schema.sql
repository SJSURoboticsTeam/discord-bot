-- =====================================================================
-- Team Tracker — SQLite schema (ported from supabase/schema.sql)
-- The bot applies this automatically the first time it starts.
--
-- How Postgres types are represented:
--   uuid        → text, random v4 UUID by default
--   timestamptz → text, always UTC as YYYY-MM-DDTHH:MM:SS.ffffffZ
--                 (fixed width, so string order is time order)
--   boolean     → integer, 0 or 1
--   text[]      → text holding a JSON array
--   enum        → text with a check constraint
--
-- SQLite has no users or row-level security: anything that can open the
-- database file can read and write all of it.
--
-- Foreign keys (and their cascades) are only enforced on connections that run
-- `pragma foreign_keys = on`. The bot does; do the same in the sqlite3 shell.
-- Requires SQLite 3.37 or newer.
-- =====================================================================

begin;

-- ---------------------------------------------------------------------
-- Structure: subsystems → projects
-- ---------------------------------------------------------------------
create table subsystems (
  id              text primary key not null default (
                    lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
                      substr(hex(randomblob(2)), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) ||
                      substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))
                  ) check (length(id) = 36),
  name            text not null unique,
  discord_role_id text,                 -- filled in by the bot
  sort_order      int  not null default 0,
  created_at      text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                    check (created_at glob '????-??-??T??:??:??.??????Z')
) strict;

create table projects (
  id           text primary key not null default (
                 lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
                   substr(hex(randomblob(2)), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) ||
                   substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))
               ) check (length(id) = 36),
  subsystem_id text not null references subsystems(id) on delete cascade,
  name         text not null,
  description  text,
  status       text not null default 'in_progress'
                 check (status in ('in_progress', 'completed', 'inactive')),
  sort_order   int not null default 0,
  created_at   text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                 check (created_at glob '????-??-??T??:??:??.??????Z'),
  unique (subsystem_id, name)
) strict;

-- ---------------------------------------------------------------------
-- People (synced from the Discord server by the bot)
-- ---------------------------------------------------------------------
create table members (
  discord_id   text primary key not null,
  username     text,
  display_name text,
  avatar_url   text,
  disciplines  text not null default '[]'
                 check (json_valid(disciplines) and json_type(disciplines) = 'array'),
  is_lead      int not null default 0 check (is_lead in (0, 1)),
  is_admin     int not null default 0 check (is_admin in (0, 1)),
  in_guild     int not null default 1 check (in_guild in (0, 1)),
  updated_at   text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                 check (updated_at glob '????-??-??T??:??:??.??????Z')
) strict;

-- The disciplines_valid constraint. These are triggers because a SQLite check
-- constraint can't look at the individual elements of an array.
create trigger disciplines_valid_insert before insert on members
when exists (
  select 1 from json_each(new.disciplines)
  where value is null or value not in ('mechanical','firmware','electrical',
                                       'intelligent_systems','science','mission_controls')
)
begin
  select raise(abort, 'CHECK constraint failed: disciplines_valid');
end;

create trigger disciplines_valid_update before update of disciplines on members
when exists (
  select 1 from json_each(new.disciplines)
  where value is null or value not in ('mechanical','firmware','electrical',
                                       'intelligent_systems','science','mission_controls')
)
begin
  select raise(abort, 'CHECK constraint failed: disciplines_valid');
end;

-- Direct subsystem membership (for subsystems without projects,
-- e.g. Drone or Non-Technical, or people who float across a subsystem).
create table subsystem_members (
  subsystem_id text not null references subsystems(id) on delete cascade,
  member_id    text not null references members(discord_id) on delete cascade,
  primary key (subsystem_id, member_id)
) strict;

-- Project membership (a person can be on many projects).
create table project_members (
  project_id text not null references projects(id) on delete cascade,
  member_id  text not null references members(discord_id) on delete cascade,
  primary key (project_id, member_id)
) strict;

-- ---------------------------------------------------------------------
-- Weekly check-ins
-- ---------------------------------------------------------------------
create table checkin_cycles (
  id                text primary key not null default (
                      lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
                        substr(hex(randomblob(2)), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) ||
                        substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))
                    ) check (length(id) = 36),
  opens_at          text not null check (opens_at glob '????-??-??T??:??:??.??????Z'),
  due_at            text not null unique check (due_at glob '????-??-??T??:??:??.??????Z'),
  pinged_at         text check (pinged_at glob '????-??-??T??:??:??.??????Z'),
  reminded_at       text check (reminded_at glob '????-??-??T??:??:??.??????Z'),
  summarized_at     text check (summarized_at glob '????-??-??T??:??:??.??????Z'),
  summary_requested int not null default 0 check (summary_requested in (0, 1)),
  created_at        text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                      check (created_at glob '????-??-??T??:??:??.??????Z')
) strict;

-- One update per member per project per week.
-- project_id is null for a "general" subsystem update (no specific project).
create table updates (
  id           text primary key not null default (
                 lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
                   substr(hex(randomblob(2)), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) ||
                   substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))
               ) check (length(id) = 36),
  cycle_id     text not null references checkin_cycles(id) on delete cascade,
  member_id    text not null references members(discord_id) on delete cascade,
  subsystem_id text not null references subsystems(id) on delete cascade,
  project_id   text references projects(id) on delete cascade,
  progress     text not null,
  blockers     text,        -- blockers / conflicts / dependencies
  next_steps   text,
  is_late      int not null default 0 check (is_late in (0, 1)),
  submitted_at text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                 check (submitted_at glob '????-??-??T??:??:??.??????Z')
) strict;

-- "unique nulls not distinct": SQLite treats nulls as distinct, so map a null
-- project_id to '' (never a real id) inside the index.
create unique index updates_one_per_week
  on updates (cycle_id, member_id, subsystem_id, ifnull(project_id, ''));

-- Auto summaries. project_id null = whole-subsystem summary.
create table summaries (
  id           text primary key not null default (
                 lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
                   substr(hex(randomblob(2)), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) ||
                   substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))
               ) check (length(id) = 36),
  cycle_id     text not null references checkin_cycles(id) on delete cascade,
  subsystem_id text not null references subsystems(id) on delete cascade,
  project_id   text references projects(id) on delete cascade,
  summary      text not null,
  generated_by text not null default 'rules',   -- 'rules' or 'llm'
  generated_at text not null default (strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')
                 check (generated_at glob '????-??-??T??:??:??.??????Z')
) strict;

create unique index summaries_one_per_week
  on summaries (cycle_id, subsystem_id, ifnull(project_id, ''));

create index projects_subsystem_id_idx on projects (subsystem_id);
create index updates_cycle_id_idx on updates (cycle_id);
create index summaries_cycle_id_idx on summaries (cycle_id);

-- ---------------------------------------------------------------------
-- Who is expected to check in this week.
-- One row per (member, in-progress project). Members assigned directly to a
-- subsystem with no in-progress project there get one "general" row.
-- ---------------------------------------------------------------------
create view checkin_assignments as
select pm.member_id, p.subsystem_id, p.id as project_id
from project_members pm
join projects p on p.id = pm.project_id
join members  m on m.discord_id = pm.member_id
where p.status = 'in_progress' and m.in_guild
union
select sm.member_id, sm.subsystem_id, null as project_id
from subsystem_members sm
join members m on m.discord_id = sm.member_id
where m.in_guild
  and not exists (
    select 1
    from project_members pm
    join projects p on p.id = pm.project_id
    where pm.member_id = sm.member_id
      and p.subsystem_id = sm.subsystem_id
      and p.status = 'in_progress'
  );

-- ---------------------------------------------------------------------
-- Seed data
-- ---------------------------------------------------------------------
insert into subsystems (name, sort_order) values
  ('Arm', 1), ('Drive', 2), ('Astrobiology', 3), ('Chassis', 4),
  ('Comms', 5), ('Autonomy', 6), ('Drone', 7), ('Non-Technical', 8);

with p(sub, name, ord) as (
  values
  ('Arm',      'Base Arm', 1),
  ('Arm',      'End Effector', 2),
  ('Arm',      'Visual Servoing', 3),
  ('Drive',    'Drivetrain', 1),
  ('Drive',    'Autonomous Driving', 2),
  ('Chassis',  'LED Beacon', 1),
  ('Chassis',  'The Box™', 2),
  ('Chassis',  'Frame + Suspension', 3),
  ('Comms',    'PoE Electrical Board', 1),
  ('Comms',    'Undermount Camera', 2),
  ('Comms',    'Antenna Mount', 3),
  ('Comms',    'Base Station Antenna Rotation System', 4),
  ('Comms',    'Portable Communication Network', 5),
  ('Autonomy', 'Behavior Tree', 1),
  ('Autonomy', 'Object Detection / Gesture Recognition & Audio', 2),
  ('Autonomy', 'Camera Array', 3),
  ('Autonomy', 'Test Bench for Drive', 4)
)
insert into projects (subsystem_id, name, sort_order)
select s.id, p.name, p.ord
from p
join subsystems s on s.name = p.sub;

-- Schema version; the bot applies this file only while it is still 0.
pragma user_version = 1;

commit;
