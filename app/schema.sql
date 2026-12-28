-- Every primary key starts with tenant_id, so no query plan or upsert can cross tenants.

CREATE TABLE IF NOT EXISTS ingest_run (
    tenant_id text NOT NULL,
    run_id uuid NOT NULL DEFAULT gen_random_uuid(),
    status text NOT NULL,
    summary jsonb NOT NULL DEFAULT '{}',
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    PRIMARY KEY (tenant_id, run_id)
);

-- Append-only. Same content in a newer snapshot is a new version, because "still true on
-- the 20th" matters when a value changes and then changes back.
CREATE TABLE IF NOT EXISTS source_version (
    tenant_id text NOT NULL,
    feed text NOT NULL,
    record_key text NOT NULL,
    snapshot_date text NOT NULL,
    content_hash text NOT NULL,
    raw json NOT NULL,
    clean json NOT NULL,
    warnings text[] NOT NULL,
    first_run_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, feed, record_key, snapshot_date, content_hash)
);

-- Dead letters: records with no usable member ID, kept with their payload.
CREATE TABLE IF NOT EXISTS reject (
    tenant_id text NOT NULL,
    feed text NOT NULL,
    content_hash text NOT NULL,
    reason text NOT NULL,
    raw json NOT NULL,
    first_run_id uuid NOT NULL,
    first_seen timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, feed, content_hash)
);

-- Exceptions queue: the record is in use, but a person should look at it.
CREATE TABLE IF NOT EXISTS issue (
    tenant_id text NOT NULL,
    feed text NOT NULL,
    record_key text NOT NULL,
    code text NOT NULL,
    first_seen timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    PRIMARY KEY (tenant_id, feed, record_key, code)
);

-- Every source member keeps its own random public ID forever. Merging or splitting only
-- changes the anchor, so bookmarks never break.
CREATE TABLE IF NOT EXISTS member_identity (
    tenant_id text NOT NULL,
    mbr_id text NOT NULL,
    public_id uuid NOT NULL DEFAULT gen_random_uuid(),
    anchor text NOT NULL,
    PRIMARY KEY (tenant_id, mbr_id),
    UNIQUE (tenant_id, public_id)
);

CREATE INDEX IF NOT EXISTS identity_anchor ON member_identity (tenant_id, anchor);

CREATE TABLE IF NOT EXISTS golden_record (
    tenant_id text NOT NULL,
    anchor text NOT NULL,
    data jsonb NOT NULL,
    last_name_key text,
    first_name_keys text[] NOT NULL,
    phone text,
    birth_year int,
    care_manager text,
    version int NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, anchor)
);
CREATE INDEX IF NOT EXISTS golden_last_name ON golden_record (tenant_id, last_name_key);
CREATE INDEX IF NOT EXISTS golden_phone ON golden_record (tenant_id, phone);
CREATE INDEX IF NOT EXISTS golden_manager ON golden_record (tenant_id, care_manager);

CREATE TABLE IF NOT EXISTS match_state (
    tenant_id text NOT NULL,
    left_id text NOT NULL,
    right_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('auto_merge', 'review')),
    evidence text[] NOT NULL,
    first_seen timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, left_id, right_id)
);

CREATE TABLE IF NOT EXISTS match_decision (
    tenant_id text NOT NULL,
    left_id text NOT NULL,
    right_id text NOT NULL,
    choice text NOT NULL CHECK (choice IN ('link', 'split')),
    PRIMARY KEY (tenant_id, left_id, right_id)
);

CREATE TABLE IF NOT EXISTS merge_audit (
    tenant_id text NOT NULL,
    id bigint GENERATED ALWAYS AS IDENTITY,
    left_id text NOT NULL,
    right_id text NOT NULL,
    event text NOT NULL,
    evidence text[] NOT NULL,
    actor text NOT NULL,
    reason text,
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

-- Append-only, so the newest row is the current setting and the rest are its history.
CREATE TABLE IF NOT EXISTS priority_setting (
    tenant_id text NOT NULL,
    id bigint GENERATED ALWAYS AS IDENTITY,
    enabled boolean NOT NULL,
    boost double precision NOT NULL,
    window_days int NOT NULL,
    bilingual_managers text[],
    actor text NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
