"""Durable, source-scoped crawl evidence. No network calls inside these transactions."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import logging
import os

import database

log = logging.getLogger(__name__)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


@contextmanager
def connection(*, write=False):
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('Crawler database unavailable')
    try:
        yield conn
        if write:
            conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def retry(cur, source, scope, item_id, error):
    cur.execute('''INSERT INTO crawler_retries(source,scope,item_id,error) VALUES (%s,%s,%s,%s)
        ON CONFLICT(source,scope,item_id) DO UPDATE SET attempts=crawler_retries.attempts+1,
        error=excluded.error, updated_at=CURRENT_TIMESTAMP''',
                (source, scope, str(item_id), str(error).replace('\x00', '')[:1000]))


def failures(source, scope, failed):
    """Independent failure transaction after rollback. Caller also returns keys in job summary."""
    if failed:
        try:
            with connection(write=True) as conn:
                for key, error in failed.items():
                    retry(conn.cursor(), source, scope, key, error)
        except Exception:
            log.exception('Could not persist retry keys %s %s %s', source, scope, list(failed))


def confirmed(cur, source, scope, item_id, data):
    cur.execute('''INSERT INTO crawler_items(source,set_code,item_id,content_hash) VALUES(%s,%s,%s,%s)
        ON CONFLICT(source,set_code,item_id) DO UPDATE SET content_hash=excluded.content_hash,
        checked_at=CURRENT_TIMESTAMP''', (source, scope, str(item_id), digest(data)))
    cur.execute('DELETE FROM crawler_retries WHERE source=%s AND scope=%s AND item_id=%s',
                (source, scope, str(item_id)))


def observe(cur, source, entries, error=''):
    cur.execute('''INSERT INTO crawler_sources(source,checked_at,changed_at,last_complete_at,
          content_hash,expected_count,error,entries)
        VALUES(%s,CURRENT_TIMESTAMP,CASE WHEN %s THEN CURRENT_TIMESTAMP END,
          CASE WHEN %s THEN CURRENT_TIMESTAMP END,%s,%s,%s,%s)
        ON CONFLICT(source) DO UPDATE SET checked_at=CURRENT_TIMESTAMP, error=excluded.error,
          changed_at=CASE WHEN excluded.content_hash IS DISTINCT FROM crawler_sources.content_hash
                     AND excluded.error='' THEN CURRENT_TIMESTAMP ELSE crawler_sources.changed_at END,
          last_complete_at=COALESCE(excluded.last_complete_at,crawler_sources.last_complete_at),
          expected_count=CASE WHEN excluded.error='' THEN excluded.expected_count ELSE crawler_sources.expected_count END,
          entries=CASE WHEN excluded.error='' THEN excluded.entries ELSE crawler_sources.entries END,
          content_hash=CASE WHEN excluded.error='' THEN excluded.content_hash ELSE crawler_sources.content_hash END''',
                (source, not error, not error, digest(entries), len(entries), error, json.dumps(entries)))


@dataclass
class Scan:
    source: str
    code: str
    pages: dict = field(default_factory=dict)
    state: str = 'scanning'
    next_page: int = 1
    error: str = ''
    expected: int = 0

    @property
    def ids(self):
        return list(dict.fromkeys(str(i) for page in self.pages.values() for i in page))

    def add(self, page, ids):
        ids = list(dict.fromkeys(map(str, ids)))
        if not ids or not set(ids).difference(self.ids):
            raise ValueError(f'Empty/repeated {self.source} page {page}')
        self.pages[page] = ids
        self.next_page = page + 1

    def finish(self):
        if self.expected and len(self.ids) != self.expected:
            raise ValueError(f'Expected {self.expected}, found {len(self.ids)}')
        self.state = 'listed' if self.ids else 'empty'
        self.next_page = 1

    def interrupt(self, exc):
        self.state, self.error = 'interrupted', str(exc)

    def save(self, gaps):
        ids = self.ids
        complete = self.state == 'listed' and not gaps and bool(ids)
        state = 'complete' if complete else 'gaps' if self.state == 'listed' else self.state
        broken = state in ('interrupted', 'truncated')
        with connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute('DELETE FROM crawler_pages WHERE source=%s AND set_code=%s', (self.source, self.code))
            for page, keys in self.pages.items():
                cur.execute('''INSERT INTO crawler_pages(source,set_code,page,ids,content_hash)
                               VALUES (%s,%s,%s,%s,%s)''', (self.source, self.code, page, json.dumps(keys), digest(keys)))
            cur.execute('''INSERT INTO crawler_manifests AS m(source,set_code,expected_count,ids,gaps,
                  content_hash,state,next_page,failures,retry_at,last_complete_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN CURRENT_TIMESTAMP + interval '10 minutes' END,
                  CASE WHEN %s THEN CURRENT_TIMESTAMP END)
                ON CONFLICT(source,set_code) DO UPDATE SET ids=excluded.ids,gaps=excluded.gaps,
                  expected_count=excluded.expected_count,checked_at=CURRENT_TIMESTAMP,
                  changed_at=CASE WHEN excluded.content_hash<>m.content_hash THEN CURRENT_TIMESTAMP ELSE m.changed_at END,
                  content_hash=excluded.content_hash, state=excluded.state,next_page=excluded.next_page,
                  failures=CASE WHEN excluded.failures=0 THEN 0 ELSE m.failures+1 END,
                  retry_at=CASE WHEN excluded.failures>0 THEN CURRENT_TIMESTAMP + interval '10 minutes' *
                      power(2,LEAST(m.failures,10)) END,
                  last_complete_at=COALESCE(excluded.last_complete_at,m.last_complete_at)''',
                        (self.source, self.code, self.expected or len(ids), json.dumps(ids), json.dumps(sorted(gaps)),
                         digest(ids), state, self.next_page if broken else None, int(not complete), not complete, complete))
            cur.execute('DELETE FROM crawler_retries WHERE source=%s AND scope=%s', (self.source + ':page', self.code))
            if broken or state == 'empty':
                retry(cur, self.source + ':page', self.code, self.next_page, self.error or state)
        return state


def resume(source, code):
    scan = Scan(source, code)
    with connection() as conn:
        cur = conn.cursor()
        cur.execute('''SELECT page,p.ids FROM crawler_pages p JOIN crawler_manifests m USING(source,set_code)
            WHERE source=%s AND set_code=%s AND page<m.next_page AND m.failures<4 ORDER BY page''', (source, code))
        for row in cur.fetchall():
            if row['page'] != scan.next_page:
                raise RuntimeError('Broken page checkpoint')
            scan.add(row['page'], row['ids'])
    return scan


def due_sql(source):
    # Oldest attempt first, including unverified legacy sets. Even a daily job
    # whose retry_at elapsed overnight cannot keep taking the first three slots.
    if source == 'jp':
        table, code = 'jp_expansion_sets', "COALESCE(NULLIF(s.pg_id,''),s.set_code)"
        have = """SELECT 1 FROM jp_cards c WHERE c.card_id='jp'||lpad(x.id,6,'0')
                  AND c.source_system='official_jp'"""
    else:
        table, code = 'expansion_sets', 's.set_code'
        have = """SELECT 1 FROM cards c WHERE c.card_id=x.id AND c.source='official'
                  AND c.card_id ~ '^[0-9]+$' AND c.replaced_by IS NULL AND c.set_code=s.set_code"""
    return f'''SELECT {code} AS set_code FROM {table} s
        LEFT JOIN crawler_manifests m ON m.source='{source}' AND m.set_code={code}
        WHERE (m.retry_at IS NULL OR m.retry_at<=CURRENT_TIMESTAMP)
          AND (m.last_complete_at IS NULL OR m.state<>'complete' OR
               m.checked_at < CURRENT_TIMESTAMP-interval '14 days' OR EXISTS (
                 SELECT 1 FROM jsonb_array_elements_text(m.ids) x(id) WHERE NOT EXISTS ({have})))
        ORDER BY m.checked_at NULLS FIRST,COALESCE(s.sort_order,999999),s.set_code LIMIT %s'''


def existing(source, ids, *, code=None, folder=None):
    if not ids:
        return set()
    jp = source == 'jp'
    keys = [f'jp{int(i):06d}' if jp else str(i) for i in ids]
    query = ("SELECT card_id,image_file FROM jp_cards WHERE source_system='official_jp'" if jp else
             """SELECT card_id,image_file FROM cards WHERE source='official' AND replaced_by IS NULL
                AND card_id ~ '^[0-9]+$' AND COALESCE(set_code,'') NOT IN ('','CUSTOM')
                AND COALESCE(set_number,'')<>'' AND LOWER(name)<>'unknown'""")
    params = [keys]
    if not jp and code:
        query += ' AND set_code=%s'
        params.append(code)
    with connection() as conn:
        cur = conn.cursor()
        cur.execute(query + ' AND card_id = ANY(%s)',
                    tuple(reversed(params)))
        rows = cur.fetchall()
    return {str(int(row['card_id'][2:])) if jp else row['card_id'] for row in rows
            if folder is None or (row['image_file'] and os.path.isfile(os.path.join(folder, row['image_file'])))}
