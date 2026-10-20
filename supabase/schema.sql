-- =====================================================================
-- Team Tracker — Supabase schema
-- Run this once in the Supabase SQL editor (Dashboard → SQL → New query).
--
-- Who can do what:
--   * The Discord bot uses the service-role key and bypasses RLS.
--   * Anyone who logs into the dashboard with Discord AND is in the server
--     can read everything.
--   * Only members with a lead/admin Discord role can edit subsystems,
--     projects, assignments, and disciplines.
-- =====================================================================

create extension if not exists pgcrypto;

create type project_status as enum ('in_progress', 'completed', 'inactive');

-- ---------------------------------------------------------------------
-- Structure: subsystems → projects
-- ---------------------------------------------------------------------
create table subsystems (
  id              uuid primary key default gen_random_uuid(),
  name            text not null unique,
  discord_role_id text,                 -- filled in by the bot
  sort_order      int  not null default 0,
  created_at      timestamptz not null default now()
);

create table projects (
  id           uuid primary key default gen_random_uuid(),
  subsystem_id uuid not null references subsystems(id) on delete cascade,
  name         text not null,
  description  text,
  status       project_status not null default 'in_progress',
  sort_order   int not null default 0,
  created_at   timestamptz not null default now(),
  unique (subsystem_id, name)
);

-- ---------------------------------------------------------------------
-- People (synced from the Discord server by the bot)
-- ---------------------------------------------------------------------
create table members (
  discord_id   text primary key,
  username     text,
  display_name text,
  avatar_url   text,
  disciplines  text[] not null default '{}',
  is_lead      boolean not null default false,
  is_admin     boolean not null default false,
  in_guild     boolean not null default true,
  updated_at   timestamptz not null default now(),
  constraint disciplines_valid check (
    disciplines <@ array['mechanical','firmware','electrical',
                         'intelligent_systems','science','mission_controls']
  )
);

-- Direct subsystem membership (for subsystems without projects,
-- e.g. Drone or Non-Technical, or people who float across a subsystem).
create table subsystem_members (
  subsystem_id uuid not null references subsystems(id) on delete cascade,
  member_id    text not null references members(discord_id) on delete cascade,
  primary key (subsystem_id, member_id)
);

-- Project membership (a person can be on many projects).
create table project_members (
  project_id uuid not null references projects(id) on delete cascade,
  member_id  text not null references members(discord_id) on delete cascade,
  primary key (project_id, member_id)
);

-- ---------------------------------------------------------------------
-- Weekly check-ins
-- ---------------------------------------------------------------------
create table checkin_cycles (
  id                uuid primary key default gen_random_uuid(),
  opens_at          timestamptz not null,
  due_at            timestamptz not null unique,
  pinged_at         timestamptz,
  reminded_at       timestamptz,
  summarized_at     timestamptz,
  summary_requested boolean not null default false,
  created_at        timestamptz not null default now()
);

-- One update per member per project per week.
-- project_id is null for a "general" subsystem update (no specific project).
create table updates (
  id           uuid primary key default gen_random_uuid(),
  cycle_id     uuid not null references checkin_cycles(id) on delete cascade,
  member_id    text not null references members(discord_id) on delete cascade,
  subsystem_id uuid not null references subsystems(id) on delete cascade,
  project_id   uuid references projects(id) on delete cascade,
  progress     text not null,
  blockers     text,        -- blockers / conflicts / dependencies
  next_steps   text,
  is_late      boolean not null default false,
  submitted_at timestamptz not null default now(),
  unique nulls not distinct (cycle_id, member_id, subsystem_id, project_id)
);

-- Auto summaries. project_id null = whole-subsystem summary.
create table summaries (
  id           uuid primary key default gen_random_uuid(),
  cycle_id     uuid not null references checkin_cycles(id) on delete cascade,
  subsystem_id uuid not null references subsystems(id) on delete cascade,
  project_id   uuid references projects(id) on delete cascade,
  summary      text not null,
  generated_by text not null default 'rules',   -- 'rules' or 'llm'
  generated_at timestamptz not null default now(),
  unique nulls not distinct (cycle_id, subsystem_id, project_id)
);

create index on projects (subsystem_id);
create index on updates (cycle_id);
create index on summaries (cycle_id);

-- ---------------------------------------------------------------------
-- Who is expected to check in this week.
-- One row per (member, in-progress project). Members assigned directly to a
-- subsystem with no in-progress project there get one "general" row.
-- ---------------------------------------------------------------------
create view checkin_assignments with (security_invoker = true) as
select pm.member_id, p.subsystem_id, p.id as project_id
from project_members pm
join projects p on p.id = pm.project_id
join members  m on m.discord_id = pm.member_id
where p.status = 'in_progress' and m.in_guild
union
select sm.member_id, sm.subsystem_id, null::uuid as project_id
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
-- Auth helpers: map the Supabase (Discord OAuth) login to a member row.
-- ---------------------------------------------------------------------
create or replace function public.current_discord_id()
returns text language sql stable as $$
  select coalesce(
    auth.jwt() -> 'user_metadata' ->> 'provider_id',
    auth.jwt() -> 'user_metadata' ->> 'sub'
  )
$$;

create or replace function public.is_member()
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from members
    where discord_id = public.current_discord_id() and in_guild
  )
$$;

create or replace function public.is_lead()
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from members
    where discord_id = public.current_discord_id()
      and in_guild and (is_lead or is_admin)
  )
$$;

-- ---------------------------------------------------------------------
-- Row level security
-- ---------------------------------------------------------------------
alter table subsystems        enable row level security;
alter table projects          enable row level security;
alter table members           enable row level security;
alter table subsystem_members enable row level security;
alter table project_members   enable row level security;
alter table checkin_cycles    enable row level security;
alter table updates           enable row level security;
alter table summaries         enable row level security;

-- Read access for team members
create policy "members read" on subsystems        for select to authenticated using (public.is_member());
create policy "members read" on projects          for select to authenticated using (public.is_member());
create policy "members read" on members           for select to authenticated using (public.is_member());
create policy "members read" on subsystem_members for select to authenticated using (public.is_member());
create policy "members read" on project_members   for select to authenticated using (public.is_member());
create policy "members read" on checkin_cycles    for select to authenticated using (public.is_member());
create policy "members read" on updates           for select to authenticated using (public.is_member());
create policy "members read" on summaries         for select to authenticated using (public.is_member());

-- Leads/admins manage structure and assignments
create policy "leads insert" on subsystems for insert to authenticated with check (public.is_lead());
create policy "leads update" on subsystems for update to authenticated using (public.is_lead()) with check (public.is_lead());
create policy "leads delete" on subsystems for delete to authenticated using (public.is_lead());

create policy "leads insert" on projects for insert to authenticated with check (public.is_lead());
create policy "leads update" on projects for update to authenticated using (public.is_lead()) with check (public.is_lead());
create policy "leads delete" on projects for delete to authenticated using (public.is_lead());

create policy "leads insert" on subsystem_members for insert to authenticated with check (public.is_lead());
create policy "leads delete" on subsystem_members for delete to authenticated using (public.is_lead());

create policy "leads insert" on project_members for insert to authenticated with check (public.is_lead());
create policy "leads delete" on project_members for delete to authenticated using (public.is_lead());

-- Leads may edit disciplines only (lead/admin flags come from Discord roles via the bot)
revoke update on members from authenticated, anon;
grant  update (disciplines) on members to authenticated;
create policy "leads update disciplines" on members for update to authenticated
  using (public.is_lead()) with check (public.is_lead());

-- Leads may ask the bot to regenerate a summary
revoke update on checkin_cycles from authenticated, anon;
grant  update (summary_requested) on checkin_cycles to authenticated;
create policy "leads request summary" on checkin_cycles for update to authenticated
  using (public.is_lead()) with check (public.is_lead());

-- (updates and summaries are written only by the bot)

-- The discord_role_id column is managed by the bot; leads cannot change it.
revoke update on subsystems from authenticated, anon;
grant  update (name, sort_order) on subsystems to authenticated;

-- ---------------------------------------------------------------------
-- Seed data
-- ---------------------------------------------------------------------
insert into subsystems (name, sort_order) values
  ('Arm', 1), ('Drive', 2), ('Astrobiology', 3), ('Chassis', 4),
  ('Comms', 5), ('Autonomy', 6), ('Drone', 7), ('Non-Technical', 8);

insert into projects (subsystem_id, name, sort_order)
select s.id, p.name, p.ord
from (values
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
) as p(sub, name, ord)
join subsystems s on s.name = p.sub;
