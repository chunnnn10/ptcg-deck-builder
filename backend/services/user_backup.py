"""Daily user-only backup. The v2 gzip is data, never an executable SQL script.

Canonical JSON header, named COPY text sections, JSON manifest, SHA-256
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
from collections import Counter

import config
import database
from . import deck_contract, workspace

FORMAT_VERSION = 2
# v2 describes the container; the entire schema profile is part of the checksummed
# byte grammar. NEVER fill in missing sections of pre-010 four-table archives.
SCHEMA_PROFILE = 'workspace-010'
TABLE_COLUMNS = {
    'users': ('id', 'username', 'email', 'password_hash', 'role', 'is_verified', 'ai_enabled', 'created_at'),
    'user_workspace': ('id', 'user_id', 'name', 'parent_id', 'item_type', 'content', 'sort_order',
                       'created_at', 'updated_at', 'promotion_revision', 'revision', 'card_count', 'deleted_at'),
    'user_workspace_timeline': ('id', 'item_id', 'user_id', 'action', 'source', 'content_json',
                                'card_count', 'created_at', 'revision', 'name', 'item_type', 'parent_id',
                                'sort_order', 'is_deleted'),
    'decks': ('id', 'name', 'content', 'created_at', 'is_public', 'user_id', 'source_item_id',
              'current_release_id', 'share_revision', 'revoked_at'),
    'deck_releases': ('id', 'share_id', 'user_id', 'item_id', 'source_revision', 'share_revision', 'name',
                      'content', 'document', 'validation', 'created_at'),
    'workspace_requests': ('id', 'user_id', 'operation', 'request_id', 'payload_hash', 'result_json', 'created_at'),
}
BACKUP_TABLES = tuple(TABLE_COLUMNS)
BACKUP_DIR = os.path.normpath(os.path.join(config.ROOT_DIR, 'data', 'backups'))
RETENTION_DAYS = 7
BACKUP_HOUR = int(os.environ.get('USER_BACKUP_HOUR', 4))
BACKUP_MINUTE = int(os.environ.get('USER_BACKUP_MINUTE', 17))
_lock = threading.Lock()


def _json_line(value):
    return json.dumps(value, separators=(',', ':')).encode('ascii') + b'\n'


_HEADER = _json_line({'format_version': FORMAT_VERSION, 'schema': SCHEMA_PROFILE, 'tables': TABLE_COLUMNS})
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
            raise ValueError('需要 v2 workspace-010 完整備份；舊四表 v2 只可在隔離舊庫還原後遷移')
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
            # A cut-over in the same minute must not replace the last four-table archive.
            path = os.path.join(BACKUP_DIR, f'ptcg_user_data_{SCHEMA_PROFILE}_{stamp}.sql.gz')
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
        WHERE u.id IS NULL OR (w.parent_id IS NOT NULL AND
            (p.id IS NULL OR p.item_type <> 'folder' OR (p.deleted_at IS NOT NULL AND w.deleted_at IS NULL)))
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
    _check_documents(cursor)


def _check_documents(cursor):
    # LIKE does not copy FKs/triggers. Check all chains and projections before
    # TRUNCATE, not just during the final, deferred FK checks at commit.
    cursor.execute('''
        WITH RECURSIVE tree(id) AS (
            SELECT id FROM pg_temp.restore_user_workspace WHERE parent_id IS NULL
            UNION ALL SELECT c.id FROM pg_temp.restore_user_workspace c JOIN tree ON c.parent_id=tree.id
        ), snapshots AS (
            SELECT item_id,count(*) AS n FROM pg_temp.restore_user_workspace_timeline
            WHERE revision IS NOT NULL GROUP BY item_id
        ), releases AS (
            SELECT share_id,count(*) AS n FROM pg_temp.restore_deck_releases GROUP BY share_id
        )
        SELECT 1 FROM pg_temp.restore_user_workspace w
        LEFT JOIN tree t ON t.id=w.id
        LEFT JOIN snapshots s ON s.item_id=w.id
        LEFT JOIN pg_temp.restore_user_workspace_timeline h ON h.item_id=w.id AND h.revision=w.revision
        WHERE t.id IS NULL OR
          ((w.revision>1 OR w.card_count IS NOT NULL OR s.n IS NOT NULL OR w.deleted_at IS NOT NULL) AND
           (s.n IS DISTINCT FROM w.revision OR h.content_json IS DISTINCT FROM w.content OR
            h.name IS DISTINCT FROM w.name OR h.parent_id IS DISTINCT FROM w.parent_id OR
            h.item_type IS DISTINCT FROM w.item_type OR h.sort_order IS DISTINCT FROM w.sort_order OR
            h.card_count IS DISTINCT FROM w.card_count OR h.is_deleted IS DISTINCT FROM (w.deleted_at IS NOT NULL)))
        UNION ALL
        SELECT 1 FROM pg_temp.restore_user_workspace_timeline h
        JOIN pg_temp.restore_user_workspace w ON h.item_id=w.id
        WHERE h.revision IS NOT NULL AND (h.revision>w.revision OR h.item_type IS DISTINCT FROM w.item_type
              OR h.name IS NULL OR (h.is_deleted AND h.revision<>w.revision)
              OR (h.revision>1 AND h.card_count IS NULL))
        UNION ALL
        SELECT 1 FROM pg_temp.restore_decks d
        LEFT JOIN releases n ON n.share_id=d.id
        LEFT JOIN pg_temp.restore_deck_releases r ON r.id=d.current_release_id AND r.share_id=d.id
        LEFT JOIN pg_temp.restore_user_workspace w ON w.id=d.source_item_id AND w.user_id=d.user_id
        WHERE (d.revoked_at IS NOT NULL AND (d.is_public IS DISTINCT FROM 0 OR NOT EXISTS (
                 SELECT FROM pg_temp.restore_workspace_requests q WHERE q.operation='revoke'
                 AND q.user_id=d.user_id AND q.result_json->>'share_id'=d.id))) OR
          (d.current_release_id IS NULL AND d.share_revision<>1+(d.revoked_at IS NOT NULL)::int) OR
          (d.current_release_id IS NOT NULL AND (r.id IS NULL OR w.id IS NULL OR w.item_type<>'deck' OR
           (w.deleted_at IS NOT NULL AND d.revoked_at IS NULL) OR r.name IS DISTINCT FROM d.name OR
           r.content IS DISTINCT FROM d.content OR r.share_revision<>n.n OR
           r.share_revision+(d.revoked_at IS NOT NULL)::int<>d.share_revision))
        UNION ALL
        SELECT 1 FROM pg_temp.restore_deck_releases r
        LEFT JOIN pg_temp.restore_decks d ON d.id=r.share_id AND d.user_id=r.user_id AND d.source_item_id=r.item_id
        LEFT JOIN pg_temp.restore_user_workspace_timeline h ON h.item_id=r.item_id AND h.user_id=r.user_id
                  AND h.revision=r.source_revision
        LEFT JOIN pg_temp.restore_workspace_requests q ON q.operation='publish' AND q.user_id=r.user_id
                  AND q.result_json->>'release_id'=r.id
        WHERE d.id IS NULL OR h.id IS NULL OR h.is_deleted OR h.name IS DISTINCT FROM r.name OR q.id IS NULL
              OR (r.id=d.current_release_id AND d.revoked_at IS NULL
                  AND q.result_json->'is_public' IS DISTINCT FROM to_jsonb(d.is_public=1))
              OR r.share_revision>d.share_revision-(d.revoked_at IS NOT NULL)::int
        UNION ALL
        SELECT 1 FROM pg_temp.restore_workspace_requests q
        LEFT JOIN pg_temp.restore_users u ON q.user_id=u.id
        LEFT JOIN pg_temp.restore_decks d ON d.id=q.result_json->>'share_id' AND d.user_id=q.user_id
        LEFT JOIN pg_temp.restore_deck_releases r ON r.id=q.result_json->>'release_id' AND r.share_id=d.id
        LEFT JOIN pg_temp.restore_user_workspace_timeline h ON h.id=q.result_json#>>'{timeline,id}' AND h.user_id=q.user_id
        LEFT JOIN pg_temp.restore_user_workspace_timeline orig ON orig.id=q.result_json->>'restored_from'
                  AND orig.item_id=h.item_id AND orig.user_id=q.user_id
        WHERE u.id IS NULL OR q.result_json->>'request_id' IS DISTINCT FROM q.request_id OR
          CASE q.operation
            WHEN 'publish' THEN r.id IS NULL OR r.item_id IS DISTINCT FROM q.result_json->>'item_id'
                OR r.source_revision::text IS DISTINCT FROM q.result_json->>'source_revision'
                OR r.share_revision::text IS DISTINCT FROM q.result_json->>'share_revision'
                OR r.share_id IS DISTINCT FROM q.result_json->>'id'
                OR jsonb_typeof(q.result_json->'is_public') IS DISTINCT FROM 'boolean'
            WHEN 'revoke' THEN d.revoked_at IS NULL OR d.share_revision::text IS DISTINCT FROM q.result_json->>'share_revision'
            WHEN 'delete' THEN jsonb_typeof(q.result_json->'deleted_ids') IS DISTINCT FROM 'array'
                OR jsonb_array_length(q.result_json->'deleted_ids')=0 OR EXISTS (
                SELECT FROM jsonb_array_elements_text(q.result_json->'deleted_ids') k(id)
                LEFT JOIN pg_temp.restore_user_workspace w ON w.id=k.id AND w.user_id=q.user_id
                WHERE w.deleted_at IS NULL OR w.revision::text IS DISTINCT FROM q.result_json->'deleted_revisions'->>k.id)
            ELSE q.operation NOT IN ('create','update','restore','move') OR h.id IS NULL
                OR h.item_id IS DISTINCT FROM q.result_json#>>'{item,id}'
                OR h.name IS DISTINCT FROM q.result_json#>>'{item,name}'
                OR h.item_type IS DISTINCT FROM q.result_json#>>'{item,type}'
                OR h.card_count::text IS DISTINCT FROM q.result_json#>>'{item,card_count}'
                OR h.revision::text IS DISTINCT FROM q.result_json#>>'{item,revision}'
                OR h.revision::text IS DISTINCT FROM q.result_json->>'revision'
                OR (q.operation='restore' AND (orig.id IS NULL OR orig.content_json IS DISTINCT FROM h.content_json))
                OR (h.item_type='deck' AND h.content_json::jsonb IS DISTINCT FROM q.result_json#>'{item,content}')
          END
        LIMIT 1
    ''')
    if cursor.fetchone():
        raise ValueError('暫存資料的樹、版本、發佈或操作紀錄不一致')
    # Stream the large payloads, not an entire account history into memory.
    # Unnumbered history and cut-over baselines retain their old, untrusted counts.
    with cursor.connection.cursor(name='check_snapshots') as rows:
        rows.itersize = 64
        rows.execute('''SELECT content_json,card_count,item_type FROM pg_temp.restore_user_workspace_timeline
                        WHERE revision IS NOT NULL AND card_count IS NOT NULL''')
        for row in rows:
            count = 0
            if row['item_type'] == 'deck':
                count = workspace.inspect_content(row['content_json'], legacy=False)['card_count']
            if count != row['card_count']:
                raise ValueError('暫存時間軸張數不符')
    with cursor.connection.cursor(name='check_releases') as rows:
        rows.itersize = 32
        rows.execute('''SELECT r.*,h.content_json AS original,h.card_count FROM pg_temp.restore_deck_releases r
            JOIN pg_temp.restore_user_workspace_timeline h ON h.item_id=r.item_id AND h.revision=r.source_revision''')
        for row in rows:
            _check_release(row)


def _check_release(row):
    """Compare all frozen representations, never re-judge under today's catalog or rotation."""
    try:
        report = row['validation']
        info = workspace.inspect_content(row['original'], legacy=row['card_count'] is None)
        size = deck_contract.DECK_SIZE
        # Bound expansion BEFORE iterating a possibly corrupted qty.
        if (info['card_count'] != size or report['total_cards'] != size or report['ok'] is not True or
                report['structure_ok'] is not True or not report['rules_version'] or report['violations'] != [] or
                report['unverified_cards'] != [] or report['format'] != 'standard'):
            raise ValueError
        doc = deck_contract.to_deck_v2(info['content'], title=row['name'], fmt='standard', keep_fields=(),
                                       rules_version=report['rules_version'])
        doc['sourceRef'] = None
        cards = workspace.decode(row['content'])
        ids = [line['printingId'] for line in doc['lines'] for _ in range(line['qty'])]
        if (doc != row['document'] or doc['unresolved'] or len(ids) != size or
                [c['printingId'] for c in cards] != ids or
                any(set(deck_contract.QTY_FIELDS + deck_contract.INSTANCE_ID_FIELDS).intersection(c) for c in cards)):
            raise ValueError
        counts = Counter()
        entries = deck_contract.normalize_deck_entries(info['content'])['entries']
        for line, entry in zip(report['lines'], entries, strict=True):
            if line['printingId'] != entry['printingId'] or type(line['qty']) is not int or line['qty'] != entry['qty']:
                raise ValueError
            counts[line['copyLimitKey']] += line['qty']
        if dict(counts) != report['copy_counts']:
            raise ValueError
    except (workspace.Problem, ValueError, KeyError, TypeError) as exc:
        raise ValueError('暫存發佈內容與來源不一致') from exc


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
