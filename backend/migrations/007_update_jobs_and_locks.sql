-- All timestamps are UTC. The portable coordination schema is also exercised by SQLite.
BEGIN;
CREATE TABLE IF NOT EXISTS update_resource_leases (
    scope TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    run_id TEXT,
    epoch BIGINT NOT NULL DEFAULT 1,
    acquired_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    lease_until TIMESTAMP NOT NULL,
    heartbeat_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    metadata_json TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_update_resource_leases_until
    ON update_resource_leases (lease_until);
CREATE INDEX IF NOT EXISTS idx_update_resource_leases_run_id
    ON update_resource_leases (run_id);

CREATE TABLE IF NOT EXISTS update_job_runs (
    run_id TEXT PRIMARY KEY,
    pipeline TEXT NOT NULL,
    scope TEXT NOT NULL,
    slot_key TEXT,
    idempotency_key TEXT,
    params_hash TEXT,
    trigger_source TEXT DEFAULT 'manual',
    actor TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN (
        'queued', 'running', 'succeeded', 'no_change', 'partial', 'failed', 'cancelled'
    )),
    epoch BIGINT,
    attempt INTEGER NOT NULL DEFAULT 1,
    retry_at TIMESTAMP,
    cancel_requested_at TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    planned_count INTEGER NOT NULL DEFAULT 0,
    committed_inserted INTEGER NOT NULL DEFAULT 0,
    committed_updated INTEGER NOT NULL DEFAULT 0,
    verified_unchanged INTEGER NOT NULL DEFAULT 0,
    quarantined_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    pending_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT DEFAULT '{}',
    error_message TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK (planned_count = committed_inserted + committed_updated + verified_unchanged
                         + quarantined_count + failed_count + pending_count)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_update_job_slot
    ON update_job_runs (pipeline, scope, slot_key)
    WHERE slot_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_update_job_idempotency
    ON update_job_runs (pipeline, scope, actor, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_update_job_active
    ON update_job_runs (status, scope, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_update_job_runs_pipeline_created
    ON update_job_runs (pipeline, created_at DESC);

CREATE TABLE IF NOT EXISTS update_job_attempts (
    run_id TEXT NOT NULL REFERENCES update_job_runs(run_id),
    attempt INTEGER NOT NULL,
    epoch BIGINT NOT NULL,
    status TEXT NOT NULL,
    finished_at TIMESTAMP NOT NULL,
    summary_json TEXT NOT NULL,
    PRIMARY KEY (run_id,attempt)
);
CREATE TABLE IF NOT EXISTS update_cursors (
    source TEXT PRIMARY KEY,
    next_page INTEGER NOT NULL
);
-- PostgreSQL upgrades
-- Short-lived per-host HTTP reservations: no connection held during a request.
CREATE TABLE IF NOT EXISTS update_host_limits (
    host TEXT PRIMARY KEY,
    next_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    permits JSONB NOT NULL DEFAULT '{}'::jsonb
);
-- Security counters used to be created on the first request.
CREATE TABLE IF NOT EXISTS rate_limit_events (action VARCHAR(64), ip VARCHAR(64), ts DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS idx_rate_limit_events_action_ip_ts ON rate_limit_events(action, ip, ts);
CREATE TABLE IF NOT EXISTS anon_quota (ip VARCHAR(64) PRIMARY KEY, day VARCHAR(16), count INTEGER DEFAULT 0);
ALTER TABLE auto_update_runs ADD COLUMN IF NOT EXISTS run_id TEXT;
ALTER TABLE auto_update_runs ADD COLUMN IF NOT EXISTS attempt INTEGER;
CREATE UNIQUE INDEX IF NOT EXISTS uq_auto_run_attempt ON auto_update_runs(run_id,attempt);
ALTER TABLE id_mapping
    ADD COLUMN IF NOT EXISTS confidence VARCHAR DEFAULT 'MEDIUM',
    ADD COLUMN IF NOT EXISTS score INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS match_detail TEXT,
    ADD COLUMN IF NOT EXISTS matched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ADD COLUMN IF NOT EXISTS source VARCHAR DEFAULT 'ptcgtw';
CREATE INDEX IF NOT EXISTS idx_id_mapping_confidence ON id_mapping(confidence);
CREATE INDEX IF NOT EXISTS idx_id_mapping_local ON id_mapping(local_card_id);
CREATE INDEX IF NOT EXISTS idx_workspace_user ON user_workspace(user_id);
CREATE INDEX IF NOT EXISTS idx_workspace_parent ON user_workspace(parent_id);

-- Normalize old non-unique expansion tables once, not while serving a SELECT.
DO $$
DECLARE tab TEXT;
BEGIN
    FOREACH tab IN ARRAY ARRAY['expansion_sets','jp_expansion_sets'] LOOP
        EXECUTE format($ddl$ALTER TABLE %I ADD COLUMN IF NOT EXISTS series VARCHAR DEFAULT '',
            ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 999999,
            ADD COLUMN IF NOT EXISTS last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            ADD COLUMN IF NOT EXISTS checked_at TIMESTAMP$ddl$, tab);
        -- Some old crawler-created tables used TEXT and omitted defaults.
        EXECUTE format($ddl$ALTER TABLE %I ALTER COLUMN set_code TYPE VARCHAR,
            ALTER COLUMN set_name TYPE VARCHAR, ALTER COLUMN series TYPE VARCHAR,
            ALTER COLUMN series SET DEFAULT '', ALTER COLUMN sort_order SET DEFAULT 999999,
            ALTER COLUMN last_updated SET DEFAULT CURRENT_TIMESTAMP$ddl$, tab);
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid=tab::regclass AND contype='p') THEN
            EXECUTE format('DELETE FROM %I WHERE ctid IN (SELECT tid FROM
                (SELECT ctid tid, row_number() OVER (PARTITION BY set_code ORDER BY last_updated DESC NULLS LAST, ctid DESC) n FROM %I) d
                WHERE n>1)', tab, tab);
            EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY (set_code)', tab);
        END IF;
        EXECUTE format('ALTER TABLE %I DROP CONSTRAINT IF EXISTS %I', tab, tab || '_set_code_key');
        EXECUTE format('DROP INDEX IF EXISTS %I', tab || '_set_code_key');
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='deck_search_index'::regclass
                   AND conname='uq_deck_search_index_deck_card') THEN
        ALTER TABLE deck_search_index ADD CONSTRAINT uq_deck_search_index_deck_card
            UNIQUE USING INDEX uq_deck_search_index_deck_card;
    END IF;
    FOR tab IN SELECT conname FROM pg_constraint WHERE conrelid='deck_cards'::regclass
        AND contype='f' AND NOT convalidated LOOP
        EXECUTE format('ALTER TABLE deck_cards VALIDATE CONSTRAINT %I', tab);
    END LOOP;
END $$;
COMMIT;
