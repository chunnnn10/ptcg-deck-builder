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
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
import config
import database
from services.card_identity import _db
from services.crawler import ledger
from services.deck_importer.card_resolver import resolve_variant, normalized_id, prefetch_variants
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

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer': 'https://ptcgtw.shop/',
    'Origin': 'https://ptcgtw.shop',
    'x-requested-with': 'XMLHttpRequest'
}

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
    try:
        response = update_http.request(url, method=method, headers=HEADERS, timeout=REQUEST_TIMEOUT,
                                       attempts=RETRY_COUNT, **({'json': payload} if payload else {}))
        return response if response.status_code == 200 else None
    except requests.RequestException:
        return None


# ── 狀態追蹤 ──
class UpdateState:
    def __init__(self):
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
def parse_deck_articles(html_content):
    """解析 ptcgtw.shop 列表頁（/DJ、/DE 共用結構）。"""
    decks = []
    soup = BeautifulSoup(html_content, 'html.parser')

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
            except Exception:
                pass
            image_url = images[0] if images else ""

            body = article.find('div', class_='deck-body')
            if not body:
                continue

            date_span = None
            meta_div = body.find('div', class_='deck-meta')
            if meta_div:
                date_span = meta_div.find('span')
            deck_date = date_span.get_text(strip=True) if date_span else ""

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

    return decks


def _count_decks_on_page(source_path, page_num):
    """打開指定列表頁，回傳該頁實際牌組數。請求失敗回傳 None。"""
    resp = _fetch_with_retry('GET', f"{BASE_URL}/{source_path}?path={source_path}&page={page_num}")
    if not resp:
        return None
    return len(parse_deck_articles(resp.text))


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


def detect_total_pages(source_path):
    """用真實列表頁探測最後一頁，失敗時保留上次已知邊界並標記 unknown，絕不回假常數。"""
    try:
        resp = _fetch_with_retry('GET', f"{BASE_URL}/{source_path}?path={source_path}&page=1")
        if not resp or not parse_deck_articles(resp.text):
            raise RuntimeError(f'Could not verify first page: {source_path}')
        hinted = max([int(m) for m in re.findall(r'page=(\d+)', resp.text)] or [1])
        hinted = max(1, hinted)
        count = _count_decks_on_page(source_path, hinted)
        if count is None:
            raise RuntimeError('Page probe failed')
        if count > 0:
            last = hinted
            page = hinted + 1
            while page <= hinted + 400:
                nxt = _count_decks_on_page(source_path, page)
                if nxt is None:
                    raise RuntimeError('Page probe failed')
                if not nxt:
                    _record_source_bounds(source_path, pages=last)
                    return last
                last = page
                page += 1
            raise RuntimeError('Page probe limit reached')

        page = hinted - 1
        while page >= 1:
            nxt = _count_decks_on_page(source_path, page)
            if nxt is None:
                raise RuntimeError('Page probe failed')
            if nxt:
                _record_source_bounds(source_path, pages=page)
                return page
            page -= 1
            if hinted - page > 400:
                break
        raise RuntimeError('Unverified empty source')
    except Exception as exc:
        _record_source_bounds(source_path, error=str(exc))
        raise


def count_source_decks(source_path):
    """準確來源總數 = (最後頁-1)*第1頁數量 + 最後頁數量；探頁失敗拋錯並保留上次邊界為 unknown。"""
    total_pages = detect_total_pages(source_path)
    first = _count_decks_on_page(source_path, 1)
    last = _count_decks_on_page(source_path, total_pages)
    if first is None or last is None or first <= 0 or last <= 0:
        _record_source_bounds(source_path, error='Count probe failed')
        raise RuntimeError(f'Could not verify page counts: {source_path}')
    exact = last if total_pages <= 1 else first * (total_pages - 1) + last
    _record_source_bounds(
        source_path,
        pages=total_pages,
        per_page=first,
        last_page_count=last,
        total=exact,
    )
    return {
        "pages": total_pages,
        "per_page": first,
        "last_page_count": last,
        "total": exact,
        "probe_status": "verified",
    }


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
        deck_info.get("date") or "",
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
                deck_date = COALESCE(NULLIF(EXCLUDED.deck_date, ''), imported_decks.deck_date),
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
    normalized_source = _source_for_path(source)
    for code in sorted(set(codes)):
        cursor.execute(
            """
            INSERT INTO shop_detail_queue (deck_code, source, state, enqueued_at, updated_at)
            VALUES (%s, %s, 'pending', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (deck_code) DO UPDATE SET
                state = CASE WHEN shop_detail_queue.state = 'quarantined' THEN 'quarantined' ELSE 'pending' END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (code, normalized_source),
        )


def _quarantine_detail(deck_code, raw_payload, reason, *, state_name='quarantined'):
    """Isolate broken/incomplete detail payload without touching published card_list/deck_cards/index."""
    conn = None
    try:
        conn = database.get_db_connection()
        if not conn or not _is_pg_009(conn):
            return
        cur = conn.cursor()
        raw_text = json.dumps(raw_payload, ensure_ascii=False, default=str) if raw_payload is not None else None
        err = str(reason or 'Invalid deck detail')[:1000]
        cur.execute(
            """
            INSERT INTO shop_detail_queue
                (deck_code, state, attempts, last_error, raw_payload, updated_at, retry_at)
            VALUES (%s, %s, 1, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP + interval '1 hour')
            ON CONFLICT (deck_code) DO UPDATE SET
                state = EXCLUDED.state,
                attempts = shop_detail_queue.attempts + 1,
                last_error = EXCLUDED.last_error,
                raw_payload = COALESCE(EXCLUDED.raw_payload, shop_detail_queue.raw_payload),
                updated_at = CURRENT_TIMESTAMP,
                retry_at = CURRENT_TIMESTAMP + interval '1 hour'
            """,
            (deck_code, state_name, err, raw_text),
        )
        # Record raw staging & error on parent row ONLY — never touch card_list, deck_cards,
        # deck_search_index, updated_at, or detail_updated_at!
        cur.execute(
            """
            UPDATE imported_decks
            SET raw_detail_json = COALESCE(%s, raw_detail_json),
                detail_status = %s,
                detail_error = %s
            WHERE deck_code = %s
            """,
            (raw_text, state_name, err, deck_code),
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


def crawl_list_page(source_path, page_num, code_collector=None, *, state=None):
    state = state or update_state
    label = f'{source_path}#{page_num}'
    url = f'{BASE_URL}/{source_path}?path={source_path}&page={page_num}'
    normalized_source = _source_for_path(source_path)
    decks = {}
    accepted, failed = {}, {}
    try:
        resp = _fetch_with_retry('GET', url)
        if resp is not None:
            decks = {d['code']: d for d in parse_deck_articles(resp.text) if d.get('code')}
        if not decks:
            raise ValueError(f'Empty or unavailable list: {label}')
        with ledger.connection(write=True) as conn:
            cur = conn.cursor()
            cur.execute("""SELECT item_id,content_hash FROM crawler_items i JOIN imported_decks d ON d.deck_code=i.item_id
                WHERE i.source='shop' AND i.set_code=%s AND item_id=ANY(%s)""", (label, list(decks)))
            previous = {r['item_id']: r['content_hash'] for r in cur.fetchall()}
            for code in sorted(decks):
                try:
                    with _db.savepoint(conn):
                        if previous.get(code) == ledger.digest(decks[code]):
                            inserted = False
                        else:
                            row = upsert_deck_from_list(cur, decks[code], normalized_source)
                            inserted = bool(row['inserted'])
                        ledger.confirmed(cur, 'shop', label, code, decks[code])
                    accepted[code] = inserted
                except Exception as exc:
                    ledger.retry(cur, 'shop', label, code, exc)
                    failed[code] = str(exc)
            if failed:
                ledger.retry(cur, 'shop:page', source_path, page_num, ','.join(failed))
            else:
                cur.execute("DELETE FROM crawler_retries WHERE source='shop:page' AND scope=%s AND item_id=%s",
                            (source_path, str(page_num)))
    except Exception as exc:
        accepted.clear()
        failed = dict.fromkeys(decks, str(exc))
        ledger.failures('shop', label, failed)
        ledger.failures('shop:page', source_path, {page_num: exc})
        state.update(message=str(exc))
    if failed or not decks:
        state.add_failed_page(label, failed)
    if code_collector is not None:
        seen = set(code_collector)
        for code in accepted:
            if code not in seen:
                code_collector.append(code)
                seen.add(code)
    inserted = sum(1 for v in accepted.values() if v)
    updated_existing = len(accepted) - inserted
    errors = len(failed) or int(not decks)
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
        if data.get('success'):
            return data.get('deck', [])
    except Exception:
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
        raw_qty = None
        for key in ('張數', '張数', 'c', 'count'):
            if key in card and card[key] is not None:
                raw_qty = card[key]
                break
        if raw_qty is None:
            raise ValueError(f'Missing quantity for variant {vid}')
        qty = strict_positive_count(raw_qty)
        if qty > 60:
            raise ValueError(f'Excessive quantity {qty} for variant {vid}')
        aggregated[vid] = aggregated.get(vid, 0) + qty
    total_qty = sum(aggregated.values())
    if total_qty <= 0 or total_qty > 120:
        raise ValueError(f'Invalid total deck quantity: {total_qty}')
    return [{'variant_id': vid, '張數': qty} for vid, qty in sorted(aggregated.items())], total_qty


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
    state = state or update_state
    capture_seq = int(fetch_seq) if fetch_seq is not None else time.time_ns()
    deck_cards_api = fetch_deck_from_api(deck_code)
    if not deck_cards_api:
        _quarantine_detail(deck_code, deck_cards_api, 'Empty or unavailable API response', state_name='failed')
        state.increment(details_failed=1)
        state.update(message=f"詳情失敗：{deck_code}")
        return 'failed'

    try:
        validated_cards, _ = validate_raw_deck_detail(deck_cards_api)
    except ValueError as exc:
        _quarantine_detail(deck_code, deck_cards_api, str(exc), state_name='quarantined')
        state.increment(details_quarantined=1)
        state.update(message=f"詳情已隔離：{deck_code} ({exc})")
        return 'quarantined'

    prefetched = prefetch_variants(c['variant_id'] for c in validated_cards)
    for attempt in range(1, 4):
        conn = database.get_db_connection()
        if not conn:
            state.increment(details_failed=1)
            return 'failed'
        pg009 = _is_pg_009(conn)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO imported_decks (deck_code) VALUES (%s) ON CONFLICT (deck_code) DO NOTHING",
                (deck_code,),
            )
            if pg009:
                cursor.execute(
                    "SELECT id, detail_generation FROM imported_decks WHERE deck_code = %s FOR UPDATE",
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

            if pg009 and int(row.get('detail_generation') or 0) > capture_seq:
                conn.rollback()
                return 'stale'

            # Resolve & validate full coverage BEFORE deleting existing good deck_cards / search_index.
            resolved_items = []
            names = {}
            unmatched = 0
            for item in validated_cards:
                vid = item['variant_id']
                qty = item['張數']
                resolved = resolve_variant(cursor, vid, prefetched=prefetched, write_mapping=True)
                local_id = resolved.get('local_card_id') if isinstance(resolved, dict) else None
                if not local_id:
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
                _quarantine_detail(
                    deck_code,
                    deck_cards_api,
                    f'Unmatched variants ({unmatched}) or empty resolved set',
                    state_name='quarantined',
                )
                state.increment(details_quarantined=1)
                return 'quarantined'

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
        except Exception as e:
            if conn:
                conn.rollback()
            if getattr(e, 'pgcode', None) in ('40P01', '40001') and attempt < 3:
                print(f"[DeckUpdater] deadlock for {deck_code}, retry {attempt}", flush=True)
                time.sleep(attempt * 1.5)
                continue
            state.increment(details_failed=1)
            print(f"[DeckUpdater] detail DB error for {deck_code}: {e}", flush=True)
            return 'failed'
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
    needed = []
    for code in sorted(set(codes)):
        cursor.execute('SELECT id FROM imported_decks WHERE deck_code = %s', (code,))
        row = cursor.fetchone()
        if not row:
            raise RuntimeError(f'Missing committed deck: {code}')
        if deck_needs_detail_refresh(cursor, row['id']):
            needed.append(code)
    return needed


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
            except Exception:
                failed += 1
            else:
                failed += errors or int(not found or found != len(page_codes))
                inserted += new
                collector.update(page_codes)
    # Count each distinct deck code once; updated reflects actual existing rows updated.
    updated = max(0, len(collector) - inserted)
    state.update(decks_found=len(collector))
    codes = sorted(set(explicit_codes or []))
    pending = 0
    if collector:
        conn = database.get_db_connection()
        try:
            cur = conn.cursor()
            needed = _collect_detail_codes(cur, collector)
            unchanged = len(collector) - len(needed)
            state.update(decks_skipped=unchanged)
            # Persist ALL needing detail refresh into shop_detail_queue before applying batch cap!
            if needed and _db.has_table(conn, 'shop_detail_queue'):
                _enqueue_detail_codes(cur, needed)
                conn.commit()
            codes = needed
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
        pending = max(0, len(codes) - DETAIL_FETCH_CAP)
        codes = codes[:DETAIL_FETCH_CAP]
    elif pages and not failed:
        failed = 1
    state.update(total_details=len(codes) + pending, details_pending=pending)
    if codes:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [jobs.submit(pool, process_deck_detail, code, state=state) for code in codes]
            for future in as_completed(futures):
                try:
                    outcome = future.result()
                except Exception:
                    outcome = 'failed'
                    state.increment(details_failed=1)
                if outcome == 'new':
                    updated += 1
                elif outcome == 'stale':
                    unchanged += 1
                elif outcome == 'quarantined':
                    quarantined += 1
                else:
                    failed += 1
    return jobs.result(
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        quarantined=quarantined,
        failed=failed,
        pending=pending,
        message=f'新增 {inserted}，更新 {updated}，隔離 {quarantined}，失敗 {failed}，待處理 {pending}',
    )


def _backfill_codes(limit, stale_days):
    conn = database.get_db_connection()
    try:
        cur = conn.cursor()
        codes = []
        seen = set()
        if _db.has_table(conn, 'shop_detail_queue'):
            cur.execute(
                """
                SELECT deck_code FROM shop_detail_queue
                WHERE state IN ('pending', 'failed', 'quarantined')
                  AND (retry_at IS NULL OR retry_at <= CURRENT_TIMESTAMP)
                ORDER BY CASE state WHEN 'pending' THEN 0 WHEN 'failed' THEN 1 ELSE 2 END,
                         enqueued_at ASC, deck_code ASC
                LIMIT %s
                """,
                (limit,),
            )
            for row in cur.fetchall():
                code = row['deck_code']
                if code not in seen:
                    seen.add(code)
                    codes.append(code)
        remaining = limit - len(codes)
        if remaining > 0:
            has_detail_ts = (
                isinstance(getattr(conn, 'server_version', None), int)
                and 'detail_updated_at' in _db.columns(conn, 'imported_decks')
            )
            ts_col = "COALESCE(detail_updated_at, updated_at)" if has_detail_ts else "updated_at"
            extra = f"OR {ts_col} < CURRENT_TIMESTAMP - %s * interval '1 day'" if stale_days else ''
            cur.execute(
                f"""SELECT deck_code FROM imported_decks
                    WHERE COALESCE(card_list,'') IN ('','[]') {extra}
                    ORDER BY {ts_col} ASC NULLS FIRST, deck_code
                    LIMIT %s""",
                (stale_days, remaining) if stale_days else (remaining,),
            )
            for row in cur.fetchall():
                code = row['deck_code']
                if code not in seen:
                    seen.add(code)
                    codes.append(code)
        return codes
    finally:
        if conn:
            conn.close()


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
        if mode == 'detail_backfill':
            codes = _backfill_codes(max_decks or DETAIL_FETCH_CAP, stale_days)
        else:
            totals = {}
            for source in DECK_SOURCES:
                path = source['path']
                totals[path] = ((pages_per_source or {}).get(path, DAILY_PAGES_PER_SOURCE[path])
                                if mode == 'daily' else detect_total_pages(path))
            if mode == 'gap_fill':
                pages, cursors = _gap_pages(totals, pages_per_run)
            else:
                pages = [(path, i) for path, total in totals.items() for i in range(1, total + 1)]
            if not pages:
                raise ValueError('Empty page plan')
        state.update(total_pages=len(pages))
        stats = _execute(pages, worker_count, state, codes)
    except Exception as exc:
        stats = jobs.result(failed=1, message=str(exc))
    finally:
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


def run_detail_backfill(worker_count=3, max_decks=None, stale_days=None, **claim):
    return start_shop('detail_backfill', worker_count, max_decks=max_decks, stale_days=stale_days, **claim)


def get_update_status():
    status = jobs.progress(update_state.to_dict(), 'jp_decks.daily', 'jp_decks.full',
                           'jp_decks.gap_fill', 'jp_decks.detail_backfill')
    with jobs.coordinator().transaction() as conn:
        for mode in ('daily', 'gap_fill', 'full', 'detail_backfill'):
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
