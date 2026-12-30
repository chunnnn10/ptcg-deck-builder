# Legacy Archive

This directory holds verified zero-reference legacy scripts, SQLite-era utilities, backup snapshots, and one-off experiments moved out of active directories during Phase 1B cleanup.

Every archived file preserves its original relative path under `legacy_archive/<original-path>` so historical logic remains inspectable without cluttering active code paths or production Docker builds (`Dockerfile.prod` only copies `backend/` and `frontend/`).

## Archived Files (19)

All files below were verified to have **zero** runtime, CI, or Docker references across `backend/`, `frontend/`, `Dockerfile*`, `docker-compose*.yml`, and `.github/workflows/deploy.yml`.

| Original Path | Category | Reason Archived |
|---|---|---|
| `backend/services/deck_importer/deck_importer.py` | Wave 4.3 legacy shop importer | Uncoordinated legacy scraper/importer writing `imported_decks`/`deck_cards` without `card_list`, `deck_search_index`, or shared job locks. Use `backend/services/deck_importer/deck_updater.py` (CLI/API unified job). |
| `backend/services/crawler/update_pokemon.py` | Wave 4.2 SQLite | Unreferenced HK scan; obsolete database path and unbounded queue. Do not execute. |
| `backend/services/crawler/update_japanese_name.py` | Wave 4.2 SQLite | Unreferenced name-only PTCGSP writer. Use the printing-checked PostgreSQL supplement instead. |
| `backend/services/crawler/crawler_app.py.bak` | Legacy SQLite crawler backup | Superseded by PostgreSQL `backend/services/crawler/crawler.py`; `.bak` leftover also risked being bundled into `Dockerfile.prod`. |
| `tools/add_gold_energy.py` | Legacy SQLite script | Hardcoded `sqlite3` writer targeting retired `data/pokemon_card_database.db`. |
| `tools/api_manager.py` | Legacy SQLite AI tool | Old AI Logic Factory client targeting `sqlite3` `data/ptcg_ai_tool.db` (`go-model.com` / `openrouter.ai`); replaced by `backend/services/ai_assistant/client.py`. |
| `tools/bridge_manager.py` | Legacy SQLite bridge | Old `sqlite3` + `api.pokemontcg.io/v2/cards` + `imagehash` matcher; replaced by PostgreSQL bindings and TCGDex/Limitless bridges. |
| `tools/crawler_progress.json` | Legacy checkpoint file | Leftover progress state referenced only by retired `crawler_app.py.bak`. |
| `tools/create_english_db.py` | Legacy SQLite DB builder | Creates retired `data/english_card_database.db` SQLite schema. |
| `tools/db_logic.py` | Legacy SQLite AI pipeline | Old AI Factory worker targeting `pokemon_card_database.db` + `ptcg_ai_tool.db`; replaced by `backend/services/logic_extractor/`. |
| `tools/db_migration.py` | Legacy SQLite migration | Adds columns to retired SQLite `pokemon_card_database.db`; project uses PostgreSQL (`backend/database.py` & `backend/migrations/`). |
| `tools/fix_search.js` | One-off patch script | Historical Node.js one-off patch script that rewrote an older version of `backend/routes.py`. |
| `tools/limitless_db_crawler.py` | Legacy SQLite Limitless scraper | Writes directly to retired SQLite `pokemon_card_database.db` and `english_card_database.db`. Preserved here in case its `/cards/en/` link parsing helper is referenced later. |
| `tools/limitless_jp_parse_test.py` | Standalone local parse scratchpad | Standalone offline HTML parsing scratchpad (not wired into any test suite, CI job, or backend runtime). |
| `tools/main.py` | Legacy Streamlit UI | Streamlit UI for the retired SQLite `ptcg_ai_tool.db` AI Factory (`db_logic.py`). |
| `tools/main_gui.py` | Legacy Tkinter desktop GUI | Local desktop wrapper around the superseded `deck_importer.py` scraper; replaced by web admin APIs (`deck_updater.py`). |
| `tools/search_block.txt` | One-off scratch snippet | Leftover text snippet from the historical `fix_search.js` route refactor. |
| `tools/update_schema.py` | Legacy SQLite migration | `ALTER TABLE cards` script for retired SQLite `pokemon_card_database.db`. |
| `tools/archive/limitless_lab.py` | Experimental Flask lab | Standalone prototype referencing missing `limitless_lab.html`; superseded by `backend/services/limitless_decks/`. |

## Retained Reference Scrapers (3 — Intentionally Not Archived)

The following 3 reference files contain valuable parsing logic under active review/extraction (Worker 1A) and are intentionally kept at their original paths:

1. `參考資料/HK/official_hk.py` — Reference HK/TW official scraper containing `RARITY_CODES` (`?rarity[]=` 21 rarity codes), `artist`, `evolves_to`, and `_detect_rules` extraction logic.
2. `tools/RarityFinder.py` — Reference TW official `?rarity[]=` scraper logic.
3. `tools/archive/translation_lab.py` — Reference `ptcgsp.com` precision matcher using `set_code` + `set_number` verification.

## Other Active or Deferred Files Left In Place

- **Active runtime/ops assets (kept)**:
  - `scripts/backup_user_data.sh` — Referenced by `backend/services/user_backup.py` and `docs/BACKUP_RESTORE.md`.
  - `參考資料/HK/擴充包彈窗完整HTML路徑.html` — Offline expansion modal HTML reference used as fallback in `backend/services/crawler/crawler.py`.
  - `參考資料/` HTML snapshots — Static HTML parser reference captures (non-executable).
