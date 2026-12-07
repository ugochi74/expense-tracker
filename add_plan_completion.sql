-- Add a persistent completion status to existing Future Plans.
-- Run this once in the Supabase SQL Editor for the expense-tracker project.
alter table public.plans
add column if not exists is_completed boolean not null default false;
