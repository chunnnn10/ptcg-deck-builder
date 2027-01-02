"""Execute the cron wrapper against a private PG16; do not contact Docker."""
import getpass
import gzip
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import test_phase4_1_jobs_and_locks as base


def setUpModule():
    base.setUpModule()


class Backup(unittest.TestCase):
    def test_all_six_tables_and_missing_table_guard(self):
        from services.user_backup import BACKUP_TABLES
        import psycopg2
        from contextlib import closing
        dsn = self.enterContext(base.pg16_cluster())
        host = dsn.split()[0].removeprefix('host=')
        self.assertTrue(host.startswith(('/tmp/wave41-', '/var/tmp/wave41-')))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        docker = tmp / 'docker'
        docker.write_text('#!/bin/sh\n[ "$1 $2" = "exec ptcg_db" ] || exit 1\nshift 2\nexec "$@"\n')
        docker.chmod(0o700)
        env = {k:v for k,v in os.environ.items() if not k.startswith(('PG','POSTGRES_'))}
        env.update(PGHOST=host, POSTGRES_USER=getpass.getuser(), POSTGRES_DB='postgres',
                   DB_CONTAINER='ptcg_db', BACKUP_DIR=str(tmp), PATH=f"{tmp}:{base.pg16_bin()}:{env['PATH']}")
        script = ['bash',base.ROOT/'scripts/backup_user_data.sh']
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cursor:
            cursor.execute('SELECT inet_server_addr() IS NULL')
            self.assertTrue(cursor.fetchone()[0])
            for table in BACKUP_TABLES:
                cursor.execute(f'CREATE TABLE {table}(n integer); INSERT INTO {table} VALUES (15)')
            conn.commit()
            subprocess.run(script, env=env, check=True, timeout=30)
            path, = tmp.glob('*.sql.gz')
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            content = gzip.decompress(path.read_bytes())
            for table in BACKUP_TABLES:
                self.assertIn(f'COPY public.{table} (n) FROM stdin;\n15\n'.encode(),content)
            cursor.execute('ALTER TABLE workspace_requests RENAME TO incomplete')
            conn.commit()
            self.assertNotEqual(subprocess.run(script, env=env, timeout=30).returncode, 0)
            self.assertEqual(list(tmp.glob('*.sql.gz')), [path])
            self.assertEqual(gzip.decompress(path.read_bytes()), content)
            self.assertFalse(list(tmp.glob('.snapshot.*')))
