-- Source snapshots are separate from the merged admin selector. UTC throughout.
CREATE TABLE IF NOT EXISTS crawler_sources (
    source text PRIMARY KEY, checked_at timestamp NOT NULL, changed_at timestamp,
    last_complete_at timestamp, content_hash text, expected_count integer NOT NULL DEFAULT 0,
    error text, entries jsonb NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS crawler_manifests (
    source text NOT NULL, set_code text NOT NULL, expected_count integer NOT NULL,
    ids jsonb NOT NULL, gaps jsonb NOT NULL, content_hash text NOT NULL,
    state text NOT NULL, next_page integer, failures integer NOT NULL DEFAULT 0,
    retry_at timestamp, checked_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    changed_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP, last_complete_at timestamp,
    PRIMARY KEY (source,set_code)
);
CREATE TABLE IF NOT EXISTS crawler_pages (
    source text NOT NULL, set_code text NOT NULL, page integer NOT NULL,
    ids jsonb NOT NULL, content_hash text NOT NULL, checked_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(source,set_code,page)
);
CREATE TABLE IF NOT EXISTS crawler_items (
    source text NOT NULL, set_code text NOT NULL, item_id text NOT NULL,
    content_hash text NOT NULL, checked_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(source,set_code,item_id)
);
CREATE TABLE IF NOT EXISTS crawler_retries (
    source text NOT NULL, scope text NOT NULL, item_id text NOT NULL,
    error text NOT NULL, attempts integer NOT NULL DEFAULT 1, updated_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(source,scope,item_id)
);
CREATE INDEX IF NOT EXISTS idx_crawler_retry ON crawler_retries(source,updated_at);
ALTER TABLE cards ADD COLUMN IF NOT EXISTS image_url text, ADD COLUMN IF NOT EXISTS image_status text,
    ADD COLUMN IF NOT EXISTS artist text;
ALTER TABLE jp_cards ADD COLUMN IF NOT EXISTS image_url text, ADD COLUMN IF NOT EXISTS image_status text,
    ADD COLUMN IF NOT EXISTS artist text;
-- One outstanding event per entity and stage. Replays always read the locked CURRENT row.
CREATE TABLE IF NOT EXISTS identity_outbox (
    stage text NOT NULL, entity_id text NOT NULL, input_version text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}', attempts integer NOT NULL DEFAULT 0, last_error text,
    updated_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP, done_at timestamp,
    PRIMARY KEY(stage,entity_id)
);
CREATE INDEX IF NOT EXISTS idx_identity_pending ON identity_outbox(updated_at) WHERE done_at IS NULL;
CREATE TABLE IF NOT EXISTS card_redirects (
    source_id text PRIMARY KEY, target_id text NOT NULL, reason text NOT NULL,
    created_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP, CHECK (source_id <> target_id)
);
CREATE TABLE IF NOT EXISTS card_promotions (
    id bigserial PRIMARY KEY, temp_id text NOT NULL, official_id text NOT NULL, evidence jsonb NOT NULL,
    before_state jsonb NOT NULL, after_state jsonb NOT NULL, actor text NOT NULL, source text NOT NULL,
    created_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP, reversed_at timestamp, reversed_by text
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_card_promotion ON card_promotions(temp_id) WHERE reversed_at IS NULL;
ALTER TABLE user_workspace ADD COLUMN IF NOT EXISTS promotion_revision bigint NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS mapping_decisions (
    source text NOT NULL, external_key text NOT NULL, target_id text, status text NOT NULL,
    priority smallint NOT NULL, confidence real NOT NULL, evidence jsonb NOT NULL DEFAULT '{}',
    version bigint NOT NULL DEFAULT 1, actor text NOT NULL, decided_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (source,external_key)
);
CREATE TABLE IF NOT EXISTS mapping_scan (
    variant_id integer PRIMARY KEY, state text NOT NULL, checked_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
    retry_at timestamp, error text
);
ALTER TABLE limitless_deck_cards ADD COLUMN IF NOT EXISTS binding_source text NOT NULL DEFAULT 'limitless';
CREATE TABLE IF NOT EXISTS card_logic_versions (
    id bigserial PRIMARY KEY, card_id text NOT NULL, source_hash text NOT NULL, extractor_version text NOT NULL,
    scope text NOT NULL, status text NOT NULL CHECK(status IN ('matched','valid_empty','parse_failed','stale','unsupported')),
    original_text text NOT NULL, predicates jsonb NOT NULL, diagnostics jsonb NOT NULL,
    verified_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP, superseded_at timestamp
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_current_logic ON card_logic_versions(card_id,scope) WHERE superseded_at IS NULL;
-- Do not rehabilitate historical name guesses by importing their obsolete HIGH flags.
UPDATE id_mapping SET confidence='LOW',score=LEAST(score,40)
 WHERE source IN ('energy_name','exact_name','name_skill_fallback') AND confidence='HIGH';
DELETE FROM external_card_aliases a USING id_mapping m
 WHERE a.source='ptcgtw_variant' AND a.external_key=m.external_variant_id::text
   AND COALESCE(m.confidence,'') <> 'HIGH' AND a.confidence>=1;
-- Admin artwork is a distinct, non-official printing, never coverage of an official set.
ALTER TABLE card_printings DROP CONSTRAINT IF EXISTS card_printings_source_system_check;
ALTER TABLE card_printings ADD CONSTRAINT card_printings_source_system_check CHECK (source_system IN
 ('official_tw','official_jp','limitless_jp','limitless_en','tcgdex','provisional','admin_variant'));
