"""H/I/J rules catalog + strict zh-TW template compiler tests.

Runs standalone against ``backend/battle_engine/rules_hij.py`` (pure stdlib)
and the read-only ``work/cards-core.json`` source used by the H/I/J expansion
specs.  It never mutates engine state and never requires Flask / psycopg2 /
third-party packages.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from backend.battle_engine import rules_hij as rh
from backend.battle_engine.rules_hij import (
    HIJ_ABILITIES,
    HIJ_ATTACK_OVERRIDES,
    HIJ_STADIUMS,
    HIJ_TOOLS,
    HIJ_TRAINERS,
    build_support_summary,
    compile_ability_text,
    compile_attack_text,
    compile_trainer_text,
)

ROOT = Path(__file__).resolve().parents[1]
CARDS_CORE = Path(os.environ.get(
    'HIJ_CARDS_CORE',
    '/home/codexhost/Documents/Codex/2026-12-30/'
    'https-battle-subway-easygod-net/work/cards-core.json',
))


def _nodes(value):
    """Yield every nested dict (depth-first) from plain JSON-shaped data."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _nodes(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _nodes(child)


def _filter_atoms(filter_string: str):
    """Return bare atoms of a composable filter expression."""
    atoms = []
    expression = filter_string.replace('(', '').replace(')', '')
    for comma_part in expression.split(','):
        for or_part in comma_part.split('|'):
            atom = or_part.strip()
            if not atom:
                continue
            atom = atom.lstrip('!')
            if ':' in atom:
                atom = atom.split(':', 1)[0]
            atoms.append(atom)
    return atoms


def _filter_strings(value):
    """Collect ``filter`` / ``*_filter`` string values, including ``parts``."""
    for node in _nodes(value):
        for key, child in node.items():
            if key == 'filter' or key.endswith('_filter'):
                if isinstance(child, str):
                    yield child
            if key == 'parts' and isinstance(child, list):
                for part in child:
                    if isinstance(part, dict) and isinstance(part.get('filter'), str):
                        yield part['filter']


def _check_legal_outputs(case, value, context):
    for node in _nodes(value):
        if 'op' in node:
            case.assertIn(
                node['op'], rh.LEGAL_OPS,
                f'{context}: unknown op {node["op"]!r}',
            )
    for filter_string in _filter_strings(value):
        for atom in _filter_atoms(filter_string):
            case.assertIn(
                atom, rh.LEGAL_FILTERS,
                f'{context}: unknown filter atom {atom!r} in {filter_string!r}',
            )


def _supported(row_payload) -> bool:
    """A row is covered when it carries no op (metadata-only) or at least one
    supported op; UNSUPPORTED-only rows are the sole uncovered case."""
    ops = [node for node in _nodes(row_payload) if 'op' in node]
    if not ops:
        return True
    return any(node['op'] != 'UNSUPPORTED' for node in ops)


class HijRulesCompilerTests(unittest.TestCase):

    def test_expected_exports_exist(self):
        for symbol, expected_type in (
            (HIJ_TRAINERS, dict),
            (HIJ_TOOLS, dict),
            (HIJ_STADIUMS, dict),
            (HIJ_ABILITIES, dict),
            (HIJ_ATTACK_OVERRIDES, dict),
        ):
            self.assertIsInstance(symbol, expected_type)
        self.assertTrue(HIJ_TRAINERS)
        self.assertTrue(HIJ_TOOLS)
        self.assertTrue(HIJ_STADIUMS)
        self.assertTrue(HIJ_ABILITIES)
        self.assertTrue(HIJ_ATTACK_OVERRIDES)

    def test_pure_stdlib_import_via_E_and_S(self):
        """The module must import with site-packages suppressed."""
        cmd = 'import backend.battle_engine.rules_hij as rh; print(len(rh.HIJ_TRAINERS))'
        result = subprocess.run(
            [sys.executable, '-E', '-S', '-c', cmd],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue(result.stdout.strip().isdigit())

    def test_all_exports_are_legal_ops_and_filters(self):
        for name, table in (
            ('HIJ_TRAINERS', HIJ_TRAINERS),
            ('HIJ_TOOLS', HIJ_TOOLS),
            ('HIJ_STADIUMS', HIJ_STADIUMS),
            ('HIJ_ABILITIES', HIJ_ABILITIES),
            ('HIJ_ATTACK_OVERRIDES', HIJ_ATTACK_OVERRIDES),
        ):
            for key, value in table.items():
                with self.subTest(table=name, key=key):
                    _check_legal_outputs(self, value, f'{name}[{key!r}]')
        # Special energy metadata is private by contract but still compiled.
        for key, value in rh._HIJ_ENERGY_BUILT.items():
            with self.subTest(table='_HIJ_ENERGY_BUILT', key=key):
                _check_legal_outputs(self, value, f'_HIJ_ENERGY_BUILT[{key!r}]')

    def test_all_266_rows_compile_to_legal_outputs(self):
        """Every H/I/J trainer+energy row must compile without invalid primitives."""
        rows = []
        for key, _tier, names, _payload in rh._HIJ_TRAINER_ROWS:
            kind = 'item' if key.startswith('item-') else 'supporter'
            rows.append((key, names, kind))
        for key, _tier, names, _payload in rh._HIJ_TOOL_ROWS:
            rows.append((key, names, 'tool'))
        for key, _tier, names, _payload in rh._HIJ_STADIUM_ROWS:
            rows.append((key, names, 'stadium'))
        for key, _tier, names, _payload in rh._HIJ_ENERGY_ROWS:
            rows.append((key, names, 'energy'))

        self.assertEqual(len(rows), 266)

        for key, names, kind in rows:
            zh = names[0]
            en = names[1] if len(names) > 1 else zh
            with self.subTest(key=key, name=zh):
                row = {'enName': en}
                loc = {'name': zh}
                active, passives, unsupported = compile_trainer_text(
                    key, row, loc, kind)
                _check_legal_outputs(self, [active, passives, unsupported],
                                     f'compile_trainer_text({key})')

        for names, _step in rh._HIJ_ABILITY_ROWS:
            label = names[0]
            with self.subTest(kind='ability', name=label):
                step, unsupported = compile_ability_text(
                    f'ability::{label}', {'enName': label}, 0, label, '')
                _check_legal_outputs(self, [step, unsupported],
                                     f'compile_ability_text({label})')

        for names, _payload in rh._HIJ_ATTACK_ROWS:
            # Only preferred-language attacks need an override; every override
            # must still emit legal op/filter vocabulary.
            name = names[0]
            with self.subTest(kind='attack', name=name):
                mods, effects, unsupported = compile_attack_text(
                    f'attack::{name}', {'enName': name}, 0, name, '', 0, [])
                _check_legal_outputs(self, [mods, effects, unsupported],
                                     f'compile_attack_text({name})')

    def test_exact_user_battle_cards(self):
        # 寶可平板 / Poké Pad
        active, passives, unsupported = compile_trainer_text(
            'item-00231', {'enName': 'Poké Pad'}, {'name': '寶可平板'}, 'item')
        self.assertEqual(active, {
            'op': 'SEARCH_DECK', 'filter': 'plain_pokemon', 'count': 1,
            'destination': 'hand', 'reveal': True,
        })
        self.assertEqual(passives, [])
        self.assertEqual(unsupported, [])

        # 神奇糖果 / Rare Candy
        active, _, _ = compile_trainer_text(
            'item-00010', {'enName': 'Rare Candy'}, {'name': '神奇糖果'}, 'item')
        self.assertEqual(active, {'op': 'RARE_CANDY_EVOLVE'})

        # 喵喵ex【殺手鐧捕捉】(Meowth ex)
        meowth_text = (
            '在自己的回合，從手牌將這張卡放置於備戰區時，可使用1次。'
            '從自己的牌庫選擇1張支援者卡，在給對手看過後加入手牌。並且重洗牌庫。'
            '在這個回合，若已經使出了名稱中有「殺手鐧」的特性，則這個特性無法使用。'
        )
        step, unsupported = compile_ability_text(
            'pokemon-meowth', {'enName': 'Meowth ex'}, 0, '殺手鐧捕捉', meowth_text)
        self.assertEqual(step, {
            'op': 'SEARCH_DECK', 'filter': 'supporter', 'count': 1,
            'destination': 'hand', 'trigger': 'bench', 'optional': True,
            'once_family': 'okunote', 'reveal': True, 'shuffle': True,
        })
        self.assertEqual(unsupported, [])
        mods, effects, unsupported = compile_attack_text(
            'pokemon-meowth', {'enName': 'Meowth ex'}, 0, '夾尾巴逃跑', '', 0, [])
        self.assertEqual(mods, [])
        self.assertEqual(effects, [{'op': 'RETURN_SELF_ALL'}])
        self.assertEqual(unsupported, [])

        # 願增猿【腎上腺腦力】(Munkidori — per-copy once/turn, NOT player-wide)
        step, _ = compile_ability_text(
            'pokemon-munkidori', {'enName': 'Munkidori'}, 0, '腎上腺腦力',
            '若這隻寶可夢身上附有【惡】能量卡，則在自己的回合時可使用1次。'
            '選擇最多3個自己的1隻場上寶可夢身上放置的傷害指示物，'
            '改放於對手的1隻場上寶可夢身上。')
        self.assertEqual(step, {
            'op': 'MOVE_COUNTERS', 'limit': 3, 'from_scope': 'own_board',
            'to_scope': 'opponent_any',
            'when': {'attached_energy': 'Darkness'},
        })

        # 含羞苞【癢癢花粉】(Budew)
        mods, effects, unsupported = compile_attack_text(
            'pokemon-budew', {'enName': 'Budew'}, 0, '癢癢花粉', '', 0, [])
        self.assertEqual(mods, [])
        self.assertEqual(effects, [{'op': 'ITEM_LOCK', 'expires': 'opponent_next_turn'}])
        self.assertEqual(unsupported, [])

        # 多龍巴魯托ex【幻影奇襲】(Dragapult ex)
        mods, effects, unsupported = compile_attack_text(
            'pokemon-dragapult', {'enName': 'Dragapult ex'}, 0, '幻影奇襲', '', 0, [])
        self.assertEqual(effects, [{
            'op': 'PLACE_COUNTERS', 'count': 6, 'bench': True, 'distribute': True,
        }])

        # 多龍奇【偵查指令】(Drakloak)
        step, _ = compile_ability_text(
            'pokemon-drakloak', {'enName': 'Drakloak'}, 0, '偵查指令', '')
        self.assertEqual(step, {'op': 'LOOK_TOP', 'count': 2, 'take': 1, 'rest': 'bottom'})

        # 火焰雞ex【爆熱傳導 / Seething Spirit】(Blaziken ex)
        step, _ = compile_ability_text(
            'pokemon-blaziken', {'enName': 'Blaziken ex'}, 0, 'Seething Spirit', '')
        self.assertEqual(step, {
            'op': 'ATTACH_ENERGY_FROM_DECK', 'zone': 'discard',
            'filter': 'basic_energy', 'count': 1,
        })

        # 謝米【花之帷幕 / 花之帷幔】(Shaymin)
        step, _ = compile_ability_text(
            'pokemon-shaymin', {'enName': 'Shaymin'}, 0, '花之帷幕',
            '只要這隻寶可夢在場上，自己的所有備戰寶可夢'
            '（「擁有規則的寶可夢」除外）不會受到對手的招式的傷害。')
        self.assertEqual(step, {'op': 'PROTECT_BENCH', 'scope': 'no_rule'})

        # 黑夜魔靈【咒詛炸彈】(13) / 彷徨夜靈【咒詛炸彈】(5)
        step, _ = compile_ability_text(
            'pokemon-dusknoir', {'enName': 'Dusknoir'}, 0, '咒詛炸彈',
            '在自己的回合時可使用1次，若使用，則將這隻寶可夢【昏厥】。'
            '在對手的1隻寶可夢身上放置13個傷害指示物。')
        self.assertEqual(step, {
            'op': 'SELF_KO_PLACE_COUNTERS', 'count': 13, 'target': 'opponent_any',
        })
        step, _ = compile_ability_text(
            'pokemon-dusclops', {'enName': 'Dusclops'}, 0, '咒詛炸彈',
            '在自己的回合時可使用1次，若使用，則將這隻寶可夢【昏厥】。'
            '在對手的1隻寶可夢身上放置5個傷害指示物。')
        self.assertEqual(step['op'], 'SELF_KO_PLACE_COUNTERS')
        self.assertEqual(step['count'], 5)
        self.assertEqual(step['target'], 'opponent_any')

    def test_template_compiler_positive(self):
        row = {'enName': 'Unseen New Trainer'}
        loc = {'name': '未收錄新卡',
               'effect_text': '從自己的牌庫選擇1張支援者卡在給對手看過後加入手牌'}
        active, passives, unsupported = compile_trainer_text(
            'new-item-1', row, loc, 'item')
        self.assertEqual(active, {
            'op': 'SEARCH_DECK', 'filter': 'supporter', 'count': 1,
            'destination': 'hand', 'reveal': True, 'shuffle': True,
        })
        self.assertEqual(passives, [])
        self.assertEqual(unsupported, [])
        summary = build_support_summary(row, loc, active, passives, [], [], [])
        self.assertEqual(summary['status'], 'full')
        self.assertEqual(summary['unsupported_clauses'], [])

    def test_template_compiler_negative_and_partial(self):
        row = {'enName': 'Weird Card'}
        loc = {'name': '怪異新卡',
               'effect_text': '將整個宇宙翻轉過來並獲得勝利'}
        active, passives, unsupported = compile_trainer_text(
            'new-item-2', row, loc, 'supporter')
        self.assertEqual(active, {})
        self.assertEqual(passives, [])
        self.assertEqual(len(unsupported), 1)
        self.assertEqual(unsupported[0]['source'], 'trainer')
        self.assertEqual(unsupported[0]['text'], '將整個宇宙翻轉過來並獲得勝利')
        summary = build_support_summary(row, loc, active, passives, [], [], unsupported)
        self.assertEqual(summary['status'], 'unimplemented')
        self.assertEqual(summary['unsupported_clauses'], unsupported)

        # A supported effect plus a genuinely unknown second sentence upgrades
        # the summary to `partial` without silently dropping the unknown part.
        loc_partial = {
            'name': '半成品卡',
            'effect_text': '從自己的牌庫選擇2張寶可夢卡在給對手看過後加入手牌。'
                           '觸發無法翻譯的神秘規則。',
        }
        active, passives, unsupported = compile_trainer_text(
            'new-item-3', {'enName': 'Half Card'}, loc_partial, 'item')
        self.assertEqual(active['op'], 'SEARCH_DECK')
        self.assertTrue(unsupported)
        summary = build_support_summary(
            {'enName': 'Half Card'}, loc_partial, active, passives, [], [], unsupported)
        self.assertEqual(summary['status'], 'partial')
        self.assertEqual(summary['unsupported_clauses'], unsupported)

    def test_coverage_statistics_against_cards_core(self):
        self.assertTrue(CARDS_CORE.exists(), f'missing cards-core.json: {CARDS_CORE}')
        core = json.loads(CARDS_CORE.read_text(encoding='utf-8'))['cards']
        hij = {'H', 'I', 'J'}
        card_keys = [
            key for key, card in core.items()
            if (set(card.get('regulationMarks') or []) & hij)
            and (card.get('kind') in ('item', 'supporter', 'tool', 'stadium')
                 or (card.get('kind') == 'energy' and card.get('subtype') == 'special'))
        ]
        self.assertEqual(len(card_keys), 266)

        rows: dict[str, tuple[int, bool]] = {}
        for key, tier, _names, payload in rh._HIJ_TRAINER_ROWS:
            rows[key] = (tier, _supported(payload))
        for key, tier, _names, payload in rh._HIJ_TOOL_ROWS:
            rows[key] = (tier, _supported(payload))
        for key, tier, _names, payload in rh._HIJ_STADIUM_ROWS:
            rows[key] = (tier, _supported(payload))
        for key, tier, _names, payload in rh._HIJ_ENERGY_ROWS:
            rows[key] = (tier, _supported(payload))

        self.assertEqual(set(rows), set(card_keys))

        tier1 = [key for key in card_keys if rows[key][0] == 1]
        tier12 = [key for key in card_keys if rows[key][0] in (1, 2)]
        covered_t1 = sum(1 for key in tier1 if rows[key][1])
        covered_t12 = sum(1 for key in tier12 if rows[key][1])
        cov_t1 = covered_t1 / len(tier1)
        cov_t12 = covered_t12 / len(tier12)

        print(f'\nH/I/J coverage: Tier1 {covered_t1}/{len(tier1)} '
              f'({cov_t1:.2%}); Tier1+2 {covered_t12}/{len(tier12)} ({cov_t12:.2%})')

        self.assertGreaterEqual(cov_t1, 0.95)
        self.assertGreaterEqual(cov_t12, 0.90)


if __name__ == '__main__':
    unittest.main(verbosity=2)
