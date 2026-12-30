-- Supabase schema for the next secured multi-company release.
-- This schema stores company/audit metadata only; never upload bank CSV files here.
-- Run in Supabase SQL Editor after creating a new project.

create extension if not exists pgcrypto;

create table if not exists public.companies (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(trim(name)) between 2 and 200),
  created_by uuid not null references auth.users(id) on delete restrict,
  created_at timestamptz not null default now()
);

create table if not exists public.company_members (
  company_id uuid not null references public.companies(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check (role in ('owner','admin','auditor','viewer')),
  created_at timestamptz not null default now(),
  primary key (company_id, user_id)
);

create table if not exists public.audit_runs (
  id uuid primary key default gen_random_uuid(),
  company_id uuid not null references public.companies(id) on delete cascade,
  created_by uuid not null references auth.users(id) on delete restrict,
  audit_type text not null check (audit_type in ('payment_fee_reconciliation')),
  currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
  rows_checked integer not null check (rows_checked >= 0),
  duplicate_count integer not null check (duplicate_count >= 0),
  fee_issue_count integer not null check (fee_issue_count >= 0),
  potential_overcharge numeric(20,2) not null check (potential_overcharge >= 0),
  created_at timestamptz not null default now()
);

create index if not exists audit_runs_company_created_idx
  on public.audit_runs(company_id, created_at desc);

alter table public.companies enable row level security;
alter table public.company_members enable row level security;
alter table public.audit_runs enable row level security;

-- SECURITY DEFINER avoids recursive RLS when checking membership.
create or replace function public.is_company_member(target_company uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
  select exists (
    select 1 from public.company_members m
    where m.company_id = target_company and m.user_id = auth.uid()
  );
$$;

revoke all on function public.is_company_member(uuid) from public;
grant execute on function public.is_company_member(uuid) to authenticated;

-- A user can see companies only when they are a member.
create policy "members can read their companies"
  on public.companies for select to authenticated
  using (public.is_company_member(companies.id));

-- Users can see membership records for companies they belong to.
create policy "members can read company memberships"
  on public.company_members for select to authenticated
  using (public.is_company_member(company_members.company_id));

-- Only members can read audit metadata for their company.
create policy "members can read company audit runs"
  on public.audit_runs for select to authenticated
  using (public.is_company_member(audit_runs.company_id));

-- No client-side INSERT/UPDATE/DELETE policies are provided intentionally.
-- The application must not expose the service-role key in a browser.
-- A later authenticated backend endpoint should validate membership and role,
-- then write audit metadata using a server-side secret.
