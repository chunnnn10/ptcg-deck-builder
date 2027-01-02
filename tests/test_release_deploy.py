"""Offline release guards: no real Git, Docker, HTTP, database or host state."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Only these local utilities and the stubs below are on the child PATH.
STUB = r'''#!/bin/bash
set -eu
cmd=${0##*/}
echo "$cmd $*" >> trace
case "$cmd $1" in
  'git rev-parse')
    if [[ $2 == origin/main ]]; then echo "$NEW"; else cat head; fi ;;
  'git checkout'|'git reset') echo "${@: -1}" > head ;;
  'git fetch') : ;;
  'git diff') [[ $FAULT != dirty ]] ;;
  'git ls-tree') if [[ $FAULT == tracked && $3 == "$NEW" ]]; then echo data; fi ;;
  'docker ps')
    case $FAULT in
      inspect) exit 17 ;;
      missing|fresh) exit 0 ;;
      stopped) if [[ $2 == -a ]]; then echo ptcg_db; fi; exit 0 ;;
      no_web) echo ptcg_db; exit 0 ;;
    esac
    printf 'ptcg_db\nptcg_web\n' ;;
  'docker inspect') cat live ;;
  'docker image') [[ $2 == tag && $3 == "$OLD_IMAGE" ]] ;;
  'docker exec')
    case "$*" in
      *pg_dump*)
        case $FAULT in
          dump) echo partial; exit 12 ;;
          empty) exit 0 ;;
        esac
        echo archive ;;
      *pg_restore*)
        [[ $* == 'exec -i ptcg_db pg_restore --exit-on-error --file=/dev/null' && $(cat) == archive && $FAULT != corrupt ]] ;;
      *) exit 91 ;;
    esac ;;
  'docker compose')
    case " $* " in
      *' build '*) [[ $FAULT != build ]] ;;
      *' up '*--no-build*--no-deps*|*' up '*--no-deps*--no-build*)
        if [[ $* == *' -f - '* ]]; then
          [[ $* == *'--pull never'* && $(cat) == *'image: ptcg-web:rollback'* && $(cat head) == "$OLD" ]] || exit 92
          [[ $FAULT != rollback ]] || exit 19
          echo "$OLD_IMAGE" > live
          exit 0
        fi
        echo candidate > live
        [[ $FAULT != up ]] ;;
      *' up '*)
        if [[ $* == *--build* && $FAULT == build ]]; then exit 18; fi
        echo candidate > live; [[ $FAULT != up ]] ;;
      *' ps '*|*' logs '*) : ;;
      *) exit 93 ;;
    esac ;;
  'curl '*)
    [[ $FAULT != bad_recovery ]] || exit 22
    if [[ $(<live) == candidate ]]; then
      case $FAULT in
        timeout|rollback) exit 22 ;;
        redirect) echo '302'; exit 0 ;;
      esac
    fi
    printf '{"ready":true}\n200' ;;
  'sleep '*) : ;;
  *) exit 94 ;;
esac
'''


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools = self.tmp / 'bin'
        tools.mkdir()
        for name in 'cat chmod cmp cp date flock grep ls mkdir mktemp mv rm seq tail xargs'.split():
            (tools / name).symlink_to(shutil.which(name))
        for name in ('git', 'docker', 'curl', 'sleep'):
            (tools / name).write_text(STUB)
            (tools / name).chmod(0o700)
        self.env = dict(PATH=str(tools), DEPLOY_DIR=str(self.tmp), STATE_DIR=str(self.tmp / 'state'),
                        INSTALL_PATH=str(self.tmp / 'installed'), OLD='a' * 40, NEW='b' * 40,
                        OLD_IMAGE='sha256:' + '1' * 64)
        (self.tmp / 'state').mkdir()
        (self.tmp / 'data/backups').mkdir(parents=True)
        (self.tmp / '.env.production').write_text('DUMMY=only')
        (self.tmp / 'data/backups/pre_deploy_previous.dump').write_text('safe')
        (self.tmp / 'state/deployed_sha').write_text(self.env['OLD'])
        (self.tmp / 'head').write_text(self.env['OLD'])
        (self.tmp / 'live').write_text(self.env['OLD_IMAGE'])

    def read(self, path):
        return (self.tmp / path).read_text().strip()

    def deploy(self, fault=''):
        result = subprocess.run(['/bin/bash', ROOT / 'deploy/auto-deploy.sh'], cwd=self.tmp,
                                env=dict(self.env, FAULT=fault), timeout=15, text=True, capture_output=True)
        self.assertEqual(self.read('.env.production'), 'DUMMY=only')
        self.assertEqual(self.read('data/backups/pre_deploy_previous.dump'), 'safe')
        return result

    def assert_rejected(self, result):
        self.assertNotEqual(result.returncode, 0, result)
        self.assertEqual(self.read('state/deployed_sha'), self.env['OLD'])
        self.assertEqual(self.read('state/failed_sha'), self.env['NEW'])
        self.assertTrue(self.read('state/failed_at').isdigit())
        self.assertEqual(self.read('head'), self.env['OLD'])
        self.assertEqual(self.read('live'), self.env['OLD_IMAGE'])

    def test_success_requires_private_verified_backup_then_readiness(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(self.read('state/deployed_sha'), self.env['NEW'])
        log = self.read('trace')
        self.assertLess(log.index('pg_dump'), log.index('pg_restore'))
        self.assertLess(log.index('pg_restore'), log.index('git checkout'))
        self.assertLess(log.index('docker compose'), log.index('curl '))
        backups = list((self.tmp / 'data/backups').glob('*.dump'))
        self.assertEqual(len(backups), 2)
        new, = [p for p in backups if p.read_text().strip() == 'archive']
        self.assertEqual(new.stat().st_mode & 0o077, 0)
        self.assertIn('up -d --no-build --no-deps ptcg-web', log)

    def test_retries_only_rotate_verified_backups_after_success(self):
        folder = self.tmp / 'data/backups'
        for day in (1, 2, 3):
            (folder / f'pre_deploy_2000010{day}T000000.dump').write_text(str(day))
        self.env['RETRY_AFTER'] = '0'
        self.assert_rejected(self.deploy('up'))
        self.assert_rejected(self.deploy('dump'))
        self.assertEqual((folder / 'pre_deploy_pending.dump').read_text().strip(), 'archive')
        self.assertEqual(len(list(folder.glob('pre_deploy_2*.dump'))), 3)
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result)
        self.assertFalse((folder / 'pre_deploy_pending.dump').exists())
        self.assertEqual(sorted(p.read_text().strip() for p in folder.glob('pre_deploy_2*.dump')),
                         ['2', '3', 'archive'])

    def test_no_database_is_only_allowed_on_first_boot(self):
        self.env['STATE_DIR'] = str(self.tmp / 'fresh')
        self.env['RETRY_AFTER'] = '0'
        self.assertNotEqual(self.deploy('stopped').returncode, 0)
        self.assertNotIn('git checkout', self.read('trace'))
        result = self.deploy('fresh')
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(self.read('fresh/deployed_sha'), self.env['NEW'])
        self.assertNotIn('pg_dump', self.read('trace'))

    def test_checkout_and_existing_service_guards(self):
        self.env['RETRY_AFTER'] = '0'
        for fault in ('dirty', 'tracked', 'no_web'):
            with self.subTest(fault=fault):
                self.assert_rejected(self.deploy(fault))
                self.assertNotIn('git checkout', self.read('trace'))

    def test_backup_failures_stop_before_checkout(self):
        for fault in ('inspect', 'missing', 'dump', 'empty', 'corrupt'):
            with self.subTest(fault=fault):
                self.env['RETRY_AFTER'] = '0'
                self.assert_rejected(self.deploy(fault))
                self.assertNotIn('git checkout', self.read('trace'))
                self.assertNotIn('docker compose', self.read('trace'))
                self.assertEqual(len(list((self.tmp / 'data/backups').glob('*.dump'))), 1)

    def test_build_failure_keeps_old_service(self):
        self.assert_rejected(self.deploy('build'))
        self.assertNotIn(' up ', self.read('trace'))

    def test_partial_up_and_failed_probes_restore_image_without_db_restore(self):
        for fault in ('up', 'timeout', 'redirect'):
            with self.subTest(fault=fault):
                self.env['RETRY_AFTER'] = '0'
                self.assert_rejected(self.deploy(fault))
                log = self.read('trace')
                self.assertIn('docker image tag ' + self.env['OLD_IMAGE'], log)
                self.assertIn(' -f - up ', log)
                self.assertIn('curl ', log.rsplit(' -f - up ', 1)[1])
                self.assertNotIn(' down ', log)
                self.assertNotIn('pg_restore -d ', log)

    def test_rollback_failure_holds_for_operator(self):
        self.assertNotEqual(self.deploy('rollback').returncode, 0)
        self.assertEqual(self.read('state/deployed_sha'), self.env['OLD'])
        self.assertIn(self.env['OLD_IMAGE'], self.read('state/rollback_pending'))
        self.env['RETRY_AFTER'] = '0'
        before = self.read('trace')
        self.assertNotEqual(self.deploy().returncode, 0)
        self.assertNotIn('docker ', self.read('trace')[len(before):])

    def test_rollback_requires_previous_service_to_be_ready(self):
        result = self.deploy('bad_recovery')
        self.assert_rejected(result)
        self.assertIn('CRITICAL', result.stdout)
        self.assertIn(self.env['OLD_IMAGE'], self.read('state/rollback_pending'))

    def test_failed_target_observes_cooldown(self):
        self.assert_rejected(self.deploy('up'))
        before = self.read('trace')
        self.assertEqual(self.deploy().returncode, 0)
        self.assertNotIn('docker ', self.read('trace')[len(before):])


class PackagingTest(unittest.TestCase):
    def test_production_copy_inputs_and_context_rules(self):
        rules = (ROOT / '.dockerignore').read_text().splitlines()
        for pattern in ('**/.env', '**/.env.*', 'data', '**/*.dump', '**/*.backup', '**/*.sql.gz'):
            self.assertIn(pattern, rules)
        self.assertLess(rules.index('**/*.sql'), rules.index('!backend/migrations/*.sql'))
        for line in (ROOT / 'Dockerfile.prod').read_text().splitlines():
            if line.startswith('COPY '):
                self.assertTrue((ROOT / line.split()[1]).exists(), line)

    def test_failed_manifest_generation_and_read_cannot_cancel_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, script in [('python', 'echo "$1" >> trace; [ "$1" != backend/migration_bundle.py ]'),
                                 ('cat', 'exit 1')]:
                stub = Path(tmp) / name
                stub.write_text('#!/bin/sh\n' + script)
                stub.chmod(0o700)
            result = subprocess.run(['/bin/sh', ROOT / 'backend/start.sh', '/bin/true'], env={'PATH': tmp},
                                    cwd=tmp, capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((Path(tmp) / 'trace').read_text().splitlines(), ['backend/migration_bundle.py'])
