"""Offline Phase 2A regressions. Real SQLite transactions and the unmodified TW snapshot."""
from __future__ import annotations

import hashlib
import json
import py_compile
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
FIXTURE = BACKEND / 'eval/fixtures/real_cards.json'

with patch.object(sys, 'path', [str(BACKEND), *sys.path]):
    from services.card_identity import CardIdentityHub, ensure_identity_schema
    from services.card_identity.backfill import run_full_backfill
    from services.card_identity.battle_export import (
        export_contract_from_cards, export_contract_from_db, export_contract_from_real_cards_json,
    )
    from services.card_identity.keys import (
        classify_basic_energy, compute_logical_card_key, format_ptcgl_line, make_jp_pivot_key,
        make_printing_id, normalize_set_number, parse_ptcgl_line,
    )
    from services.card_identity.live_exporter import export_tw_deck_to_ptcgl
    from services.card_locale_bindings import get_binding, upsert_binding


FIRE = {'card_id': '201', 'name': '噴火龍ex', 'card_type': 'Pokémon', 'sub_type': '2階進化',
        'hp': 330, 'element_type': '惡', 'set_code': 'Sv3', 'set_number': '066/108',
        'regulation_mark': 'G', 'japanese_name': 'リザードンex',
        'skills': [{'type': 'attack', 'name': '燃燒黑暗', 'cost': ['Fire', 'Fire'], 'damage': '180+'},
                   {'type': 'ability', 'name': '煉獄支配', 'effect': '從牌庫選擇能量。'}]}
ALT = {**FIRE, 'card_id': '101', 'set_code': 'SV4a', 'set_number': '349/190',
       'rarity': 'SAR', 'regulation_mark': 'H'}
OTHER = {**FIRE, 'card_id': '202', 'set_number': '067/108',
         'skills': [{'type': 'attack', 'name': '爆焰旋渦', 'cost': ['Fire'] * 4, 'damage': '330'}]}
TOOL = {'card_id': '301', 'name': '粉碎之錘', 'card_type': 'Trainer', 'sub_type': 'Item',
        'set_code': 'SV1a', 'set_number': '012/073'}
JP = {**FIRE, 'card_id': 'jp050220', 'name': 'リザードンex', 'set_code': 'sv3', 'set_number': '66',
      'skills': [{'type': 'attack', 'name': 'バーニングダーク', 'cost': ['炎', '炎'], 'damage': '180+'}],
      'image_file': 'jp050220.jpg'}
ENERGY = {'card_id': 'water', 'name': '基本水能量', 'card_type': 'Energy', 'count': 8}


class KeyTests(unittest.TestCase):
    def test_energy_in_three_languages_and_sve_numbering(self):
        for n, (sym, element, tw, jp) in enumerate(zip(
                'GRWLPFDMY', 'grass fire water lightning psychic fighting darkness metal fairy'.split(),
                '草火水雷超鬥惡鋼妖', '草炎水雷超闘悪鋼妖'), 1):
            for name in (f'基本{tw}能量', f'基本{jp}エネルギー', f'Basic {element.title()} Energy',
                         f'{element.title()} Energy', f'Basic {{{sym}}} Energy'):
                self.assertEqual(classify_basic_energy(name, 'Energy'),
                                 (element, f'Basic {{{sym}}} Energy SVE {n}' if n < 9 else None))
                self.assertEqual(compute_logical_card_key(dict(name=name, card_type='Energy', set_code=name)),
                                 'energy::basic::' + element)
        self.assertIsNone(classify_basic_energy('燃火能量', 'Energy'))
        self.assertEqual(compute_logical_card_key({**ENERGY, 'name': '燃火能量'}), 'energy::special::燃火能量')

    def test_set_keys_and_live_round_trip(self):
        self.assertEqual(make_jp_pivot_key(' ｓｖ３ ', '066/108'), 'SV3:66')
        self.assertEqual(make_jp_pivot_key('sv-p', 'SV-P 0123'), 'SV-P:123')
        self.assertEqual(normalize_set_number('WAT'), 'WAT')
        self.assertEqual(normalize_set_number('TG01/TG30'), 'TG01')
        self.assertEqual(make_jp_pivot_key('SV3', None), '')
        self.assertEqual(make_printing_id('en', 'limitless_en', set_code='obf', set_number='125/197'), 'en:OBF:125')
        for line in ['2 Basic {R} Energy SVE 2', "1 Boss's Orders PAL 172", '3 Charizard ex OBF 125']:
            self.assertEqual(format_ptcgl_line(**parse_ptcgl_line(line)), line)
        for invalid in ('Pokémon: 3', '0 card ABC 1', 'garbage', 'Total Cards: 60'):
            self.assertIsNone(parse_ptcgl_line(invalid))

    def test_trainer_overrides_and_same_name_different_subtype(self):
        key = compute_logical_card_key(TOOL)
        for name, label in [('Crushing Hammer', 'Item'), ('クラッシュハンマー', 'グッズ'), ('粉碎之錘', '物品卡')]:
            self.assertEqual(compute_logical_card_key({**TOOL, 'name': name, 'sub_type': label}), key)
        self.assertNotEqual(compute_logical_card_key({**TOOL, 'sub_type': 'Stadium'}), key)

    def test_pokemon_rule_boundaries_and_json(self):
        key = compute_logical_card_key(FIRE)
        self.assertEqual(compute_logical_card_key(ALT), key)
        self.assertEqual(compute_logical_card_key({**ALT, 'skills': None, 'skills_json': json.dumps(FIRE['skills']),
                                                   'sub_type': 'Stage 2', 'element_type': 'Darkness'}), key)
        for change in ({'hp': 320}, {'element_type': 'Fire'}, {'sub_type': 'Basic'}, {'skills': OTHER['skills']}):
            self.assertNotEqual(compute_logical_card_key({**FIRE, **change}), key)
        for i, change in [(0, {'cost': ['Fire']}), (0, {'damage': '180'}), (1, {'name': '其他特性'})]:
            skills = [s.copy() for s in FIRE['skills']]
            skills[i].update(change)
            self.assertNotEqual(compute_logical_card_key({**FIRE, 'skills': skills}), key)


LEGACY = '''
    PRAGMA foreign_keys=ON;
    CREATE TABLE cards(card_id TEXT PRIMARY KEY, name TEXT, card_type TEXT, sub_type TEXT,
        hp INTEGER, element_type TEXT, set_code TEXT, set_number TEXT, regulation_mark TEXT,
        skills_json TEXT, japanese_name TEXT, source TEXT, replaced_by TEXT, image_file TEXT);
    CREATE TABLE jp_cards(card_id TEXT PRIMARY KEY, name TEXT NOT NULL, card_type TEXT, sub_type TEXT,
        hp INTEGER, element_type TEXT, set_code TEXT, set_number TEXT, regulation_mark TEXT,
        skills_json TEXT, chinese_name TEXT, image_file TEXT, evolves_from TEXT);
    CREATE TABLE processed_cards(card_id TEXT PRIMARY KEY, predicates TEXT, logic_json TEXT);
    CREATE TABLE id_mapping(external_variant_id INTEGER PRIMARY KEY, local_card_id TEXT, confidence TEXT);
    CREATE TABLE provisional_cards(temp_card_id TEXT PRIMARY KEY, name TEXT, card_type TEXT,
        set_code TEXT, set_number TEXT, status TEXT, replaced_by TEXT);
    CREATE TABLE limitless_card_mapping(jp_set_code TEXT, jp_set_number TEXT, jp_name TEXT,
        en_set_code TEXT, en_set_number TEXT, en_name TEXT, mode TEXT, confidence REAL);
    CREATE TABLE limitless_deck_cards(deck_id TEXT, language TEXT, mode TEXT, section TEXT,
        line_order INTEGER, count INTEGER, card_name TEXT, set_code TEXT, set_number TEXT, local_tw_card_id TEXT);
'''


def insert_legacy(db, table, card):
    data = {**card, 'skills_json': json.dumps(card.get('skills', []))}
    cols = [r[1] for r in db.execute(f'PRAGMA table_info({table})') if r[1] in data]
    db.execute(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
               [data[k] for k in cols])


class DbCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(LEGACY)
        ensure_identity_schema(self.db)
        self.hub = CardIdentityHub(self.db)

    def seed(self):
        for card in FIRE, ALT, TOOL, OTHER:
            insert_legacy(self.db, 'cards', card)
        insert_legacy(self.db, 'jp_cards', JP)
        self.db.executescript('''
            INSERT INTO processed_cards VALUES ('jp050220','[{"type":"threshold"}]',NULL);
            INSERT INTO id_mapping VALUES (789, '101', 'HIGH');
            INSERT INTO provisional_cards VALUES ('prov_x', '暫存', 'Pokémon', 'PROMO', '1','pending',NULL);
            INSERT INTO limitless_card_mapping VALUES ('SV3','0066','リザードンex','OBF','125','Charizard ex','normal',1);
            INSERT INTO limitless_deck_cards VALUES
              ('d1','jp','bling','trainer',3,2,'クラッシュハンマー','sv1A','12','301'),
              ('d1','en','bling','trainer',3,2,'Crushing Hammer','SVI','168',NULL),
              ('d1','en','normal','trainer',3,2,'wrong-mode','BAD','1',NULL),
              ('d1','en','bling','trainer',3,1,'wrong-count','BAD','2',NULL),
              ('d1','en','bling','energy',3,2,'wrong-section','BAD','3',NULL),
              ('d1','en','bling','trainer',4,2,'wrong-order','BAD','4',NULL),
              ('d2','en','bling','trainer',3,2,'wrong-deck','BAD','5',NULL);
        ''')
        return run_full_backfill(self.db)

    def scalar(self, sql):
        return self.db.execute(sql).fetchone()[0]

    def assert_consistent(self):
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        for table in ('card_locale_bindings', 'external_card_aliases'):
            self.assertFalse(self.scalar(f'''SELECT COUNT(*) FROM {table} a LEFT JOIN card_printings p
                              ON a.printing_id=p.printing_id WHERE a.printing_id IS NOT NULL AND
                              (p.printing_id IS NULL OR a.logical_card_key!=p.logical_card_key)'''))


class HubTests(DbCase):
    def test_006_rerun_existing_legacy_tables_and_caller_transaction(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(LEGACY + '''
            CREATE TABLE card_locale_bindings(id INTEGER PRIMARY KEY, source_key TEXT UNIQUE, status TEXT);
            INSERT INTO card_locale_bindings VALUES (1, 'jp|X|1', 'approved');
            INSERT INTO jp_cards(card_id,name) VALUES ('jp050220','公式'),('jp_SV3_055','fallback');
        ''')
        ensure_identity_schema(db)
        ensure_identity_schema(db)
        self.assertEqual(db.execute('SELECT name,source_system FROM jp_cards ORDER BY name').fetchall(),
                         [('fallback', 'limitless_jp'), ('公式', 'official_jp')])
        self.assertEqual(db.execute('SELECT status,printing_id,logical_card_key FROM card_locale_bindings').fetchone(),
                         ('approved', None, None))
        self.db.commit()
        self.hub.upsert_card_record(FIRE)
        self.db.rollback()
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 0)

    def test_full_backfill_all_bridges_and_idempotence(self):
        counts = self.seed()
        self.assertEqual(counts, {'cards': 4, 'jp_cards': 1, 'provisional_cards': 1, 'limitless_card_mapping': 1,
                                  'limitless_deck_cards': 1, 'id_mapping': 1})
        tables = ('logical_cards', 'card_printings', 'external_card_aliases', 'card_locale_bindings')
        before = [self.scalar('SELECT count(*) FROM ' + table) for table in tables]
        self.assertEqual(run_full_backfill(self.db), counts)
        self.assertEqual(before, [self.scalar('SELECT count(*) FROM ' + table) for table in tables])
        key = self.hub.resolve_to_logical(card_id='201')
        self.assertEqual(key, compute_logical_card_key(FIRE))
        for args in (dict(card_id='101'), dict(card_id='jp050220'), dict(source='ptcgtw_variant', external_key='v_789'),
                     dict(source='limitless_en', external_key='obf:0125'), dict(source='limitless_jp', external_key='SV3:66'),
                     dict(set_code='sv3', set_number='0066/108')):
            self.assertEqual(self.hub.resolve_to_logical(**args), key)
        self.assertIsNone(self.hub.resolve_to_logical(tw_name='噴火龍ex'))
        self.assertEqual(self.hub.resolve_to_tw_printing(jp_set_code='SV3', jp_set_number='66')['card_id'], '201')
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='ptcgtw_variant', external_key=789)['card_id'], '101')
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='limitless_en', external_key='OBF:125')['card_id'], '201')
        self.assertEqual(len(self.hub.get_printings_for_logical(key, 'tw')), 2)
        self.assertEqual({p['region'] for p in self.hub.get_variants_for_card_id('101')}, {'tw', 'jp', 'en'})
        self.assertEqual(json.loads(self.scalar("SELECT regulation_marks FROM logical_cards WHERE processed_card_id='jp050220'")),
                         ['G', 'H'])
        self.assertIsNotNone(self.hub.resolve_to_logical(source='provisional', external_key='prov_x'))
        self.assertEqual(self.hub.resolve_to_ptcgl('301')['ptcgl_code'], 'Crushing Hammer SVI 168')
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM external_card_aliases WHERE set_code='BAD'"), 0)
        for lang_key, expected in [('jp|SV3|66', '201'), ('en|OBF|125', '201'), ('en|SVI|168', '301')]:
            binding = get_binding(self.db.cursor(), lang_key)
            self.assertEqual(binding['tw_card_id'], expected)
            self.assertEqual(binding['printing_id'], 'tw:' + expected)
            self.assertTrue(binding['logical_card_key'])
        self.assert_consistent()

    def test_verified_slot_on_merged_tw_set_retains_jp_pivot(self):
        insert_legacy(self.db, 'cards', {**TOOL, 'set_code': 'MIX', 'set_number': '211/300'})
        self.db.execute("""INSERT INTO limitless_deck_cards VALUES
              ('d1','jp','normal','trainer',3,2,'クラッシュハンマー','sv1A','12','301'),
              ('d1','en','normal','trainer',3,2,'Crushing Hammer','SVI','168',NULL)""")
        run_full_backfill(self.db)
        self.assertEqual(self.hub.resolve_to_logical(set_code='SV1a', set_number='12'), compute_logical_card_key(TOOL))
        self.assertEqual(self.hub.resolve_to_tw_printing(jp_set_code='SV1a', jp_set_number='12')['card_id'], '301')
        self.assertEqual(self.hub.resolve_to_ptcgl(jp_set_code='SV1a', jp_set_number='12')['ptcgl_num'], '168')

    def test_old_approvals_and_ambiguous_name_bridge(self):
        self.db.execute('ALTER TABLE cards ADD COLUMN jp_id TEXT')
        for card in FIRE, ALT, OTHER, TOOL:
            insert_legacy(self.db, 'cards', {**card, 'jp_id': '-804' if card != TOOL else '12345'})
        upsert_binding(self.db.cursor(), key='en|OLD|3', tw_card_id='201', status='approved', method='admin')
        run_full_backfill(self.db)
        self.assertIsNone(self.hub.resolve_to_logical(source='ptcgsp', external_key='-804'))
        self.assertEqual(self.hub.resolve_to_logical(source='ptcgsp', external_key='12345'), compute_logical_card_key(TOOL))
        self.assertEqual(get_binding(self.db.cursor(), 'en|OLD|3')['printing_id'], 'tw:201')
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='limitless_en', external_key='OLD:3')['card_id'], '201')

    def test_correction_of_sole_tw_anchor_moves_foreign_prints(self):
        self.hub.upsert_card_record({**FIRE, 'hp': 300})
        self.hub.upsert_card_record(JP, region='jp')
        self.hub.link_english_printing(jp_set_code='SV3', jp_set_number='66', en_set_code='OBF',
                                       en_set_number='125', en_name='Charizard ex')
        self.hub.upsert_card_record(FIRE)
        for source, value in [('limitless_en', 'OBF:125'), ('jp_official', 'jp050220'),
                              ('ptcgl_code', 'Charizard ex OBF 125')]:
            self.assertEqual(self.hub.resolve_to_logical(source=source, external_key=value), compute_logical_card_key(FIRE))
        self.assertEqual(self.scalar('SELECT count(*) FROM logical_cards'), 1)
        self.assert_consistent()

    def test_partial_backfill_fallback_by_logical_key(self):
        self.hub.upsert_card_record(FIRE)
        self.hub.upsert_card_record(ALT)
        self.db.execute("INSERT INTO limitless_card_mapping VALUES ('SV3','066',NULL,'OBF','125','Charizard ex','normal',1)")
        self.assertEqual(self.hub.resolve_to_ptcgl(logical_card_key=compute_logical_card_key(FIRE))['ptcgl_num'], '125')
        self.assertEqual(self.hub.resolve_to_ptcgl('101')['ptcgl_num'], '125')

    def test_exact_print_over_sibling_and_provider_collision(self):
        self.seed()
        self.hub.bind_alias('ptcgl_code', 'Charizard ex OBF 223', compute_logical_card_key(ALT), 'tw:101')
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['ptcgl_num'], '125')
        self.assertEqual(self.hub.resolve_to_ptcgl('101')['ptcgl_num'], '223')
        conflict = self.hub.link_english_printing(jp_set_code='SV3', jp_set_number='67', en_set_code='OBF',
                                                   en_set_number='125', en_name='Charizard ex')
        self.assertIsNone(conflict)
        self.assertIsNone(self.hub.resolve_to_ptcgl('202'))
        self.assert_consistent()

    def test_foreign_before_tw_and_pivot_export(self):
        self.db.row_factory = sqlite3.Row
        foreign = self.hub.upsert_card_record(JP, region='jp')
        self.hub.bind_alias('ptcgl_code', 'Charizard ex OBF 125', **foreign)
        self.hub.upsert_card_record(FIRE)
        self.assertEqual(self.hub.resolve_to_logical(card_id='jp050220'), compute_logical_card_key(FIRE))
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['method'], 'jp_pivot')
        self.assertEqual(self.hub.resolve_to_ptcgl(jp_set_code='sv3', jp_set_number='66')['ptcgl_num'], '125')
        self.assertEqual(get_binding(self.db.cursor(), 'en|OBF|125')['tw_card_id'], '201')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 1)
        self.assert_consistent()

    def test_failed_alias_rolls_back_only_that_record(self):
        self.hub.upsert_card_record(FIRE)
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            self.hub.upsert_card_record(TOOL, aliases=[dict(source='ptcgsp', external_key='bad', printing_id='tw:201')])
        self.assertEqual(self.scalar('SELECT count(*) FROM logical_cards'), 1)
        self.assertIsNotNone(self.hub.resolve_to_logical(card_id='201'))
        self.assertIsNone(self.hub.resolve_to_logical(card_id='301'))
        self.assert_consistent()

    def test_automatic_writes_respect_manual_decisions(self):
        self.hub.upsert_card_record(ALT)
        for number, status in (('66', 'approved'), ('67', 'rejected')):
            upsert_binding(self.db.cursor(), key='jp|SV3|' + number, tw_card_id='101', method='admin', status=status)
        self.hub.upsert_card_record(FIRE)
        self.hub.upsert_card_record(OTHER)
        self.assertEqual(self.hub.resolve_to_tw_printing(jp_set_code='sv3', jp_set_number='66')['card_id'], '101')
        self.assertIsNone(self.hub.resolve_to_tw_printing(jp_set_code='sv3', jp_set_number='67'))
        self.assertEqual(get_binding(self.db.cursor(), 'jp|SV3|66')['method'], 'admin')

    def test_promotion_preserves_external_ids_and_no_ghost(self):
        self.seed()
        key = self.hub.resolve_to_logical(card_id='prov_x')
        self.hub.bind_alias('ptcgsp', 'ref1', key, 'prov:prov_x')
        self.assertFalse(self.hub.replace_provisional_identity('prov_x', 'missing'))
        self.assertTrue(self.hub.replace_provisional_identity('prov_x', '201'))
        run_full_backfill(self.db)  # even a stale provisional snapshot cannot undo promotion
        self.assertEqual(self.scalar("SELECT count(*) FROM card_printings WHERE region='prov'"), 0)
        self.assertEqual(get_binding(self.db.cursor(), 'prov|PROMO|1')['tw_card_id'], '201')
        self.db.execute("UPDATE provisional_cards SET status='replaced', replaced_by='201'")
        run_full_backfill(self.db)
        self.assertEqual(self.hub.resolve_to_logical(card_id='prov_x'), self.hub.resolve_to_logical(card_id='201'))
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='ptcgsp', external_key='ref1')['card_id'], '201')
        self.assertEqual(self.scalar("SELECT count(*) FROM card_printings WHERE region='prov'"), 0)
        self.assert_consistent()

    def test_empty_hub_and_mapping_fallback(self):
        insert_legacy(self.db, 'cards', FIRE)
        self.db.execute("INSERT INTO limitless_card_mapping VALUES ('SV3','0066',NULL,'OBF','125','Charizard ex','normal',1)")
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['method'], 'limitless_card_mapping')
        self.assertIsNone(self.hub.resolve_to_ptcgl(tw_card_id='999'))
        self.assertIsNone(self.hub.resolve_to_tw_printing(jp_name='未收錄'))


class LiveTests(DbCase):
    def test_local_first_canonical_sections_merge_and_sibling(self):
        self.seed()
        callback = Mock(side_effect=AssertionError('unexpected network'))
        items = [{**FIRE, 'count': 2}, ALT, TOOL, ENERGY]
        result = export_tw_deck_to_ptcgl(items, self.hub, remote_fallback_fn=callback, allow_remote_fallback=True)
        callback.assert_not_called()
        self.assertEqual(result['resolved_local'][1]['method'], 'sibling')
        self.assertFalse(result['unresolved'])
        self.assertEqual(result['live_text'], 'Pokémon: 1\n3 Charizard ex OBF 125\n\nTrainer: 1\n1 Crushing Hammer SVI 168'
                         '\n\nEnergy: 1\n8 Basic {W} Energy SVE 3\n\nTotal Cards: 12')
        self.assertEqual(result['stats']['exported_cards'], 12)
        self.assertIsNone(self.hub.resolve_to_ptcgl('202'))  # not the same rules

    def test_remote_only_for_unresolved_and_explicit_opt_in(self):
        self.seed()
        cb = Mock(return_value='4 Charizard ex MEW 6')
        items = [ALT, OTHER, ENERGY]
        partial = export_tw_deck_to_ptcgl(items, conn=self.db, remote_fallback_fn=cb)
        cb.assert_not_called()
        self.assertEqual(partial['unresolved'], [OTHER])
        self.assertTrue(partial['warnings'])
        self.assertIn('Total Cards: 9', partial['live_text'])
        result = export_tw_deck_to_ptcgl(items, self.hub, remote_fallback_fn=cb, allow_remote_fallback=True)
        cb.assert_called_once_with(OTHER)
        self.assertEqual(result['stats']['resolved_remote'], 1)
        self.assertIn('1 Charizard ex MEW 6', result['live_text'])
        self.assertFalse(result['unresolved'])

    def test_unavailable_remote_preserves_partial_export(self):
        result = export_tw_deck_to_ptcgl([OTHER, ENERGY], self.hub, allow_remote_fallback=True,
                                         remote_fallback_fn=Mock(side_effect=TimeoutError))
        self.assertEqual(result['stats']['unresolved'], 1)
        self.assertIn('TimeoutError', result['warnings'][0])
        self.assertIn('Total Cards: 8', result['live_text'])


class WriterTests(DbCase):
    def setUp(self):
        super().setUp()
        # Only the crawler imports need browser/DB modules. Exercise their real SQL, not mocks.
        self.enterContext(patch.object(sys, 'path', [str(BACKEND), *sys.path]))
        self.enterContext(patch.dict(sys.modules, {
            'config': SimpleNamespace(ROOT_DIR=str(ROOT)), 'database': SimpleNamespace(),
            'bs4': SimpleNamespace(BeautifulSoup=object, Tag=object),
            'requests': SimpleNamespace(Session=Mock(side_effect=AssertionError('network'))),
        }))
        from services.crawler import jp_crawler, limitless_jp_crawler
        from services.tcgdex.bridge import record_tcgdex_card_to_hub
        self.jp, self.limitless, self.record = jp_crawler, limitless_jp_crawler, record_tcgdex_card_to_hub
        self.enterContext(patch.object(self.jp, '_regulation_flag_for_mark', return_value='Standard'))
        self.enterContext(patch.object(self.jp, 'upsert_gap_a_for_jp_card', return_value={'written': 0}))
        self.card = {'set_code': 'Sv3', 'set_number': '066/108', 'card_type': 'Pokémon', 'name': 'Charizard ex',
                     'image_url': 'https://example.invalid/limitless.png', '_card_id': 12345,
                     'en_prints': [{'url': '/cards/en/OBF/125', 'set_number': '125'}]}

    def test_limitless_never_clobbers_official_and_still_links_live(self):
        insert_legacy(self.db, 'jp_cards', JP)
        insert_legacy(self.db, 'cards', FIRE)
        self.assertTrue(self.limitless.save_to_jp_cards(self.card, self.db))
        self.assertEqual(self.db.execute('SELECT name,image_file,source_system FROM jp_cards').fetchall(),
                         [('リザードンex', 'jp050220.jpg', 'official_jp')])
        key = self.hub.resolve_to_logical(card_id='201')
        for source, external in [('limitless_jp', 'SV3:66'), ('limitless_jp', '12345'), ('limitless_en', 'OBF:125')]:
            self.assertEqual(self.hub.resolve_to_logical(source=source, external_key=external), key)
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['ptcgl_code'], 'Charizard ex OBF 125')
        self.assertEqual(get_binding(self.db.cursor(), 'en|OBF|125')['tw_card_id'], '201')
        self.assertEqual(get_binding(self.db.cursor(), 'jp|SV3|66')['source_name'], 'リザードンex')
        self.assert_consistent()

    def test_limitless_fallback_then_official_claim(self):
        self.assertTrue(self.limitless.save_to_jp_cards(self.card, self.db))
        self.assertTrue(self.limitless.save_to_jp_cards({**self.card, 'set_number': '66'}, self.db))
        self.assertEqual(self.db.execute('SELECT source_system FROM jp_cards').fetchall(), [('limitless_jp',)])
        official = self.jp.JPCardData(card_id=50220, name=JP['name'], set_code='SV3', set_number='066',
                                      hp=330, skills=JP['skills'])
        self.assertTrue(self.jp.save_card_to_db(official, skip_images=True, conn=self.db))
        self.assertTrue(self.limitless.save_to_jp_cards({**self.card, 'name': 'changed'}, self.db))
        self.assertEqual(self.scalar("SELECT name FROM jp_cards WHERE source_system='official_jp'"), 'リザードンex')
        self.assertEqual(self.scalar("SELECT name FROM jp_cards WHERE source_system='limitless_jp'"), 'Charizard ex')
        self.assertEqual(self.scalar('SELECT count(*) FROM logical_cards'), 1)
        self.assert_consistent()

    def test_translation_is_not_a_fake_live_print(self):
        self.assertTrue(self.limitless.save_to_jp_cards({**self.card, 'en_prints': []}, self.db))
        self.assertIsNone(self.hub.resolve_to_ptcgl(jp_set_code='SV3', jp_set_number='66'))
        self.assertEqual(self.scalar("SELECT count(*) FROM card_locale_bindings WHERE source_lang='en'"), 1)

    def test_official_pre_006_and_failed_hook_keep_worker_transaction(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(LEGACY)
        official = self.jp.JPCardData(card_id=50220, name=JP['name'], set_code='SV3', set_number='066')
        self.assertTrue(self.jp.save_card_to_db(official, skip_images=True, conn=db))
        self.assertEqual(db.execute('SELECT card_id FROM jp_cards').fetchone()[0], 'jp050220')
        with patch.object(CardIdentityHub, 'upsert_card_record', side_effect=ValueError('bad record')), \
             patch.object(self.jp, 'jp_log'):
            self.assertTrue(self.jp.save_card_to_db(official, skip_images=True, conn=self.db))
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.scalar('SELECT source_system FROM jp_cards'), 'official_jp')

    def test_old_tcgdex_row_and_raw_json_are_one_foreign_print(self):
        insert_legacy(self.db, 'jp_cards', {**JP, 'card_id': 'jpSV3-066', 'source_system': 'tcgdex'})
        run_full_backfill(self.db)
        self.record(self.db, {'id': 'SV3-066', 'name': JP['name'], 'set': {'id': 'SV3'}, 'localId': '066'})
        self.assertEqual(self.scalar("SELECT count(*) FROM card_printings WHERE source_system='tcgdex'"), 1)
        self.assertEqual(self.hub.resolve_to_logical(card_id='jpSV3-066'),
                         self.hub.resolve_to_logical(source='tcgdex', external_key='SV3-066'))

    def test_tcgdex_raw_and_route_row_without_legacy_writes(self):
        insert_legacy(self.db, 'cards', FIRE)
        raw = {'id': 'SV3-066', 'name': JP['name'], 'set': {'id': 'SV3'}, 'localId': '066',
               'category': 'Pokemon', 'types': ['Darkness'], 'image': 'https://example.invalid/card'}
        result = self.record(self.db, raw)
        self.assertEqual(self.record(self.db, {**JP, 'card_id': 'jpSV3-066'}), result)
        self.assertEqual(self.scalar('SELECT count(*) FROM jp_cards'), 0)
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='tcgdex', external_key='SV3-066')['card_id'], '201')
        self.assertEqual(get_binding(self.db.cursor(), 'jp|SV3|66')['logical_card_key'], compute_logical_card_key(FIRE))
        self.assert_consistent()


class BattleTests(DbCase):
    def test_real_946_contract_references_locale_rules_and_manifest(self):
        original = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as output:
            docs = export_contract_from_real_cards_json(FIXTURE, output)
            self.assertEqual(FIXTURE.read_bytes(), original)
            core = docs['cards-core.json']['cards']
            printings = docs['cards-printings.json']['printings']
            locale = docs['cards-locale-zh-tw.json']['cards']
            manifest = docs['cards-manifest.json']
            self.assertEqual(docs['cards-locale-zh-tw.json']['locale'], 'zh-TW')
            self.assertEqual(len(printings), 946)
            self.assertLess(len(core), len(printings))
            self.assertEqual(set(core), set(locale))
            self.assertEqual(manifest['counts']['logical_cards'], len(core))
            self.assertEqual(set(manifest['files']), set(docs) - {'cards-manifest.json'})
            for filename, doc in docs.items():
                self.assertEqual(doc['schema_version'], 'ptcg-hub-v1')
                data = (Path(output) / filename).read_bytes()
                self.assertEqual(json.loads(data), doc)
                if filename in manifest['files']:
                    self.assertEqual(hashlib.sha256(data).hexdigest(), manifest['sha256'][filename])
            for row in json.loads(original):
                pid = 'tw:' + row['card_id']
                self.assertEqual(printings[pid]['printing_id'], pid)
                key = printings[pid]['logical_card_key']
                self.assertEqual(core[key]['logical_card_key'], key)
                self.assertTrue(locale[key]['name'])
                if row['card_type'] == 'Pokémon':
                    self.assertEqual(core[key]['hp'], row['hp'] or 0)
                for field in ('attacks', 'abilities'):
                    self.assertEqual([a['name_key'] for a in core[key][field]], [a['name_key'] for a in locale[key][field]])
                for attack in core[key]['attacks']:
                    self.assertIsInstance(attack['damage_base'], int)
                    self.assertIsInstance(attack['energy_cost'], list)
                    self.assertNotIn('effect', attack)
            dragons = Counter(p['logical_card_key'] for p in printings.values()
                              if p['logical_card_key'].startswith('pokemon::噴火龍ex::hp330::'))
            self.assertEqual(sorted(dragons.values()), [2, 6])
            key = printings['tw:9360']['logical_card_key']
            self.assertEqual(key, printings['tw:15893']['logical_card_key'])
            self.assertNotEqual(key, printings['tw:8308']['logical_card_key'])
            self.assertEqual(core[key]['rule_boxes'], ['ex', 'tera'])
            self.assertEqual(core[key]['types'], ['Darkness'])
            self.assertEqual(core[key]['stage'], 'Stage 2')
            self.assertEqual(core[key]['weaknesses'], [{'type': 'Grass', 'value': '×2'}])
            attack, = core[key]['attacks']
            self.assertEqual((attack['energy_cost'], attack['damage_base'], attack['damage_modifier']), (['Fire', 'Fire'], 180, '+'))
            self.assertEqual(locale[key]['abilities'][0]['name'], '煉獄支配')
            self.assertEqual(locale[key]['attacks'][0]['name'], '燃燒黑暗')
            self.assertIn('附於', locale['energy::special::燃火能量']['effect_text'])
            self.assertEqual(printings['tw:5375']['ptcgl_code'], 'Basic {W} Energy SVE 3')
            self.assertEqual(export_contract_from_cards(reversed(json.loads(original)))['cards-manifest.json'], manifest)

    def test_structured_and_string_skills(self):
        cards = [{**FIRE, 'skills': [], 'attacks': ['【炎】【火】【無】 ほのお 60×\n追加効果'],
                  'abilities': ['[特性]ふしぎな力\n特性の効果'], 'rule': '規則',
                  'weakness': '水×2', 'retreat': ['Colorless', 'Colorless']}]
        docs = export_contract_from_cards(cards)
        c, = docs['cards-core.json']['cards'].values()
        a, = c['attacks']
        self.assertEqual(a['energy_cost'], ['Fire', 'Fire', 'Colorless'])
        self.assertEqual((a['damage_base'], a['damage_modifier'], a['has_effect']), (60, '×', True))
        self.assertEqual(c['retreat_cost'], 2)
        self.assertTrue(c['abilities'][0]['has_effect'])
        self.assertEqual(c['weaknesses'], [{'type': 'Water', 'value': '×2'}])

    def test_db_printings_and_processed_jp_logic(self):
        self.seed()
        docs = export_contract_from_db(self.db)
        key = compute_logical_card_key(FIRE)
        self.assertEqual(docs['cards-core.json']['cards'][key]['logic_facts'], [{'type': 'threshold'}])
        self.assertEqual(docs['cards-core.json']['cards'][key]['regulation_marks'], ['G', 'H'])
        prints = docs['cards-printings.json']['printings']
        self.assertEqual(len(prints), self.scalar('SELECT COUNT(*) FROM card_printings'))
        for pid in ('tw:201', 'tw:101', 'jp:jp050220', 'en:OBF:125'):
            self.assertEqual(prints[pid]['logical_card_key'], key)
            self.assertEqual(prints[pid]['ptcgl_code'], 'Charizard ex OBF 125')

    def test_compile_touched_backend(self):
        paths = list((BACKEND / 'services/card_identity').glob('*.py'))
        paths.extend(BACKEND / path for path in ('database.py', 'init_db.py', 'services/card_locale_bindings.py',
                     'services/crawler/jp_crawler.py', 'services/crawler/limitless_jp_crawler.py', 'services/tcgdex/bridge.py'))
        with tempfile.TemporaryDirectory() as output:
            for path in paths:
                py_compile.compile(str(path), str(Path(output) / (path.name + 'c')), doraise=True)
