"""No site config, existing DSN, HTTP, fixtures or credentials. Socket-only PG16."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import test_phase4_1_jobs_and_locks as base
else:
    import test_phase4_1_jobs_and_locks as base

CLI = base.BACKEND / 'catalog_seed.py'
FILE = 'PTCG_CATALOG_SEED_FILE'
SHA = 'PTCG_CATALOG_SEED_SHA256'
TABLES = ('expansion_sets', 'jp_expansion_sets', 'cards', 'jp_cards', 'logical_cards',
          'card_printings', 'external_card_aliases', 'card_locale_bindings')
COUNTS = dict(cards=2, jp_cards=1, expansion_sets=1, jp_expansion_sets=1)
SKILLS = [{'name': '測試技', 'effect': '試驗\n第二行', 'type': 'attack', 'cost': ['Fire'], 'damage': '10+'}]


class OptInTests(unittest.TestCase):
    def test_disabled_even_without_site_packages_and_partial_configuration_fails(self):
        for env, code in (({}, 0), ({FILE: 'not-a-file'}, 1), ({SHA: 'a' * 64}, 1)):
            result = subprocess.run([sys.executable, '-ISB', CLI, 'ingest-if-configured'], env=env,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn(b'Traceback', result.stderr)


class CataloguePG16Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global pg, seed, jobs, cli, config
        cls.enterClassContext(patch.object(sys, 'path', [str(base.BACKEND), *sys.path]))
        config = SimpleNamespace(DATABASE_URL='')  # don't import config.py or load a .env
        cls.enterClassContext(patch.dict(sys.modules, config=config))
        for name in list(sys.modules):
            if name.split('.')[0] in ('database', 'catalog_seed', 'services'):
                sys.modules.pop(name)
        try:
            import psycopg2 as pg
        except ImportError:
            raise unittest.SkipTest('requires psycopg2')
        cls.dsn = config.DATABASE_URL = cls.enterClassContext(base.pg16_cluster())
        import database
        import catalog_seed as cli
        from services import catalog_seed as seed, update_jobs as jobs
        database.init_db()
        with closing(pg.connect(cls.dsn)) as db:
            assert 160000 <= db.server_version < 170000
            db.autocommit = True
            db.cursor().execute('CREATE DATABASE origin TEMPLATE postgres')
        cls.origin = cls.dsn.replace('dbname=postgres', 'dbname=origin')
        cls.reader = cls.origin + ' user=seed_reader'
        cls.writer = cls.dsn + ' user=seed_writer'
        # Neither role has access to ANY private table. Even a new column in
        # the allowed source tables is inaccessible to the exporter.
        cls.sql('''CREATE ROLE seed_writer LOGIN;
            GRANT SELECT, INSERT, UPDATE ON cards,jp_cards,expansion_sets,jp_expansion_sets,
                logical_cards,card_printings,external_card_aliases,card_locale_bindings TO seed_writer;
            GRANT SELECT,UPDATE ON update_resource_leases TO seed_writer;
            GRANT USAGE ON external_card_aliases_id_seq,card_locale_bindings_id_seq TO seed_writer''')
        cls.sql('''CREATE ROLE seed_reader LOGIN;
            ALTER TABLE cards ADD COLUMN private_note text DEFAULT 'not-public';
            INSERT INTO expansion_sets(set_code,set_name,series,sort_order,checked_at)
                VALUES('TEST','合成系列','測試',3,now()),('CUSTOM','not-public','',4,now());
            INSERT INTO jp_expansion_sets(set_code,set_name,pg_id,card_set_code,checked_at)
                VALUES('42','合成シリーズ','42','TEST',now());
            INSERT INTO cards(card_id,card_type,name,hp,skills_json,set_code,set_number,image_file,
                              image_url,artist,regulation_mark,japanese_name,jp_id,processing_status)
                VALUES('10','Pokémon','測試甲',100,%s,'TEST','001/010','not-public.png',
                       'https://asia.pokemon-card.com/tw/card-img/tw00000010.png','合成畫師','I','テスト甲','-8',9);
            INSERT INTO cards(card_id,card_type,name,source,set_code,replaced_by,image_url,description)
                VALUES('2','Energy','測試乙','official','TEST',NULL,
                    'https://asia.pokemon-card.com/tw/card-img/tw00000002.png?token=not-public',%s),
                    ('3','Energy','not-public','provisional','TEST',NULL,NULL,''),
                    ('4','Energy','not-public','variant','TEST',NULL,NULL,''),
                    ('5','Energy','not-public','official','TEST','2',NULL,''),
                    ('6','Energy','not-public','official','CUSTOM',NULL,NULL,''),
                    ('prov_other','Energy','not-public','official','TEST',NULL,NULL,'');
            INSERT INTO jp_cards(card_id,card_type,name,source_system,set_code,set_number,set_total,image_url)
                VALUES('jp000007','Pokémon','テスト甲','official_jp','test','1','010',
                  'https://www.pokemon-card.com/assets/images/card_images/large/TEST/000007_TEST.jpg'),
                  ('jp000008','Trainer','not-public','limitless_jp','TEST','1','',NULL),
                  ('jp000009','Trainer','not-public','tcgdex','TEST','1','',NULL),
                  ('jp_X_Y','Trainer','not-public','official_jp','TEST','1','',NULL)''',
                (json.dumps(SKILLS), "合成 ' ; -- %s"), cls.origin)
        for table, columns in seed.COLUMNS.items():
            extra = ',replaced_by' if table == 'cards' else ''
            cls.sql(f'GRANT SELECT({",".join(columns)}{extra}) ON {table} TO seed_reader', dsn=cls.origin)

    @classmethod
    def sql(cls, query, params=None, dsn=None):
        with closing(pg.connect(dsn or cls.dsn)) as db, db, db.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall() if cur.description else []

    def setUp(self):
        self.sql('TRUNCATE ' + ','.join(TABLES) + ',update_resource_leases,update_job_attempts,update_job_runs')
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'catalog.ndjson'
        with closing(pg.connect(self.reader)) as db:
            self.report = seed.export_snapshot(db, self.path)
        self.raw = self.path.read_bytes()
        self.sha = hashlib.sha256(self.raw).hexdigest()

    def ingest(self):
        with closing(pg.connect(self.writer)) as db:
            return seed.ingest_snapshot(db, self.path, self.sha)

    def command(self, dsn, *args, env=None, code=0):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(config, 'DATABASE_URL', dsn), patch.dict(os.environ, env or {}, clear=True), \
             redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(args), code, err.getvalue())
        self.assertNotIn('not-public', err.getvalue() + out.getvalue())
        return json.loads(out.getvalue()) if not code else err.getvalue()

    def assert_empty(self):
        self.assertEqual(self.sql(' UNION ALL '.join('SELECT count(*) FROM ' + t for t in TABLES)),
                         [(0,)] * len(TABLES))

    def test_cli_public_only_round_trip_indexes_and_restart(self):
        self.assertEqual(self.report, dict(status='exported', counts=COUNTS, sha256=self.sha))
        self.assertNotIn(b'not-public', self.raw)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        new = self.path.with_name('second')
        self.assertEqual(self.command(self.reader, 'export', '--output', str(new)), self.report)
        self.assertEqual(new.read_bytes(), self.raw)
        env = {FILE: str(new), SHA: self.sha.upper()}
        self.assertEqual(self.command(self.writer, 'ingest-if-configured', env=env)['status'], 'ingested')
        self.assertEqual(self.sql('SELECT card_id,skills_json,image_file,image_status,image_url,processing_status,'
                                  'jp_id,artist,description FROM cards ORDER BY card_id'), [
            ('10', SKILLS, None, None, 'https://asia.pokemon-card.com/tw/card-img/tw00000010.png', 0, '-8', '合成畫師',''),
            ('2', None, None, None, None, 0, None, None, "合成 ' ; -- %s")])
        self.assertEqual(self.sql('SELECT pg_id,card_set_code,checked_at,last_updated FROM jp_expansion_sets'),
                         [('42','TEST',None,None)])
        self.assertEqual(self.sql('SELECT sort_order,checked_at,last_updated FROM expansion_sets'), [(3,None,None)])
        self.assertEqual(self.sql('SELECT source_system,set_total,image_url FROM jp_cards'), [
            ('official_jp', '010', 'https://www.pokemon-card.com/assets/images/card_images/large/TEST/000007_TEST.jpg')])
        self.assertEqual(self.sql('SELECT count(DISTINCT logical_card_key), count(*) FROM card_printings'), [(2,3)])
        self.assertEqual(self.sql('SELECT source_key,tw_card_id FROM card_locale_bindings'), [('jp|TEST|1','10')])
        self.assertEqual(self.sql('SELECT source,external_key FROM external_card_aliases ORDER BY 1,2'),
                         [('jp_official','jp000007'),('tw_official','10'),('tw_official','2')])
        from services.card_identity import export_contract_from_db
        from services.crawler.ledger import due_sql
        with closing(pg.connect(self.dsn)) as db:
            counts = export_contract_from_db(db)['cards-manifest.json']['counts']
            self.assertEqual(counts['logical_cards'], 2)
        for region, code in [('jp','42'), ('tw','TEST')]:
            self.assertEqual(self.sql(due_sql(region), (10,)), [(code,)])
        for table in ('crawler_sources','crawler_manifests','crawler_items','update_job_runs','identity_outbox'):
            self.assertEqual(self.sql(f'SELECT count(*) FROM {table}'), [(0,)])
        new.unlink()
        self.sql("UPDATE cards SET name='較新' WHERE card_id='10'")
        self.assertEqual(self.command(self.writer, 'ingest-if-configured', env=env)['status'], 'skipped')
        self.assertEqual(self.sql("SELECT name FROM cards WHERE card_id='10'"), [('較新',)])

    def test_partial_base_or_index_never_filled_or_replaced(self):
        for stmt, table in [("INSERT INTO jp_expansion_sets(set_code) VALUES('existing')", 'jp_expansion_sets'),
                            ("INSERT INTO card_locale_bindings(source_key) VALUES('manual')", 'card_locale_bindings'),
                            ("INSERT INTO cards(card_id,card_type,name) VALUES('10','Trainer','existing')", 'cards')]:
            self.sql(stmt)
            before = self.sql(f'SELECT * FROM {table}')
            self.assertEqual(self.ingest()['status'], 'skipped')
            self.assertEqual(self.sql(f'SELECT * FROM {table}'), before)
            self.sql(f'TRUNCATE {table}')
            self.assert_empty()

    def test_hash_limits_file_types_and_no_clobber(self):
        for digest in ('00' * 32, 'g' * 64, '1' * 63):
            self.command(self.writer, 'ingest-if-configured', env={FILE: str(self.path), SHA: digest}, code=1)
        self.command(self.reader, 'export', '--output', str(self.path), code=1)
        self.assertEqual(self.raw, self.path.read_bytes())
        with patch.object(seed, 'MAX_BYTES', len(self.raw)-1):
            with self.assertRaises(seed.SeedError):
                self.ingest()
            with closing(pg.connect(self.reader)) as db, self.assertRaises(seed.SeedError):
                seed.export_snapshot(db, self.path.with_name('failed'))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        original = self.path.rename(self.path.with_name('saved'))
        self.path.symlink_to(original)
        with self.assertRaises(OSError):
            self.ingest()
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(seed.SeedError):
            self.ingest()
        self.assert_empty()

    def test_export_sees_one_snapshot_and_wont_publish_invalid_public_fields(self):
        # Commit another writer between the manifest counts and the row streams.
        output = self.path.with_name('another')
        encode = seed._line

        def change_on_header(obj):
            if 'format' in obj:
                self.sql('''INSERT INTO cards(card_id,card_type,name,skills_json)
                            VALUES('99','Trainer','合成', '[{"token":"not-public"}]')''', dsn=self.origin)
            return encode(obj)

        try:
            with patch.object(seed, '_line', side_effect=change_on_header), closing(pg.connect(self.reader)) as db:
                self.assertEqual(seed.export_snapshot(db, output), self.report)
            output.unlink()
            with closing(pg.connect(self.reader)) as db, self.assertRaisesRegex(seed.SeedError, 'skill field'):
                seed.export_snapshot(db, output)
            self.sql("UPDATE cards SET description=repeat('x',200000) WHERE card_id='99'", dsn=self.origin)
            with closing(pg.connect(self.reader)) as db, self.assertRaisesRegex(seed.SeedError, 'oversized'):
                seed.export_snapshot(db, output)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        finally:
            self.sql("DELETE FROM cards WHERE card_id='99'", dsn=self.origin)

    def test_rewrite_after_first_sha_check_even_with_correct_new_trailer_rolls_back(self):
        verify = seed._verify_file

        def replace_contents(src, expected):
            verify(src, expected)
            body = b''.join(self.raw.splitlines(keepends=True)[:-1]).replace(b'"hp":100', b'"hp":200')
            self.path.write_bytes(body + seed._line({'sha256': hashlib.sha256(body).hexdigest()}))

        with patch.object(seed, '_verify_file', side_effect=replace_contents), \
             self.assertRaisesRegex(seed.SeedError, 'changed'):
            self.ingest()
        self.assert_empty()

    def test_rehashed_invalid_files_rollback_every_table(self):
        def change(index, **fields):
            rows = [json.loads(line) for line in self.raw.splitlines()[:-1]]
            rows[index].update(fields)
            body = b''.join(seed._line(row) for row in rows)
            return body + seed._line({'sha256': hashlib.sha256(body).hexdigest()})

        for bad in (change(0, format='unknown'), change(0, counts=dict(COUNTS, users=1)),
                    change(0, counts=dict(COUNTS, cards=True)), change(0, counts=dict(COUNTS, jp_cards=0)),
                    change(0, counts=dict(COUNTS, jp_cards=seed.MAX_CARDS+1)), change(-1, extra='not-public'),
                    change(-1, source_system='tcgdex'), change(-1, card_id='prov_bad'), change(-1, hp=True),
                    change(-1, skills_json=[{'token':'not-public'}]), change(-1, skills_json='[]'),
                    change(-1, image_url='https://not-public/'), change(-2, card_id='10'),
                    self.raw.replace(b'"hp":100', b'"hp":100,"hp":100'), b' ' * seed.MAX_LINE + b'\n',
                    self.raw[:-3], self.raw[:-66] + b'0'*63 + b'"}\n', self.raw + b'{}\n'):
            with self.subTest(size=len(bad)):
                self.path.write_bytes(bad)
                self.sha = hashlib.sha256(bad).hexdigest()
                with self.assertRaises(seed.SeedError):
                    self.ingest()
                self.assert_empty()

    def test_deferred_index_write_failure_rolls_back_and_retry_works(self):
        self.sql('''CREATE FUNCTION fail_seed() RETURNS trigger LANGUAGE plpgsql AS $$
                        BEGIN RAISE EXCEPTION 'not-public'; END; $$;
                    CREATE CONSTRAINT TRIGGER seed_fault AFTER INSERT ON external_card_aliases
                        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_seed()''')
        try:
            self.command(self.writer, 'ingest-if-configured', env={FILE: str(self.path), SHA: self.sha}, code=1)
            self.assert_empty()
        finally:
            self.sql('DROP FUNCTION fail_seed() CASCADE')
        self.assertEqual(self.ingest()['status'], 'ingested')

    def test_active_job_blocks_import_and_import_blocks_claims_and_serializes_replicas(self):
        coord = jobs.Coordinator(connect=lambda: pg.connect(self.dsn))
        lease = coord.claim('test', 'cards:all')
        with self.assertRaisesRegex(seed.SeedError, 'Update active'):
            self.ingest()
        self.assert_empty()
        coord.finish(lease, jobs.result())
        inside, release = threading.Event(), threading.Event()
        load = seed._load

        def hold(*args):
            inside.set()
            self.assertTrue(release.wait(10))
            return load(*args)

        with patch.object(seed, '_load', side_effect=hold), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.ingest)
            try:
                self.assertTrue(inside.wait(5))
                second = pool.submit(self.ingest)
                for scope in ('cards:tw', 'decks:all', 'admin:reset'):
                    with self.assertRaises(jobs.Conflict):
                        coord.claim('test', scope)
            finally:
                release.set()
            self.assertEqual([first.result()['status'], second.result()['status']], ['ingested','skipped'])
        self.assertEqual(self.sql('SELECT count(*) FROM card_printings'), [(3,)])
