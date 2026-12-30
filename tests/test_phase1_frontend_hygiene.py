import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent


def _read_text(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


class TestPhase1FrontendHygiene(unittest.TestCase):
    """Static, behavioral (Node), secret-redaction, and archival hygiene tests for Phase 1B."""

    ARCHIVED_FILES = [
        "backend/services/crawler/crawler_app.py.bak",
        "tools/add_gold_energy.py",
        "tools/api_manager.py",
        "tools/bridge_manager.py",
        "tools/crawler_progress.json",
        "tools/create_english_db.py",
        "tools/db_logic.py",
        "tools/db_migration.py",
        "tools/fix_search.js",
        "tools/limitless_db_crawler.py",
        "tools/limitless_jp_parse_test.py",
        "tools/main.py",
        "tools/main_gui.py",
        "tools/search_block.txt",
        "tools/update_schema.py",
        "tools/archive/limitless_lab.py",
    ]

    RETAINED_REFERENCE_FILES = [
        "參考資料/HK/official_hk.py",
        "tools/RarityFinder.py",
        "tools/archive/translation_lab.py",
    ]

    ACTIVE_PROTECTED_FILES = [
        "scripts/backup_user_data.sh",
        "參考資料/HK/擴充包彈窗完整HTML路徑.html",
    ]

    MODIFIED_JS_FILES = [
        "frontend/js/simulation.js",
        "frontend/js/ai_assistant.js",
    ]

    def _run_node(self, script: str) -> dict:
        node = shutil.which("node")
        self.assertIsNotNone(node, "node binary is required for JS verification")
        proc = subprocess.run(
            [node, "-e", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node script failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        return json.loads(proc.stdout.strip())

    # ------------------------------------------------------------------
    # 1. search_panel.html card type filter values
    # ------------------------------------------------------------------
    def test_search_panel_uses_accented_pokemon_filter_values(self):
        html = _read_text("frontend/html/partials/search_panel.html")
        match = re.search(
            r'<select[^>]*v-model="searchFilters\.type"[^>]*>(.*?)</select>',
            html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match, "Could not locate searchFilters.type <select> in search_panel.html")
        select_body = match.group(1)
        option_values = re.findall(r'<option\s+value="([^"]*)"', select_body)

        self.assertIn("Pokémon", option_values)
        self.assertIn("Pokémon Tool", option_values)
        self.assertNotIn("Pokemon", option_values)
        self.assertNotIn("Pokemon Tool", option_values)

        expected_allowed = {"", "Pokémon", "Trainer", "Item", "Pokémon Tool", "Supporter", "Stadium", "Energy"}
        self.assertEqual(set(option_values), expected_allowed)

    # ------------------------------------------------------------------
    # 2. JS syntax validation via node --check
    # ------------------------------------------------------------------
    def test_modified_frontend_js_syntax_check(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node binary is required for `node --check`")
        for rel_path in self.MODIFIED_JS_FILES:
            full_path = REPO_ROOT / rel_path
            proc = subprocess.run(
                [node, "--check", str(full_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"node --check failed for {rel_path}:\n{proc.stderr}",
            )

    # ------------------------------------------------------------------
    # 3. simulation.js accented & unaccented Pokémon matching
    # ------------------------------------------------------------------
    def test_simulation_handles_accented_and_unaccented_pokemon(self):
        src = _read_text("frontend/js/simulation.js")
        self.assertIn("pokémon", src.lower())
        self.assertIn("normalize('NFD')", src)

        # Execute simulation.js in Node with a lightweight Vue mock
        script = r"""
const fs = require('fs');
const vm = require('vm');

const Vue = {
    ref: (v) => ({ value: v }),
    reactive: (v) => v,
    computed: (fn) => ({ get value() { return fn(); } }),
};

const code = fs.readFileSync('frontend/js/simulation.js', 'utf8');
const sandbox = { Vue, console, setTimeout, Math, Set, Map, Array, Object, String, Number, parseInt, parseFloat };
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const deck = Vue.ref([
    { name: 'Basic Fire Energy', card_type: 'Energy', sub_type: 'Basic Energy' },
    { name: 'Bravery Charm', card_type: 'Trainer', sub_type: 'Pokémon Tool' },
    { name: 'Nest Ball', card_type: 'Trainer', sub_type: 'Item' },
    { name: 'Pikachu (accented)', card_type: 'Pokémon', sub_type: 'Basic' },
    { name: 'Eevee (unaccented)', card_type: 'pokemon', sub_type: 'Basic' },
    { name: 'Raichu (UPPER ACCENTED)', card_type: 'POKÉMON', sub_type: 'Stage 1' },
    { name: 'Boss Orders', card_type: 'Trainer', sub_type: 'Supporter' },
]);
const isStandardMode = Vue.ref(true);
const sim = sandbox.useSimulation(deck, isStandardMode);

// Disable actual shuffles so sorted initialState order is preserved in lastHand
sim.simSettings.iterations = 1;
sim.simSettings.initialState = 'sorted';
sim.simSettings.methods.hindu = false;
sim.simSettings.methods.mash = false;

const basicChecks = {
    accentedBasic: sim.isBasicPokemon({ name: '皮卡丘', card_type: 'Pokémon', sub_type: 'Basic' }),
    unaccentedBasic: sim.isBasicPokemon({ name: 'Pikachu', card_type: 'Pokemon', sub_type: 'Basic' }),
    basicEnergy: sim.isBasicPokemon({ name: '基本雷能量', card_type: 'Energy', sub_type: 'Basic Energy' }),
    pokemonTool: sim.isBasicPokemon({ name: '勇氣護符', card_type: 'Trainer', sub_type: 'Pokémon Tool' }),
};

// Synchronously invoke setTimeout callbacks during runSimulation
const origSetTimeout = sandbox.setTimeout;
sandbox.setTimeout = (fn) => fn();
sim.runSimulation();
sandbox.setTimeout = origSetTimeout;

const sortedOrder = sim.simResults.lastHand.map(c => c.card_type);
console.log(JSON.stringify({ basicChecks, sortedOrder }));
"""
        result = self._run_node(script)
        self.assertTrue(result["basicChecks"]["accentedBasic"])
        self.assertTrue(result["basicChecks"]["unaccentedBasic"])
        self.assertFalse(result["basicChecks"]["basicEnergy"])
        self.assertFalse(result["basicChecks"]["pokemonTool"])

        # All 3 Pokémon variants (Pokémon, pokemon, POKÉMON) must sort before Trainer and Energy
        sorted_order = result["sortedOrder"]
        self.assertEqual(len(sorted_order), 7)
        self.assertEqual(
            set(sorted_order[:3]),
            {"Pokémon", "pokemon", "POKÉMON"},
            f"Expected all Pokémon variants first in sorted deck, got: {sorted_order}",
        )
        self.assertEqual(sorted_order[3:6], ["Trainer", "Trainer", "Trainer"])
        self.assertEqual(sorted_order[6], "Energy")

    # ------------------------------------------------------------------
    # 4. ai_assistant.js dynamic regulation marks + caching + fallback
    # ------------------------------------------------------------------
    def test_ai_assistant_loads_dynamic_regulation_marks(self):
        js_src = _read_text("frontend/js/ai_assistant.js")
        html_src = _read_text("frontend/html/partials/ai_assistant.html")

        # Hardcoded H/I/J array / welcome string must be gone
        self.assertNotIn("standard_marks: ['H', 'I', 'J']", js_src)
        self.assertNotIn('standard_marks: ["H", "I", "J"]', js_src)
        self.assertNotIn("標準 H/I/J 卡池", js_src)
        self.assertNotIn("H/I/J, Meta, RAG", html_src)
        self.assertIn("aiStandardMarksLabel", html_src)

        # Must reference dynamic regulation endpoints and avoid colliding with admin_function.js's `standardMarks`
        self.assertIn("/api/regulation-settings", js_src)
        self.assertIn("/api/admin/regulation-settings", js_src)
        self.assertIn("loadAIStandardMarks", js_src)
        self.assertNotRegex(js_src, r"\bstandardMarks\s*,")

        # Behavioral test in Node across 3 scenarios:
        # (1) /api/regulation-settings succeeds & caches
        # (2) /api/regulation-settings 404 -> falls back to /api/admin/regulation-settings
        # (3) both endpoints unavailable -> safe fallback default without throwing
        script = r"""
const fs = require('fs');
const vm = require('vm');

function makeEnv(fetchImpl) {
    const Vue = {
        ref: (v) => ({ value: v }),
        computed: (fn) => ({ get value() { return fn(); } }),
        nextTick: (fn) => fn && fn(),
    };
    const code = fs.readFileSync('frontend/js/ai_assistant.js', 'utf8');
    const sandbox = {
        Vue,
        fetch: fetchImpl,
        window: { setTimeout, clearTimeout },
        document: { getElementById: () => null },
        console,
        Date,
        Set,
        Array,
        Object,
        String,
        Number,
        Promise,
        JSON,
        Error,
        encodeURIComponent,
        parseInt,
    };
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    return sandbox.useAIAssistant(() => {}, { getDeck: () => [] });
}

(async () => {
    // Scenario 1: Public endpoint succeeds and caches
    let calls1 = [];
    const ai1 = makeEnv(async (url) => {
        calls1.push(url);
        if (url === '/api/regulation-settings') {
            return { ok: true, json: async () => ({ success: true, standard_marks: ['G', 'H', 'I'] }) };
        }
        return { ok: false, status: 404, json: async () => ({}) };
    });
    const m1First = await ai1.loadAIStandardMarks();
    const m1Cached = await ai1.loadAIStandardMarks();
    const welcome1 = ai1.aiMessages.value[0].content;
    const label1 = ai1.aiStandardMarksLabel.value;

    // Scenario 2: Public 404 -> Admin endpoint with `marks` array succeeds
    let calls2 = [];
    const ai2 = makeEnv(async (url) => {
        calls2.push(url);
        if (url === '/api/admin/regulation-settings') {
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    marks: [
                        { mark: 'G', is_standard: false },
                        { mark: 'H', is_standard: true },
                        { mark: 'I', is_standard: true },
                        { mark: 'J', is_standard: true },
                        { mark: 'K', is_standard: true },
                    ],
                }),
            };
        }
        return { ok: false, status: 404, json: async () => ({}) };
    });
    const m2 = await ai2.loadAIStandardMarks();
    const label2 = ai2.aiStandardMarksLabel.value;

    // Scenario 3: Both endpoints fail -> safe fallback
    const ai3 = makeEnv(async () => ({ ok: false, status: 403, json: async () => ({}) }));
    const m3 = await ai3.loadAIStandardMarks();

    // Scenario 4: sendAIMessage sends dynamically loaded standard_marks in payload
    let sentBody = null;
    const ai4 = makeEnv(async (url, opts) => {
        if (url === '/api/regulation-settings') {
            return { ok: true, json: async () => ({ success: true, standard_marks: ['I', 'J', 'K'] }) };
        }
        if (url === '/api/ai/chat/jobs') {
            sentBody = JSON.parse(opts.body);
            return { ok: true, json: async () => ({ success: true, job_id: 'job-1' }) };
        }
        if (url === '/api/ai/chat/jobs/job-1') {
            return { ok: true, json: async () => ({ success: true, status: 'completed', result: { success: true, answer: 'ok' } }) };
        }
        return { ok: false, status: 404, json: async () => ({}) };
    });
    ai4.aiInput.value = 'test question';
    await ai4.sendAIMessage();

    console.log(JSON.stringify({
        calls1, m1First, m1Cached, welcome1, label1,
        calls2, m2, label2,
        m3,
        sentMarks: sentBody && sentBody.context && sentBody.context.standard_marks,
    }));
})();
"""
        result = self._run_node(script)
        self.assertEqual(result["m1First"], ["G", "H", "I"])
        self.assertEqual(result["m1Cached"], ["G", "H", "I"])
        self.assertEqual(result["calls1"], ["/api/regulation-settings"], "Expected cached result without repeat fetch")
        self.assertEqual(result["label1"], "G/H/I")
        self.assertIn("G/H/I", result["welcome1"])

        self.assertEqual(result["calls2"], ["/api/regulation-settings", "/api/admin/regulation-settings"])
        self.assertEqual(result["m2"], ["H", "I", "J", "K"])
        self.assertEqual(result["label2"], "H/I/J/K")

        self.assertEqual(result["m3"], ["F", "G", "H", "I", "J"])
        self.assertEqual(result["sentMarks"], ["I", "J", "K"])

    # ------------------------------------------------------------------
    # 5. Deploy script secret redaction & deprecation notice
    # ------------------------------------------------------------------
    def test_deploy_scripts_redact_vps_secrets_and_mark_deprecated(self):
        ps1 = _read_text("deploy/sync-code-to-vps.ps1")
        bat = _read_text("deploy/sync-code-to-vps.bat")

        # Hardcoded host, user, custom SSH port must be removed
        self.assertNotIn("archun.net", ps1.lower())
        self.assertNotIn("'chun'", ps1.lower())
        self.assertNotIn('"chun"', ps1.lower())
        self.assertNotRegex(ps1, r"\$VpsPort\s*=\s*2005\b")

        # No non-loopback IPv4 addresses anywhere in the PowerShell deploy script
        ipv4_matches = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", ps1)
        non_loopback_ips = [ip for ip in ipv4_matches if not ip.startswith("127.")]
        self.assertEqual(non_loopback_ips, [], f"Found hardcoded non-loopback IPv4 addresses: {non_loopback_ips}")

        # Must read from environment variables
        for env_var in ("$env:VPS_HOST", "$env:VPS_USER", "$env:VPS_PORT", "$env:VPS_PATH"):
            self.assertIn(env_var, ps1)

        # Must carry clear deprecation notice pointing to .github/workflows/deploy.yml
        self.assertIn("DEPRECATED", ps1)
        self.assertIn(".github/workflows/deploy.yml", ps1)
        self.assertIn("DEPRECATED", bat)
        self.assertIn(".github/workflows/deploy.yml", bat)

    # ------------------------------------------------------------------
    # 6. Legacy archival hygiene & zero active references
    # ------------------------------------------------------------------
    def test_legacy_archive_catalog_and_absence_from_active_dirs(self):
        readme_path = REPO_ROOT / "legacy_archive" / "README.md"
        self.assertTrue(readme_path.is_file(), "legacy_archive/README.md must exist")
        readme_text = readme_path.read_text(encoding="utf-8")

        for rel_path in self.ARCHIVED_FILES:
            orig_path = REPO_ROOT / rel_path
            archived_path = REPO_ROOT / "legacy_archive" / rel_path
            self.assertFalse(orig_path.exists(), f"Archived file still present at active path: {rel_path}")
            self.assertTrue(archived_path.is_file(), f"Archived file missing in legacy_archive: {rel_path}")
            self.assertIn(rel_path, readme_text, f"legacy_archive/README.md must catalog {rel_path}")

        for rel_path in self.RETAINED_REFERENCE_FILES:
            self.assertTrue((REPO_ROOT / rel_path).is_file(), f"Retained reference file must not be moved: {rel_path}")
            self.assertIn(rel_path, readme_text, f"legacy_archive/README.md must note retained file {rel_path}")

        for rel_path in self.ACTIVE_PROTECTED_FILES:
            self.assertTrue((REPO_ROOT / rel_path).is_file(), f"Active referenced file must remain in place: {rel_path}")

    def test_no_active_runtime_ci_or_docker_references_to_archived_files(self):
        active_files = []
        for single in (
            "Dockerfile",
            "Dockerfile.prod",
            "docker-compose.yml",
            "docker-compose.prod.yml",
            "docker-compose.prod.local.yml",
            ".github/workflows/deploy.yml",
        ):
            p = REPO_ROOT / single
            if p.is_file():
                active_files.append(p)

        for directory in ("backend", "frontend"):
            base = REPO_ROOT / directory
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for fname in files:
                    if fname.endswith((".woff2", ".ico", ".png", ".jpg", ".webp", ".pyc")):
                        continue
                    active_files.append(Path(root) / fname)

        archived_basenames = [os.path.basename(p) for p in self.ARCHIVED_FILES]
        violations = []
        for active in active_files:
            text = active.read_text(encoding="utf-8", errors="ignore")
            rel_active = active.relative_to(REPO_ROOT).as_posix()
            for base_name in archived_basenames:
                if base_name in text:
                    violations.append(f"{rel_active} references archived file {base_name}")

        self.assertEqual(violations, [], "Active runtime/CI/Docker references found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
