-- ============================================================================
-- skill-base — Complete Supabase Free-Tier Sharing & Guardrails Schema + RLS
-- ============================================================================
-- Single idempotent migration covering:
--   1. Three canonical visibility levels enforced at the database layer:
--      - private : visible ONLY to the owning user (auth.uid() = owner_id)
--      - public  : visible to anyone on the owner's public profile & share links
--      - group   : visible ONLY to the owner and members of linked invite-only groups
--   2. Quality-filtering columns (`curator_verified`, `ymyl_flagged`) on `skills`,
--      protected by `public.is_curator()`, a BEFORE INSERT/UPDATE trigger guard
--      (`guard_curator_verified`), and curator-only RLS so regular users cannot
--      self-verify.
--   3. Lightweight human moderation (`public.skill_reports`) with strict RLS so
--      authenticated users can submit/view their own reports while curators and
--      `service_role` can review and update report status.
--
-- Apply in the Supabase SQL Editor (PostgreSQL 15+ with pgcrypto enabled).
-- ============================================================================

create extension if not exists pgcrypto;

-- ----------------------------------------------------------------------------
-- 1. Tables
-- ----------------------------------------------------------------------------

create table if not exists public.profiles (
    id uuid primary key references auth.users (id) on delete cascade,
    username text not null unique
        check (username ~ '^[a-z0-9][a-z0-9_-]{1,38}[a-z0-9]$'),
    display_name text not null default '',
    bio text not null default '',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.skills (
    id uuid primary key default gen_random_uuid(),
    owner_id uuid not null references auth.users (id) on delete cascade,
    slug text not null
        check (slug ~ '^[a-z0-9][a-z0-9-]{0,63}$'),
    category text not null,
    title text not null,
    description text not null default '',
    skill_markdown text not null,
    metadata jsonb not null default '{}'::jsonb,
    visibility text not null default 'private'
        check (visibility in ('private', 'public', 'group')),
    curator_verified boolean not null default false,
    ymyl_flagged boolean not null default false,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint skills_owner_slug_unique unique (owner_id, slug)
);

-- Idempotent upgrade guard if public.skills already existed prior to guardrails
alter table public.skills
    add column if not exists curator_verified boolean not null default false,
    add column if not exists ymyl_flagged boolean not null default false;

create table if not exists public.groups (
    id uuid primary key default gen_random_uuid(),
    name text not null check (char_length(trim(name)) >= 2),
    slug text not null unique
        check (slug ~ '^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$'),
    description text not null default '',
    owner_id uuid not null references auth.users (id) on delete cascade,
    invite_code text not null unique default encode(gen_random_bytes(8), 'hex'),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.group_members (
    group_id uuid not null references public.groups (id) on delete cascade,
    user_id uuid not null references auth.users (id) on delete cascade,
    role text not null default 'member'
        check (role in ('owner', 'admin', 'member')),
    invited_by uuid references auth.users (id) on delete set null,
    joined_at timestamptz not null default now(),
    primary key (group_id, user_id)
);

create table if not exists public.group_skills (
    group_id uuid not null references public.groups (id) on delete cascade,
    skill_id uuid not null references public.skills (id) on delete cascade,
    shared_by uuid not null references auth.users (id) on delete cascade,
    shared_at timestamptz not null default now(),
    primary key (group_id, skill_id)
);

create table if not exists public.skill_reports (
    id uuid primary key default gen_random_uuid(),
    skill_id uuid not null references public.skills (id) on delete cascade,
    reporter_id uuid not null references auth.users (id) on delete cascade,
    reason text not null
        check (reason in ('inaccurate', 'unsafe_or_ymyl', 'spam_or_duplicate', 'broken_steps', 'other')),
    details text default ''
        check (char_length(coalesce(details, '')) <= 2000),
    status text not null default 'open'
        check (status in ('open', 'reviewing', 'resolved', 'dismissed')),
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 2. Indexes
-- ----------------------------------------------------------------------------

create index if not exists idx_skills_owner_id on public.skills (owner_id);
create index if not exists idx_skills_visibility_category on public.skills (visibility, category);
create index if not exists idx_skills_curator_verified
    on public.skills (curator_verified)
    where curator_verified = true;
create index if not exists idx_skills_ymyl_flagged
    on public.skills (ymyl_flagged)
    where ymyl_flagged = true;
create index if not exists idx_groups_owner_id on public.groups (owner_id);
create index if not exists idx_group_members_user_id on public.group_members (user_id);
create index if not exists idx_group_skills_skill_id on public.group_skills (skill_id);
create index if not exists idx_group_skills_group_id on public.group_skills (group_id);
create index if not exists idx_skill_reports_skill_id on public.skill_reports (skill_id);
create index if not exists idx_skill_reports_reporter_id on public.skill_reports (reporter_id);
create index if not exists idx_skill_reports_status_created on public.skill_reports (status, created_at desc);

-- ----------------------------------------------------------------------------
-- 3. Triggers & Helper Functions
-- ----------------------------------------------------------------------------

create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists trg_profiles_updated_at on public.profiles;
create trigger trg_profiles_updated_at
    before update on public.profiles
    for each row execute function public.set_updated_at();

drop trigger if exists trg_skills_updated_at on public.skills;
create trigger trg_skills_updated_at
    before update on public.skills
    for each row execute function public.set_updated_at();

drop trigger if exists trg_groups_updated_at on public.groups;
create trigger trg_groups_updated_at
    before update on public.groups
    for each row execute function public.set_updated_at();

-- Curator privilege check: trusts only server-controlled JWT app_metadata claims
-- (never user_metadata), Supabase service_role, or database admin roles.
create or replace function public.is_curator()
returns boolean
language sql
stable
security definer
set search_path = public, auth
as $$
    select
        current_user in ('postgres', 'supabase_admin')
        or coalesce(auth.role() = 'service_role', false)
        or coalesce((auth.jwt() -> 'app_metadata' ->> 'role') = 'curator', false)
        or coalesce((auth.jwt() -> 'app_metadata' ->> 'is_curator')::boolean, false);
$$;

revoke all on function public.is_curator() from public;
grant execute on function public.is_curator() to authenticated, service_role;

-- Trigger guard preventing regular users from self-setting or tampering with curator_verified
create or replace function public.guard_curator_verified()
returns trigger
language plpgsql
security definer
set search_path = public, auth
as $$
begin
    if tg_op = 'INSERT' then
        if new.curator_verified is true and not public.is_curator() then
            raise exception 'Only curators or service_role may set curator_verified = true.'
                using errcode = '42501';
        end if;
    elsif tg_op = 'UPDATE' then
        if new.curator_verified is distinct from old.curator_verified
           and not public.is_curator() then
            raise exception 'Only curators or service_role may modify curator_verified.'
                using errcode = '42501';
        end if;
    end if;

    return new;
end;
$$;

drop trigger if exists trg_skills_guard_curator_verified on public.skills;
create trigger trg_skills_guard_curator_verified
    before insert or update on public.skills
    for each row execute function public.guard_curator_verified();

-- Automatically add group creator as owner in group_members
create or replace function public.handle_new_group()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
    insert into public.group_members (group_id, user_id, role, invited_by)
    values (new.id, new.owner_id, 'owner', new.owner_id)
    on conflict (group_id, user_id) do nothing;
    return new;
end;
$$;

drop trigger if exists trg_groups_add_owner on public.groups;
create trigger trg_groups_add_owner
    after insert on public.groups
    for each row execute function public.handle_new_group();

-- Automatically provision a default profile when a new Supabase Auth user signs up
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
declare
    base_name text;
    candidate text;
begin
    base_name := lower(regexp_replace(split_part(coalesce(new.email, 'user'), '@', 1), '[^a-z0-9_-]+', '-', 'g'));
    base_name := trim(both '-_' from base_name);
    if char_length(base_name) < 2 then
        base_name := 'user';
    end if;
    candidate := left(base_name, 28) || '-' || left(replace(new.id::text, '-', ''), 8);
    insert into public.profiles (id, username, display_name)
    values (new.id, candidate, coalesce(new.raw_user_meta_data ->> 'display_name', base_name))
    on conflict (id) do nothing;
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function public.handle_new_user();

-- SECURITY DEFINER helpers avoid recursive RLS lookups between groups and group_members
create or replace function public.is_group_member(target_group_id uuid, target_user_id uuid default auth.uid())
returns boolean
language sql
stable
security definer
set search_path = public
as $$
    select exists (
        select 1
        from public.group_members gm
        where gm.group_id = target_group_id
          and gm.user_id = target_user_id
    );
$$;

create or replace function public.is_group_admin(target_group_id uuid, target_user_id uuid default auth.uid())
returns boolean
language sql
stable
security definer
set search_path = public
as $$
    select exists (
        select 1
        from public.group_members gm
        where gm.group_id = target_group_id
          and gm.user_id = target_user_id
          and gm.role in ('owner', 'admin')
    );
$$;

-- Join an invite-only group using its secret invite_code without exposing groups publicly
create or replace function public.join_group_by_invite(code text)
returns uuid
language plpgsql
security definer
set search_path = public
as $$
declare
    matched_group_id uuid;
    caller_id uuid := auth.uid();
begin
    if caller_id is null then
        raise exception 'Authentication required to join a group';
    end if;

    select g.id into matched_group_id
    from public.groups g
    where g.invite_code = trim(code);

    if matched_group_id is null then
        raise exception 'Invalid invite code';
    end if;

    insert into public.group_members (group_id, user_id, role)
    values (matched_group_id, caller_id, 'member')
    on conflict (group_id, user_id) do nothing;

    return matched_group_id;
end;
$$;

revoke all on function public.join_group_by_invite(text) from public;
grant execute on function public.join_group_by_invite(text) to authenticated;

-- ----------------------------------------------------------------------------
-- 4. Row-Level Security (RLS)
-- ----------------------------------------------------------------------------

alter table public.profiles enable row level security;
alter table public.skills enable row level security;
alter table public.groups enable row level security;
alter table public.group_members enable row level security;
alter table public.group_skills enable row level security;
alter table public.skill_reports enable row level security;

-- ---- profiles policies ----
drop policy if exists "profiles_select_public" on public.profiles;
create policy "profiles_select_public"
    on public.profiles
    for select
    using (true);

drop policy if exists "profiles_insert_own" on public.profiles;
create policy "profiles_insert_own"
    on public.profiles
    for insert
    to authenticated
    with check (auth.uid() = id);

drop policy if exists "profiles_update_own" on public.profiles;
create policy "profiles_update_own"
    on public.profiles
    for update
    to authenticated
    using (auth.uid() = id)
    with check (auth.uid() = id);

drop policy if exists "profiles_delete_own" on public.profiles;
create policy "profiles_delete_own"
    on public.profiles
    for delete
    to authenticated
    using (auth.uid() = id);

-- ---- skills policies ----
-- Enforces private (owner only), public (everyone), and group (owner or member of linked group)
drop policy if exists "skills_select_visibility" on public.skills;
create policy "skills_select_visibility"
    on public.skills
    for select
    using (
        visibility = 'public'
        or owner_id = auth.uid()
        or (
            visibility = 'group'
            and auth.uid() is not null
            and exists (
                select 1
                from public.group_skills gs
                where gs.skill_id = skills.id
                  and public.is_group_member(gs.group_id, auth.uid())
            )
        )
    );

drop policy if exists "skills_insert_own" on public.skills;
create policy "skills_insert_own"
    on public.skills
    for insert
    to authenticated
    with check (auth.uid() = owner_id);

drop policy if exists "skills_update_own" on public.skills;
create policy "skills_update_own"
    on public.skills
    for update
    to authenticated
    using (auth.uid() = owner_id)
    with check (auth.uid() = owner_id);

-- Curators can moderate rows (e.g. toggle curator_verified / ymyl_flagged); trigger blocks non-curators
drop policy if exists "skills_curator_update" on public.skills;
create policy "skills_curator_update"
    on public.skills
    for update
    to authenticated
    using (public.is_curator())
    with check (public.is_curator());

drop policy if exists "skills_delete_own" on public.skills;
create policy "skills_delete_own"
    on public.skills
    for delete
    to authenticated
    using (auth.uid() = owner_id);

-- ---- groups policies ----
drop policy if exists "groups_select_members" on public.groups;
create policy "groups_select_members"
    on public.groups
    for select
    to authenticated
    using (
        owner_id = auth.uid()
        or public.is_group_member(id, auth.uid())
    );

drop policy if exists "groups_insert_authenticated" on public.groups;
create policy "groups_insert_authenticated"
    on public.groups
    for insert
    to authenticated
    with check (auth.uid() = owner_id);

drop policy if exists "groups_update_admin" on public.groups;
create policy "groups_update_admin"
    on public.groups
    for update
    to authenticated
    using (owner_id = auth.uid() or public.is_group_admin(id, auth.uid()))
    with check (owner_id = auth.uid() or public.is_group_admin(id, auth.uid()));

drop policy if exists "groups_delete_owner" on public.groups;
create policy "groups_delete_owner"
    on public.groups
    for delete
    to authenticated
    using (auth.uid() = owner_id);

-- ---- group_members policies ----
drop policy if exists "group_members_select_members" on public.group_members;
create policy "group_members_select_members"
    on public.group_members
    for select
    to authenticated
    using (public.is_group_member(group_id, auth.uid()));

drop policy if exists "group_members_insert_admin" on public.group_members;
create policy "group_members_insert_admin"
    on public.group_members
    for insert
    to authenticated
    with check (
        public.is_group_admin(group_id, auth.uid())
        or (
            auth.uid() = user_id
            and role = 'owner'
            and exists (
                select 1 from public.groups g
                where g.id = group_id and g.owner_id = auth.uid()
            )
        )
    );

drop policy if exists "group_members_update_admin" on public.group_members;
create policy "group_members_update_admin"
    on public.group_members
    for update
    to authenticated
    using (public.is_group_admin(group_id, auth.uid()))
    with check (public.is_group_admin(group_id, auth.uid()));

drop policy if exists "group_members_delete_self_or_admin" on public.group_members;
create policy "group_members_delete_self_or_admin"
    on public.group_members
    for delete
    to authenticated
    using (
        auth.uid() = user_id
        or public.is_group_admin(group_id, auth.uid())
    );

-- ---- group_skills policies ----
drop policy if exists "group_skills_select_members" on public.group_skills;
create policy "group_skills_select_members"
    on public.group_skills
    for select
    to authenticated
    using (public.is_group_member(group_id, auth.uid()));

drop policy if exists "group_skills_insert_owner_member" on public.group_skills;
create policy "group_skills_insert_owner_member"
    on public.group_skills
    for insert
    to authenticated
    with check (
        auth.uid() = shared_by
        and public.is_group_member(group_id, auth.uid())
        and exists (
            select 1
            from public.skills s
            where s.id = skill_id
              and s.owner_id = auth.uid()
        )
    );

drop policy if exists "group_skills_delete_sharer_or_admin" on public.group_skills;
create policy "group_skills_delete_sharer_or_admin"
    on public.group_skills
    for delete
    to authenticated
    using (
        auth.uid() = shared_by
        or public.is_group_admin(group_id, auth.uid())
    );

-- ---- skill_reports policies ----
revoke all on table public.skill_reports from anon, authenticated;
grant select, insert on table public.skill_reports to authenticated;
grant update (status, details) on table public.skill_reports to authenticated;
grant all on table public.skill_reports to service_role;

-- Authenticated users can submit reports only as themselves (initial status 'open')
drop policy if exists "skill_reports_insert_own" on public.skill_reports;
create policy "skill_reports_insert_own"
    on public.skill_reports
    for insert
    to authenticated
    with check (
        auth.uid() = reporter_id
        and status = 'open'
    );

-- Authenticated users can view only their own submitted reports
drop policy if exists "skill_reports_select_own" on public.skill_reports;
create policy "skill_reports_select_own"
    on public.skill_reports
    for select
    to authenticated
    using (auth.uid() = reporter_id);

-- Curators can view all reports for moderation review (service_role bypasses RLS)
drop policy if exists "skill_reports_curator_select" on public.skill_reports;
create policy "skill_reports_curator_select"
    on public.skill_reports
    for select
    to authenticated
    using (public.is_curator());

-- Curators can review and update report status (service_role bypasses RLS)
drop policy if exists "skill_reports_curator_update" on public.skill_reports;
create policy "skill_reports_curator_update"
    on public.skill_reports
    for update
    to authenticated
    using (public.is_curator())
    with check (public.is_curator());
