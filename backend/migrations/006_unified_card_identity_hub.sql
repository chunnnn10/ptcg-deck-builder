-- Also applied by both initializers via services.card_identity.schema.
-- No bulk import on application startup: run run_full_backfill(conn) separately.
BEGIN;

CREATE TABLE IF NOT EXISTS logical_cards (
    logical_card_key TEXT PRIMARY KEY,
    card_supertype TEXT NOT NULL CHECK (card_supertype IN ('pokemon','trainer','energy')),
    card_subtype TEXT DEFAULT '',
    canonical_jp_name TEXT DEFAULT '',
    canonical_tw_name TEXT DEFAULT '',
    canonical_en_name TEXT DEFAULT '',
    hp INTEGER,
    element_type TEXT DEFAULT '',
    stage TEXT DEFAULT '',
    regulation_marks TEXT DEFAULT '[]',
    rules_fingerprint TEXT DEFAULT '',
    processed_card_id TEXT,
    metadata_json TEXT DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_logical_tw_name ON logical_cards(canonical_tw_name);
CREATE INDEX IF NOT EXISTS idx_logical_jp_name ON logical_cards(canonical_jp_name);
CREATE INDEX IF NOT EXISTS idx_logical_en_name ON logical_cards(canonical_en_name);

CREATE TABLE IF NOT EXISTS card_printings (
    printing_id TEXT PRIMARY KEY,
    logical_card_key TEXT NOT NULL REFERENCES logical_cards(logical_card_key),
    region TEXT NOT NULL CHECK (region IN ('tw','jp','en','prov')),
    source_system TEXT NOT NULL CHECK (source_system IN
        ('official_tw','official_jp','limitless_jp','limitless_en','tcgdex','provisional')),
    set_code TEXT DEFAULT '',
    set_number TEXT DEFAULT '',
    normalized_number TEXT DEFAULT '',
    jp_pivot_key TEXT DEFAULT '',
    regulation_mark TEXT DEFAULT '',
    rarity TEXT DEFAULT '',
    artist TEXT DEFAULT '',
    image_url TEXT DEFAULT '',
    local_image_path TEXT DEFAULT '',
    is_provisional BOOLEAN DEFAULT FALSE,
    legacy_card_id TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_printings_logical ON card_printings(logical_card_key);
CREATE INDEX IF NOT EXISTS idx_printings_region_set_number ON card_printings(region,set_code,normalized_number);
CREATE INDEX IF NOT EXISTS idx_printings_pivot ON card_printings(jp_pivot_key);
CREATE INDEX IF NOT EXISTS idx_printings_legacy ON card_printings(legacy_card_id);

CREATE TABLE IF NOT EXISTS external_card_aliases (
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('tw_official','jp_official','limitless_jp','limitless_en',
        'ptcgl_code','ptcgtw_variant','tcgdex','ptcgsp','provisional')),
    external_key TEXT NOT NULL,
    logical_card_key TEXT REFERENCES logical_cards(logical_card_key),
    printing_id TEXT REFERENCES card_printings(printing_id),
    locale TEXT DEFAULT '',
    display_name TEXT DEFAULT '',
    set_code TEXT DEFAULT '',
    set_number TEXT DEFAULT '',
    extra_json TEXT DEFAULT '{}',
    confidence REAL DEFAULT 1.0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source, external_key)
);
CREATE INDEX IF NOT EXISTS idx_aliases_printing ON external_card_aliases(printing_id);
CREATE INDEX IF NOT EXISTS idx_aliases_logical ON external_card_aliases(logical_card_key,source);
CREATE INDEX IF NOT EXISTS idx_aliases_name ON external_card_aliases(display_name);

-- Some older installations were initialized by init_db.py without this table.
CREATE TABLE IF NOT EXISTS card_locale_bindings (
    id SERIAL PRIMARY KEY,
    source_key VARCHAR UNIQUE NOT NULL,
    source_lang VARCHAR DEFAULT 'jp',
    source_set_code VARCHAR,
    source_set_number VARCHAR,
    source_name TEXT,
    tw_card_id VARCHAR,
    tw_name TEXT,
    tw_set_code VARCHAR,
    tw_set_number VARCHAR,
    status VARCHAR DEFAULT 'pending',
    method VARCHAR DEFAULT 'auto',
    context TEXT,
    reviewed_by VARCHAR,
    reviewed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE card_locale_bindings ADD COLUMN IF NOT EXISTS logical_card_key TEXT;
ALTER TABLE card_locale_bindings ADD COLUMN IF NOT EXISTS printing_id TEXT;
CREATE INDEX IF NOT EXISTS idx_card_locale_bindings_status ON card_locale_bindings(status);
CREATE INDEX IF NOT EXISTS idx_card_locale_bindings_logical ON card_locale_bindings(logical_card_key);
CREATE INDEX IF NOT EXISTS idx_card_locale_bindings_printing ON card_locale_bindings(printing_id);

ALTER TABLE jp_cards ADD COLUMN IF NOT EXISTS source_system TEXT DEFAULT 'official_jp';
-- Recognizable legacy writer IDs only. Never change names, IDs or images.
UPDATE jp_cards SET source_system = 'limitless_jp'
WHERE source_system = 'official_jp' AND card_id LIKE 'jp!_%!_%' ESCAPE '!';
UPDATE jp_cards SET source_system = 'tcgdex'
WHERE source_system = 'official_jp' AND card_id LIKE 'jp%-%' AND image_file LIKE '%tcgdex%';
CREATE INDEX IF NOT EXISTS idx_jp_cards_normalized_set ON jp_cards(UPPER(set_code));

COMMIT;
