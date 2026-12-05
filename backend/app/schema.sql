-- Idempotent. Applied by app/db_apply.py. RLS with no policies: only the owner connection reads.
create schema if not exists claude;

create table if not exists claude.patients (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.patients enable row level security;

create table if not exists claude.sessions (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.sessions enable row level security;

create table if not exists claude.source_messages (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.source_messages enable row level security;

create table if not exists claude.facts (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.facts enable row level security;

create table if not exists claude.fact_evidence (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.fact_evidence enable row level security;

create table if not exists claude.gaps (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.gaps enable row level security;

create table if not exists claude.questions (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.questions enable row level security;

create table if not exists claude.answers (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.answers enable row level security;

create table if not exists claude.outputs (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.outputs enable row level security;

create table if not exists claude.agent_runs (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.agent_runs enable row level security;

create table if not exists claude.audit_log (
    id text primary key,
    session_id text,
    data jsonb not null,
    created_at timestamptz not null default now()
);
alter table claude.audit_log enable row level security;
