"""Bounded shop list walk. The list checkpoint and its detail outbox commit together.

Only the coordinator publishes update_cursors, and only for successful jobs.
A partial job can still have committed list pages (e.g. missing local cards).
The per-region manifest is their receipt, not evidence of a published detail.
Daily, home-only and gap-fill jobs share neither cursor nor receipt.
"""
from collections import deque

from services.crawler import ledger


NAMESPACE = 'shop:history'
PAGE_RETRY = NAMESPACE + ':page'


class History:
    def __init__(self, paths, limit):
        self.paths = list(paths)
        self.blocked = set()
        self.repairs = deque()
        self.next = {}
        self.ends = {}
        self.previous = {}
        with ledger.connection() as conn:
            cur = conn.cursor()
            cur.execute('SELECT source,next_page FROM update_cursors WHERE source LIKE %s', (NAMESPACE + ':%',))
            saved = {r['source']: r['next_page'] for r in cur.fetchall()}
            self.turn = (saved.get(NAMESPACE + ':source', 1) - 1) % len(paths)
            cur.execute('''SELECT set_code,expected_count,next_page,checked_at,ids
                FROM crawler_manifests WHERE source=%s''', (NAMESPACE,))
            receipts = {r['set_code']: r for r in cur.fetchall()}
            attempts = {}
            for path in paths:
                receipt = receipts.get(path)
                self.next[path] = saved.get(f'{NAMESPACE}:{path}', 1)
                self.ends[path] = 0
                if receipt:
                    self.next[path] = receipt['next_page']
                    self.ends[path] = receipt['expected_count']
                    self.previous[path] = set(receipt['ids'])
                    attempts[path] = receipt['checked_at']
            cur.execute('''SELECT scope,item_id,updated_at,attempts >= 2 AND
                updated_at + interval '1 minute' * power(2, LEAST(attempts, 8)) > CURRENT_TIMESTAMP AS cooling
                FROM crawler_retries WHERE source=%s AND scope=ANY(%s)
                ORDER BY updated_at,item_id''', (PAGE_RETRY, self.paths))
            for row in cur.fetchall():
                path = row['scope']
                if not row['item_id'].isdecimal():
                    continue
                page = int(row['item_id'])
                if page == self.next[path]:
                    attempts[path] = row['updated_at']
                    if row['cooling']:
                        self.blocked.add(path)
                elif 0 < page < self.next[path] and not row['cooling']:
                    self.repairs.append((path, page))
            # One-page batches must rotate even when the last run was partial.
            if attempts:
                self.turn = (self.paths.index(max(attempts, key=attempts.get)) + 1) % len(paths)
            if not any(self._walking(p) and p not in self.blocked for p in paths):
                self._plan_repairs(cur, limit)

    def _plan_repairs(self, cur, limit):
        # Compare the latest *page snapshot*, not all items ever seen on that
        # page. Entries can shift when new decks arrive. Don't repeatedly fetch
        # a short region while the other region is still advancing.
        cur.execute('''SELECT p.set_code,p.page FROM crawler_pages p
            CROSS JOIN LATERAL jsonb_array_elements_text(p.ids) x(code)
            LEFT JOIN imported_decks d ON d.deck_code=x.code
            WHERE p.source=%s AND p.set_code=ANY(%s)
              AND NOT EXISTS (SELECT 1 FROM crawler_retries r WHERE r.source=%s
                    AND r.scope=p.set_code AND r.item_id=p.page::text)
            GROUP BY p.source,p.set_code,p.page HAVING bool_or(d.id IS NULL)
                OR p.checked_at<CURRENT_TIMESTAMP-interval '30 days'
            ORDER BY bool_or(d.id IS NULL) DESC,p.checked_at,p.page,p.set_code LIMIT %s''',
            (NAMESPACE, [p for p in self.paths if p not in self.blocked], PAGE_RETRY, limit))
        self.repairs.extend((r['set_code'], r['page']) for r in cur.fetchall())

    def _walking(self, path):
        return not self.ends[path] or self.next[path] <= self.ends[path]

    def take(self):
        for offset in range(len(self.paths)):
            index = (self.turn + offset) % len(self.paths)
            path = self.paths[index]
            if path not in self.blocked and self._walking(path):
                self.turn = (index + 1) % len(self.paths)
                return path, self.next[path]
        while self.repairs:
            path, page = self.repairs.popleft()
            if path not in self.blocked and page < self.next[path]:
                return path, page
        return None

    def checkpoint(self, cur, path, page, last, codes):
        """Called inside the page transaction. A rolled-back page has no receipt."""
        if page > self.next[path] or (page == self.next[path] and set(codes) == self.previous.get(path)):
            raise ValueError(f'Non-contiguous or repeated page: {path}#{page}')
        digest = ledger.digest(codes)
        cur.execute('''INSERT INTO crawler_pages (source,set_code,page,ids,content_hash)
            VALUES (%s,%s,%s,to_jsonb(%s::text[]),%s)
            ON CONFLICT(source,set_code,page) DO UPDATE SET ids=excluded.ids,
            content_hash=excluded.content_hash,checked_at=CURRENT_TIMESTAMP''',
            (NAMESPACE, path, page, codes, digest))
        if page < self.next[path]:
            # A refreshed page may reveal new pages after the old tail.
            if last > self.ends[path]:
                cur.execute('''UPDATE crawler_manifests SET expected_count=%s,state='scanning'
                    WHERE source=%s AND set_code=%s''', (last, NAMESPACE, path))
            if page == self.next[path] - 1:
                # The old tail may now be on the next page, legitimately. Use
                # the refreshed snapshot for duplicate detection across runs.
                cur.execute('''UPDATE crawler_manifests SET ids=to_jsonb(%s::text[]),
                    content_hash=%s,changed_at=CURRENT_TIMESTAMP WHERE source=%s AND set_code=%s''',
                    (codes, digest, NAMESPACE, path))
            return
        cur.execute('''INSERT INTO crawler_manifests
            (source,set_code,expected_count,ids,gaps,content_hash,state,next_page)
            VALUES (%s,%s,%s,to_jsonb(%s::text[]),'[]',%s,%s,%s)
            ON CONFLICT(source,set_code) DO UPDATE SET expected_count=excluded.expected_count,
            ids=excluded.ids,content_hash=excluded.content_hash,state=excluded.state,
            next_page=excluded.next_page,checked_at=CURRENT_TIMESTAMP,changed_at=CURRENT_TIMESTAMP''',
            (NAMESPACE, path, last, codes, digest, 'listed' if page == last else 'scanning', page + 1))

    def committed(self, path, page, last, codes):
        if page == self.next[path]:
            self.previous[path] = set(codes)
            self.next[path] = page + 1
            self.ends[path] = last
        else:
            self.ends[path] = max(self.ends[path], last)
            if page == self.next[path] - 1:
                self.previous[path] = set(codes)

    def cursors(self):
        return {**{f'{NAMESPACE}:{p}': self.next[p] for p in self.paths},
                NAMESPACE + ':source': self.turn + 1}
