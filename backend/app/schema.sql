CREATE SCHEMA IF NOT EXISTS uptake_codex;
REVOKE ALL ON SCHEMA uptake_codex FROM PUBLIC, anon, authenticated, service_role;

CREATE TABLE IF NOT EXISTS uptake_codex.patients (
    id text PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS uptake_codex.sessions (
    id text PRIMARY KEY,
    patient_id text NOT NULL REFERENCES uptake_codex.patients(id),
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS uptake_codex.source_messages (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    id text NOT NULL,
    chat_id text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (session_id, id),
    UNIQUE (session_id, id, chat_id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.facts (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    id text NOT NULL,
    data jsonb NOT NULL,
    superseded_by text,
    PRIMARY KEY (session_id, id),
    FOREIGN KEY (session_id, superseded_by) REFERENCES uptake_codex.facts(session_id, id),
    CHECK (id <> superseded_by)
);

CREATE TABLE IF NOT EXISTS uptake_codex.fact_evidence (
    session_id text NOT NULL,
    fact_id text NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    message_id text NOT NULL,
    chat_id text NOT NULL,
    quote text NOT NULL CHECK (length(btrim(quote)) > 0),
    PRIMARY KEY (session_id, fact_id, position),
    FOREIGN KEY (session_id, fact_id) REFERENCES uptake_codex.facts(session_id, id),
    FOREIGN KEY (session_id, message_id, chat_id)
        REFERENCES uptake_codex.source_messages(session_id, id, chat_id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.gaps (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    field_id text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (session_id, field_id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.questions (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    id text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (session_id, id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.answers (
    session_id text NOT NULL,
    question_id text NOT NULL,
    message_id text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (session_id, question_id),
    FOREIGN KEY (session_id, question_id) REFERENCES uptake_codex.questions(session_id, id),
    FOREIGN KEY (session_id, message_id) REFERENCES uptake_codex.source_messages(session_id, id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.outputs (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    kind text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (session_id, kind)
);

CREATE TABLE IF NOT EXISTS uptake_codex.agent_runs (
    id uuid PRIMARY KEY,
    session_id text REFERENCES uptake_codex.sessions(id),
    agent text NOT NULL,
    prompt_hash text NOT NULL,
    input_hash text NOT NULL,
    model text NOT NULL,
    duration_ms integer NOT NULL CHECK (duration_ms >= 0),
    outcome text NOT NULL,
    input_tokens integer CHECK (input_tokens >= 0),
    output_tokens integer CHECK (output_tokens >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS uptake_codex.provider_access (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    provider_id uuid NOT NULL,
    PRIMARY KEY (session_id, provider_id)
);

CREATE TABLE IF NOT EXISTS uptake_codex.access_audit (
    session_id text NOT NULL REFERENCES uptake_codex.sessions(id),
    actor_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('read_output', 'read_approval', 'read_patient_summary', 'export_pdf', 'export_json')),
    created_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON ALL TABLES IN SCHEMA uptake_codex FROM PUBLIC, anon, authenticated, service_role;
