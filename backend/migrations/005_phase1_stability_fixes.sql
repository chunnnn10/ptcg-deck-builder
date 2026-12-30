-- 005_phase1_stability_fixes.sql
-- Phase 1 backend cascade-bug fixes (idempotent; safe to re-run on existing prod DBs).
-- Kept in sync with backend/database.py (JP_EXPANSION_PHASE1_DDL, executed by
-- _ensure_expansion_table_ready(cursor, 'jp_expansion_sets') on every startup / sync).
--
-- 1) jp_expansion_sets key alignment
--    jp_expansion_sets.set_code stores the official numeric `pg` value from the JP search
--    page JS (e.g. "954"), while jp_cards.set_code stores the detail-page URL slug
--    (/ex/M5/ -> "M5"). Joining the two on set_code never matched, so
--    jp_crawler.detect_new_jp_expansion_codes() re-crawled the newest sets every day and
--    data_health always reported "JP sets without cards".
--
--    Design (backward compatible):
--      * set_code      : UNCHANGED primary key = official pg (existing APIs / ?pg= crawl keep working)
--      * pg_id         : NEW explicit copy of the official numeric pg id
--      * card_set_code : NEW slug used by jp_cards.set_code (e.g. "M5"); learnt by
--                        jp_crawler.crawl_by_expansions() from search-result image paths
--                        (/card_images/large/M5/050220_*.jpg) and back-filled here from
--                        jp_cards.set_name == jp_expansion_sets.set_name.
--    Matching predicate used by code (database.JP_EXPANSION_CARD_MATCH_SQL):
--      UPPER(c.set_code) = UPPER(s.card_set_code)  OR  UPPER(c.set_code) = UPPER(s.set_code)
--      OR c.set_name = s.set_name
--
-- 2) id_mapping is no longer deleted by the admin "clear imported decks" endpoint
--    (code-only change in backend/routes.py; no DDL required).
--
-- 3) deck_search_index variant counts are now aggregated per (deck_id, card_name)
--    (code-only change; relies on the UNIQUE index created by migration 004).
--
-- 執行方式（VPS）：
--   docker exec -i ptcg_db psql -U ptcg -d ptcg_db -f - < backend/migrations/005_phase1_stability_fixes.sql

BEGIN;

DO $$
BEGIN
    IF to_regclass('public.jp_expansion_sets') IS NULL THEN
        RETURN;
    END IF;

    ALTER TABLE jp_expansion_sets ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 999999;
    ALTER TABLE jp_expansion_sets ADD COLUMN IF NOT EXISTS pg_id VARCHAR;
    ALTER TABLE jp_expansion_sets ADD COLUMN IF NOT EXISTS card_set_code VARCHAR;

    UPDATE jp_expansion_sets
    SET pg_id = set_code
    WHERE pg_id IS NULL OR pg_id = '';

    -- Non-numeric pg values (e.g. "SV-P", "M-P") are already slugs.
    UPDATE jp_expansion_sets
    SET card_set_code = UPPER(set_code)
    WHERE COALESCE(card_set_code, '') = ''
      AND set_code !~ '^[0-9]+$'
      AND COALESCE(set_code, '') <> '';

    CREATE INDEX IF NOT EXISTS idx_jp_expansion_sets_card_set_code
        ON jp_expansion_sets (UPPER(card_set_code));

    IF to_regclass('public.jp_cards') IS NOT NULL THEN
        UPDATE jp_expansion_sets s
        SET card_set_code = m.card_set_code
        FROM (
            SELECT DISTINCT ON (c.set_name) c.set_name, UPPER(c.set_code) AS card_set_code
            FROM jp_cards c
            WHERE COALESCE(c.set_name, '') <> '' AND COALESCE(c.set_code, '') <> ''
            GROUP BY c.set_name, UPPER(c.set_code)
            ORDER BY c.set_name, COUNT(*) DESC, UPPER(c.set_code)
        ) m
        WHERE COALESCE(s.card_set_code, '') = ''
          AND COALESCE(s.set_name, '') <> ''
          AND m.set_name = s.set_name;
    END IF;
END $$;

COMMIT;
