"""Wave 4.3 — Audit A Packages E–H + Audit B P1-14~17 offline, Node JS, and real PG16+pgvector tests."""
import json
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

import test_phase4_1_jobs_and_locks as base


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND_JS = ROOT / "frontend" / "js"
NODE_BIN = "/opt/codexhost-node/bin/node"


def setUpModule():
    global shop, rebuild, resolver, search_index, ll_parser, ll_repo, ll_updater, ll_rematcher
    global meta_field, tagger, indexer, regulation, data_health, jobs, database
    base.setUpModule()
    database = base.database
    jobs = base.jobs
    from services.deck_importer import (
        card_resolver as resolver,
        deck_updater as shop,
        rebuild_search_index as rebuild,
        search_index,
    )
    from services.limitless_decks import (
        meta_field,
        parser as ll_parser,
        rematcher as ll_rematcher,
        repository as ll_repo,
        updater as ll_updater,
    )
    from services.card_roles import tagger
    from services.ai_assistant import indexer
    from services import data_health, regulation


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1])


class OfflineAndFrontendTests(unittest.TestCase):
    def test_package_e_legacy_archived_and_validator_rejects_malformed_shop_payload(self):
        self.assertFalse((BACKEND / "services/deck_importer/deck_importer.py").exists())
        self.assertTrue((ROOT / "legacy_archive/backend/services/deck_importer/deck_importer.py").exists())
        readme = (ROOT / "legacy_archive/README.md").read_text(encoding="utf-8")
        self.assertIn("backend/services/deck_importer/deck_importer.py", readme)

        for bad in (
            [{"variant_id": "img.jpg", "張數": 2}],
            [],
            [{"variant_id": "v_12", "張數": 0}],
            [{"variant_id": "v_12", "張數": -3}],
            [{"variant_id": "v_12"}],
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                shop.validate_raw_deck_detail(bad)

        merged, total_qty = shop.validate_raw_deck_detail([
            {"variant_id": "v_10", "張數": 2},
            {"variant_id": 10, "張数": "2"},
            {"variant_id": "25", "count": 1},
        ])
        self.assertEqual(merged, [{"variant_id": 10, "張數": 4}, {"variant_id": 25, "張數": 1}])
        self.assertEqual(total_qty, 5)

        # JSONB already-decoded list/dict skills + positive count guard
        payload = resolver.card_row_to_payload(
            {
                "card_id": "tw1",
                "name": "小火龍",
                "card_type": "Pokémon",
                "skills_json": [{"name": "火花", "damage": "30"}],
            },
            count=2,
            include_logic=False,
        )
        self.assertEqual(len(payload), 2)
        self.assertEqual(payload[0]["skills"], [{"name": "火花", "damage": "30"}])
        self.assertEqual(resolver.card_row_to_payload({"card_id": "tw1", "name": "小火龍"}, count=0), [])

    def test_package_f_limitless_parser_thousands_iso_date_strict_lang_and_count(self):
        html = """
        <div class="infobox">
            <div class="infobox-heading">Regional 2026</div>
            <div class="infobox-line">2026-12-01 • 1,234 Players • Standard • Tokyo</div>
        </div>
        """
        info = ll_parser._parse_infobox(ll_parser.BeautifulSoup(html, "html.parser"))
        self.assertEqual(info["date"], "2026-12-01")
        self.assertEqual(info["players"], 1234)
        self.assertEqual(info["title"], "Regional 2026")

        idx_html = """
        <table>
          <tr data-date="2026-12-01" data-name="Worlds" data-players="1,234" data-format="standard">
            <td><a href="/tournaments/567">Worlds</a></td>
          </tr>
        </table>
        """
        parsed_idx = ll_parser.parse_global_tournament_index(idx_html)
        self.assertEqual(len(parsed_idx), 1)
        self.assertEqual(parsed_idx[0]["players"], 1234)

        wrong_lang_html = """
        <div class="decklist-column">
          <div class="decklist-column-heading">Pokémon (2)</div>
          <div class="decklist-card" data-set="OBF" data-number="125">
            <a class="card-link" href="/cards/en/OBF/125">
              <span class="card-count">2</span>
              <span class="card-name">Charizard ex</span>
            </a>
          </div>
        </div>
        """
        with self.assertRaises(ValueError):
            ll_parser.parse_decklist(wrong_lang_html, language="jp", mode="normal")

        zero_count_html = wrong_lang_html.replace("/cards/en/", "/cards/jp/").replace(">2<", ">0<")
        with self.assertRaises(ValueError):
            ll_parser.parse_decklist(zero_count_html, language="jp", mode="normal")

        valid_jp_html = wrong_lang_html.replace("/cards/en/", "/cards/jp/")
        valid = ll_parser.parse_decklist(valid_jp_html, language="jp", mode="normal")
        self.assertEqual(valid["total_cards"], 2)
        self.assertTrue(valid["raw_hash"])

        interleaved = ll_updater._interleave_regions(
            {"global": [{"tournament_id": "g1"}, {"tournament_id": "g2"}],
             "jp": [{"tournament_id": "jp-1"}, {"tournament_id": "jp-2"}]},
            ["global", "jp"],
            start_offset=0,
        )
        self.assertEqual([t["tournament_id"] for t in interleaved], ["g1", "jp-1", "g2", "jp-2"])
        rotated = ll_updater._interleave_regions(
            {"global": [{"tournament_id": "g1"}], "jp": [{"tournament_id": "jp-1"}]},
            ["global", "jp"],
            start_offset=1,
        )
        self.assertEqual([t["tournament_id"] for t in rotated], ["jp-1", "g1"])

    def test_package_g_embeddings_pre_enqueue_validation_and_policy(self):
        for bad_kwargs in (
            {"source_type": "invalid"},
            {"batch_size": 0},
            {"batch_size": 256},
            {"batch_size": True},
            {"max_items": 0},
            {"max_items": -5},
            {"max_items": "abc"},
            {"max_items": True},
        ):
            with self.assertRaises(ValueError, msg=str(bad_kwargs)):
                indexer.validate_rebuild_options(**bad_kwargs)
        self.assertEqual(indexer.validate_rebuild_options("cards", 32, 100), ("cards", 32, 100))
        self.assertFalse(indexer.INDEXED_SOURCE_POLICY["shop_decks_indexed"])

    def test_package_h_admin_function_js_contracts_and_state_machines(self):
        admin_js_path = json.dumps(str(FRONTEND_JS / "admin_function.js"))
        script = f"""
        const fs = require('fs');
        const vm = require('vm');
        const code = fs.readFileSync({admin_js_path}, 'utf8');

        const timers = [];
        const alerts = [];
        const calls = [];
        let fetchImpl = null;

        const Vue = {{
            ref: (v) => ({{ value: v }}),
            reactive: (o) => o,
            computed: (fn) => ({{ get value() {{ return fn(); }} }}),
        }};

        const sandbox = {{
            Vue,
            console,
            Date,
            Math,
            Set,
            URLSearchParams,
            encodeURIComponent,
            JSON,
            Number,
            String,
            Array,
            Object,
            Boolean,
            Promise,
            alert: (m) => alerts.push(String(m)),
            confirm: () => true,
            prompt: () => '',
            setTimeout: (fn, ms) => {{ const id = timers.length + 1; timers.push({{ id, fn, ms, cleared: false }}); return id; }},
            clearTimeout: (id) => {{ const t = timers.find(x => x.id === id); if (t) t.cleared = true; }},
            fetch: (url, opts) => {{ calls.push({{ url, opts }}); return fetchImpl(url, opts); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext(code, sandbox);
        const api = sandbox.useAdminUpdate();

        (async () => {{
            const out = {{}};

            // 1) Double-click synchronous guard + Idempotency-Key + 409 resume
            let resolvePost;
            fetchImpl = (url, opts) => {{
                if (url === '/api/admin/deck-update/daily') {{
                    return new Promise(r => {{ resolvePost = () => r({{ status: 409, ok: false, json: async () => ({{ holder: {{ run_id: 'run-409' }}, error: 'busy' }}) }}); }});
                }}
                if (url === '/api/admin/deck-update/status') {{
                    return Promise.resolve({{ status: 200, ok: true, json: async () => ({{ success: true, status: {{ running: true, mode: 'daily', progress: 42, message: 'tracking 409' }} }}) }});
                }}
                return Promise.resolve({{ status: 200, ok: true, json: async () => ({{ success: true }}) }});
            }};
            const p1 = api.startDailyUpdate();
            const p2 = api.startDailyUpdate(); // double-click blocked synchronously!
            resolvePost();
            await Promise.all([p1, p2]);
            await new Promise(r => setImmediate(r));
            const dailyPosts = calls.filter(c => c.url === '/api/admin/deck-update/daily');
            out.doubleClickPosts = dailyPosts.length;
            out.hasIdempotencyKey = Boolean(dailyPosts[0].opts.headers['Idempotency-Key']);
            out.resumedRunId = api.dailyUpdateState.run_id;
            out.resumedProgress = api.dailyUpdateState.progress;

            // 2) Isolated shop channels: full status must NOT overwrite dailyUpdateState.running
            fetchImpl = async (url) => ({{ status: 200, ok: true, json: async () => ({{ success: true, status: {{ running: true, mode: 'full', progress: 77, message: 'full running' }} }}) }});
            await api.loadDeckUpdateStatus();
            out.fullRunning = api.fullUpdateState.running;
            out.fullProgress = api.fullUpdateState.progress;
            out.dailyNotRunning = !api.dailyUpdateState.running;

            // 3) Monotonic requestSeq discards stale out-of-order response
            let rSlow, rFast;
            let n = 0;
            fetchImpl = () => {{
                n += 1;
                if (n === 1) return new Promise(r => {{ rSlow = () => r({{ status: 200, ok: true, json: async () => ({{ success: true, status: {{ running: true, progress: 10, message: 'stale' }} }}) }}); }});
                return new Promise(r => {{ rFast = () => r({{ status: 200, ok: true, json: async () => ({{ success: true, status: {{ running: true, progress: 90, message: 'fresh' }} }}) }}); }});
            }};
            const s1 = api.pollLimitlessUpdate();
            const s2 = api.pollLimitlessUpdate();
            rFast();
            await s2;
            rSlow();
            await s1;
            out.seqProgress = api.limitlessUpdateState.progress;
            out.seqMessage = api.limitlessUpdateState.message;

            // 4) Bounded error backoff (3 consecutive errors stops retrying & sets connectionStatus='unknown')
            let timerBefore = timers.length;
            fetchImpl = async () => ({{ status: 503, ok: false, json: async () => ({{}}) }});
            await api.pollLimitlessUpdate(); // err 1 -> scheduled
            const t1 = timers[timers.length - 1];
            await t1.fn(); // err 2 -> scheduled
            const t2 = timers[timers.length - 1];
            const countBeforeThird = timers.length;
            await t2.fn(); // err 3 -> stops!
            out.boundedStopped = timers.length === countBeforeThird;
            out.connectionUnknown = api.limitlessUpdateState.connectionStatus === 'unknown';
            out.preservedProgress = api.limitlessUpdateState.progress === 90;

            // 5) TW crawler mutual exclusion: customUrl allows empty selectedExpansions
            api.selectedExpansions.value = ['SV8'];
            api.customUrl.value = 'https://asia.pokemon-card.com/tw/card-search/list/?keyword=test';
            api.updateState.running = false;
            calls.length = 0;
            fetchImpl = async (url, opts) => ({{ status: 202, ok: true, json: async () => ({{ success: true, run_id: 'tw-1' }}) }});
            await api.startUpdate();
            const twPost = calls.find(c => c.url === '/api/crawler/start');
            const twBody = JSON.parse(twPost.opts.body);
            out.twCustomUrlSent = twBody.custom_url;
            out.twExpansionsCleared = Array.isArray(twBody.target_expansion_codes) && twBody.target_expansion_codes.length === 0;

            // 6) checkVersion non-200 sets status='unknown' (NOT ok)
            fetchImpl = async () => ({{ status: 502, ok: false, json: async () => ({{ success: false, status: 'unknown', error: 'upstream 503', local: {{ total_cards: 50, last_update: '2026-01-01' }}, official: null }}) }});
            await api.checkVersion();
            out.checkVersionUnknown = api.versionInfo.status === 'unknown' && api.versionInfo.officialCount === null;

            // 7) clearAllDecks sends clear_id_mapping flag explicitly
            calls.length = 0;
            fetchImpl = async () => ({{ status: 200, ok: true, json: async () => ({{ success: true, message: 'ok' }}) }});
            api.clearIdMapping.value = false;
            await api.clearAllDecks();
            const clearDefault = JSON.parse(calls.find(c => c.url === '/api/admin/deck-update/clear').opts.body);
            calls.length = 0;
            api.clearIdMapping.value = true;
            await api.clearAllDecks();
            const clearOptIn = JSON.parse(calls.find(c => c.url === '/api/admin/deck-update/clear').opts.body);
            out.clearDefaultFalse = clearDefault.clear_id_mapping === false;
            out.clearOptInTrue = clearOptIn.clear_id_mapping === true;

            // 8) openJPUpdateModal reconnects active status
            calls.length = 0;
            fetchImpl = async (url) => ({{ status: 200, ok: true, json: async () => (url.includes('status') ? {{ is_running: true, progress: 55, message: 'reconnected', logs: [] }} : {{ status: 'success', sets: [] }}) }});
            api.openJPUpdateModal();
            await new Promise(r => setImmediate(r));
            out.jpReconnected = calls.some(c => c.url === '/api/limitless-jp/status') && api.jpUpdateState.progress === 55;

            // 9) Manual Limitless update uses async: true and tracks /jobs/<run_id>
            calls.length = 0;
            fetchImpl = async (url) => {{
                if (url.includes('/update/deck/')) return {{ status: 202, ok: true, json: async () => ({{ success: true, run_id: 'manual-run-9' }}) }};
                if (url === '/api/admin/auto-update/jobs/manual-run-9') return {{ status: 200, ok: true, json: async () => ({{ success: true, job: {{ status: 'succeeded', summary: {{ message: 'done' }} }} }}) }};
                return {{ status: 200, ok: true, json: async () => ({{ success: true, stats: {{}} }}) }};
            }};
            api.limitlessManualDeck.value = 'jp-70083';
            await api.updateLimitlessDeck();
            await new Promise(r => setImmediate(r));
            const manualCall = calls.find(c => c.url.includes('/update/deck/'));
            out.manualAsyncSent = JSON.parse(manualCall.opts.body).async === true;
            out.manualJobPolled = calls.some(c => c.url === '/api/admin/auto-update/jobs/manual-run-9');
            out.manualDone = api.limitlessManualState.status === 'succeeded' && !api.limitlessManualState.running;

            // 10) scanDataHealth resets running=false in finally on network failure
            fetchImpl = async () => {{ throw new Error('offline'); }};
            await api.scanDataHealth();
            out.scanFinallyReset = api.dataHealthState.running === false;

            // 11) acknowledgeDataHealth failure keeps modal open & acknowledged=false
            api.showDataHealthModal.value = true;
            api.dataHealthState.report = {{ id: 7, data_generation: 'gen-7', acknowledged: false }};
            fetchImpl = async () => ({{ status: 500, ok: false, json: async () => ({{ success: false, error: 'db down' }}) }});
            await api.acknowledgeDataHealth();
            out.ackFailedKeptOpen = api.showDataHealthModal.value === true && api.dataHealthState.report.acknowledged === false;

            // 12) repairDataHealth sends report_id & data_generation
            calls.length = 0;
            fetchImpl = async () => ({{ status: 202, ok: true, json: async () => ({{ success: true, run_id: 'rep-7', status: {{ repairing: true }} }}) }});
            await api.repairDataHealth();
            const repCall = calls.find(c => c.url === '/api/admin/data-health/repair');
            const repBody = JSON.parse(repCall.opts.body);
            out.repairBoundReport = repBody.report_id === 7 && repBody.data_generation === 'gen-7';

            console.log(JSON.stringify(out));
        }})();
        """
        res = _run_node(script)
        for key, val in res.items():
            if key == "doubleClickPosts":
                self.assertEqual(val, 1, res)
            elif key == "resumedRunId":
                self.assertEqual(val, "run-409", res)
            elif key == "resumedProgress":
                self.assertEqual(val, 42, res)
            elif key == "fullProgress":
                self.assertEqual(val, 77, res)
            elif key == "seqProgress":
                self.assertEqual(val, 90, res)
            elif key == "seqMessage":
                self.assertEqual(val, "fresh", res)
            elif key == "twCustomUrlSent":
                self.assertIn("asia.pokemon-card.com", val, res)
            else:
                self.assertTrue(val, f"{key} failed: {res}")

    def test_audit_b_io_manager_js_p1_14_and_p1_16_races_and_guards(self):
        io_js_path = json.dumps(str(FRONTEND_JS / "io_manager.js"))
        script = f"""
        const fs = require('fs');
        const vm = require('vm');
        const code = fs.readFileSync({io_js_path}, 'utf8');

        const alerts = [];
        const openedTabs = [];
        let fetchImpl = null;
        const calls = [];

        const Vue = {{
            ref: (v) => ({{ value: v }}),
            reactive: (o) => o,
            computed: (fn) => ({{ get value() {{ return fn(); }} }}),
            watch: () => {{}},
        }};

        const sandbox = {{
            Vue,
            console,
            Date,
            Math,
            Set,
            URLSearchParams,
            encodeURIComponent,
            JSON,
            Number,
            String,
            Array,
            Object,
            Boolean,
            Promise,
            window: {{ location: {{ origin: 'https://test.local' }} }},
            alert: (m) => alerts.push(String(m)),
            setTimeout,
            clearTimeout,
            fetch: (url, opts) => {{ calls.push({{ url, opts }}); return fetchImpl(url, opts); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext(code, sandbox);

        const deck = Vue.ref([]);
        const deckName = Vue.ref('');
        const workspaceAPI = {{
            openImportedDeckTab: (payload) => {{ openedTabs.push(payload); return true; }},
        }};
        const api = sandbox.useIOManager(deck, () => true, deckName, workspaceAPI);

        (async () => {{
            const out = {{}};

            // P1-14 (a): Rapid switch Deck A -> Deck B discards slow Deck A detail/combo
            let resolveA;
            fetchImpl = (url) => {{
                if (url === '/api/limitless-decks/deck-A') {{
                    return new Promise(r => {{ resolveA = () => r({{ json: async () => ({{ success: true, deck: {{ deck_id: 'deck-A', title: 'Deck A' }}, available: {{ tw: {{ normal: true }}, jp: {{ normal: true }} }} }}) }}); }});
                }}
                if (url === '/api/limitless-decks/deck-B') {{
                    return Promise.resolve({{ json: async () => ({{ success: true, deck: {{ deck_id: 'deck-B', title: 'Deck B' }}, available: {{ tw: {{ normal: true, bling: false }}, jp: {{ normal: true, bling: false }} }} }}) }});
                }}
                if (url.includes('/cards?')) {{
                    return Promise.resolve({{ json: async () => ({{ success: true, cards: [{{ card_name: 'CardB', count: 4 }}] }}) }});
                }}
                if (url === '/api/limitless-decks/deck-B/combo') {{
                    return Promise.resolve({{ json: async () => ({{ success: true, combo: {{ combo_key: 'combo-B', label_zh: '組合B' }} }}) }});
                }}
                return Promise.resolve({{ json: async () => ({{ success: false }}) }});
            }};

            const pA = api.openLimitlessDeck({{ entry_id: 'eA', deck_id: 'deck-A', player_name: 'Alice', placement: 1 }});
            const pB = api.openLimitlessDeck({{ entry_id: 'eB', deck_id: 'deck-B', player_name: 'Bob', placement: 2 }});
            await pB;
            resolveA();
            await pA;
            out.raceKeptB = api.selectedLimitlessDeck.value.deck.deck_id === 'deck-B';
            out.raceKeptEntryB = api.selectedLimitlessDeck.value.deck.entry_id === 'eB' && api.selectedLimitlessDeck.value.deck.player_name === 'Bob';
            out.raceKeptComboB = api.selectedLimitlessCombo.value && api.selectedLimitlessCombo.value.combo_key === 'combo-B';

            // P1-14 (b): Empty mode guard blocks bling import when bling unavailable
            api.limitlessMode.value = 'bling';
            out.blingUnavailable = api.isLimitlessModeAvailable('bling') === false;
            calls.length = 0;
            await api.importLimitlessDeck();
            out.emptyModeBlockedFetch = calls.length === 0;

            // P1-14 (c): Import with missing cards pauses for preview/confirm, preserves frozen meta & missing_cards
            api.limitlessMode.value = 'normal';
            fetchImpl = async (url) => ({{
                status: 200,
                text: async () => JSON.stringify({{
                    success: true,
                    name: 'Deck B TW',
                    deck: [{{ card_id: 'tw1', name: '小火龍' }}],
                    missing: [{{ jp_name: '欠品', jp_code: 'SV8 99', count: 2 }}],
                    imported_count: 1,
                }}),
            }});
            await api.importLimitlessDeck();
            out.pausedBeforeConfirm = openedTabs.length === 0 && api.importMissingNotice.value && api.importMissingNotice.value.pendingConfirm === true;
            api.confirmPendingMissingImport();
            out.confirmedOpened = openedTabs.length === 1;
            out.preservedMeta = openedTabs[0].meta.entry_id === 'eB'
                && openedTabs[0].meta.player === 'Bob'
                && openedTabs[0].meta.placement === 2
                && openedTabs[0].meta.missing_cards.length === 1;

            // P1-16 (a): Reopening JP deck library refreshes even when jpDecks is non-empty
            let jpCallCount = 0;
            fetchImpl = async (url) => {{
                jpCallCount += 1;
                return {{ json: async () => ({{ success: true, decks: [{{ code: 'DK_' + jpCallCount, title: 'Deck ' + jpCallCount }}], page: 1, pages: 1 }}) }};
            }};
            await api.openJpDeckLibrary();
            await api.openJpDeckLibrary();
            out.jpReopenRefreshed = jpCallCount === 2 && api.jpDecks.value[0].code === 'DK_2';

            // P1-16 (b): Out-of-order JP search discards stale response
            let resolveSlowSearch;
            let sIdx = 0;
            fetchImpl = () => {{
                sIdx += 1;
                if (sIdx === 1) {{
                    return new Promise(r => {{ resolveSlowSearch = () => r({{ json: async () => ({{ success: true, decks: [{{ code: 'OLD' }}], page: 1, pages: 1 }}) }}); }});
                }}
                return Promise.resolve({{ json: async () => ({{ success: true, decks: [{{ code: 'NEW' }}], page: 1, pages: 1 }}) }});
            }};
            const sp1 = api.searchJpDecks(1);
            const sp2 = api.searchJpDecks(1);
            await sp2;
            resolveSlowSearch();
            await sp1;
            out.jpSearchRaceKeptNew = api.jpDecks.value[0].code === 'NEW';

            // P1-16 (c): JP load missing cards previews before opening tab; cancel opens nothing
            openedTabs.length = 0;
            fetchImpl = async () => ({{ json: async () => ({{ success: true, name: 'JP Partial', deck: [{{ card_id: 'tw1' }}], missing_cards: [{{ variant_id: '999', name_jp: '未收錄', count: 1 }}] }}) }});
            await api.loadJpDeck('DK_PARTIAL');
            out.jpPausedForMissing = openedTabs.length === 0 && api.importMissingNotice.value.pendingConfirm === true;
            api.closeImportMissingNotice();
            out.jpCancelOpenedNothing = openedTabs.length === 0;

            console.log(JSON.stringify(out));
        }})();
        """
        res = _run_node(script)
        for key, val in res.items():
            self.assertTrue(val, f"{key} failed: {res}")


class PostgreSQL16Wave43Tests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    api = base.PostgreSQL16Tests.api
    wait_terminal = base.PostgreSQL16Tests.wait_terminal

    @classmethod
    def setUpClass(cls):
        base.PostgreSQL16Tests.setUpClass.__func__(cls)

    def setUp(self):
        base.PostgreSQL16Tests.setUp(self)
        self.routes = base.routes
        regulation.invalidate_standard_marks()
        self.sql("""TRUNCATE cards, jp_cards, expansion_sets, jp_expansion_sets,
            imported_decks, deck_cards, deck_search_index, deck_search_index_staging,
            shop_detail_queue, shop_source_bounds, id_mapping,
            limitless_tournaments, limitless_decks, limitless_tournament_deck_entries,
            limitless_deck_cards, limitless_deck_snapshots, limitless_deck_staging,
            limitless_card_mapping, limitless_update_logs,
            format_archetype_briefs, format_brief_revisions, format_window_cache,
            format_meta_reset_backups,
            card_role_tags, card_role_label_progress,
            ai_embeddings, ai_embedding_cursors,
            data_health_reports, card_locale_bindings, provisional_cards,
            logical_cards, card_printings, external_card_aliases
            RESTART IDENTITY CASCADE""")
        self.sql("UPDATE deck_search_index_state SET active_generation = 0 WHERE id = 1")
        self.sql("UPDATE format_meta_state SET reset_epoch = 0 WHERE id = 1")
        self.sql("UPDATE regulation_state SET version = 1 WHERE id = 1")
        self.sql("UPDATE regulation_settings SET is_standard = (mark IN ('F','G','H','I','J'))")

    def one(self, query, params=()):
        return self.sql(query, params)[0]

    # =========================================================================
    # Package E — Shop Deck Quarantine, Fence, Backlog, Bounds, Atomic Rebuild,
    #             and Audit B P1-17 Multi-Term AND + Typed Variant ID Search
    # =========================================================================

    def test_package_e_shop_quarantine_generation_fence_backlog_and_bounds(self):
        self.sql("""INSERT INTO cards(card_id, card_type, name, japanese_name, set_code, set_number, regulation_mark)
                    VALUES ('c10', 'Pokémon', '噴火龍ex', 'リザードンex', 'SV3', '066', 'G')""")
        self.sql("INSERT INTO id_mapping(external_variant_id, local_card_id) VALUES (10, 'c10')")

        # Seed valid published deck with detail_generation = 2
        with patch.object(shop, "fetch_deck_from_api", return_value=[{"variant_id": "v_10", "張數": 4}]):
            self.assertEqual(shop.process_deck_detail("DK_GOOD", fetch_seq=2), "new")
        good_before = self.one("SELECT card_list, detail_generation, detail_updated_at FROM imported_decks WHERE deck_code='DK_GOOD'")
        self.assertEqual(json.loads(good_before["card_list"]), [{"id": 10, "c": 4}])
        self.assertEqual(good_before["detail_generation"], 2)

        # Malformed payload -> quarantined, published version untouched!
        with patch.object(shop, "fetch_deck_from_api", return_value=[{"variant_id": "img.jpg", "張數": 2}]):
            self.assertEqual(shop.process_deck_detail("DK_GOOD", fetch_seq=3), "quarantined")
        good_after_bad = self.one("SELECT card_list, detail_status, detail_generation, detail_updated_at FROM imported_decks WHERE deck_code='DK_GOOD'")
        self.assertEqual(good_after_bad["card_list"], good_before["card_list"])
        self.assertEqual(good_after_bad["detail_status"], "quarantined")
        self.assertEqual(good_after_bad["detail_generation"], 2)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM deck_search_index")["n"], 1)
        self.assertEqual(self.one("SELECT state FROM shop_detail_queue WHERE deck_code='DK_GOOD'")["state"], "quarantined")

        # Late stale fetch_seq=1 (< detail_generation=2) must NOT overwrite committed version!
        with patch.object(shop, "fetch_deck_from_api", return_value=[{"variant_id": "v_10", "張數": 1}]):
            self.assertEqual(shop.process_deck_detail("DK_GOOD", fetch_seq=1), "stale")
        self.assertEqual(
            json.loads(self.one("SELECT card_list FROM imported_decks WHERE deck_code='DK_GOOD'")["card_list"]),
            [{"id": 10, "c": 4}],
        )

        # Duplicate deck codes across list pages -> 1 parent row + accurate new vs updated + source normalized
        sample_page = [{"code": "DK_DUP", "date": "2026-12-01", "title": "Dup Deck", "image_url": "https://img/1.png", "source": "DJ"}]
        st = shop.UpdateState()
        with patch.object(shop, "_fetch_with_retry", return_value=Mock(text="<html></html>")), \
             patch.object(shop, "parse_deck_articles", return_value=sample_page):
            found1, new1, err1 = shop.crawl_list_page("DJ", 1, [], state=st)
            found2, new2, err2 = shop.crawl_list_page("DJ", 2, [], state=st)
        self.assertEqual((found1, new1, err1), (1, 1, 0))
        self.assertEqual((found2, new2, err2), (1, 0, 0))
        self.assertEqual((st.decks_new, st.decks_updated), (1, 1))
        dup_row = self.one("SELECT source, list_updated_at FROM imported_decks WHERE deck_code='DK_DUP'")
        self.assertEqual(dup_row["source"], "jp")
        self.assertIsNotNone(dup_row["list_updated_at"])

        # Persistent backlog beyond DETAIL_FETCH_CAP (overflow never dropped; _backfill_codes drains remaining!)
        for code in ("DK_Q1", "DK_Q2", "DK_Q3", "DK_Q4"):
            self.sql("INSERT INTO imported_decks(deck_code, title, source) VALUES (%s, %s, 'jp')", (code, code))
        with closing(database.get_db_connection()) as conn:
            shop._enqueue_detail_codes(conn.cursor(), ["DK_Q1", "DK_Q2", "DK_Q3", "DK_Q4"], source="DJ")
            conn.commit()
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM shop_detail_queue WHERE state='pending'")["n"], 4)
        batch1 = shop._backfill_codes(2, None)
        self.assertEqual(len(batch1), 2)
        for code in batch1:
            with patch.object(shop, "fetch_deck_from_api", return_value=[{"variant_id": "v_10", "張數": 2}]):
                self.assertEqual(shop.process_deck_detail(code), "new")
        batch2 = shop._backfill_codes(2, None)
        self.assertEqual(len(batch2), 2)
        self.assertTrue(set(batch1).isdisjoint(set(batch2)))

        # Source bounds preservation on probe failure (fail-closed raise + probe_status='unknown', known bounds kept!)
        shop._record_source_bounds("DJ", pages=12, per_page=18, last_page_count=2, total=200)
        with patch.object(shop, "_fetch_with_retry", side_effect=RuntimeError("network down")):
            with self.assertRaises(RuntimeError):
                shop.detect_total_pages("DJ")
        bound = shop.get_source_bounds("DJ")
        self.assertEqual((bound["known_pages"], bound["known_total"], bound["probe_status"]), (12, 200, "unknown"))

    def test_package_e_atomic_search_index_rebuild_interleaved_and_crash_safe(self):
        self.sql("""INSERT INTO cards(card_id, card_type, name, set_code, set_number)
                    VALUES ('c1', 'Pokémon', '小火龍', 'SV3', '1'), ('c2', 'Pokémon', '噴火龍ex', 'SV3', '2')""")
        self.sql("INSERT INTO id_mapping(external_variant_id, local_card_id) VALUES (1, 'c1'), (2, 'c2')")
        self.sql("""INSERT INTO imported_decks(deck_code, title, card_list, detail_generation)
                    VALUES ('D1', 'Deck 1', '[{"id": 1, "c": 2}]', 1),
                           ('D2', 'Deck 2', '[{"id": 2, "c": 3}]', 1)""")
        d1_id = self.one("SELECT id FROM imported_decks WHERE deck_code='D1'")["id"]
        d2_id = self.one("SELECT id FROM imported_decks WHERE deck_code='D2'")["id"]
        self.sql("INSERT INTO deck_search_index(deck_id, card_name, count) VALUES (%s, '舊索引卡', 9)", (d1_id,))

        # 1) Crash mid-rebuild -> old live deck_search_index MUST remain intact!
        def crash_hook(gen, processed):
            raise RuntimeError("mid-rebuild crash")

        with self.assertRaises(RuntimeError):
            rebuild._rebuild(batch_hook=crash_hook)
        self.assertEqual(self.sql("SELECT card_name, count FROM deck_search_index"), [{"card_name": "舊索引卡", "count": 9}])

        # 2) Interleaved incremental update + concurrent live reader sees non-empty index during rebuild!
        observed_reader_rows = []
        interleaved = [False]

        def interleave_hook(gen, processed):
            if interleaved[0]:
                return
            interleaved[0] = True
            with closing(database.get_db_connection()) as reader:
                cur = reader.cursor()
                cur.execute("SELECT card_name, count FROM deck_search_index")
                observed_reader_rows.extend(cur.fetchall())
            # Mutate D1 and add D3 mid-rebuild!
            with closing(database.get_db_connection()) as writer:
                cur = writer.cursor()
                cur.execute(
                    "UPDATE imported_decks SET card_list = %s, detail_generation = 2 WHERE id = %s",
                    (json.dumps([{"id": 1, "c": 4}, {"id": 2, "c": 1}]), d1_id),
                )
                cur.execute(
                    "INSERT INTO imported_decks(deck_code, title, card_list, detail_generation) VALUES ('D3', 'Deck 3', %s, 1)",
                    (json.dumps([{"id": 1, "c": 3}]),),
                )
                writer.commit()

        res = rebuild._rebuild(batch_hook=interleave_hook)
        self.assertTrue(res["success"])
        self.assertEqual(observed_reader_rows, [{"card_name": "舊索引卡", "count": 9}])  # Zero empty window!
        d3_id = self.one("SELECT id FROM imported_decks WHERE deck_code='D3'")["id"]
        rows = self.sql("SELECT deck_id, card_name, count FROM deck_search_index ORDER BY deck_id, card_name")
        self.assertEqual(
            rows,
            [
                {"deck_id": d1_id, "card_name": "噴火龍ex", "count": 1},
                {"deck_id": d1_id, "card_name": "小火龍", "count": 4},
                {"deck_id": d2_id, "card_name": "噴火龍ex", "count": 3},
                {"deck_id": d3_id, "card_name": "小火龍", "count": 3},
            ],
        )

    def test_studio_deck_region_applies_before_paging_and_to_the_search_count(self):
        self.sql("""INSERT INTO imported_decks(deck_code, title, deck_date, source, card_list)
                    SELECT 'demo-' || n, 'Example', '2026-12-22', 'jp', '[]' FROM generate_series(1,21) AS n""")
        self.sql("""INSERT INTO imported_decks(deck_code, title, deck_date, source, card_list)
                    VALUES ('older', 'Example', '2026-12-04', 'en','[]'), ('unknown', 'Example', NULL, 'en','[]')""")
        self.sql("""INSERT INTO deck_search_index(deck_id,card_name,count)
                    SELECT id,'Test',1 FROM imported_decks""")
        for query in ('', 'q=Test&'):
            get = lambda params: self.api(self.routes.get_japanese_decks, '/?' + query + params, method='GET')
            status, body = get('source=en')
            self.assertEqual(status, 200, body)
            self.assertEqual((body['total'], body['pages']), (2, 1))
            self.assertEqual(body['latest_dates'], {'jp':'2026-12-22', 'en':'2026-12-04'})
            self.assertEqual([(d['code'], d['source']) for d in body['decks']], [('older', 'en'), ('unknown', 'en')])
            status, body = get('source=jp&page=2')
            self.assertEqual((status, body['total'], body['pages'], len(body['decks'])), (200, 21, 2, 1))
            self.assertEqual(get('source=all')[0], 400)
            self.assertEqual(get('')[1]['total'], 23)

    def test_shop_detail_never_truncates_a_corrupt_list(self):
        self.sql("""INSERT INTO imported_decks(deck_code, title, deck_date, source, card_list)
                    VALUES ('MIX', 'Example', '9999-01-01', 'jp','[{"id":1,"c":1},{"id":1,"c":1.5}]')""")
        status, body = self.api(self.routes.get_japanese_decks, '/', method='GET')
        self.assertEqual(status, 200, body)
        self.assertIsNone(body['decks'][0]['card_count'])
        self.assertFalse(body['latest_dates'])
        status, body = self.api(lambda: self.routes.get_japanese_deck_content('MIX'), '/', method='GET')
        self.assertEqual(status, 422, body)
        self.assertFalse(body['success'])

    def test_package_e_and_audit_b_p1_17_jp_search_multi_term_and_typed_variant_id_and_detail_guard(self):
        self.sql("""INSERT INTO cards(card_id, card_type, name, japanese_name, set_code, set_number) VALUES
                    ('c12', 'Pokémon', '噴火龍ex', 'リザードンex', 'SV3', '066'),
                    ('c45', 'Pokémon', '比雕ex', 'ピジョットex', 'SV3', '089'),
                    ('c123', 'Pokémon', '水箭龜ex', 'カメックスex', 'SV2a', '009')""")
        self.sql("INSERT INTO id_mapping(external_variant_id, local_card_id) VALUES (12, 'c12'), (45, 'c45'), (123, 'c123')")
        self.sql("""INSERT INTO imported_decks(deck_code, title, deck_date, card_list) VALUES
                    ('D_BOTH', 'Charizard Pidgeot', '2026-12-10', '[{"id": 12, "c": 2}, {"id": 45, "c": 2}]'),
                    ('D_ONLY_A', 'Charizard Only', '2026-12-09', '[{"id": 12, "c": 4}]'),
                    ('D_PREFIX_123', 'Blastoise 123', '2026-12-08', '[{"id": 123, "c": 4}]'),
                    ('D_STR_V12', 'String v_12', '2026-12-07', '[{"id": "v_12", "c": 2}]'),
                    ('D_ZERO_12', 'Zero qty', '2026-12-06', '[{"id": 12, "c": 0}]'),
                    ('D_BROKEN', 'Broken JSON', '2026-12-05', '[broken')""")
        # Populate deck_search_index for D_BOTH and D_ONLY_A (leave D_STR_V12 on JSONB live branch!)
        for code, pairs in (("D_BOTH", [("噴火龍ex", 2), ("比雕ex", 2)]), ("D_ONLY_A", [("噴火龍ex", 4)])):
            did = self.one("SELECT id FROM imported_decks WHERE deck_code=%s", (code,))["id"]
            for name, cnt in pairs:
                self.sql("INSERT INTO deck_search_index(deck_id, card_name, count) VALUES (%s, %s, %s)", (did, name, cnt))

        # 1) Multi-term AND across two distinct rows -> ONLY D_BOTH!
        code, body = self.api(self.routes.get_japanese_decks, "/?q=%E5%99%B4%E7%81%AB%E9%BE%8D%20%E6%AF%94%E9%9B%95", method="GET")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["total"], 1)
        self.assertEqual([d["code"] for d in body["decks"]], ["D_BOTH"])

        # 2) Single term variant 12 matches D_BOTH, D_ONLY_A, D_STR_V12; NEVER D_PREFIX_123 (12 vs 123) or D_ZERO_12!
        code, body = self.api(self.routes.get_japanese_decks, "/?q=%E5%99%B4%E7%81%AB%E9%BE%8D", method="GET")
        self.assertEqual(code, 200, body)
        codes = {d["code"] for d in body["decks"]}
        self.assertEqual(codes, {"D_BOTH", "D_ONLY_A", "D_STR_V12"})
        self.assertEqual(body["total"], len(body["decks"]))

        # 3) Detail endpoint rejects corrupt JSON (HTTP 500) and skips zero count
        code, broken = self.api(lambda: self.routes.get_japanese_deck_content("D_BROKEN"), "/", method="GET")
        self.assertEqual(code, 500, broken)
        self.assertFalse(broken["success"])
        code, zero_res = self.api(lambda: self.routes.get_japanese_deck_content("D_ZERO_12"), "/", method="GET")
        self.assertEqual(code, 200, zero_res)
        self.assertEqual(zero_res["deck"], [])

    # =========================================================================
    # Package F — Limitless Atomic Mode Publish, Swapped Pairs, Entries, Budget,
    #             Empty Import Guard, and Rematcher Durability/Rollback
    # =========================================================================

    def test_studio_event_import_checks_the_selected_active_entry_and_rechecks_after_matching(self):
        self.sql("INSERT INTO limitless_tournaments(tournament_id, title, source_region) VALUES ('T','Cup','jp')")
        self.sql("INSERT INTO limitless_decks(deck_id, tournament_id, title) VALUES ('A','T','First'),('B','T','Other')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id, language, mode, section, line_order, count, card_name)
                    VALUES ('A','jp','normal','pokemon',1,2,'Test')""")
        self.sql("""INSERT INTO limitless_tournament_deck_entries
                    (entry_id,tournament_id,deck_id,player_name,placement,is_active) VALUES
                    ('E1','T','A','Ada',1,true), ('E2','T','A','Jay',2,true),
                    ('old','T','A','Old',3,false), ('other','T','B','Different',4,true)""")
        def submit(entry_id):
            return self.api(lambda: self.routes.import_limitless_deck.__wrapped__('A'),
                            body={'entry_id':entry_id,'use_tcgdex':False})
        with patch.object(ll_repo, '_tw_import_card', return_value=None) as match:
            for malformed in ([], False, 0, '', ['E1']):
                status, _ = self.api(lambda: self.routes.import_limitless_deck.__wrapped__('A'), body=malformed)
                self.assertEqual(status, 400)
            for bad in ('old','other','absent'):
                status, result = submit(bad)
                self.assertEqual((status,result.get('code')), (409,'entry_changed'))
            for malformed in ('',False,{},'\0',' '):
                self.assertEqual(submit(malformed)[0],400)
            match.assert_not_called()
            for eid, name, place in [('E1','Ada',1),('E2','Jay',2)]:
                status, result = submit(eid)
                self.assertEqual(status,200,result)
                self.assertEqual(result['entry_id'],eid)
                self.assertEqual(result['entry'],dict(tournament_id='T',player_name=name,placement=place))
                self.assertEqual(result['total_count'],2)
            self.assertNotIn('entry',submit(None)[1])
            def retire(*args, **kwargs):
                self.sql("UPDATE limitless_tournament_deck_entries SET is_active=false WHERE entry_id='E1'")
            match.side_effect = retire
            self.assertEqual(submit('E1')[0],409)

    def test_package_f_limitless_atomic_mode_matrix_swapped_pairs_entries_budget_and_rematch(self):
        self.sql("""INSERT INTO cards(card_id, card_type, name, japanese_name, set_code, set_number, regulation_mark) VALUES
                    ('tw1', 'Pokémon', '噴火龍ex', 'リザードンex', 'SV3', '066', 'G'),
                    ('tw_dead', 'Pokémon', '舊卡', '旧カード', 'SV3', '001', 'G')""")
        self.sql("UPDATE cards SET source='replaced', replaced_by='tw1' WHERE card_id='tw_dead'")

        jp_ok = {
            "language": "jp", "mode": "normal", "title": "Deck 1", "raw_text": "jp1", "raw_hash": "h_jp1",
            "total_cards": 4,
            "cards": [
                {"line_order": 1, "section": "pokemon", "count": 2, "card_name": "リザードンex", "set_code": "SV3", "set_number": "66"},
                {"line_order": 2, "section": "pokemon", "count": 2, "card_name": "未知のA", "set_code": "SV3", "set_number": "88"},
            ],
        }
        en_ok = {
            "language": "en", "mode": "normal", "title": "Deck 1", "raw_text": "en1", "raw_hash": "h_en1",
            "total_cards": 4,
            "cards": [
                # Swapped equal-count cards (both count=2) with unverified identities -> must NOT blindly pair!
                {"line_order": 1, "section": "pokemon", "count": 2, "card_name": "Unknown B", "set_code": "OBF", "set_number": "99"},
                {"line_order": 2, "section": "pokemon", "count": 2, "card_name": "Charizard ex", "set_code": "OBF", "set_number": "125"},
            ],
        }

        # 1) Both JP + EN succeed -> published under generation 1; ambiguous equal-count unverified pairs NOT blindly mapped!
        client = Mock(get_text=Mock(return_value="<html></html>"))
        with patch.object(ll_updater.parser, "parse_decklist", side_effect=[jp_ok, en_ok]):
            res = ll_updater.update_deck("jp-100", client=client, use_tcgdex=False)
        self.assertTrue(res["success"], res)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM limitless_deck_cards WHERE deck_id='jp-100' AND generation=1")["n"], 4)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM limitless_card_mapping")["n"], 0)
        self.assertIsNotNone(self.one("SELECT fetched_at FROM limitless_decks WHERE deck_id='jp-100'")["fetched_at"])

        # 2) Partial failure (JP succeeds, EN fails) -> staged only, published generation=1 rows UNTOUCHED!
        jp_v2 = {**jp_ok, "raw_text": "jp2", "raw_hash": "h_jp2", "cards": [
            {"line_order": 1, "section": "pokemon", "count": 4, "card_name": "リザードンex", "set_code": "SV3", "set_number": "66"}
        ]}
        with patch.object(ll_updater.parser, "parse_decklist", side_effect=[jp_v2, ValueError("EN 503")]):
            res2 = ll_updater.update_deck("jp-100", client=client, use_tcgdex=False)
        self.assertEqual(res2["status"], "partial")
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM limitless_deck_cards WHERE deck_id='jp-100' AND generation=1")["n"], 4)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM limitless_deck_staging WHERE deck_id='jp-100'")["n"], 1)
        self.assertEqual(self.one("SELECT status FROM limitless_deck_snapshots WHERE deck_id='jp-100' AND language='en'")["status"], "partial")

        # 3) Count mismatch (JP total 4 vs EN total 2) -> rejected/staged, never published!
        en_mismatch = {**en_ok, "total_cards": 2, "cards": [en_ok["cards"][0]]}
        with patch.object(ll_updater.parser, "parse_decklist", side_effect=[jp_v2, en_mismatch]):
            res3 = ll_updater.update_deck("jp-101", client=client, use_tcgdex=False)
        self.assertEqual(res3["status"], "partial")
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM limitless_deck_cards WHERE deck_id='jp-101'")["n"], 0)
        self.assertIsNone(self.one("SELECT fetched_at FROM limitless_decks WHERE deck_id='jp-101'")["fetched_at"])

        # 4) Empty JP import rejected (EN only, 0 JP rows -> success=False, code='empty_source')
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('en-only', 'EN Only')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id, language, mode, section, line_order, count, card_name, set_code, set_number)
                    VALUES ('en-only', 'en', 'normal', 'pokemon', 1, 2, 'Charizard ex', 'OBF', '125')""")
        imp = ll_repo.import_deck("en-only", language="tw", mode="normal", use_tcgdex=False)
        self.assertFalse(imp["success"])
        self.assertEqual(imp["code"], "empty_source")

        # 5) Stable tournament entries: placement change updates without duplicate; vanished entry retired!
        self.sql("INSERT INTO limitless_tournaments(tournament_id, title, source_region) VALUES ('t1', 'Cup', 'jp')")
        self.sql("INSERT INTO limitless_decks(deck_id, tournament_id, title) VALUES ('jp-200', 't1', 'Lugia')")
        with closing(database.get_db_connection()) as conn:
            cur = conn.cursor()
            ll_repo.sync_tournament_entries(cur, "t1", [
                {"deck_id": "jp-100", "player_name": "Alice", "placement": 1, "archetype": "Charizard"},
                {"deck_id": "jp-200", "player_name": "Bob", "placement": 2, "archetype": "Lugia"},
            ])
            ll_repo.sync_tournament_entries(cur, "t1", [
                {"deck_id": "jp-100", "player_name": "Alice Renamed", "placement": 3, "archetype": "Charizard"},
            ])
            conn.commit()
        active_entries = self.sql("SELECT deck_id, player_name, placement, is_active FROM limitless_tournament_deck_entries WHERE tournament_id='t1' ORDER BY deck_id")
        self.assertEqual(len(active_entries), 2)
        self.assertTrue(active_entries[0]["is_active"])
        self.assertEqual(active_entries[0]["placement"], 3)
        self.assertFalse(active_entries[1]["is_active"])
        listed = ll_repo.list_tournament_decks("t1")
        self.assertEqual([d["deck_id"] for d in listed["decks"]], ["jp-100"])

        # 6) Budget-after-staleness: 2 fresh tournaments + 1 missing tournament with max_tournaments=1 selects missing one!
        self.sql("""INSERT INTO limitless_tournaments(tournament_id, title, source_region, raw_html) VALUES
                    ('fresh-1', 'Fresh 1', 'global', '<html></html>'),
                    ('fresh-2', 'Fresh 2', 'jp', '<html></html>')""")
        for idx, tid in enumerate(("fresh-1", "fresh-2"), start=1):
            did = f"d-fresh-{idx}"
            self.sql("INSERT INTO limitless_decks(deck_id, tournament_id, title, fetched_at) VALUES (%s, %s, 'F', CURRENT_TIMESTAMP)", (did, tid))
            self.sql("INSERT INTO limitless_tournament_deck_entries(entry_id, tournament_id, deck_id, is_active) VALUES (%s, %s, %s, TRUE)", (f"e-{idx}", tid, did))
            for lang in ("jp", "en"):
                self.sql("""INSERT INTO limitless_deck_snapshots(deck_id, mode, language, generation, status, gap_reason, fetched_at)
                            VALUES (%s, 'normal', %s, 1, 'published', '', CURRENT_TIMESTAMP)""", (did, lang))
        called_tids = []
        with patch.object(ll_updater, "_fetch_indexes", return_value=[
                {"tournament_id": "fresh-1", "title": "Fresh 1", "source_region": "global"},
                {"tournament_id": "fresh-2", "title": "Fresh 2", "source_region": "jp"},
                {"tournament_id": "stale-3", "title": "Stale 3", "source_region": "jp"},
             ]), \
             patch.object(ll_updater, "update_tournament", side_effect=lambda tid, *a, **k: (called_tids.append(tid) or {"decks": 1, "fetched": 1, "skipped": 0, "failed": 0})):
            ll_updater.start_update({"max_tournaments": 1, "stale_hours": 24}, background=False)
        self.assertEqual(called_tids, ["stale-3"])

        # 7) Rematcher: broadened missing/dead/low-conf scope + RETURNING accuracy + rollback doesn't advance last_id + durable cancel
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('rm-1', 'Rematch')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id, language, mode, section, line_order, count, card_name, set_code, set_number, local_tw_card_id, binding_confidence) VALUES
                    ('rm-1', 'jp', 'normal', 'pokemon', 1, 2, 'リザードンex', 'SV3', '66', NULL, 0.0),
                    ('rm-1', 'jp', 'normal', 'pokemon', 2, 2, 'リザードンex', 'SV3', '66', 'tw_dead', 1.0),
                    ('rm-1', 'jp', 'normal', 'pokemon', 3, 2, 'リザードンex', 'SV3', '66', 'tw1', 0.5)""")
        stats_before = ll_rematcher.missing_stats(languages=["jp"])
        self.assertEqual(stats_before["total_missing"], 4)  # 3 on rm-1 + 1 unmatched on jp-100

        # RETURNING returns False when target row does not exist
        with closing(database.get_db_connection()) as conn:
            self.assertFalse(ll_repo.persist_local_tw_binding(conn.cursor(), {"id": 999999}, "tw1", confidence=1.0))

        # Rematcher rollback safety: DB failure during batch must NOT advance last_id or inflate matched!
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('rm-rb', 'Rollback')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id, language, mode, section, line_order, count, card_name, set_code, set_number, local_tw_card_id)
                    VALUES ('rm-rb', 'jp', 'normal', 'pokemon', 1, 2, 'リザードンex', 'SV3', '66', NULL)""")
        with patch.object(ll_rematcher, "_rematch_single_row", side_effect=RuntimeError("db write fault")):
            rb_res = ll_rematcher.start_rematch(deck_ids=["rm-rb"], use_tcgdex=False, languages=["jp"], background=False)
        self.assertFalse(rb_res["success"])
        self.assertEqual(ll_rematcher.get_status()["matched"], 0)
        # Durable stop persists cancel_requested_at in update_job_runs
        lease = jobs.coordinator().claim("limitless.rematch", "decks:limitless")
        ll_rematcher.rematch_state.running = True
        ll_rematcher.rematch_state.run_id = lease.run_id
        ok_stop, _ = ll_rematcher.stop_rematch()
        self.assertTrue(ok_stop)
        self.assertIsNotNone(self.one("SELECT cancel_requested_at FROM update_job_runs WHERE run_id=%s", (lease.run_id,))["cancel_requested_at"])
        jobs.coordinator().finish(lease, jobs.result(message="cancelled"))
        ll_rematcher.rematch_state.running = False

        # Run rematch on rm-1 -> repairs all 3 rows!
        rematch_res = ll_rematcher.start_rematch(deck_ids=["rm-1"], use_tcgdex=False, languages=["jp"], background=False)
        self.assertTrue(rematch_res["success"], rematch_res)
        self.assertEqual(rematch_res["committed_updated"], 3)
        self.assertEqual(ll_rematcher.get_status()["matched"], 3)
        self.assertEqual(ll_rematcher.missing_stats(languages=["jp"])["total_missing"], 2)  # jp-100 + rm-rb

    # =========================================================================
    # Package G — AI Meta, Card Roles, Embeddings Indexer, Cross-Worker Regulation
    # =========================================================================

    def test_package_g_ai_meta_concurrency_window_and_human_protection(self):
        today = meta_field._business_today()
        d_in = (today - timedelta(days=5)).isoformat()
        d_out = (today - timedelta(days=31)).isoformat()

        self.sql("""INSERT INTO limitless_tournaments(tournament_id, title, date, format, players, source_region) VALUES
                    ('t_in_big', 'Big Cup', %s, 'standard', 500, 'global'),
                    ('t_in_small', 'Small Cup', %s, 'standard', 64, 'jp'),
                    ('t_out_31', 'Old Cup', %s, 'standard', 999, 'global'),
                    ('t_exp', 'Expanded Cup', %s, 'expanded', 800, 'global')""", (d_in, d_in, d_out, d_in))
        self.sql("""INSERT INTO limitless_decks(deck_id, tournament_id, title, archetype, fetched_at) VALUES
                    ('md1', 't_in_big', 'Charizard', 'Charizard', CURRENT_TIMESTAMP),
                    ('md2', 't_in_big', 'Charizard 2', 'Charizard', CURRENT_TIMESTAMP),
                    ('md3', 't_out_31', 'Old Charizard', 'Charizard', CURRENT_TIMESTAMP),
                    ('md4', 't_exp', 'Exp Charizard', 'Charizard', CURRENT_TIMESTAMP)""")
        for did, tid in (("md1", "t_in_big"), ("md2", "t_in_big"), ("md3", "t_out_31"), ("md4", "t_exp")):
            self.sql("INSERT INTO limitless_tournament_deck_entries(entry_id, tournament_id, deck_id, is_active) VALUES (%s, %s, %s, TRUE)", (f"e_{did}", tid, did))
            self.sql("""INSERT INTO limitless_deck_cards(deck_id, language, mode, section, line_order, count, card_name, set_code, set_number)
                        VALUES (%s, 'jp', 'normal', 'pokemon', 1, 3, 'リザードンex', 'SV3', '66')""", (did,))

        # 1) 30-day half-open window excludes day-31 & expanded; deduplicates players_touched (500, NOT 1000!)
        field = meta_field.build_field_stats(days=30, fmt="standard", use_cache=False)
        self.assertTrue(field["success"])
        self.assertEqual(field["decks"], 2)
        self.assertEqual(field["tournaments"]["count"], 1)
        self.assertEqual(field["tournaments"]["largest"]["tournament_id"], "t_in_big")
        combo = field["combinations"][0]
        self.assertEqual(combo["players_touched"], 500)
        combo_key = combo["combo_key"]

        # 2) run_monthly_briefs creates brief & updates cache so has_brief is immediately True
        with patch.object(meta_field, "start_brief_annotations", return_value={"started": False}):
            run1 = meta_field.run_monthly_briefs(days=30, quota=5, fmt="standard")
        self.assertTrue(run1["success"])
        self.assertEqual(run1["created_count"], 1)
        field_after = meta_field.build_field_stats(days=30, fmt="standard", use_cache=True)
        self.assertTrue(field_after["combinations"][0]["has_brief"])

        # 3) Human edit via API route sets analysis_source='human', verified=True, revision=2
        code, put_res = self.api(
            lambda: self.routes.put_limitless_meta_brief(combo_key),
            "/",
            method="PUT",
            body={"label_zh": "噴火龍人手版", "analysis": {"gameplan": "人手寫的打法"}, "base_revision": 1, "reset_epoch": 0},
        )
        self.assertEqual(code, 200, put_res)
        self.assertEqual(put_res["brief"]["revision"], 2)
        self.assertTrue(put_res["brief"]["verified"])
        self.assertEqual(put_res["brief"]["analysis_source"], "human")

        # Stale revision PUT returns HTTP 409!
        code, conflict_put = self.api(
            lambda: self.routes.put_limitless_meta_brief(combo_key),
            "/",
            method="PUT",
            body={"analysis": {"gameplan": "stale"}, "base_revision": 1, "reset_epoch": 0},
        )
        self.assertEqual(code, 409, conflict_put)

        # 4) Re-running monthly briefs refreshes profile WITHOUT overwriting human analysis!
        with patch.object(meta_field, "start_brief_annotations", return_value={"started": False}):
            meta_field.run_monthly_briefs(days=30, quota=5, fmt="standard")
        brief_kept = meta_field.get_brief(combo_key)["brief"]
        self.assertEqual(brief_kept["analysis"]["gameplan"], "人手寫的打法")
        self.assertTrue(brief_kept["verified"])
        self.assertEqual(brief_kept["analysis_source"], "human")

        # 5) Late AI proposal against stale base_revision=1 -> conflict, human untouched, verified NOT spoofed!
        stale_ai = meta_field.propose_brief_update(
            combo_key,
            {"gameplan": "AI 覆蓋嘗試", "verified": True, "source": "human"},
            base_revision=1,
            base_reset_epoch=0,
        )
        self.assertTrue(stale_ai["conflict"])
        self.assertFalse(stale_ai["success"])
        after_stale = meta_field.get_brief(combo_key)["brief"]
        self.assertEqual(after_stale["analysis"]["gameplan"], "人手寫的打法")
        self.assertEqual(after_stale["proposal_status"], "conflict")
        self.assertFalse(after_stale["pending_proposal"]["verified"])
        self.assertEqual(after_stale["pending_proposal"]["source"], "model")

        # 6) Valid AI proposal + explicit human accept-proposal promotes to revision 3
        ok_prop = meta_field.propose_brief_update(
            combo_key,
            {"gameplan": "AI 建議新打法"},
            base_revision=2,
            base_reset_epoch=0,
        )
        self.assertTrue(ok_prop["success"])
        self.assertTrue(ok_prop["proposal_only"])
        code, acc = self.api(lambda: self.routes.accept_limitless_meta_proposal(combo_key), "/", method="POST", body={"base_revision": 2})
        self.assertEqual(code, 200, acc)
        self.assertEqual(acc["brief"]["revision"], 3)
        self.assertEqual(acc["brief"]["analysis"]["gameplan"], "AI 建議新打法")
        self.assertTrue(acc["brief"]["verified"])

        # 7) reset_meta_data creates backup, bumps reset_epoch -> late AI cannot resurrect deleted brief!
        reset_res = meta_field.reset_meta_data(actor="tester")
        self.assertTrue(reset_res["success"])
        self.assertEqual(reset_res["reset_epoch"], 1)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM format_meta_reset_backups")["n"], 1)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM format_archetype_briefs")["n"], 0)
        resurrect = meta_field.propose_brief_update(
            combo_key,
            {"gameplan": "企圖復活"},
            base_revision=3,
            base_reset_epoch=0,
        )
        self.assertFalse(resurrect["success"])
        self.assertTrue(resurrect["stale_epoch"])
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM format_archetype_briefs")["n"], 0)

    def test_package_g_card_roles_versioning_outcomes_returning_worker_error_and_clear(self):
        self.sql("""INSERT INTO cards(card_id, card_type, name, description, source, replaced_by) VALUES
                    ('r1', 'Trainer', '博士的研究', '將自己的手牌全部丟棄，從牌庫抽出7張卡。', 'official', NULL),
                    ('r2', 'Trainer', '無效果卡', '這是一段沒有角色標籤的描述文字。', 'official', NULL),
                    ('r3', 'Trainer', '中等信心卡', '將自己的手牌全部丟棄。', 'official', NULL),
                    ('r_dead', 'Trainer', '已取代卡', '將自己的手牌全部丟棄，從牌庫抽出7張卡。', 'replaced', 'r1')""")

        with closing(database.get_db_connection()) as conn:
            pending = tagger._fetch_pending_cards(conn, 20, model_version="m1", rules_version=tagger.RULES_VERSION)
        self.assertEqual({c["card_id"] for c in pending}, {"r1", "r2", "r3"})  # r_dead excluded!

        # 1) Label batch: r1 gets approved, r3 gets pending, r2 gets no_roles
        def fake_llm(messages, **kwargs):
            user_txt = messages[1]["content"]
            if "博士的研究" in user_txt:
                return json.dumps({
                    "roles": [{"role": "draw", "params": {"count": 7}, "evidence": "從牌庫抽出7張卡"}],
                    "confidence": 0.95,
                })
            if "中等信心卡" in user_txt:
                return json.dumps({
                    "roles": [{"role": "discard", "params": {"target": "hand", "count": "all"}, "evidence": "將自己的手牌全部丟棄"}],
                    "confidence": 0.75,
                })
            return json.dumps({"roles": [], "confidence": 0.9})

        with patch.object(tagger, "chat_completion", side_effect=fake_llm), \
             patch.object(tagger, "current_model_version", return_value="m1"):
            out = tagger.run_label_batch(limit=10, worker_count=1)
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(out["auto_approved"], 1)
        self.assertEqual(out["pending_added"], 1)
        self.assertEqual(out["no_roles"], 1)
        self.assertEqual(self.one("SELECT outcome FROM card_role_label_progress WHERE card_id='r2'")["outcome"], "no_roles")

        # Unchanged cards are NOT re-fetched for same hash/model/rules
        with closing(database.get_db_connection()) as conn:
            self.assertEqual(tagger._fetch_pending_cards(conn, 20, model_version="m1", rules_version=tagger.RULES_VERSION), [])

        # Card text update changes hash -> automatically re-selected!
        self.sql("UPDATE cards SET description='更新後卡文：抽出8張卡。' WHERE card_id='r2'")
        with closing(database.get_db_connection()) as conn:
            refetched = tagger._fetch_pending_cards(conn, 20, model_version="m1", rules_version=tagger.RULES_VERSION)
        self.assertEqual([c["card_id"] for c in refetched], ["r2"])

        # 2) ON CONFLICT DO NOTHING returns inserted=0 via RETURNING id
        with closing(database.get_db_connection()) as conn:
            dup = tagger._insert_tags(
                conn,
                "r1",
                [{"role": "draw", "params": {"count": 7}, "evidence": "從牌庫抽出7張卡", "confidence": 0.95}],
                content_hash="h",
                model_version="m1",
            )
        self.assertEqual(dup["inserted"], 0)

        # 3) Worker error MUST NOT report succeeded!
        with patch.object(tagger, "_run_batch", side_effect=RuntimeError("worker boom")), \
             patch.object(tagger, "current_model_version", return_value="m1"):
            fail_out = tagger.run_label_batch(limit=10, worker_count=1)
        self.assertEqual(fail_out["status"], "failed")
        self.assertTrue(fail_out["worker_errors"])

        # 4) clear_queue deletes pending & requeues r3 progress while PRESERVING approved r1!
        cleared = tagger.clear_queue("pending", requeue=True)
        self.assertEqual(cleared["deleted"], 1)
        self.assertEqual(cleared["requeued"], 1)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM card_role_tags WHERE status='approved'")["n"], 1)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM card_role_label_progress WHERE card_id='r3'")["n"], 0)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM card_role_label_progress WHERE card_id='r1'")["n"], 1)

        # 5) Card roles status returns 503 when DB unavailable (never fake 0!)
        with patch.object(database, "get_db_connection", return_value=None):
            code, body = self.api(self.routes.get_card_role_status, "/", method="GET")
        self.assertEqual(code, 503)
        self.assertFalse(body["success"])
        self.assertIsNone(body["queue"])

    def test_package_g_embeddings_keyset_metadata_rollback_orphan_and_cross_worker_regulation(self):
        # 1) Pre-enqueue validation returns HTTP 400 (never 202!)
        code, bad = self.api(self.routes.ai_embeddings_rebuild, "/", method="POST", body={"source_type": "bogus"})
        self.assertEqual(code, 400, bad)
        code, bad2 = self.api(self.routes.ai_embeddings_rebuild, "/", method="POST", body={"source_type": "cards", "max_items": 0})
        self.assertEqual(code, 400, bad2)

        # Seed 2 standard TW cards + 1 orphan embedding row
        self.sql("""INSERT INTO cards(card_id, card_type, name, set_code, set_name, set_number, regulation_mark, description) VALUES
                    ('e1', 'Pokémon', '卡一', 'SV8', '舊系列名', '001', 'G', '效果一'),
                    ('e2', 'Pokémon', '卡二', 'SV8', '系列二', '002', 'H', '效果二')""")
        vec = "[" + ",".join(["0.1"] * 1536) + "]"
        self.sql("""INSERT INTO ai_embeddings(id, source_type, source_id, language, title, content, content_hash, model, metadata, embedding)
                    VALUES ('card:tw:orphan_deleted', 'card', 'orphan_deleted', 'tw', 'Orphan', 'Orphan text', 'h0', 'test-emb', '{}'::jsonb, %s::vector)""", (vec,))

        embed_calls = []

        def fake_embed(texts):
            embed_calls.append(list(texts))
            return [[0.1] * 1536 for _ in texts]

        with patch.object(indexer, "embed_texts", side_effect=fake_embed), \
             patch("services.ai_assistant.embeddings.get_embedding_config", return_value={"embedding_model": "test-emb"}), \
             patch.object(indexer.config, "AI_EMBEDDING_MODEL", "test-emb"), \
             patch.object(indexer.config, "AI_EMBEDDING_DIMENSIONS", 1536):
            # Rollback safety: DB failure during upsert must NOT advance cursor or inflate processed!
            with patch.object(indexer, "_upsert_docs", side_effect=RuntimeError("upsert crash")):
                rb = indexer.rebuild_embeddings(source_type="cards", batch_size=2, max_items=1)
            self.assertFalse(rb["success"])
            self.assertEqual(rb["processed"], 0)
            self.assertEqual(self.sql("SELECT last_key FROM ai_embedding_cursors WHERE source_key='cards_tw'"), [])
            embed_calls.clear()

            # 2) Keyset continuation with max_items=1: run 1 embeds e1; run 2 skips e1 (doesn't burn quota!) and embeds e2
            r1 = indexer.rebuild_embeddings(source_type="cards", batch_size=2, max_items=1)
            self.assertEqual(r1["processed"], 1)
            self.assertEqual(self.one("SELECT last_key FROM ai_embedding_cursors WHERE source_key='cards_tw'")["last_key"], "e1")

            r2 = indexer.rebuild_embeddings(source_type="cards", batch_size=2, max_items=1)
            self.assertEqual(r2["processed"], 1)
            self.assertEqual(len(embed_calls), 2)

            # Full scan completes cycle & removes orphan_deleted!
            r3 = indexer.rebuild_embeddings(source_type="cards", batch_size=10, max_items=None)
            self.assertGreaterEqual(r3["stale_removed"], 1)
            self.assertEqual(self.one("SELECT COUNT(*) AS n FROM ai_embeddings WHERE source_id='orphan_deleted'")["n"], 0)

            # 3) Metadata-only drift (same content_hash, stale metadata/metadata_hash) updates DB WITHOUT calling embed_texts!
            before_embed_count = len(embed_calls)
            self.sql("UPDATE ai_embeddings SET metadata = '{\"set_name\": \"過期快取\"}'::jsonb, metadata_hash = 'stale_meta' WHERE source_id = 'e1'")
            r4 = indexer.rebuild_embeddings(source_type="cards", batch_size=10, max_items=None)
            self.assertEqual(len(embed_calls), before_embed_count)
            self.assertEqual(r4["metadata_updated"], 1)
            self.assertEqual(self.one("SELECT metadata->>'set_name' AS sn FROM ai_embeddings WHERE source_id='e1'")["sn"], "舊系列名")

        # 4) Cross-worker regulation update: rejects empty [], bumps version, updates flags, deletes rotated embeddings!
        code, empty_reg = self.api(self.routes.update_regulation_settings, "/", method="PUT", body={"standard_marks": []})
        self.assertEqual(code, 400, empty_reg)

        # Warm Worker B in-memory cache with ['F','G','H','I','J']
        self.assertIn("G", regulation.standard_marks())
        # Admin rotates out 'G' -> only ['H', 'I'] are standard
        code, reg_ok = self.api(self.routes.update_regulation_settings, "/", method="PUT", body={"standard_marks": ["H", "I"]})
        self.assertEqual(code, 200, reg_ok)
        self.assertGreaterEqual(reg_ok["rotated_embeddings_deleted"], 1)
        self.assertEqual(self.one("SELECT regulation_flags FROM cards WHERE card_id='e1'")["regulation_flags"], "Expanded")
        self.assertEqual(self.one("SELECT regulation_flags FROM cards WHERE card_id='e2'")["regulation_flags"], "Standard")
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM ai_embeddings WHERE source_id='e1'")["n"], 0)
        self.assertEqual(self.one("SELECT COUNT(*) AS n FROM ai_embeddings WHERE source_id='e2'")["n"], 1)

        # Simulate another worker whose in-memory cache is STILL populated within 60s TTL (never got invalidate call!)
        with regulation._lock:
            regulation._marks = ("F", "G", "H", "I", "J")
            regulation._cached_version = 1
            regulation._expires = 9e12
        # Instant DB version check immediately detects version bump without waiting 60s!
        self.assertEqual(regulation.standard_marks(), ["H", "I"])

    # =========================================================================
    # Package H — Data Health Probes, Minimal Gap Repair, Generation Check,
    #             Admin Endpoint Contracts, and Async Backfills
    # =========================================================================

    def test_package_h_data_health_probes_minimal_repair_generation_and_admin_endpoints(self):
        # 1) Remote probe failure -> 'unknown' (NEVER fake 0!); jp_deck_local=0 with DE present does NOT borrow DE count!
        self.sql("INSERT INTO imported_decks(deck_code, title, source, card_list) VALUES ('DE_1', 'English Deck', 'en', '[{\"id\":1,\"c\":4}]')")
        with patch.object(data_health, "_probe_remote_shop", return_value={"status": "unknown", "pages": None, "total": None, "newest_codes": [], "error": "timeout"}):
            rep_unknown = data_health.scan_database(trigger="manual")
        self.assertEqual(rep_unknown["status"], "unknown")
        self.assertIn("shop_remote", rep_unknown["unknown_probes"])
        self.assertIsNone(rep_unknown["counts"]["jp_source_est"])
        self.assertEqual(rep_unknown["counts"]["jp_deck_total"], 1)
        self.assertEqual(rep_unknown["counts"]["jp_deck_local"], 0)

        # 2) Limitless-only gap: shop healthy, Limitless has 1 empty deck -> repair runs ONLY limitless_fill (NEVER shop_full!)
        self.sql("INSERT INTO imported_decks(deck_code, title, source, card_list) VALUES ('DJ_1', 'JP Deck', 'jp', '[{\"id\":1,\"c\":4}]')")
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('ll-empty-1', 'Empty LL')")
        with patch.object(data_health, "_probe_remote_shop", return_value={"status": "ok", "pages": 1, "total": 1, "newest_codes": ["DJ_1"], "error": None}):
            rep = data_health.scan_database(trigger="manual")
        self.assertEqual(rep["status"], "missing")
        self.assertEqual([step["task"] for step in rep["repair_plan"]], ["limitless_fill"])

        # Stale generation rejected BEFORE repair runs
        with self.assertRaisesRegex(ValueError, "mismatch|Stale"):
            data_health.start_repair(report_id=rep["id"], expected_generation="wrong-gen", background=False)

        with patch.object(shop, "shop_stage", side_effect=AssertionError("shop_full must NOT run for LL-only gap!")), \
             patch.object(data_health, "_fill_limitless_empty_decks", return_value=(1, 0)) as fill_ll, \
             patch.object(data_health, "_probe_remote_shop", return_value={"status": "ok", "pages": 1, "total": 1, "newest_codes": ["DJ_1"], "error": None}):
            rep_res = data_health.start_repair(
                report_id=rep["id"],
                expected_generation=rep["data_generation"],
                background=False,
            )
        self.assertTrue(rep_res["success"], rep_res)
        fill_ll.assert_called_once()
        self.assertEqual(rep_res["executed_tasks"], ["limitless_fill"])

        # 3) Acknowledge honesty: unknown report_id returns HTTP 404, valid report_id returns 200
        code, bad_ack = self.api(self.routes.ack_data_health, "/", method="POST", body={"report_id": 999999})
        self.assertEqual(code, 404, bad_ack)
        self.assertFalse(bad_ack["success"])
        code, ok_ack = self.api(self.routes.ack_data_health, "/", method="POST", body={"report_id": rep["id"]})
        self.assertEqual(code, 200, ok_ack)
        self.assertTrue(ok_ack["report"]["acknowledged"])

        # 4) check_version upstream non-200 returns 502 + status='unknown' + needs_update=None
        with patch.object(self.routes.update_http, "request", return_value=Mock(status_code=503, text="Service Unavailable")):
            code, ver = self.api(self.routes.check_version, "/", method="GET")
        self.assertEqual(code, 502, ver)
        self.assertFalse(ver["success"])
        self.assertEqual(ver["status"], "unknown")
        self.assertIsNone(ver["needs_update"])

        # 5) /api/crawler/start rejects BOTH custom_url and target_expansion_codes
        code, bad_crawl = self.api(
            self.routes.start_update,
            "/",
            method="POST",
            body={
                "custom_url": "https://asia.pokemon-card.com/tw/card-search/list/?keyword=test",
                "target_expansion_codes": ["SV8"],
            },
        )
        self.assertEqual(code, 400, bad_crawl)

        # 6) /api/admin/capabilities exposes contract
        code, caps = self.api(self.routes.admin_capabilities, "/", method="GET")
        self.assertEqual(code, 200, caps)
        self.assertFalse(caps["capabilities"]["shop_decks"]["clear"]["optional_flags"]["clear_id_mapping"])
        self.assertIn("custom_url", caps["capabilities"]["tw_crawler"]["mutually_exclusive"])

        # 7) Heavy endpoints support async=true returning 202 + run_id tracked in update_job_runs
        code, bf = self.api(self.routes.backfill_card_identity, "/", method="POST", body={"async": True})
        self.assertEqual(code, 202, bf)
        self.assertIn(self.wait_terminal(bf["run_id"])["status"], ("succeeded", "no_change"))

        with patch.object(ll_updater, "update_deck", return_value=jobs.result(updated=2, message="ok")):
            code, ll_async = self.api(
                lambda: self.routes.update_limitless_deck("jp-async-1"),
                "/",
                method="POST",
                body={"async": True},
            )
        self.assertEqual(code, 202, ll_async)
        self.assertEqual(self.wait_terminal(ll_async["run_id"])["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
