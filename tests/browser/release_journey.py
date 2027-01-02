"""Offline upgrade smoke. From the repo with PG16, gunicorn, Chrome and playwright-core:

    flock -w 900 /tmp/ptcg-studio-browser.lock python3 -B tests/browser/release_journey.py

Optional RELEASE_SHOTS points outside the repo. No existing DB, browser profile,
server URL, app env file or deployed service is used. Keep the baseline pinned
so the exercise still runs after main has moved.
"""
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager, ExitStack
from unittest.mock import patch

import psycopg2
from PIL import Image
from werkzeug.security import generate_password_hash

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = '382145f3f2f1d2c23b671045657717dd08d29e72'


def serve():
    """Gunicorn worker factory. Block outbound connections *before* app imports."""
    home = Path(os.environ['HOME'])
    if (Path.cwd().parent.parent != home or home.parent != Path('/tmp') or
            not os.environ.get('DATABASE_URL', '').startswith(f'host={home}/wave41-')):
        raise RuntimeError('Refusing non-fixture server or database')

    def guard(event, args):
        if event in ('socket.getaddrinfo', 'socket.gethostbyname', 'socket.connect', 'smtplib.connect'):
            Path(os.environ['HOME'], 'blocked').touch()
            raise PermissionError('release smoke forbids outbound connections: ' + event)

    sys.addaudithook(guard)
    import config
    assert Path(config.ROOT_DIR) == Path.cwd() and config.DATABASE_URL == os.environ['DATABASE_URL']
    assert not config.ALLOW_INSECURE_COOKIES and not config.ALLOW_WEAK_SECRETS
    # Use only the startup gate in app.py, after config has enforced production
    # secrets and cookies. Flask itself stays in non-debug mode under Gunicorn.
    with patch.object(config, 'FLASK_DEBUG', True):
        from app import app
    assert not app.debug and not app.testing and app.config['SESSION_COOKIE_SECURE']
    return app


def copies(tmp):
    old, current = tmp / 'legacy', tmp / 'candidate'
    old.mkdir(parents=True)
    archive = subprocess.check_output(['git', 'archive', BASE, 'backend', 'frontend'], cwd=ROOT)
    subprocess.run(['tar', '-x', '-C', old], input=archive, check=True)
    # config creates a data directory on import: even that belongs in /tmp.
    for name in ('backend', 'frontend'):
        shutil.copytree(ROOT / name, current / name, ignore=shutil.ignore_patterns('__pycache__', '.env*'))
    for site in (old, current):
        images = site / 'data/images'
        images.mkdir(parents=True)
        for pid, color in [('rc01', '#087275'), ('rc02', '#805719'), ('rc03', '#18549b')]:
            Image.new('RGB', (250, 350), color).save(images / f'{pid}.png')
        (site / 'data/images_jp').mkdir()
        Image.new('RGB', (250, 350), '#823270').save(site / 'data/images_jp/jp01.png')
    # The battle lobby also renders bundled demo cards. Give them local
    # placeholders instead of missing scans or attempts to fetch remote art.
    for row in json.loads((current / 'backend/eval/fixtures/real_cards.json').read_text()):
        name = row.get('image_file') or ''
        if re.fullmatch(r'tw[0-9]+\.png', name):
            (current / 'data/images' / name).write_bytes((current / 'data/images/rc01.png').read_bytes())
    return old, current


def seed(db, password):
    if not 160000 <= db.server_version < 170000:
        raise RuntimeError('PostgreSQL 16 required')
    with db, db.cursor() as cur:
        cur.executemany('''INSERT INTO users (id,username,password_hash,role,is_verified,ai_enabled)
            VALUES (%s,%s,%s,'user',1,0)''', [(uid, uid, generate_password_hash(password))
                                               for uid in ('wide', 'touch')])
        cur.execute("""
            INSERT INTO cards(card_id, name, card_type, sub_type, regulation_mark, image_file, set_code, set_number)
            VALUES ('rc01','霧港鰩','Pokémon','Basic','J','rc01.png','BAY','001'),
                   ('rc02','霧港鰩','Pokémon','Basic','J','rc02.png','BAY','002'),
                   ('rc03','基本水能量','Energy','Basic Energy','J','rc03.png','BAY','003');
            -- Legacy mobile opens card detail, which tries TCGdex if no JP counterpart exists.
            INSERT INTO jp_cards(card_id, name, card_type, sub_type, regulation_mark, image_file, set_code, set_number)
            VALUES ('jp01','ミナトエイ','Pokémon','Basic','J','jp01.png','BAY','001');
            INSERT INTO logical_cards(logical_card_key, card_supertype, card_subtype, canonical_tw_name)
            VALUES ('bay','pokemon','Basic','霧港鰩'),('water','energy','Basic Energy','基本水能量');
            INSERT INTO card_printings(printing_id,logical_card_key,region,source_system,legacy_card_id,
                                       set_code,set_number,regulation_mark,is_provisional)
            SELECT 'tw:'||card_id, CASE WHEN card_id='rc03' THEN 'water' ELSE 'bay' END,
                   'tw','official_tw',card_id,set_code,set_number,regulation_mark,false FROM cards;
            INSERT INTO external_card_aliases(source,external_key,logical_card_key,printing_id,confidence)
            VALUES ('ptcgl_code','Bay Ray BAY 1','bay','tw:rc01',1.0),
                   ('ptcgl_code','Bay Ray BAY 2','bay','tw:rc02',1.0);
        """)
    print('PostgreSQL', db.server_version, 'Unix socket only; two synthetic members, three TW printings + JP pair', flush=True)


def verify(db):
    with db.cursor() as cur:
        cur.execute('''SELECT user_id,name,revision,card_count,content::jsonb
                       FROM user_workspace WHERE jsonb_typeof(content::jsonb)='array' ORDER BY user_id''')
        previous = cur.fetchall()
        print('PostgreSQL legacy:', previous, flush=True)
        assert previous == [(u, '舊文件-' + u, 1, 1, [{'uniqueId': u, 'card_id': 'rc02', 'count': 4}])
                            for u in ('touch', 'wide')]
        cur.execute('''SELECT user_id,name,revision,card_count,content::jsonb->'lines'
                       FROM user_workspace WHERE jsonb_typeof(content::jsonb)='object' ORDER BY user_id''')
        rows = [(u, name, rev, n, [(l['printingId'], l['qty']) for l in lines])
                for u, name, rev, n, lines in cur.fetchall()]
        print('PostgreSQL workspace:', rows, flush=True)
        assert rows == [(u, '霧港-' + u, 2, 60, [('rc01', 1), ('rc02', 1), ('rc03', 58)])
                        for u in ('touch', 'wide')]
        cur.execute('SELECT count(*) FROM user_workspace')
        assert cur.fetchone() == (4,)
        cur.execute('SELECT count(*) FROM update_job_runs')
        assert cur.fetchone() == (0,)
        print('PostgreSQL: exactly four documents and zero update jobs', flush=True)


def stop_browser(node):
    # Popen.__exit__ alone can wait forever on a stalled browser or failed upgrade.
    if node.poll() is None:
        node.terminate()
        try:
            node.wait(timeout=10)
        except subprocess.TimeoutExpired:
            node.kill()
            node.wait()


@contextmanager
def running(site, listener, env):
    # Keep the same socket across a real server replacement. No proxy, cache
    # manipulation, or fixture switch endpoint in the app.
    fd = listener.fileno()
    path = os.pathsep.join(map(str, (site / 'backend', HERE, env['PYTHONPATH'])))
    cmd = [sys.executable, '-m', 'gunicorn', '-b', f'fd://{fd}', '-w', '1', '--threads', '4',
           '--access-logfile', '-', '--access-logformat', '%(m)s %(U)s %(s)s', 'release_journey:serve()']
    server = subprocess.Popen(cmd, cwd=site, pass_fds=(fd,), env=dict(env, PYTHONPATH=path))
    try:
        with closing(http.client.HTTPConnection(*listener.getsockname(), timeout=20)) as con:
            con.request('GET', '/api/ready')
            response = con.getresponse()
            if response.status != 200:
                raise RuntimeError(f'{site.name} not ready: {response.status}')
        yield
    finally:
        server.terminate()
        server.wait(timeout=35)


def main():
    if not __debug__:
        raise RuntimeError('Run without -O: SQL assertions are required')
    sys.path.insert(0, str(ROOT / 'tests'))
    from test_phase4_1_jobs_and_locks import pg16_cluster
    print('Legacy', BASE, '-> working tree', subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(), flush=True)
    keep = ('PATH', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'LANG', 'NODE_PATH', 'CHROME', 'RELEASE_SHOTS')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='rc-journey-') as folder, socket.socket() as listener:
        tmp = Path(folder)
        old, current = copies(tmp / 'sites')
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        origin = 'http://%s:%d' % listener.getsockname()
        password = secrets.token_urlsafe(18)
        env.update(HOME=folder, TMPDIR=folder, PYTHONDONTWRITEBYTECODE='1')
        env['PYTHONPATH'] = os.pathsep.join(p for p in env.get('PYTHONPATH', '').split(os.pathsep)
                                           if p and not Path(p).resolve().is_relative_to(ROOT))
        # Do not let PGHOSTADDR, PGSERVICE or any inherited app settings override isolation.
        with (patch.dict(os.environ, env, clear=True), patch.object(tempfile, 'tempdir', folder),
              pg16_cluster() as dsn, ExitStack() as cleanup):
            if not dsn.startswith(f'host={tmp}/wave41-'):
                raise RuntimeError('Expected private PG16 socket')
            app_env = dict(env, DATABASE_URL=dsn, SECRET_KEY=secrets.token_urlsafe(48),
                           SECURITY_PASSWORD_SALT=secrets.token_urlsafe(48), PTCG_STRICT_SECRETS='1',
                           WERKZEUG_RUN_MAIN='false', PTCG_BATTLE_REMOTE_ART='0', PTCG_SERVICE_LOCK=folder+'/services.lock',
                           AI_BASE_URL='http://127.0.0.1:1', MAIL_SERVER='127.0.0.1')
            for task in ('JP_DECK_AUTO_UPDATE', 'JP_DECK_GAP_FILL', 'LIMITLESS_AUTO_UPDATE',
                         'LIMITLESS_HISTORY', 'CARD_DB_AUTO_UPDATE', 'USER_BACKUP'):
                app_env['ENABLE_' + task] = '0'
            node_env = dict(env, JOURNEY_ORIGIN=origin, JOURNEY_PASSWORD=password,
                            JOURNEY_LEGACY=str(old / 'frontend'))
            with running(old, listener, app_env):
                with closing(psycopg2.connect(dsn)) as db:
                    seed(db, password)
                # Keep Chrome alive (including HTTP cache, cookies and sessionStorage).
                node = cleanup.enter_context(subprocess.Popen(['node', HERE / 'release_journey.cjs'],
                        cwd=tmp, env=node_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
                cleanup.callback(stop_browser, node)
                if not select.select([node.stdout], [], [], 100)[0] or node.stdout.readline() != b'upgrade\n':
                    raise RuntimeError('Chrome did not complete legacy journey')
            if (tmp / 'blocked').exists():
                raise AssertionError('Legacy backend attempted outbound network')
            with running(current, listener, app_env):
                node.communicate(input=b'ready\n', timeout=120)
                if (tmp / 'blocked').exists():
                    raise AssertionError('Backend attempted outbound network')
                with closing(psycopg2.connect(dsn)) as db:
                    verify(db)
                if node.returncode:
                    raise RuntimeError(f'Chrome journey failed: {node.returncode}')
    print('PASS release journey')


if __name__ == '__main__':
    main()
