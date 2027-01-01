-- Shared PostgreSQL persistence for Battle Arena matches across Gunicorn workers and deploys.
BEGIN;
CREATE TABLE IF NOT EXISTS battle_matches (
    match_id TEXT PRIMARY KEY,
    mode VARCHAR(32) NOT NULL CHECK (mode IN ('pve', 'hotseat', 'bot_vs_bot', 'solo_practice')),
    auto_step_bot BOOLEAN NOT NULL DEFAULT TRUE,
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    phase VARCHAR(32) NOT NULL,
    state_json JSONB NOT NULL CHECK (jsonb_typeof(state_json) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_battle_matches_expires_at ON battle_matches (expires_at);
COMMIT;
