"""
牌組更新模組 — 支援每日自動更新 + 完整列表更新 + 增量詳情補齊
資料來源：ptcgtw.shop 列表頁（/DJ 日本、/DE 國際板，SSR HTML）
Wave 4.3 (P0-09, P1-12, Audit B P1-16):
- 原文、解析結果、已發佈版本分離：取鎖前驗證 variant 型別、嚴格正張數、覆蓋率。
- 壞/殘缺詳情隔離入 shop_detail_queue，絕不覆蓋既有好版 deck_cards / card_list /
  deck_search_index，亦不刷新 updated_at / detail_updated_at。
- 依 detail_generation（抓取序號）作條件寫入，防止遲到的舊 HTTP 回應覆蓋新結果。
- 區分列表更新時間 list_updated_at 與詳情更新時間 detail_updated_at；
  列表 UPSERT 準確區分新增與更新；超過 DETAIL_FETCH_CAP 的待辦持久化至 shop_detail_queue。
- 探頁失敗保留上次已核實邊界並標記 probe_status='unknown'，絕不用假常數。
"""
import json
import os
import re
import sys
import time
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from urllib.parse import parse_qs, urlsplit
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
import config
import database
from services.card_identity import _db
from services.card_identity.keys import make_jp_pivot_key
from services.crawler import ledger
from services.deck_importer.card_resolver import resolve_variant, normalized_id, prefetch_variants
from services.deck_importer.shop_history import History, PAGE_RETRY
from services.deck_importer.search_index import (
    strict_positive_count,
    write_search_index_rows,
)
from services import update_http, update_jobs as jobs

# ── 常數 ──
BASE_URL = "https://ptcgtw.shop"
# 資料來源：path（列表分頁路徑）/ source（DB 標記）
DECK_SOURCES = [
    {"path": "DJ", "source": "jp"},
    {"path": "DE", "source": "en"},
]
SOURCE_BY_PATH = {item["path"].upper(): item["source"] for item in DECK_SOURCES}
DETAIL_API_URL = "https://ptcgtw.shop/index_function/api/23_01_load_deck_ptcgtw_api.php"

# 每日更新預設掃描頁數（每來源）
DAILY_PAGES_PER_SOURCE = {"DJ": 5, "DE": 2}

HEADERS = {'User-Agent': 'PTCG-Deck-Builder/1.0 (deck sync)'}

RETRY_COUNT = 3
REQUEST_TIMEOUT = 20

# 詳情 API 增量策略（可由環境變數覆寫）
DETAIL_REFRESH_DAYS = getattr(config, 'JP_DECK_DETAIL_REFRESH_DAYS', 30)
DETAIL_FETCH_CAP = getattr(config, 'JP_DECK_DETAIL_FETCH_CAP', 500)


def _source_for_path(source_path: str) -> str:
    return SOURCE_BY_PATH.get(str(source_path or '').strip().upper(), str(source_path or 'jp').strip().lower())


def _is_pg_009(conn) -> bool:
    return (
        isinstance(getattr(conn, 'server_version', None), int)
        and _db.has_table(conn, 'shop_detail_queue')
        and 'detail_generation' in _db.columns(conn, 'imported_decks')
    )


def _fetch_with_retry(method, url, payload=None):
    if 'page' in parse_qs(urlsplit(url).query) and not getattr(config, 'JP_DECK_AUTHORIZED_PAGINATION', False):
        raise RuntimeError('Shop pagination requires authorization')
    try:
        response = update_http.request(url, method=method, headers=HEADERS, timeout=REQUEST_TIMEOUT,
                                       attempts=RETRY_COUNT, **({'json': payload} if payload else {}))
        return response if response.status_code == 200 else None
    except requests.RequestException:
        return None


# ── 狀態追蹤 ──
class UpdateState:
    def __init__(self):
        self.history = None
        self.list_changes = set()
        self.running = False
        self.mode = ""
        self.total_pages = 0
        self.pages_done = 0
        self.decks_found = 0
        self.decks_new = 0
        self.decks_updated = 0
        self.decks_skipped = 0
        self.decks_failed = 0
        self.cards_total = 0
        self.total_details = 0
        self.details_done = 0
        self.details_failed = 0
        self.details_quarantined = 0
        self.details_pending = 0
        self.message = "就緒"
        self.start_time = None
        self.failed_pages = []
        self.failed_ids = []
        self._lock = threading.Lock()

    def reset(self, mode, total_pages, total_details=0):
        with self._lock:
            self.list_changes.clear()
            self.running = True
            self.mode = mode
            self.total_pages = total_pages
            self.pages_done = 0
            self.decks_found = 0
            self.decks_new = 0
            self.decks_updated = 0
            self.decks_skipped = 0
            self.decks_failed = 0
            self.cards_total = 0
            self.total_details = total_details
            self.details_done = 0
            self.details_failed = 0
            self.details_quarantined = 0
            self.details_pending = 0
            self.message = "啟動中..."
            self.start_time = time.time()
            self.failed_pages = []
            self.failed_ids = []

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self, k):
                    setattr(self, k, v)

    def increment(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self, k):
                    setattr(self, k, getattr(self, k) + v)

    def add_failed_page(self, page_label, ids=()):
        with self._lock:
            self.failed_pages.append(page_label)
            self.failed_ids.extend(ids)

    def finish(self, message=None):
        with self._lock:
            self.running = False
            elapsed = ""
            if self.start_time:
                sec = int(time.time() - self.start_time)
                elapsed = f"{sec // 60}分{sec % 60}秒"
            self.message = message or f"更新完成（耗時 {elapsed}）"

    def to_dict(self):
        with self._lock:
            elapsed = ""
            if self.start_time:
                sec = int(time.time() - self.start_time)
                elapsed = f"{sec // 60}分{sec % 60}秒"
            details_processed = self.details_done + self.details_failed + self.details_quarantined
            total_units = self.total_pages + self.total_details
            done_units = self.pages_done + details_processed
            if total_units > 0:
                progress = min(100.0, round(done_units / total_units * 100, 1))
            else:
                progress = 100.0 if not self.running else 0.0
            return {
                "running": self.running,
                "mode": self.mode,
                "total_pages": self.total_pages,
                "pages_done": self.pages_done,
                "decks_found": self.decks_found,
                "decks_new": self.decks_new,
                "decks_updated": self.decks_updated,
                "decks_skipped": self.decks_skipped,
                "decks_failed": self.decks_failed,
                "cards_total": self.cards_total,
                "total_details": self.total_details,
                "details_done": self.details_done,
                "details_failed": self.details_failed,
                "details_quarantined": self.details_quarantined,
                "details_pending": self.details_pending,
                "failed_pages": list(self.failed_pages),
                "failed_ids": list(self.failed_ids),
                "message": self.message,
                "elapsed": elapsed,
                "progress": progress,
            }


update_state = UpdateState()


# ── 輔助函數 ──
def _has_populated_card_list(value):
    if not value:
        return False
    try:
        cards = json.loads(value) if isinstance(value, str) else value
    except Exception:
        return False
    return isinstance(cards, list) and len(cards) > 0


# ── 列表頁解析 ──
def _deck_date(value):
    """Only calendar dates belong in the VARCHAR sort key (not e.g. 名次 8)."""
    match = re.fullmatch(r'(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?',
                         str(value or '').strip())
    if match:
        try:
            return date(int(match[1]), int(match[3]), int(match[4])).isoformat()
        except ValueError:
            pass
    return ''


def _repair_dates():
    # PostgreSQL DESC puts NULL first. Clean legacy keys, including rows no longer
    # on the first pages, without touching either freshness clock or card data.
    with ledger.connection(write=True) as conn:
        cur = conn.cursor()
        cur.execute(r"""SELECT id,deck_date FROM imported_decks WHERE deck_date IS NULL OR
            (deck_date <> '' AND (deck_date !~ '^\d{4}-\d{2}-\d{2}$'
                                  OR NOT pg_input_is_valid(deck_date,'date')))""")
        rows = cur.fetchall()
        if rows:
            cur.execute('''UPDATE imported_decks d SET deck_date=x.fixed
                FROM unnest(%s::integer[],%s::text[],%s::text[]) x(id,old,fixed)
                WHERE d.id=x.id AND d.deck_date IS NOT DISTINCT FROM x.old''',
                ([r['id'] for r in rows], [r['deck_date'] for r in rows],
                 [_deck_date(r['deck_date']) for r in rows]))
            return cur.rowcount
        return 0


def parse_deck_articles(html_content):
    """解析 ptcgtw.shop 列表頁（/DJ、/DE 共用結構）。"""
    decks = []
    soup = html_content if hasattr(html_content, 'find_all') else BeautifulSoup(html_content, 'html.parser')

    for article in soup.find_all('article', class_='deck-card'):
        try:
            img_wrap = article.find('div', class_='deck-image-wrap')
            if not img_wrap:
                continue
            code = (img_wrap.get('data-ptcgtw') or '').strip()
            if not code:
                continue

            images = []
            try:
                images = json.loads(img_wrap.get('data-images') or '[]')
            except (TypeError, ValueError):
                pass
            images = [s for s in images if isinstance(s, str) and s] if isinstance(images, list) else []
            img = img_wrap.find('img', src=True)
            if not images and img and img['src']:
                images = [img['src']]
            image_url = images[0] if images else ""

            body = article.find('div', class_='deck-body')
            if not body:
                continue

            deck_date = next((d for el in body.select('.deck-meta time, .deck-meta span, .deck-date')
                              if (d := _deck_date(el.get('datetime') or el.get_text(strip=True)))), '')

            title_el = body.find('h2', class_='deck-title')
            title = title_el.get_text(strip=True) if title_el else ""
            source_url = ""
            if title_el:
                a = title_el.find('a', href=True)
                if a:
                    source_url = a.get('href', '')

            name_el = body.find('p', class_='deck-name')
            deck_name = name_el.get_text(strip=True) if name_el else ""

            event_el = body.find('p', class_='deck-event')
            event_name = event_el.get_text(strip=True) if event_el else ""

            content_el = body.find('p', class_='deck-content')
            report_text = content_el.get_text(strip=True) if content_el else ""

            tags = []
            tags_div = article.find('div', class_='deck-tags')
            if tags_div:
                tags = [a.get_text(strip=True) for a in tags_div.find_all('a')]

            decks.append({
                "code": code,
                "date": deck_date,
                "title": title,
                "source_url": source_url,
                "deck_name": deck_name,
                "event_name": event_name,
                "report_text": report_text,
                "images": images,
                "image_url": image_url,
                "tags": tags,
            })
        except Exception:
            continue

    return sorted(decks, key=lambda deck: deck['date'], reverse=True)


def _read_list(path, page):
    if type(page) is not int or page < 1:
        raise ValueError('Invalid list page')
    mode = SOURCE_BY_PATH[path].upper()
    url = f'{BASE_URL}/{path}'
    if page != 1:
        url += f'?path={path}&mode={mode}&page={page}'
    resp = _fetch_with_retry('GET', url)
    if resp is None:
        raise RuntimeError(f'Unavailable list: {path}#{page}')
    soup = BeautifulSoup(resp.text if isinstance(resp.text, (str, bytes)) else '', 'html.parser')
    rows = parse_deck_articles(soup)
    if not rows:
        raise ValueError(f'Empty list: {path}#{page}')
    articles = soup.select('article.deck-card')
    for article in articles:
        sources = set(article.get('class', ())) & {'deck-source-jp', 'deck-source-en'}
        if sources and sources != {'deck-source-' + SOURCE_BY_PATH[path]}:
            raise ValueError(f'Wrong region: {path}#{page}')
    # The same pager appears twice. Never infer a boundary from tags, search
    # links, unrelated source URLs, or a redirect/clamp back to page 1.
    numbers = set()
    for nav in soup.select('.deck-pagination'):
        current = nav.select_one('.current')
        if current:
            if current.get_text(strip=True) != str(page):
                raise ValueError(f'Wrong page: {path}#{page}')
            numbers.add(page)
        for link in nav.select('a[href]'):
            query = parse_qs(urlsplit(link['href']).query)
            if ('search' in query or query.get('path', [path]) != [path]
                    or query.get('mode', [mode]) != [mode]):
                continue
            num = query.get('page', [''])[0]
            if num.isdecimal() and 0 < int(num) < 2147483647:
                numbers.add(int(num))
    last = max(numbers, default=0)
    count = soup.select_one('.deck-count')
    count = re.search(r'([0-9,]+)\s*筆', count.get_text(strip=True)) if count else None
    total = int(count[1].replace(',', '')) if count else None
    skipped = max(0, len(articles) - len(rows))
    if total is not None and (page == 1 or page < last):
        per_page = len(articles) or len(rows)
        implied = (total + per_page - 1) // per_page
        if total < per_page or (last and last != implied):
            # Keep usable rows, but never record an incomplete page as walked.
            skipped = max(skipped, 1)
        else:
            last = implied
    elif total is not None and last == page and (total - len(articles)) % (page - 1):
        skipped = max(skipped, 1)
    if last and last < page:
        raise ValueError(f'Invalid pagination: {path}#{page}')
    return rows, last, total, skipped


def _record_source_bounds(source_path, *, pages=None, per_page=None, last_page_count=None, total=None, error=None):
    conn = None
    try:
        conn = database.get_db_connection()
        if not conn or not _db.has_table(conn, 'shop_source_bounds'):
            return
        cur = conn.cursor()
        if error is None:
            cur.execute(
                """
                INSERT INTO shop_source_bounds
                    (source_path, known_pages, per_page, last_page_count, known_total,
                     probe_status, last_verified_at, last_checked_at, last_error)
                VALUES (%s, %s, %s, %s, %s, 'verified', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL)
                ON CONFLICT (source_path) DO UPDATE SET
                    known_pages = COALESCE(EXCLUDED.known_pages, shop_source_bounds.known_pages),
                    per_page = COALESCE(EXCLUDED.per_page, shop_source_bounds.per_page),
                    last_page_count = COALESCE(EXCLUDED.last_page_count, shop_source_bounds.last_page_count),
                    known_total = COALESCE(EXCLUDED.known_total, shop_source_bounds.known_total),
                    probe_status = 'verified',
                    last_verified_at = CURRENT_TIMESTAMP,
                    last_checked_at = CURRENT_TIMESTAMP,
                    last_error = NULL
                """,
                (source_path, pages, per_page, last_page_count, total),
            )
        else:
            cur.execute(
                """
                INSERT INTO shop_source_bounds
                    (source_path, probe_status, last_checked_at, last_error)
                VALUES (%s, 'unknown', CURRENT_TIMESTAMP, %s)
                ON CONFLICT (source_path) DO UPDATE SET
                    probe_status = 'unknown',
                    last_checked_at = CURRENT_TIMESTAMP,
                    last_error = EXCLUDED.last_error
                """,
                (source_path, str(error)[:500]),
            )
        conn.commit()
    except Exception:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn:
            conn.close()


def get_source_bounds(source_path):
    """讀取上次核實的來源邊界與目前探測狀態（verified / unknown）。"""
    conn = None
    try:
        conn = database.get_db_connection()
        if not conn or not _db.has_table(conn, 'shop_source_bounds'):
            return None
        row = _db.one(conn, "SELECT * FROM shop_source_bounds WHERE source_path = %s", source_path)
        return dict(row) if row else None
    except Exception:
        return None
    finally:
        if conn:
            conn.close()


def count_source_decks(source_path):
    """Verify the advertised last page, never walk past it looking for an empty page."""
    try:
        first, pages, advertised, skipped = _read_list(source_path, 1)
        if skipped or not pages:
            raise RuntimeError(f'Unverified list boundary: {source_path}')
        last = first
        if pages > 1:
            last, end, final_count, skipped = _read_list(source_path, pages)
            if (skipped or end != pages or len(last) > len(first)
                    or {r['code'] for r in last} == {r['code'] for r in first}
                    or (final_count and advertised and final_count != advertised)):
                raise RuntimeError(f'Unverified last page: {source_path}')
        exact = len(first) * (pages - 1) + len(last)
        if advertised and exact != advertised:
            raise RuntimeError(f'Inconsistent deck total: {source_path}')
        counts = dict(pages=pages, per_page=len(first), last_page_count=len(last), total=exact)
        _record_source_bounds(source_path, **counts)
        return dict(counts, probe_status='verified')
    except Exception as exc:
        _record_source_bounds(source_path, error=str(exc))
        raise


def detect_total_pages(source_path):
    return count_source_decks(source_path)['pages']


# ── 列表頁 UPSERT（輕量，絕不覆寫詳情時間） ──
def upsert_deck_from_list(cursor, deck_info, source):
    """列表欄位 UPSERT，回傳 {id, inserted}；區分 list_updated_at 與詳情 updated_at。"""
    normalized_source = _source_for_path(source)
    has_list_ts = (
        hasattr(cursor, 'connection')
        and isinstance(getattr(cursor.connection, 'server_version', None), int)
        and 'list_updated_at' in _db.columns(cursor.connection, 'imported_decks')
    )
    params = (
        deck_info["code"],
        deck_info.get("title") or deck_info["code"],
        _deck_date(deck_info.get("date")),
        deck_info.get("title") or deck_info["code"],
        deck_info.get("image_url") or deck_info.get("image") or "",
        json.dumps(deck_info.get("tags") or [], ensure_ascii=False),
        normalized_source,
        deck_info.get("source_url") or "",
        deck_info.get("deck_name") or "",
        deck_info.get("event_name") or "",
        deck_info.get("report_text") or "",
        json.dumps(deck_info.get("images") or [], ensure_ascii=False),
    )
    if has_list_ts:
        cursor.execute("""
            INSERT INTO imported_decks
                (deck_code, name, deck_date, title, image_url, tags, source,
                 source_url, deck_name, event_name, report_text, images_json, list_updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, (now() AT TIME ZONE 'UTC'))
            ON CONFLICT (deck_code) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), imported_decks.name),
                deck_date = CASE WHEN imported_decks.deck_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                                  AND pg_input_is_valid(imported_decks.deck_date,'date')
                            THEN GREATEST(EXCLUDED.deck_date, imported_decks.deck_date)
                            ELSE EXCLUDED.deck_date END,
                title = COALESCE(NULLIF(EXCLUDED.title, ''), imported_decks.title),
                image_url = COALESCE(NULLIF(EXCLUDED.image_url, ''), imported_decks.image_url),
                tags = EXCLUDED.tags,
                source = COALESCE(NULLIF(imported_decks.source, ''), EXCLUDED.source),
                source_url = COALESCE(NULLIF(EXCLUDED.source_url, ''), imported_decks.source_url),
                deck_name = COALESCE(NULLIF(EXCLUDED.deck_name, ''), imported_decks.deck_name),
                event_name = COALESCE(NULLIF(EXCLUDED.event_name, ''), imported_decks.event_name),
                report_text = COALESCE(NULLIF(EXCLUDED.report_text, ''), imported_decks.report_text),
                images_json = EXCLUDED.images_json,
                list_updated_at = (now() AT TIME ZONE 'UTC')
            RETURNING id, (xmax=0) AS inserted
        """, params)
    else:
        cursor.execute("""
            INSERT INTO imported_decks
                (deck_code, name, deck_date, title, image_url, tags, source,
                 source_url, deck_name, event_name, report_text, images_json)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (deck_code) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), imported_decks.name),
                deck_date = COALESCE(NULLIF(EXCLUDED.deck_date, ''), imported_decks.deck_date),
                title = COALESCE(NULLIF(EXCLUDED.title, ''), imported_decks.title),
                image_url = COALESCE(NULLIF(EXCLUDED.image_url, ''), imported_decks.image_url),
                tags = EXCLUDED.tags,
                source = COALESCE(NULLIF(imported_decks.source, ''), EXCLUDED.source),
                source_url = COALESCE(NULLIF(EXCLUDED.source_url, ''), imported_decks.source_url),
                deck_name = COALESCE(NULLIF(EXCLUDED.deck_name, ''), imported_decks.deck_name),
                event_name = COALESCE(NULLIF(EXCLUDED.event_name, ''), imported_decks.event_name),
                report_text = COALESCE(NULLIF(EXCLUDED.report_text, ''), imported_decks.report_text),
                images_json = EXCLUDED.images_json
            RETURNING id, (xmax=0) AS inserted
        """, params)
    return cursor.fetchone()


def _enqueue_detail_codes(cursor, codes, source='jp'):
    if not codes or not _db.has_table(cursor.connection, 'shop_detail_queue'):
        return
    # Seeing a deck again must not reset its age, failure state or retry clock.
    cursor.execute('''INSERT INTO shop_detail_queue (deck_code,source)
        SELECT deck_code,COALESCE(NULLIF(source,''),%s) FROM imported_decks
        WHERE deck_code=ANY(%s) ORDER BY deck_code
        ON CONFLICT(deck_code) DO UPDATE SET source=excluded.source
        WHERE shop_detail_queue.source<>excluded.source''', (_source_for_path(source), sorted(set(codes))))


def _quarantine_detail(deck_code, raw_payload, reason, *, capture_seq, state_name='quarantined'):
    """Use the same parent -> queue lock order and generation fence as publication."""
    with ledger.connection(write=True) as conn:
        if not _is_pg_009(conn):
            return state_name
        cur = conn.cursor()
        raw_text = json.dumps(raw_payload, ensure_ascii=False, default=str) if raw_payload is not None else None
        err = str(reason or 'Invalid deck detail').replace('\x00', '')[:1000]
        cur.execute("""UPDATE imported_decks SET raw_detail_json=COALESCE(%s,raw_detail_json),
                    detail_status=%s,detail_error=%s
                    WHERE deck_code=%s AND detail_generation<%s RETURNING source""",
                    (raw_text, state_name, err, deck_code, capture_seq))
        row = cur.fetchone()
        if not row:
            if _db.one(conn, 'SELECT id FROM imported_decks WHERE deck_code=%s', deck_code):
                return 'stale'
            # A direct, failed detail request is not evidence of a list row.
            return 'failed'
        cur.execute("""INSERT INTO shop_detail_queue AS q
                (deck_code,source,state,attempts,last_error,raw_payload,retry_at)
            VALUES (%s,%s,%s,1,%s,%s,CURRENT_TIMESTAMP + interval '1 hour')
            ON CONFLICT (deck_code) DO UPDATE SET
                source=excluded.source,state=excluded.state,attempts=q.attempts+1,
                last_error=excluded.last_error,raw_payload=COALESCE(excluded.raw_payload,q.raw_payload),
                updated_at=CURRENT_TIMESTAMP,
                retry_at=CURRENT_TIMESTAMP + interval '1 hour' * power(2, LEAST(q.attempts, 5))""",
            (deck_code, row['source'] or 'jp', state_name, err, raw_text))
    return state_name


def crawl_list_page(source_path, page_num, code_collector=None, *, state=None):
    state = state or update_state
    label = f'{source_path}#{page_num}'
    normalized_source = _source_for_path(source_path)
    retry_source = 'shop:page'
    if state.mode == 'history':
        retry_source = PAGE_RETRY if state.history else 'shop:home'
    decks = {}
    skipped = 0
    accepted, failed = {}, {}
    try:
        jobs.checkpoint()
        rows, last, _, skipped = _read_list(source_path, page_num)
        if state.history and not last:
            skipped = max(skipped, 1)
        # A page can have multiple entries for the same provider code.
        for item in rows:
            if item.get('code'):
                decks.setdefault(item['code'], item)
        if not decks:
            raise ValueError(f'Empty or unavailable list: {label}')
        with ledger.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("""SELECT d.deck_code,i.content_hash,d.deck_date FROM imported_decks d
                LEFT JOIN crawler_items i ON i.item_id=d.deck_code AND i.source='shop' AND i.set_code=%s
                WHERE d.deck_code=ANY(%s)""", (label, list(decks)))
            previous = {r['deck_code']: r for r in cur.fetchall()}
            for code in sorted(decks):
                try:
                    with _db.savepoint(conn):
                        old = previous.get(code, {})
                        incoming = _deck_date(decks[code].get('date'))
                        # A code can recur on older pages with an earlier event.
                        if ((incoming and _deck_date(old.get('deck_date')) > incoming)
                                or (old.get('content_hash') == ledger.digest(decks[code])
                                    and (not incoming or old.get('deck_date') == incoming))):
                            inserted = None  # verified, not an UPDATE
                        else:
                            row = upsert_deck_from_list(cur, decks[code], normalized_source)
                            inserted = bool(row['inserted'])
                        ledger.confirmed(cur, 'shop', label, code, decks[code])
                    accepted[code] = inserted
                except Exception as exc:
                    ledger.retry(cur, 'shop', label, code, exc)
                    failed[code] = str(exc)
            if state.mode == 'history':
                _enqueue_detail_codes(cur, _collect_detail_codes(cur, accepted), normalized_source)
            if failed or skipped:
                ledger.retry(cur, retry_source, source_path, page_num, ','.join(failed) or 'Unparsed article')
            else:
                cur.execute("DELETE FROM crawler_retries WHERE source=%s AND scope=%s AND item_id=%s",
                            (retry_source, source_path, str(page_num)))
                if state.history:
                    state.history.checkpoint(cur, source_path, page_num, last, list(accepted))
        if state.history and not failed and not skipped:
            state.history.committed(source_path, page_num, last, accepted)
    except jobs.Fenced:
        raise
    except Exception as exc:
        accepted.clear()
        failed = dict.fromkeys(decks, str(exc))
        ledger.failures('shop', label, failed)
        ledger.failures(retry_source, source_path, {page_num: exc})
        state.update(message=str(exc))
    if failed or skipped or not decks:
        state.add_failed_page(label, failed)
    if code_collector is not None:
        seen = set(code_collector)
        for code in accepted:
            if code not in seen:
                code_collector.append(code)
                seen.add(code)
    inserted = sum(v is True for v in accepted.values())
    updated_existing = sum(v is False for v in accepted.values())
    with state._lock:
        state.list_changes.update(code for code, change in accepted.items() if change is not None)
    errors = len(failed) + skipped or int(not decks)
    state.increment(
        pages_done=1,
        decks_found=len(accepted),
        decks_new=inserted,
        decks_updated=updated_existing,
        decks_failed=errors,
    )
    return len(decks), inserted, errors


# ── 詳情 API（驗證、隔離與條件寫入） ──
def fetch_deck_from_api(deck_code):
    """從 ptcgtw 詳情 API 取得牌組卡片列表。"""
    resp = _fetch_with_retry('POST', DETAIL_API_URL, payload={'code': deck_code})
    if resp is None:
        return None
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get('success') is True:
            return data.get('deck', [])
    except ValueError:
        pass
    return None


def validate_raw_deck_detail(deck_cards_api):
    """取鎖前嚴格驗證詳情回應：非空 list、合法數值 variant_id、正整數張數、合併重複項。"""
    if not isinstance(deck_cards_api, list) or not deck_cards_api:
        raise ValueError('Empty or non-list deck detail')
    aggregated = {}
    for idx, card in enumerate(deck_cards_api):
        if not isinstance(card, dict):
            raise ValueError(f'Malformed card entry at index {idx}')
        raw_vid = card.get('variant_id')
        vid = normalized_id(raw_vid)
        if vid is None:
            raise ValueError(f'Invalid variant_id: {raw_vid!r}')
        quantities = {strict_positive_count(card[k]) for k in ('張數', '張数', 'c', 'count')
                      if card.get(k) is not None}
        if len(quantities) != 1:
            raise ValueError(f'Missing or inconsistent quantity for variant {vid}')
        qty = quantities.pop()
        aggregated[vid] = aggregated.get(vid, 0) + qty
        if aggregated[vid] > 60:
            raise ValueError(f'Excessive quantity for variant {vid}')
    total_qty = sum(aggregated.values())
    if total_qty <= 0 or total_qty > 60:
        raise ValueError(f'Invalid total deck quantity: {total_qty}')
    return [{'variant_id': vid, '張數': qty} for vid, qty in sorted(aggregated.items())], total_qty


def _provider_cards(raw):
    """DJ and DE already include the single-card fields in each deck line."""
    cards = {}
    for line in raw:
        vid = normalized_id(line['variant_id'])
        code = str(line.get('set_code') or line.get('set_name') or '').strip()
        number = str(line.get('set_no') or '').strip()
        if not ((code and number) or line.get('name_tw') or line.get('name_jp')):
            continue
        if vid in cards:
            previous = cards[vid]
            if make_jp_pivot_key(previous['set_code'], previous['set_no']) != make_jp_pivot_key(code, number):
                raise ValueError(f'Conflicting printing for variant {vid}')
        cards[vid] = dict(line, set_code=code, set_no=number)
    return cards


def _matches_printing(resolved, evidence):
    """A name/skill candidate must never substitute for a different printing."""
    if not evidence:
        return True
    key = make_jp_pivot_key(evidence.get('set_code') or evidence.get('set_name'), evidence.get('set_no'))
    if not key:
        return resolved.get('source') not in ('energy_name', 'exact_name', 'name_skill_fallback')
    row = resolved.get('card_row') or {}
    return key == make_jp_pivot_key(row.get('set_code'), row.get('set_number'))


def _retry_payload(deck_code):
    # Retry local matching without another HTTP roundtrip. Periodically refresh
    # the provider evidence too, in case an upstream correction was made.
    with ledger.connection() as conn:
        row = _db.one(conn, """SELECT raw_payload FROM shop_detail_queue
            WHERE deck_code=%s AND state='quarantined' AND last_error LIKE 'Unmatched variants%%'
              AND (attempts=0 OR mod(attempts,4)<>0)""", deck_code)
    if row and row['raw_payload']:
        try:
            return json.loads(row['raw_payload'])
        except ValueError:
            pass


def _published_size(raw):
    try:
        return sum(strict_positive_count(c['c']) for c in json.loads(raw))
    except (KeyError, ValueError, TypeError):
        return 0


def deck_needs_detail_refresh(cursor, deck_id):
    """增量策略：卡片資料缺失（card_list 空）或超過 DETAIL_REFRESH_DAYS 天未更新詳情。"""
    has_detail_ts = (
        hasattr(cursor, 'connection')
        and isinstance(getattr(cursor.connection, 'server_version', None), int)
        and 'detail_updated_at' in _db.columns(cursor.connection, 'imported_decks')
    )
    if has_detail_ts:
        cursor.execute(
            "SELECT card_list, COALESCE(detail_updated_at, updated_at) AS detail_ts FROM imported_decks WHERE id = %s",
            (deck_id,),
        )
    else:
        cursor.execute(
            "SELECT card_list, updated_at AS detail_ts FROM imported_decks WHERE id = %s",
            (deck_id,),
        )
    row = cursor.fetchone()
    if not row:
        return True
    if not _has_populated_card_list(row.get('card_list')):
        return True
    detail_ts = row.get('detail_ts')
    if detail_ts is None:
        return True
    cursor.execute("SELECT CURRENT_TIMESTAMP - %s > %s * interval '1 day' AS stale",
                   (detail_ts, int(DETAIL_REFRESH_DAYS)))
    return bool(cursor.fetchone()['stale'])


def process_deck_detail(deck_code, *, state=None, fetch_seq=None):
    """抓取一份牌組詳情、取鎖前驗證，並以 detail_generation 條件原子寫入。
    回傳 'new' | 'stale' | 'quarantined' | 'failed'。
    """
    retry = state is not None and state.running
    state = state or update_state
    capture_seq = int(fetch_seq) if fetch_seq is not None else time.time_ns()
    jobs.checkpoint()
    deck_cards_api = None

    def reject(reason, kind='quarantined'):
        outcome = _quarantine_detail(deck_code, deck_cards_api, reason, capture_seq=capture_seq, state_name=kind)
        if outcome != 'stale':
            state.increment(**{'details_' + outcome: 1})
            state.update(message=f'詳情 {outcome}：{deck_code} ({reason})')
        return outcome

    if retry:
        deck_cards_api = _retry_payload(deck_code)
    if deck_cards_api is None:
        try:
            deck_cards_api = fetch_deck_from_api(deck_code)
        except jobs.Fenced:
            raise
        except Exception as exc:
            return reject(f'Detail fetch error: {type(exc).__name__}', 'failed')
    if not deck_cards_api:
        return reject('Empty or unavailable API response', 'failed')

    try:
        validated_cards, total = validate_raw_deck_detail(deck_cards_api)
        prefetched = _provider_cards(deck_cards_api)
    except ValueError as exc:
        return reject(exc)

    # A brand-new catalog cannot resolve even one local FK. Keep the *real*
    # supplier response for later, without making 20–60 fruitless requests.
    with ledger.connection() as snapshot:
        empty_catalogue = (isinstance(getattr(snapshot, 'server_version', None), int)
                           and not _db.one(snapshot, "SELECT 1 FROM cards WHERE replaced_by IS NULL LIMIT 1"))
    if empty_catalogue:
        return reject(f'Unmatched variants ({len(validated_cards)}): empty catalogue')
    missing = [c['variant_id'] for c in validated_cards if c['variant_id'] not in prefetched]
    if missing:
        try:
            for vid, info in prefetch_variants(missing).items():
                if info and normalized_id(info.get('variant_id', vid)) == vid:
                    prefetched[vid] = info
        except jobs.Fenced:
            raise
        except Exception as exc:
            return reject(f'Variant fetch error: {type(exc).__name__}', 'failed')
    for attempt in range(1, 4):
        jobs.checkpoint()
        conn = database.get_db_connection()
        if not conn:
            state.increment(details_failed=1)
            return 'failed'
        try:
            pg009 = _is_pg_009(conn)
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO imported_decks (deck_code,deck_date) VALUES (%s,'') ON CONFLICT (deck_code) DO NOTHING",
                (deck_code,),
            )
            if pg009:
                cursor.execute(
                    "SELECT id, detail_generation, card_list FROM imported_decks WHERE deck_code = %s FOR UPDATE",
                    (deck_code,),
                )
            else:
                cursor.execute("SELECT id FROM imported_decks WHERE deck_code = %s FOR UPDATE", (deck_code,))
            row = cursor.fetchone()
            if not row:
                conn.rollback()
                state.increment(details_failed=1)
                return 'failed'
            deck_id = row['id']

            if pg009 and int(row.get('detail_generation') or 0) >= capture_seq:
                conn.rollback()
                return 'stale'
            if pg009 and total < _published_size(row['card_list']):
                conn.rollback()
                return reject(f'Truncated deck ({total} cards)')

            # Resolve & validate full coverage BEFORE deleting existing good deck_cards / search_index.
            resolved_items = []
            names = {}
            unmatched = 0
            for item in validated_cards:
                vid = item['variant_id']
                qty = item['張數']
                resolved = resolve_variant(cursor, vid, prefetched=prefetched, write_mapping=True)
                local_id = resolved.get('local_card_id') if isinstance(resolved, dict) else None
                if not local_id or not _matches_printing(resolved, prefetched.get(vid)):
                    unmatched += 1
                    continue
                card_name = ((resolved.get('card_row') or {}).get('name')) if isinstance(resolved, dict) else None
                if card_name:
                    names[vid] = card_name
                resolved_items.append((vid, local_id, qty))

            if unmatched or not resolved_items:
                conn.rollback()
                conn.close()
                conn = None
                return reject(f'Unmatched variants ({unmatched}) or empty resolved set')

            cursor.execute("DELETE FROM deck_cards WHERE deck_id = %s", (deck_id,))
            cursor.execute("DELETE FROM deck_search_index WHERE deck_id = %s", (deck_id,))

            card_list = []
            index_rows = []
            for vid, local_id, qty in resolved_items:
                card_list.append({"id": vid, "c": qty})
                cursor.execute(
                    "INSERT INTO deck_cards (deck_id, local_card_id, quantity) VALUES (%s, %s, %s)",
                    (deck_id, local_id, qty),
                )
                if vid in names:
                    index_rows.append((deck_id, names[vid], qty))
                    continue
                cursor.execute(
                    "SELECT local_card_id FROM id_mapping WHERE external_variant_id = %s", (vid,)
                )
                mr = cursor.fetchone()
                if not mr or not mr.get('local_card_id'):
                    continue
                cursor.execute("SELECT name FROM cards WHERE card_id = %s", (mr['local_card_id'],))
                cr = cursor.fetchone()
                if cr and cr.get('name'):
                    index_rows.append((deck_id, cr['name'], qty))
            write_search_index_rows(cursor, index_rows)

            card_list_json = json.dumps(card_list, ensure_ascii=False)
            if pg009:
                raw_json = json.dumps(deck_cards_api, ensure_ascii=False, default=str)
                cursor.execute(
                    """
                    UPDATE imported_decks
                    SET card_list = %s,
                        raw_detail_json = %s,
                        detail_status = 'published',
                        detail_error = NULL,
                        detail_generation = %s,
                        detail_updated_at = (now() AT TIME ZONE 'UTC'),
                        updated_at = (now() AT TIME ZONE 'UTC')
                    WHERE id = %s
                    """,
                    (card_list_json, raw_json, capture_seq, deck_id),
                )
                cursor.execute("DELETE FROM shop_detail_queue WHERE deck_code = %s", (deck_code,))
            else:
                cursor.execute(
                    "UPDATE imported_decks SET card_list = %s, updated_at = (now() AT TIME ZONE 'UTC') WHERE id = %s",
                    (card_list_json, deck_id),
                )
            conn.commit()
            state.increment(details_done=1, cards_total=len(card_list))
            return 'new'
        except jobs.Fenced:
            raise
        except Exception as e:
            if conn:
                conn.rollback()
            if getattr(e, 'pgcode', None) in ('40P01', '40001') and attempt < 3:
                print(f"[DeckUpdater] deadlock for {deck_code}, retry {attempt}", flush=True)
                time.sleep(attempt * 1.5)
                continue
            return reject(f'Detail DB error: {type(e).__name__}', 'failed')
        finally:
            if conn:
                conn.close()

    state.increment(details_failed=1)
    return 'failed'


def resolve_and_write_deck_cards(cursor, deck_id, deck_cards_api, *, resolved_names=None, prefetched=None):
    """解析 ptcgtw 卡片列表，透過 Hub / id_mapping 查 local_card_id，寫入 deck_cards。"""
    validated_cards, _ = validate_raw_deck_detail(deck_cards_api)
    card_list = []
    matched = 0
    unmatched = 0
    for card in validated_cards:
        vid = card['variant_id']
        qty = card['張數']
        card_list.append({"id": vid, "c": qty})
        resolved = resolve_variant(cursor, vid, prefetched=prefetched, write_mapping=True)
        local_id = resolved.get("local_card_id")

        if local_id:
            name = (resolved.get('card_row') or {}).get('name')
            if resolved_names is not None and name:
                resolved_names[vid] = name
            cursor.execute(
                "INSERT INTO deck_cards (deck_id, local_card_id, quantity) VALUES (%s, %s, %s)",
                (deck_id, local_id, qty)
            )
            matched += 1
        else:
            unmatched += 1
    return card_list, matched, unmatched


# ── 更新執行（背景執行緒） ──
def _collect_detail_codes(cursor, codes):
    codes = sorted(set(codes))
    if not codes:
        return []
    if _is_pg_009(cursor.connection):
        cursor.execute("""SELECT deck_code,card_list,
            COALESCE(detail_updated_at,updated_at) IS NULL OR
            COALESCE(detail_updated_at,updated_at)<CURRENT_TIMESTAMP - %s * interval '1 day' AS stale
            FROM imported_decks WHERE deck_code=ANY(%s) ORDER BY deck_code""", (int(DETAIL_REFRESH_DAYS), codes))
        rows = cursor.fetchall()
        if len(rows) != len(codes):
            raise RuntimeError('Missing committed list rows')
        return [r['deck_code'] for r in rows if r['stale'] or not _has_populated_card_list(r['card_list'])]
    needed = []
    for code in codes:
        cursor.execute('SELECT id FROM imported_decks WHERE deck_code = %s', (code,))
        row = cursor.fetchone()
        if not row:
            raise RuntimeError(f'Missing committed deck: {code}')
        if deck_needs_detail_refresh(cursor, row['id']):
            needed.append(code)
    return needed


# A known mapping miss cannot be resolved by retrying against an empty catalog.
_DUE = """(q.retry_at IS NULL OR q.retry_at<=CURRENT_TIMESTAMP)
    AND NOT (q.state='quarantined' AND COALESCE(q.last_error,'') LIKE 'Unmatched variants%%'
             AND NOT EXISTS (SELECT 1 FROM cards WHERE replaced_by IS NULL))"""


def _execute(pages, worker_count, state, explicit_codes=None):
    collector = set()
    failed = inserted = updated = unchanged = quarantined = 0
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = {}
        for path, page in pages:
            page_codes = []
            futures[jobs.submit(pool, crawl_list_page, path, page, page_codes, state=state)] = (path, page_codes)
        for future in as_completed(futures):
            path, page_codes = futures[future]
            try:
                found, new, errors = future.result()
            except jobs.Fenced:
                raise
            except Exception:
                failed += 1
            else:
                failed += errors or int(not found or found != len(page_codes))
                inserted += new
                collector.update(page_codes)
    # Count each distinct deck code once; updated reflects actual existing rows updated.
    updated = max(0, len(state.list_changes) - inserted)
    unchanged = max(0, len(collector) - inserted - updated)
    state.update(decks_found=len(collector))
    codes = sorted(set(explicit_codes or []))
    pending = 0
    if collector:
        conn = database.get_db_connection()
        try:
            cur = conn.cursor()
            needed = _collect_detail_codes(cur, collector)
            skipped = len(collector) - len(needed)
            state.update(decks_skipped=skipped)
            unchanged += skipped
            # Persist ALL needing detail refresh into shop_detail_queue before applying batch cap!
            if needed and _db.has_table(conn, 'shop_detail_queue'):
                _enqueue_detail_codes(cur, needed)
                cur.execute(f'''SELECT deck_code FROM shop_detail_queue q WHERE deck_code=ANY(%s)
                    AND {_DUE} ORDER BY q.updated_at,deck_code''', (needed,))
                due = [r['deck_code'] for r in cur.fetchall()]
                pending = len(needed) - len(due)
                needed = due
                conn.commit()
            codes = needed
        except jobs.Fenced:
            raise
        except Exception:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            failed += len(collector)
        finally:
            if conn:
                conn.close()
        pending += max(0, len(codes) - DETAIL_FETCH_CAP)
        codes = codes[:DETAIL_FETCH_CAP]
    elif pages and not failed:
        failed = 1
    state.update(total_details=len(codes) + pending, details_pending=pending)
    done, stale, quarantined, errors = _process_details(codes, worker_count, state)
    updated += done
    unchanged += stale
    failed += errors
    return jobs.result(
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        quarantined=quarantined,
        failed=failed,
        pending=pending,
        message=f'新增 {inserted}，更新 {updated}，隔離 {quarantined}，失敗 {failed}，待處理 {pending}',
    )


def _process_details(codes, worker_count, state):
    updated = unchanged = quarantined = failed = 0
    if codes:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            started = time.time_ns()
            futures = {jobs.submit(pool, process_deck_detail, code, state=state): code for code in codes}
            for future in as_completed(futures):
                try:
                    outcome = future.result()
                except jobs.Fenced:
                    raise
                except Exception as exc:
                    # Even an unexpected worker error must move the item out of
                    # the head of the due queue. Never overwrite a newer result.
                    outcome = _quarantine_detail(futures[future], None, f'Worker: {type(exc).__name__}',
                                                 capture_seq=started, state_name='failed')
                    if outcome != 'stale':
                        state.increment(details_failed=1)
                if outcome == 'new':
                    updated += 1
                elif outcome == 'stale':
                    unchanged += 1
                elif outcome == 'quarantined':
                    quarantined += 1
                else:
                    failed += 1
    return updated, unchanged, quarantined, failed


_MISSING_DETAIL = r"""(d.detail_status IN ('failed','quarantined')
    OR d.card_list IS NULL OR d.card_list !~ '^\s*\[\s*\{')"""


def _stage_legacy_details(limit):
    # Bound the migration of pre-queue rows. Give them a place in FIFO *before*
    # the new pages so they don't starve if incoming work exceeds the batch cap.
    with ledger.connection(write=True) as conn:
        conn.cursor().execute(f'''INSERT INTO shop_detail_queue
                (deck_code,source,state,raw_payload,last_error)
            SELECT deck_code,COALESCE(NULLIF(source,''),'jp'),
                CASE WHEN detail_status IN ('failed','quarantined') THEN detail_status ELSE 'pending' END,
                raw_detail_json,detail_error
            FROM imported_decks d WHERE d.deck_code<>'' AND {_MISSING_DETAIL}
                AND NOT EXISTS (SELECT 1 FROM shop_detail_queue q WHERE q.deck_code=d.deck_code)
            ORDER BY d.updated_at NULLS FIRST,d.id LIMIT %s
            ON CONFLICT (deck_code) DO NOTHING''', (limit,))


def _backfill_codes(limit, stale_days):
    """Oldest *attempt* first across pending and due retries. Never bypass retry_at."""
    with ledger.connection() as conn:
        cur = conn.cursor()
        codes = []
        queued = _db.has_table(conn, 'shop_detail_queue')
        if queued:
            cur.execute(f"""SELECT q.deck_code FROM shop_detail_queue q
                JOIN imported_decks d USING(deck_code)
                WHERE {_DUE}
                ORDER BY q.updated_at,q.enqueued_at,q.deck_code LIMIT %s""", (limit,))
            codes = [r['deck_code'] for r in cur.fetchall()]
        remaining = limit - len(codes)
        if remaining:
            pg009 = _is_pg_009(conn)
            ts = 'COALESCE(detail_updated_at,updated_at)' if pg009 else 'updated_at'
            missing = _MISSING_DETAIL if pg009 else "COALESCE(card_list,'') IN ('','[]')"
            extra = f"OR {ts} < CURRENT_TIMESTAMP - %s * interval '1 day'" if stale_days else ''
            exclude = ('AND NOT EXISTS (SELECT 1 FROM shop_detail_queue q WHERE q.deck_code=d.deck_code)'
                       if queued else '')
            cur.execute(f"""SELECT deck_code FROM imported_decks d WHERE deck_code<>''
                AND ({missing} {extra}) {exclude}
                ORDER BY {ts} ASC NULLS FIRST,deck_code LIMIT %s""",
                (stale_days, remaining) if stale_days else (remaining,))
            codes.extend(row['deck_code'] for row in cur.fetchall())
        return codes


def _history_batch(state, workers, pages_per_run, max_decks):
    # Serialize the frontier so page N+1 is never scheduled before N commits.
    # Details (the expensive part) still use jobs.submit and the shared host gate.
    history = state.history = History(list(SOURCE_BY_PATH), pages_per_run) if pages_per_run else None
    limit = min(max_decks, DETAIL_FETCH_CAP)
    _stage_legacy_details(limit)
    home = [('DJ', 1), ('DE', 1)]
    state.update(total_pages=pages_per_run if history else len(home))
    collector = set()
    errors = inserted = 0
    for index in range(state.total_pages):
        task = history.take() if history else home[index]
        if task is None:
            break
        path, page = task
        codes = []
        found, new, failed = crawl_list_page(path, page, codes, state=state)
        if failed or not found or found != len(codes):
            if history:
                history.blocked.add(path)
            errors += failed or 1
        collector.update(codes)
        inserted += new
    jobs.checkpoint()
    codes = _backfill_codes(limit, None)
    state.update(total_pages=state.pages_done, decks_found=len(collector), total_details=len(codes))
    done, stale, quarantined, failed = _process_details(codes, workers, state)
    with ledger.connection() as conn:
        backlog = _db.one(conn, f'''SELECT count(*) AS n FROM imported_decks d
            LEFT JOIN shop_detail_queue q USING(deck_code) WHERE d.deck_code<>''
            AND (q.deck_code IS NOT NULL OR {_MISSING_DETAIL})''')['n']
    state.update(details_pending=backlog)
    # Only selected work belongs to this finite job. Report the outstanding
    # durable backlog separately, not as success for unattempted deck details.
    waiting = backlog if not codes else 0
    if history and not state.pages_done and history.blocked:
        waiting += len(history.blocked)
    scope = '歷史分頁及佇列' if history else '僅 DJ／DE 首頁及佇列（不含歷史分頁）'
    progress = dict(history_next=dict(history.next), history_pages=dict(history.ends)) if history else {}
    return jobs.result(inserted=inserted, updated=len(state.list_changes)-inserted+done,
        unchanged=len(collector - state.list_changes)+stale,
        failed=errors+failed, quarantined=quarantined, pending=waiting,
        history_scope='paginated' if history else 'home_only', backlog_remaining=backlog, **progress,
        message=f'{scope}：{state.pages_done} 頁，新增 {inserted}，詳情 {done}，隔離 {quarantined}，失敗 {errors+failed}，餘下 {backlog}')


def _gap_pages(totals, limit):
    conn = database.get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute('SELECT source,next_page FROM update_cursors')
        starts = {r['source']: r['next_page'] for r in cur.fetchall()}
    finally:
        if conn:
            conn.close()
    pages, cursors = [], {}
    sources = list(totals)
    first = (starts.get('shop:source', 1) - 1) % len(sources)
    for offset in range(limit):
        for path in sources[first:] + sources[:first]:
            total = totals[path]
            if offset < total and len(pages) < limit:
                page = (starts.get(path, 1) - 1 + offset) % total + 1
                pages.append((path, page))
                cursors[path] = page % total + 1
    cursors['shop:source'] = (first + len(pages)) % len(sources) + 1
    return pages, cursors


def shop_stage(mode, worker_count, *, pages_per_source=None, pages_per_run=10, max_decks=None, stale_days=None):
    global update_state
    state = UpdateState()
    state.reset(mode, 0)
    update_state = state
    pages, codes, cursors = [], None, {}
    stats = None
    try:
        repaired = _repair_dates() if mode != 'detail_backfill' else 0
        if mode == 'detail_backfill':
            codes = _backfill_codes(max_decks or DETAIL_FETCH_CAP, stale_days)
        elif mode == 'history':
            stats = _history_batch(state, worker_count, pages_per_run, max_decks or 100)
            if state.history:
                cursors = state.history.cursors()
        else:
            totals = {}
            for source in DECK_SOURCES:
                path = source['path']
                if mode == 'daily':
                    authorized = getattr(config, 'JP_DECK_AUTHORIZED_PAGINATION', False)
                    default = DAILY_PAGES_PER_SOURCE[path] if authorized else 1
                    totals[path] = (pages_per_source or {}).get(path, default)
                else:
                    totals[path] = detect_total_pages(path)
            if mode == 'gap_fill':
                pages, cursors = _gap_pages(totals, pages_per_run)
            else:
                pages = [(path, i) for path, total in totals.items() for i in range(1, total + 1)]
            if not pages:
                raise ValueError('Empty page plan')
        if stats is None:
            state.update(total_pages=len(pages))
            stats = _execute(pages, worker_count, state, codes)
        stats['dates_repaired'] = repaired
    except jobs.Fenced:
        raise
    except Exception as exc:
        stats = jobs.result(failed=1, message=str(exc))
        if mode == 'history':
            stats['history_scope'] = 'paginated' if pages_per_run else 'home_only'
            if not pages_per_run:
                stats['message'] = f'僅 DJ／DE 首頁及佇列（不含歷史分頁）：{exc}'
    finally:
        state.history = None
        state.finish(stats['message'] if stats else 'Interrupted')
    return {**state.to_dict(), **stats, 'mode': mode, 'cursors': cursors if stats['success'] else {}}


def start_shop(mode, worker_count=3, *, background=True, pages_per_source=None, pages_per_run=10,
               max_decks=None, stale_days=None, **claim):
    workers = jobs.integer(worker_count, 'bot_count', 1, 16)
    if mode not in ('daily', 'full', 'gap_fill', 'detail_backfill'):
        raise ValueError('Invalid shop mode')
    if pages_per_source is not None:
        if not isinstance(pages_per_source, dict) or set(pages_per_source) - DAILY_PAGES_PER_SOURCE.keys():
            raise ValueError('Invalid shop page plan')
        pages_per_source = {k: jobs.integer(v, 'pages', 1, 5000) for k, v in pages_per_source.items()}
    options = dict(pages_per_source=pages_per_source, pages_per_run=jobs.integer(pages_per_run, 'pages', 1, 5000),
                   max_decks=jobs.integer(max_decks, 'max_decks', 1, 10000) if max_decks is not None else None,
                   stale_days=jobs.integer(stale_days, 'stale_days', 1, 3650) if stale_days is not None else None)
    return jobs.run('jp_decks.' + mode, 'decks:shop', lambda: shop_stage(mode, workers, **options),
                    background=background, params=dict(workers=workers, **options), **claim)


def run_daily_update(worker_count=3, pages_per_source=None, **claim):
    return start_shop('daily', worker_count, pages_per_source=pages_per_source, **claim)


def run_full_update(worker_count=4, **claim):
    return start_shop('full', worker_count, **claim)


def run_gap_fill_update(worker_count=3, pages_per_run=10, **claim):
    return start_shop('gap_fill', worker_count, pages_per_run=pages_per_run, **claim)


def run_history_batch(worker_count=3, pages_per_run=10, max_decks=100, *, background=True, **claim):
    """Zero selects only /DJ and /DE + the detail backlog, without touching history progress."""
    workers = jobs.integer(worker_count, 'bot_count', 1, 16)
    options = dict(pages_per_run=jobs.integer(pages_per_run, 'pages', 0, 5000),
                   max_decks=jobs.integer(max_decks, 'max_decks', 1, 10000))
    return jobs.run('jp_decks.history', 'decks:shop', lambda: shop_stage('history', workers, **options),
                    background=background, params=dict(workers=workers, **options), **claim)


def run_detail_backfill(worker_count=3, max_decks=None, stale_days=None, **claim):
    return start_shop('detail_backfill', worker_count, max_decks=max_decks, stale_days=stale_days, **claim)


def get_update_status():
    status = jobs.progress(update_state.to_dict(), 'jp_decks.daily', 'jp_decks.full',
                           'jp_decks.gap_fill', 'jp_decks.detail_backfill', 'jp_decks.history')
    with jobs.coordinator().transaction() as conn:
        for mode in ('daily', 'gap_fill', 'full', 'detail_backfill', 'history'):
            row = _db.one(conn, """SELECT finished_at,summary_json FROM update_job_runs
                WHERE pipeline=%s AND status IN ('succeeded','no_change') ORDER BY finished_at DESC LIMIT 1""",
                'jp_decks.' + mode)
            if row:
                summary = json.loads(row['summary_json'])
                if mode == 'daily':
                    status.update(last_run=row['finished_at'], last_summary=summary)
                else:
                    status[mode] = {'last_run': row['finished_at'], 'summary': summary}
    return status


if __name__ == '__main__':
    cli_mode = sys.argv[1] if len(sys.argv) > 1 else 'daily'
    cli_result = start_shop(cli_mode, background=False)
    if not cli_result.get('success'):
        raise SystemExit(1)
