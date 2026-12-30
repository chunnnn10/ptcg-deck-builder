"""Audit B packages A/E. Never use a configured database or contact an upstream."""
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base

from backend.battle_engine import CardCatalog, DeckValidationError, adapt_deck_builder_payload


def setUpModule():
    global backup, contract, regulation, tools, assistant, repository, CardIdentityHub
    base.setUpModule()
    from services import user_backup as backup, deck_contract as contract, regulation
    from services.ai_assistant import tools, assistant
    from services.limitless_decks import repository
    from services.card_identity import CardIdentityHub


BASIC = dict(card_id='starter', name='起步', card_type='Pokémon', sub_type='Basic', regulation_mark='H')
ENERGY = dict(card_id='water', name='基本水能量', card_type='Energy', sub_type='Basic Energy')
SPECIAL = dict(card_id='jet', name='噴射能量', card_type='Energy', sub_type='Special Energy', regulation_mark='H')


def catalog():
    result = CardCatalog()
    result.add_supplemental_cards([
        dict(card_id='starter', name='起步', supertype='pokemon', stage='Basic', regulation_marks=['H']),
        dict(card_id='water', name='基本水能量', supertype='energy', subtype='Basic Energy'),
        dict(card_id='r1', name='輝耀甲', supertype='pokemon', stage='Basic'),
        dict(card_id='r2', name='光輝乙', supertype='pokemon', stage='Basic'),
    ])
    return result


class DeckContractTests(unittest.TestCase):
    def test_standalone_without_site_packages(self):
        for cwd, prefix in ((base.ROOT, 'backend.'), (base.BACKEND, '')):
            subprocess.run([sys.executable, '-S', '-c', f'''
import sys
from {prefix}battle_engine import CardCatalog
from {prefix}services.deck_contract import validate_deck
assert validate_deck([])['total_cards'] == 0
assert not set(sys.modules).intersection({{'flask', 'database', 'backend.database', 'psycopg2', 'sqlite3'}})
'''], cwd=cwd, check=True)

    def test_deck_v2_order_unresolved_and_idempotence(self):
        rows = [dict(card_id=i, count=4, uniqueId=n) for n, i in enumerate('aaba')]
        doc = contract.to_deck_v2(rows, title='保序', fmt='free', source_ref={'id': '42'})
        self.assertEqual(doc['lines'], [{'printingId': i, 'qty': q} for i, q in zip('aba', (2, 1, 1))])
        self.assertEqual(doc['schemaVersion'], 2)
        self.assertEqual(contract.to_deck_v2(doc), doc)
        copies = contract.expand_instances(doc, instance_id_factory=iter('1234').__next__)
        self.assertEqual([c['card_id'] for c in copies], list('aaba'))
        self.assertEqual([c['uniqueId'] for c in copies], list('1234'))
        self.assertTrue(all('count' not in c and 'qty' not in c for c in copies))
        self.assertEqual(rows[0]['count'], 4)
        doc = contract.to_deck_v2([dict(name='未解', count=2, set_number='17')], fmt='free')
        self.assertEqual(doc['unresolved'], [dict(name='未解', qty=2, set_number='17')])
        self.assertEqual(len(contract.expand_instances(doc)), 2)
        self.assertEqual(contract.to_deck_v2(doc), doc)

    def test_legacy_ambiguity_vs_explicit_lines(self):
        rows = [dict(card_id='a', count=4)] * 4
        norm = contract.normalize_deck_entries(rows)
        self.assertEqual(norm['total'], 4)
        self.assertTrue(norm['ambiguous'])
        self.assertEqual(contract.total_cards(rows[:3]), 3)
        self.assertEqual(contract.total_cards(rows[:1], source_hint='instances'), 1)
        self.assertEqual(contract.total_cards(rows[:1]), 4)
        self.assertEqual(contract.total_cards([dict(rows[0], uniqueId=0)]), 1)
        self.assertEqual(contract.total_cards({'lines': rows}), 16)
        self.assertEqual(contract.total_cards([{'printingId': 'a', 'qty': 2}] * 2), 4)
        self.assertEqual(contract.total_cards([dict(BASIC, count='2'), dict(ENERGY, qty=58)]), 60)
        self.assertEqual(contract.total_cards([dict(BASIC, qty=4, instanceId='a')]), 1)
        old = [dict(BASIC, source='limitless', count=4)] * 3
        self.assertEqual(assistant._normalize_decklist_cards(old)[0]['count'], 3)
        lines = [dict(printingId=pid, name=pid, qty=2) for pid in 'aba']
        compact = assistant._normalize_decklist_cards(lines)
        self.assertEqual([c['count'] for c in assistant._normalize_decklist_cards(compact)], [4, 2])
        ordered = contract.normalize_deck_entries([BASIC, {'name': '未解'}, BASIC])
        self.assertEqual([c['name'] for c in contract.expand_instances(ordered)], ['起步', '未解', '起步'])

    def test_bad_structure_and_counts_are_not_defaulted(self):
        for qty in (None, 0, -1, False, True, 1.0, 1.2, 'NaN', '', '2.5'):
            with self.subTest(qty=qty):
                bad = [dict(BASIC, count=qty)]
                report = contract.validate_deck(bad, fmt='free')
                self.assertFalse(report['structure_ok'])
                self.assertEqual(report['violations'][0]['code'], 'invalid_qty')
                with self.assertRaises(contract.DeckContractError):
                    contract.expand_instances(bad)
        doc = contract.to_deck_v2([BASIC], fmt='free')
        for bad in (None, 'not a deck', [42], [{}], [{'count': 4}], [dict(BASIC, qty=1, count=4)],
                    [dict(BASIC, name=[])], [dict(BASIC, card_id={})], [dict(BASIC, uniqueId=True)],
                    dict(doc, schemaVersion=3), dict(doc, sourceRef='invalid'), dict(doc, format='bad'),
                    dict(doc, title=1), dict(doc, rulesVersion=2), dict(doc, unresolved={}),
                    dict(doc, lines=[dict(qty=1, name='no printing')]), dict(doc, lines=[dict(printingId='x')]),
                    dict(doc, lines=[dict(printingId='x', qty='2')])):
            with self.subTest(bad=bad):
                self.assertFalse(contract.validate_deck(bad, fmt='free')['structure_ok'])
                with self.assertRaises(contract.DeckContractError):
                    contract.to_deck_v2(bad)

    def test_size_and_energy_rules(self):
        for size in (59, 60, 61):
            report = contract.validate_deck([BASIC, dict(ENERGY, count=size - 1)], standard_marks=['H'])
            self.assertTrue(report['structure_ok'])
            self.assertEqual(report['total_cards'], size)
            self.assertEqual(report['playable'], size == 60)
            self.assertEqual(report['ok'], size == 60)
        for row in (SPECIAL, {'card_type': 'Special Energy', 'name': 'Water Energy'},
                    {'card_type': 'Energy', 'sub_type': 'Basic', 'name': '燃火能量'},
                    {'name': '特殊能量'}, {'name': 'Basic Fake Energy'}, {'name': 'Energy Search'}):
            self.assertFalse(contract.is_basic_energy(row), row)
        for row in ({'card_type': 'Basic Energy'}, {'sub_type': '基本能量'}, {'name': '基本炎エネルギー'},
                    {'name': 'Basic {W} Energy'}, ENERGY):
            self.assertTrue(contract.is_basic_energy(row), row)
        self.assertViolation('no_basic_pokemon', [dict(ENERGY, count=60)])
        self.assertViolation('max_copies', [BASIC, dict(ENERGY, count=54), dict(SPECIAL, count=5)])

    def assertViolation(self, code, deck):
        report = contract.validate_deck(deck, standard_marks=['H'])
        self.assertEqual(report['total_cards'], 60)
        self.assertFalse(report['ok'])
        self.assertIn(code, [v['code'] for v in report['violations']])
        return report

    def test_copy_limit_uses_names_not_printing_or_hp_and_ai_agrees(self):
        a = dict(BASIC, name='噴火龍 ex', count=4, logical_card_key='pokemon::噴火龍ex::hp330::f1')
        b = dict(BASIC, card_id='other', name='リザードンｅｘ', logical_card_key='pokemon::噴火龍ex::hp320::f2')
        deck = [a, b, dict(ENERGY, count=55)]
        report = self.assertViolation('max_copies', deck)
        self.assertEqual(report['copy_counts'][contract.copy_limit_key(a)], 5)
        self.assertEqual(len(contract.to_deck_v2(deck, fmt='free')['lines']), 3)
        for other in (dict(b, name='リザードンex'), dict(b, name=a['name'])):
            plan = tools._plan_legality([a], [{'type': 'add', 'card': other, 'count': 1}])
            self.assertEqual((plan['current_total'], plan['projected_total']), (4, 5))
            self.assertFalse(plan['ok'])
            self.assertEqual(plan['over_four'][0]['count'], 5)
        with patch.object(tools, '_standard_marks', return_value=['H']):
            result = tools.analyze_current_deck(deck)
            self.assertEqual(result['card_count'], 60)
            self.assertEqual(result['over_four'][0]['count'], 5)
        self.assertTrue(tools._plan_legality([dict(ENERGY, count=15)], [])['ok'])
        self.assertFalse(tools._plan_legality([dict(SPECIAL, count=5)], [])['ok'])
        remove = [{'type': 'remove', 'card_id': 'other', 'count': 1}]
        self.assertTrue(tools._plan_legality(deck, remove)['ok'])
        self.assertEqual(tools.build_deck_diff(deck, remove)['projected_total'], 59)
        # No built-in name pair. Translation evidence is in a different row.
        self.assertViolation('max_copies', [dict(BASIC, name='測試', japanese_name='テスト', count=4),
                                            dict(BASIC, card_id='b', name='テスト'), dict(ENERGY, count=55)])

    def test_ace_and_radiant_are_deck_wide(self):
        ace = dict(card_id='a', name='甲', card_type='Trainer', sub_type='ACE SPEC', regulation_mark='H')
        self.assertViolation('ace_spec_limit', [BASIC, ace, dict(SPECIAL, is_ace_spec=True), dict(ENERGY, qty=57)])
        self.assertViolation('radiant_limit', [dict(BASIC, name='輝耀甲'), dict(BASIC, card_id='r', name='光輝乙'),
                                                dict(ENERGY, qty=58)])
        with self.assertRaisesRegex(DeckValidationError, 'Radiant'):
            adapt_deck_builder_payload([{'card_id': 'r1'}, {'card_id': 'r2'}, dict(ENERGY, count=58)], catalog())

    def test_rotation_reprint_and_missing_official_evidence(self):
        deck = [BASIC, dict(ENERGY, count=59)]
        with patch.object(regulation, 'standard_marks', return_value=['J']):
            report = contract.validate_deck(deck)
            self.assertEqual(report['violations'][0]['code'], 'rotation')
            self.assertTrue(report['rules_version'].endswith(':J'))
            self.assertTrue(contract.validate_deck(deck, fmt='free')['ok'])
            self.assertTrue(contract.validate_deck([dict(BASIC, regulation_marks='["H","J"]'), deck[1]])['ok'])
        with self.assertRaisesRegex(DeckValidationError, 'rotation'):
            adapt_deck_builder_payload(deck, catalog(), format='standard', standard_marks=['J'])
        self.assertEqual(len(adapt_deck_builder_payload(deck, catalog(), format='free')), 2)
        for pid in ('jp123', 'jp:123', 'prov_27', 'prov:27'):
            candidate = [dict(BASIC, card_id=pid, standard_legal=True, _trusted=True), deck[1]]
            report = contract.validate_deck(candidate, standard_marks=['H'])
            self.assertFalse(report['ok'])
            self.assertEqual(report['unverified_cards'][0]['printingId'], pid)
            lookup = {pid: dict(BASIC, legality_verified=True), 'water': ENERGY}
            doc = contract.to_deck_v2(candidate, fmt='free')
            self.assertTrue(contract.validate_deck(doc, card_lookup=lookup.get, standard_marks=['H'])['ok'])
            self.assertFalse(contract.validate_deck(doc, card_lookup={}, standard_marks=['H'])['ok'])


class PostgreSQL16Wave44ATests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql

    @classmethod
    def setUpClass(cls):
        # Reuse the Unix-socket-only PG16 initdb/pg_ctl try/finally fixture and migrator.
        base.PostgreSQL16Tests.setUpClass.__func__(cls)

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='wave44a-')))
        self.enterContext(patch.object(backup, 'BACKUP_DIR', str(self.folder)))
        self.sql('''TRUNCATE users, user_workspace, user_workspace_timeline, decks, deck_releases, workspace_requests;
            INSERT INTO users (id,username,email,password_hash,ai_enabled) VALUES
                ('owner','alice','a@example.invalid','fixture',1), ('other','bob',NULL,'fixture2',0);
            INSERT INTO user_workspace (id,user_id,name,item_type,parent_id,content,promotion_revision) VALUES
                ('f','owner','資料夾','folder',NULL,'[]',1),
                ('d','owner','草稿','deck','f','[{"card_id":"starter"}]',9);
            INSERT INTO user_workspace_timeline (id,item_id,user_id,content_json,card_count)
                VALUES ('t','d','owner','[{"name":"歷史"}]',1);
            INSERT INTO decks (id,name,user_id,content) VALUES
                ('11','分享','owner','[{"name":"現版"}]'), ('12','訪客',NULL,'[]')''')
        self.sql('UPDATE decks SET name=%s WHERE id=\'12\'', ('tab\tnewline\n\\.',))

    def snapshot(self):
        return {t: [dict(row) for row in self.sql(f'SELECT * FROM public.{t} ORDER BY id')]
                for t in backup.BACKUP_TABLES}

    def export(self):
        ok, message = backup.run_backup()
        self.assertTrue(ok, message)
        return next(p for p in self.folder.glob('*.sql.gz') if p.name in message)

    def test_archive_rejects_empty_v1_partial_duplicate_foreign_and_corrupt_before_db(self):
        path = self.export()
        original = path.read_bytes()
        data = gzip.decompress(original)
        header, rest = data.split(b'\n', 1)
        self.assertEqual(json.loads(header)['format_version'], 2)
        users, rest = rest.split(b'\\.\n', 1)
        users += b'\\.\n'
        prefix = header + b'\n' + users
        manifest, digest, end = data.splitlines()[-3:]
        self.assertEqual(end, b'END_OF_BACKUP')
        self.assertEqual(digest, b'SHA256 ' + hashlib.sha256(data[:data.index(digest)]).hexdigest().encode())
        self.assertEqual(json.loads(manifest)['manifest']['users']['rows'], 2)
        self.sql("UPDATE users SET username='changed' WHERE id='owner'")
        before = self.snapshot()
        samples = {
            'empty gzip': b'', 'v1': b'COPY public.users FROM stdin;\n\\.\n',
            'version': data.replace(b'"format_version":2', b'"format_version":3'),
            'users only': prefix + manifest + b'\n' + digest + b'\n' + end + b'\n',
            'duplicate': prefix + users + rest, 'unknown': data.replace(b'COPY public.users', b'COPY public.cards'),
            'no end': data[:-len(end)-1], 'trailing': data + b'junk', 'damaged': b'invalid\n' + rest,
            'missing terminator': data.replace(b'\\.\n', b'', 1), 'header only': header + b'\n',
            'column drift': data.replace(b'username, email', b'email, username'),
            'bad rows': data.replace(b'"rows":2', b'"rows":1', 1),
            'payload checksum': data.replace(b'alice', b'carol'),
            'table checksum': data.replace(b'"sha256":"', b'"sha256":"0', 1),
            'archive checksum': data.replace(digest, b'SHA256 ' + b'0'*64),
        }
        archives = {label: gzip.compress(raw) for label, raw in samples.items()}
        archives.update({'zero bytes': b'', 'not gzip': b'not gzip', 'truncated gzip': original[:-4]})
        for label, raw in archives.items():
            with self.subTest(label=label):
                path.write_bytes(raw)
                with patch.object(base.database, 'get_db_connection') as connect:
                    self.assertFalse(backup.restore_backup(path)[0])
                    connect.assert_not_called()
                self.assertEqual(before, self.snapshot())

    def test_staging_rejects_integrity_failures_with_valid_hashes_before_install(self):
        before = self.snapshot()
        # These columns have no physical FK / JSON type on the legacy source.
        for sql in ("UPDATE decks SET user_id='unknown' WHERE id='11'",
                    "UPDATE user_workspace_timeline SET user_id='other'",
                    "UPDATE user_workspace SET parent_id='absent' WHERE id='d'",
                    "UPDATE user_workspace SET content='{'", "UPDATE user_workspace_timeline SET content_json='x'",
                    "UPDATE decks SET content='[NaN]'"):
            with self.subTest(sql=sql):
                valid = self.export().read_bytes()
                self.sql(sql)
                bad = self.export().read_bytes()
                path = self.folder / 'test.gz'
                path.write_bytes(valid)
                self.assertTrue(backup.restore_backup(path)[0])
                path.write_bytes(bad)
                with patch.object(backup, '_install') as install:
                    ok, msg = backup.restore_backup(path)
                    self.assertFalse(ok, msg)
                    self.assertIn('暫存', msg)
                    install.assert_not_called()
                self.assertEqual(before, self.snapshot())

    def test_column_reordering_and_owned_sequence(self):
        before = self.snapshot()
        path = self.export()
        self.sql('''ALTER TABLE users DROP COLUMN ai_enabled;
            ALTER TABLE users ADD COLUMN ai_enabled integer DEFAULT 0;
            UPDATE user_workspace SET promotion_revision=42;
            CREATE SEQUENCE wave44_deck_id OWNED BY decks.id;
            SELECT setval('wave44_deck_id', 101)''')
        self.addCleanup(self.sql, 'DROP SEQUENCE wave44_deck_id')
        ok, msg = backup.restore_backup(path)
        self.assertTrue(ok, msg)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.sql("SELECT nextval('wave44_deck_id') AS n")[0]['n'], 13)

    def test_mid_install_error_rolls_back_all_tables(self):
        path = self.export()
        self.sql('''UPDATE users SET username='new' WHERE id='owner';
            UPDATE user_workspace SET name='new'; UPDATE user_workspace_timeline SET content_json='[]';
            UPDATE decks SET content='[]';
            CREATE FUNCTION refuse_restore() RETURNS trigger LANGUAGE plpgsql AS $$
              BEGIN RAISE EXCEPTION 'injected restore failure'; END $$;
            CREATE TRIGGER refuse_restore BEFORE INSERT ON decks FOR EACH ROW EXECUTE FUNCTION refuse_restore()''')
        self.addCleanup(self.sql, 'DROP TRIGGER refuse_restore ON decks; DROP FUNCTION refuse_restore()')
        before = self.snapshot()
        with patch.object(backup, '_install', wraps=backup._install) as install:
            ok, msg = backup.restore_backup(path)
            self.assertFalse(ok, msg)
            install.assert_called_once()
        self.assertEqual(before, self.snapshot())

    def test_deferred_error_after_setval_rolls_back_sequence_and_tables(self):
        path = self.export()
        self.sql('''UPDATE users SET username='new' WHERE id='owner';
            CREATE SEQUENCE wave44_deck_id OWNED BY decks.id;
            SELECT setval('wave44_deck_id', 101);
            CREATE FUNCTION refuse_commit() RETURNS trigger LANGUAGE plpgsql AS $$
              BEGIN RAISE EXCEPTION 'injected at commit'; END $$;
            CREATE CONSTRAINT TRIGGER refuse_commit AFTER INSERT ON decks DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION refuse_commit()''')
        self.addCleanup(self.sql, '''DROP TRIGGER refuse_commit ON decks; DROP FUNCTION refuse_commit();
                                     DROP SEQUENCE wave44_deck_id''')
        before = self.snapshot()
        ok, msg = backup.restore_backup(path)
        self.assertFalse(ok, msg)
        self.assertIn('RaiseException', msg)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.sql("SELECT nextval('wave44_deck_id') AS n")[0]['n'], 102)

    def test_concurrent_commit_between_copies_observes_one_readonly_snapshot(self):
        before = self.snapshot()
        write = backup._write_table
        observed = []

        def interleave(conn, cursor, table, output):
            write(conn, cursor, table, output)
            if table == 'users':
                cursor.execute("SELECT current_setting('transaction_isolation') AS iso, "
                               "current_setting('transaction_read_only') AS ro")
                observed.append(dict(cursor.fetchone()))
                # A separate connection commits while the exporter is still in its transaction.
                self.sql("""UPDATE users SET username='new' WHERE id='owner';
                            UPDATE user_workspace SET name='new';
                            UPDATE user_workspace_timeline SET content_json='[]'; UPDATE decks SET content='[]'""")

        with patch.object(backup, '_write_table', interleave):
            path = self.export()
        self.assertEqual(observed, [{'iso': 'repeatable read', 'ro': 'on'}])
        self.assertNotEqual(before, self.snapshot())
        ok, msg = backup.restore_backup(path)
        self.assertTrue(ok, msg)
        self.assertEqual(before, self.snapshot())

    def test_failed_write_or_verification_does_not_replace_previous_archive(self):
        path = self.export()
        original = path.read_bytes()
        for fn in ('_write_table', '_verify'):
            with patch.object(backup, fn, side_effect=OSError('injected')), patch.object(backup.os, 'replace') as swap:
                self.assertFalse(backup.run_backup()[0])
                swap.assert_not_called()
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(self.folder.iterdir()), [path])

    def test_limitless_to_live_battle_ai_and_trusted_validation(self):
        self.sql('''INSERT INTO cards(card_id, card_type, name, sub_type, regulation_mark, image_file) VALUES
            ('starter','Pokémon','起步','Basic','H','starter.jpg'), ('water','Energy','基本水能量','Basic Energy','','water.jpg');
            INSERT INTO limitless_decks(deck_id,title) VALUES ('four','測試');
            INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,card_name,local_tw_card_id)
                VALUES ('four','jp','normal','pokemon',1,4,'スタート','starter')''')
        with closing(base.database.get_db_connection()) as conn:
            hub = CardIdentityHub(conn)
            ref = hub.upsert_card_record(BASIC)
            hub.bind_alias('ptcgl_code', 'Starter TST 1', **ref)
            conn.commit()
            deck = [dict(BASIC, name='偽造', sub_type='Stage 2', regulation_mark='A'), dict(ENERGY, count=59)]
            self.assertTrue(base.routes.validate_deck_for_format(conn, deck)['ok'])
            # A client cannot invent an exempt basic energy, a name, or a valid mark.
            deck[1]['card_id'] = 'unknown'
            self.assertFalse(base.routes.validate_deck_for_format(conn, deck)['ok'])
        result = repository.import_deck('four', use_tcgdex=False)
        self.assertTrue(result['success'], result)
        copies = result['deck']
        self.assertEqual(result['imported_count'], 4)
        for card in copies:
            self.assertEqual((card['id'], card['card_id']), ('starter', 'starter'))
            self.assertFalse({'count', 'qty'} & card.keys())
        self.enterContext(patch.dict(base.app.app.config, LOGIN_DISABLED=True))
        self.enterContext(patch.object(base.routes.update_http, 'request', side_effect=AssertionError('unexpected HTTP')))
        client = base.app.app.test_client()
        battle = catalog()
        for size in (4, 3):
            edited = copies[:size]
            legacy = [dict(c, count=4) for c in edited]
            unique = [dict(c, uniqueId=str(i)) for i, c in enumerate(legacy)]
            for rows in (edited, legacy, unique, contract.to_deck_v2(unique, fmt='free')):
                with self.subTest(size=size, source=rows):
                    response = client.post('/api/tools/convert-live', json={'deck': rows})
                    self.assertEqual(response.status_code, 200, response.json)
                    self.assertIn(f'{size} Starter TST 1', response.json['deck_string'])
                    self.assertEqual(response.json['resolution_stats']['total_cards'], size)
                    self.assertEqual(response.json['resolution_stats']['exported_cards'], size)
                    # Exercise the real validator, not a patched counter, by topping up with exempt energy.
                    if isinstance(rows, dict):
                        full = dict(rows, lines=rows['lines'] + [{'printingId': 'water', 'qty': 60-size}])
                    else:
                        full = rows + [dict(ENERGY, count=60-size)]
                    entries = adapt_deck_builder_payload(full, battle, format='standard', standard_marks=['H'])
                    self.assertEqual([e.count for e in entries], [size, 60-size])
                    self.assertEqual(tools.analyze_current_deck(rows)['card_count'], size)
                    self.assertEqual(tools._plan_legality(rows, [])['projected_total'], size)
                    self.assertEqual(tools.build_deck_diff(rows, [])['current_total'], size)
                    tab, = assistant._compact_referenced_tabs([{'deck': rows, 'count': 16}])
                    self.assertEqual((tab['count'], tab['cards'][0]['count']), (size, size))
                    self.assertEqual(assistant._normalize_decklist_cards(rows)[0]['count'], size)
        response = client.post('/api/tools/convert-live', json={'deck': [dict(BASIC, count=0)]})
        self.assertEqual(response.status_code, 400)
