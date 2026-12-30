"""Daily user-only backup. The v2 gzip is data, never an executable SQL script.

Canonical JSON header, four named COPY text sections, JSON manifest, SHA-256
of all preceding uncompressed bytes (including the manifest), END_OF_BACKUP.
An exact grammar also rejects v1, extra sections, duplicate keys and trailing data.
"""
from contextlib import closing, ExitStack
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time

import config
import database

FORMAT_VERSION = 2
BACKUP_TABLES = ('users', 'user_workspace', 'user_workspace_timeline', 'decks')
TABLE_COLUMNS = {
    'users': ('id', 'username', 'email', 'password_hash', 'role', 'is_verified', 'ai_enabled', 'created_at'),
    'user_workspace': ('id', 'user_id', 'name', 'parent_id', 'item_type', 'content', 'sort_order',
                       'created_at', 'updated_at', 'promotion_revision'),
    'user_workspace_timeline': ('id', 'item_id', 'user_id', 'action', 'source', 'content_json',
                                'card_count', 'created_at'),
    'decks': ('id', 'name', 'content', 'created_at', 'is_public', 'user_id'),
}
BACKUP_DIR = os.path.normpath(os.path.join(config.ROOT_DIR, 'data', 'backups'))
RETENTION_DAYS = 7
BACKUP_HOUR = int(os.environ.get('USER_BACKUP_HOUR', 4))
BACKUP_MINUTE = int(os.environ.get('USER_BACKUP_MINUTE', 17))
_lock = threading.Lock()


def _json_line(value):
    return json.dumps(value, separators=(',', ':')).encode('ascii') + b'\n'


_HEADER = _json_line({'format_version': FORMAT_VERSION, 'tables': TABLE_COLUMNS})
_END_TABLE = b'\\.\n'
_END_BACKUP = b'END_OF_BACKUP\n'


def _columns(table):
    return ', '.join(TABLE_COLUMNS[table])


def _section(table):
    return f'COPY public.{table} ({_columns(table)}) FROM stdin;\n'.encode('ascii')


class _TableData:
    """COPY text escapes embedded newlines. Hash the exact bytes, not decoded values."""
    def __init__(self, digest, output):
        self.digest = digest
        self.output = output
        self.rows = 0
        self.sha = hashlib.sha256()

    def write(self, data):
        self.rows += data.count(b'\n')
        self.sha.update(data)
        self.digest.update(data)
        if self.output is not None:
            self.output.write(data)

    def metadata(self):
        return {'rows': self.rows, 'sha256': self.sha.hexdigest()}


def _write_table(conn, cursor, table, out):
    cursor.copy_expert(f"COPY public.{table} ({_columns(table)}) TO STDOUT WITH (ENCODING 'UTF8')", out)


def _footer(digest, tables):
    manifest = _json_line({'manifest': tables})
    digest.update(manifest)
    return manifest + b'SHA256 ' + digest.hexdigest().encode('ascii') + b'\n' + _END_BACKUP


def _export(conn, out):
    digest, tables = hashlib.sha256(_HEADER), {}
    out.write(_HEADER)
    with conn.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        cursor.execute("SET LOCAL DateStyle = 'ISO, YMD'")
        for table in BACKUP_TABLES:
            section = _section(table)
            out.write(section)
            digest.update(section)
            data = _TableData(digest, out)
            _write_table(conn, cursor, table, data)
            tables[table] = data.metadata()
            out.write(_END_TABLE)
            digest.update(_END_TABLE)
    out.write(_footer(digest, tables))


def _verify(path, buffers=None):
    """Read to gzip EOF (including CRC); restore only from the bytes checked here."""
    digest, tables = hashlib.sha256(_HEADER), {}
    with gzip.open(path, 'rb') as src:
        if src.read(len(_HEADER)) != _HEADER:
            raise ValueError('缺少有效 v2 標頭或欄位清單不符')
        for table in BACKUP_TABLES:
            section = _section(table)
            if src.read(len(section)) != section:
                raise ValueError(f'表名、欄位或次序錯誤：預期 {table}')
            digest.update(section)
            data = _TableData(digest, buffers[table] if buffers else None)
            for row in src:
                if row == _END_TABLE:
                    break
                if not row.endswith(b'\n') or row.count(b'\t') != len(TABLE_COLUMNS[table]) - 1:
                    raise ValueError(f'{table} COPY 格式錯誤')
                data.write(row)
            else:
                raise ValueError(f'{table} 缺少結束符')
            digest.update(_END_TABLE)
            tables[table] = data.metadata()
        expected = _footer(digest, tables)
        if src.read(len(expected)) != expected or src.read(1):
            raise ValueError('備份列數、校驗碼或結束標記錯誤')
    return tables


def run_backup():
    """執行一次備份。回傳 (success, message)。"""
    with _lock:
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            stamp = time.strftime('%Y%m%dT%H%MZ', time.gmtime())
            path = os.path.join(BACKUP_DIR, f'ptcg_user_data_{stamp}.sql.gz')
            with ExitStack() as stack:
                with tempfile.NamedTemporaryFile(dir=BACKUP_DIR, delete=False) as tmp:
                    stack.callback(Path(tmp.name).unlink, missing_ok=True)
                    conn = database.get_db_connection()
                    if not conn:
                        return False, '備份失敗：資料庫無法連線'
                    with closing(conn), gzip.GzipFile(fileobj=tmp, mode='wb') as out:
                        _export(conn, out)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                _verify(tmp.name)
                os.replace(tmp.name, path)

            now = time.time()
            for fn in os.listdir(BACKUP_DIR):
                if fn.startswith(('ptcg_user_backup_', 'ptcg_user_data_')) and fn.endswith('.sql.gz'):
                    fp = os.path.join(BACKUP_DIR, fn)
                    if now - os.path.getmtime(fp) > RETENTION_DAYS * 86400:
                        os.remove(fp)
            size_kb = os.path.getsize(path) // 1024
            return True, f'備份完成：{os.path.basename(path)}（{size_kb}K）'
        except Exception as exc:
            return False, f'備份失敗: {exc}'


def _stage(cursor, buffers, tables):
    for table in BACKUP_TABLES:
        cursor.execute(f'CREATE TEMP TABLE restore_{table} (LIKE public.{table} '
                       'INCLUDING CONSTRAINTS INCLUDING INDEXES) ON COMMIT DROP')
        buffers[table].seek(0)
        cursor.copy_expert(f"COPY pg_temp.restore_{table} ({_columns(table)}) FROM STDIN WITH (ENCODING 'UTF8')",
                           buffers[table])
        cursor.execute(f'SELECT count(*) AS n FROM pg_temp.restore_{table}')
        if cursor.fetchone()['n'] != tables[table]['rows']:
            raise ValueError(f'{table} 暫存列數不符')

    # LIKE does not copy foreign keys. Check ownership as well as existence,
    # including the application's soft references and nullable guest shares.
    cursor.execute('''
        SELECT 1 FROM pg_temp.restore_user_workspace w
        LEFT JOIN pg_temp.restore_users u ON w.user_id = u.id
        LEFT JOIN pg_temp.restore_user_workspace p ON w.parent_id = p.id AND w.user_id = p.user_id
        WHERE u.id IS NULL OR (w.parent_id IS NOT NULL AND p.id IS NULL)
           OR w.content IS NULL OR w.content IS NOT JSON
        UNION ALL
        SELECT 1 FROM pg_temp.restore_user_workspace_timeline t
        LEFT JOIN pg_temp.restore_user_workspace w ON t.item_id = w.id AND t.user_id = w.user_id
        WHERE w.id IS NULL OR t.content_json IS NOT JSON
        UNION ALL
        SELECT 1 FROM pg_temp.restore_decks d
        LEFT JOIN pg_temp.restore_users u ON d.user_id = u.id
        WHERE (d.user_id IS NOT NULL AND u.id IS NULL) OR d.content IS NULL OR d.content IS NOT JSON
        LIMIT 1
    ''')
    if cursor.fetchone():
        raise ValueError('暫存資料的外鍵、擁有者或 JSON 無效')


def _install(cursor, tables):
    # RESTART IDENTITY makes resets transactional. Current IDs are varchar;
    # only reset an owned sequence when one actually exists on the target.
    cursor.execute('TRUNCATE ' + ', '.join('public.' + t for t in BACKUP_TABLES) + ' RESTART IDENTITY')
    for table in BACKUP_TABLES:
        columns = _columns(table)
        cursor.execute(f'INSERT INTO public.{table} ({columns}) SELECT {columns} FROM pg_temp.restore_{table}')
        if cursor.rowcount != tables[table]['rows']:
            raise ValueError(f'{table} 寫入列數不符')
    for table in BACKUP_TABLES:
        cursor.execute("SELECT pg_get_serial_sequence(%s, 'id') AS seq", ('public.' + table,))
        seq = cursor.fetchone()['seq']
        if seq and tables[table]['rows']:
            cursor.execute(f'SELECT setval(%s, max(id::bigint)) FROM public.{table}', (seq,))


def restore_backup(path):
    """Reject legacy/incomplete files before connecting; stage and install in one transaction."""
    with _lock, ExitStack() as stack:
        try:
            buffers = {t: stack.enter_context(tempfile.SpooledTemporaryFile(max_size=1024 * 1024))
                       for t in BACKUP_TABLES}
            tables = _verify(path, buffers)
            conn = database.get_db_connection()
            if not conn:
                return False, '恢復失敗：資料庫無法連線'
            with closing(conn), conn, conn.cursor() as cursor:
                _stage(cursor, buffers, tables)
                _install(cursor, tables)
            return True, f'已從 {os.path.basename(path)} 恢復 {len(tables)} 張表（{", ".join(tables)}）'
        except Exception as exc:
            # PostgreSQL error details may contain password hashes / private decks.
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            return False, f'恢復失敗: {reason}'


def _seconds_until_next_run():
    """到下一次排程時間（UTC HH:MM）的秒數。"""
    now = time.gmtime()
    seconds_today = now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec
    target = BACKUP_HOUR * 3600 + BACKUP_MINUTE * 60
    delta = target - seconds_today
    if delta <= 0:
        delta += 86400
    return delta


def start_backup_scheduler():
    """背景執行緒：每日 UTC 04:17 執行一次備份。"""
    print(
        f">>> [User Backup] enabled, first run in {_seconds_until_next_run() // 3600}h"
        f"{_seconds_until_next_run() % 3600 // 60}m (UTC {BACKUP_HOUR:02d}:{BACKUP_MINUTE:02d})",
        flush=True,
    )
    while True:
        time.sleep(_seconds_until_next_run())
        success, message = run_backup()
        print(f">>> [User Backup] {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC {message}", flush=True)
