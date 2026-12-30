-- Wave 4.3: Shop detail staging/queue/bounds, search index generation staging,
-- Limitless per-(deck, mode, language, generation) atomic publishing & entry retirement,
-- AI Meta optimistic revisions/proposals/reset epoch, card role versioning,
-- embedding keyset cursors, cross-worker regulation version, and data health probes.

-- 1. Package E: Shop decks & search index
ALTER TABLE imported_decks
    ADD COLUMN IF NOT EXISTS list_updated_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS detail_updated_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS detail_generation BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS detail_status TEXT NOT NULL DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS raw_detail_json TEXT,
    ADD COLUMN IF NOT EXISTS detail_error TEXT;

CREATE INDEX IF NOT EXISTS idx_imported_decks_detail_status
    ON imported_decks(detail_status, detail_updated_at);

CREATE TABLE IF NOT EXISTS shop_detail_queue (
    deck_code TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'jp',
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'quarantined', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    raw_payload TEXT,
    enqueued_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    retry_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_shop_detail_queue_state_updated
    ON shop_detail_queue(state, updated_at);

CREATE TABLE IF NOT EXISTS shop_source_bounds (
    source_path TEXT PRIMARY KEY,
    known_pages INTEGER,
    per_page INTEGER,
    last_page_count INTEGER,
    known_total INTEGER,
    probe_status TEXT NOT NULL DEFAULT 'unknown' CHECK (probe_status IN ('verified', 'unknown')),
    last_verified_at TIMESTAMP,
    last_checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS deck_search_index_staging (
    generation BIGINT NOT NULL,
    deck_id INTEGER NOT NULL REFERENCES imported_decks(id) ON DELETE CASCADE,
    card_name TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (generation, deck_id, card_name)
);
CREATE INDEX IF NOT EXISTS idx_dsi_staging_gen_deck
    ON deck_search_index_staging(generation, deck_id);

CREATE TABLE IF NOT EXISTS deck_search_index_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_generation BIGINT NOT NULL DEFAULT 0,
    rebuilt_at TIMESTAMP
);
INSERT INTO deck_search_index_state (id, active_generation)
VALUES (1, 0) ON CONFLICT (id) DO NOTHING;

-- 2. Package F: Limitless atomic generation publishing, entry retirement & rematch
ALTER TABLE limitless_deck_cards
    ADD COLUMN IF NOT EXISTS generation BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS binding_confidence REAL NOT NULL DEFAULT 1.0;

CREATE INDEX IF NOT EXISTS idx_limitless_deck_cards_gen
    ON limitless_deck_cards(deck_id, mode, language, generation);

CREATE TABLE IF NOT EXISTS limitless_deck_snapshots (
    deck_id TEXT NOT NULL REFERENCES limitless_decks(deck_id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK (mode IN ('normal', 'bling')),
    language TEXT NOT NULL CHECK (language IN ('jp', 'en')),
    generation BIGINT NOT NULL DEFAULT 0,
    raw_hash TEXT NOT NULL DEFAULT '',
    card_count INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'partial', 'failed')),
    gap_reason TEXT NOT NULL DEFAULT '',
    fetched_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (deck_id, mode, language)
);
CREATE INDEX IF NOT EXISTS idx_limitless_snapshots_status
    ON limitless_deck_snapshots(status, fetched_at);

CREATE TABLE IF NOT EXISTS limitless_deck_staging (
    deck_id TEXT NOT NULL REFERENCES limitless_decks(deck_id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK (mode IN ('normal', 'bling')),
    language TEXT NOT NULL CHECK (language IN ('jp', 'en')),
    generation BIGINT NOT NULL,
    raw_hash TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL DEFAULT '',
    cards_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    staged_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (deck_id, mode, language)
);

ALTER TABLE limitless_tournament_deck_entries
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS retired_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS snapshot_generation BIGINT NOT NULL DEFAULT 1;

CREATE INDEX IF NOT EXISTS idx_limitless_entries_active
    ON limitless_tournament_deck_entries(tournament_id, is_active, entry_order);

-- 3. Package G: AI Meta optimistic revisions, proposals, reset epoch & backups
CREATE TABLE IF NOT EXISTS format_meta_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    reset_epoch BIGINT NOT NULL DEFAULT 0,
    last_reset_at TIMESTAMP,
    last_reset_by TEXT NOT NULL DEFAULT ''
);
INSERT INTO format_meta_state (id, reset_epoch)
VALUES (1, 0) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS format_meta_reset_backups (
    id BIGSERIAL PRIMARY KEY,
    reset_epoch BIGINT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    briefs_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    cache_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS format_brief_revisions (
    id BIGSERIAL PRIMARY KEY,
    combo_key TEXT NOT NULL,
    revision BIGINT NOT NULL,
    reset_epoch BIGINT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('human', 'gold', 'model', 'machine')),
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    actor TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    label_zh TEXT NOT NULL DEFAULT '',
    analysis JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_format_brief_revisions_key
    ON format_brief_revisions(combo_key, revision DESC);

ALTER TABLE format_archetype_briefs
    ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS reset_epoch BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS analysis_source TEXT NOT NULL DEFAULT 'machine',
    ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS verified_by TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS verified_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS pending_proposal JSONB,
    ADD COLUMN IF NOT EXISTS proposal_base_revision BIGINT,
    ADD COLUMN IF NOT EXISTS proposal_reset_epoch BIGINT,
    ADD COLUMN IF NOT EXISTS proposal_status TEXT NOT NULL DEFAULT 'none',
    ADD COLUMN IF NOT EXISTS proposal_created_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS profile_version TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS sample_version TEXT NOT NULL DEFAULT '';

ALTER TABLE format_window_cache
    ADD COLUMN IF NOT EXISTS version_stamp TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS reset_epoch BIGINT NOT NULL DEFAULT 0;

-- 4. Package G: Card role versioning & outcomes
ALTER TABLE card_role_label_progress
    ADD COLUMN IF NOT EXISTS card_text_hash TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS model_version TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS rules_version TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS outcome TEXT NOT NULL DEFAULT 'labeled',
    ADD COLUMN IF NOT EXISTS last_error TEXT NOT NULL DEFAULT '';

ALTER TABLE card_role_tags
    ADD COLUMN IF NOT EXISTS reviewed_by TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS card_text_hash TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS model_version TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS rules_version TEXT NOT NULL DEFAULT '';

-- 5. Package G: Cross-worker regulation version & embedding cursors/metadata hash
CREATE TABLE IF NOT EXISTS regulation_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version BIGINT NOT NULL DEFAULT 1,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO regulation_state (id, version)
VALUES (1, 1) ON CONFLICT (id) DO NOTHING;

ALTER TABLE IF EXISTS ai_embeddings
    ADD COLUMN IF NOT EXISTS metadata_hash TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS ai_embedding_cursors (
    source_key TEXT PRIMARY KEY,
    last_key TEXT NOT NULL DEFAULT '',
    regulation_version BIGINT NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    completed_at TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 6. Package H: Data health probes, generation & repair plan binding
ALTER TABLE data_health_reports
    ADD COLUMN IF NOT EXISTS data_generation TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS probes_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS repair_plan_json JSONB NOT NULL DEFAULT '[]'::jsonb;
