"""
牌組更新模組 — 支援每日自動更新 + 完整列表更新 + 增量詳情補齊
資料來源：ptcgtw.shop 列表頁（/DJ 日本、/DE 國際板，SSR HTML）
列表頁：輕量 UPSERT 列表欄位（deck_code 去重），全量 2,060+38 頁約 20-30 分鐘
詳情 API：增量——僅當卡片資料缺失（card_list 空）或超過 N 天未更新才抓取，
          避免對來源站逐筆打 4 萬次請求
牌組卡片以 variant_id + count 格式直接存於 imported_decks.card_list 欄位，
載入時透過 id_mapping 解析為本地卡片。
每次執行結果寫入 auto_update_runs 表（admin 可檢視）。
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
from services.deck_importer.search_index import write_search_index_rows
from services import update_http, update_jobs as jobs

# ── 常數 ──
BASE_URL = "https://ptcgtw.shop"
# 資料來源：path（列表分頁路徑）/ source（DB 標記）
DECK_SOURCES = [
    {"path": "DJ", "source": "jp"},
    {"path": "DE", "source": "en"},
]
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
        self.decks_skipped = 0
        self.decks_failed = 0
        self.cards_total = 0
        self.total_details = 0
        self.details_done = 0
        self.details_failed = 0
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
            self.decks_skipped = 0
            self.decks_failed = 0
            self.cards_total = 0
            self.total_details = total_details
            self.details_done = 0
            self.details_failed = 0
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
            progress = round(self.pages_done / self.total_pages * 100, 1) if self.total_pages > 0 else 0
            return {
                "running": self.running,
                "mode": self.mode,
                "total_pages": self.total_pages,
                "pages_done": self.pages_done,
                "decks_found": self.decks_found,
                "decks_new": self.decks_new,
                "decks_skipped": self.decks_skipped,
                "decks_failed": self.decks_failed,
                "cards_total": self.cards_total,
                "total_details": self.total_details,
                "details_done": self.details_done,
                "details_failed": self.details_failed,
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
    """解析 ptcgtw.shop 列表頁（/DJ、/DE 共用結構）。
    回傳列表 dict：code / date / title / source_url / deck_name / event_name /
    report_text / images / tags
    """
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


def detect_total_pages(source_path):
    """用真實列表頁探測最後一頁，唔好信分頁器上寫死嘅 1980。

    1. 先讀第 1 頁 HTML 入面出現過嘅最大 page=
    2. 打開嗰頁：有牌就繼續 +1 直到空頁
    3. 冇牌就往回減直到有牌
    """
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
            return page
        page -= 1
        if hinted - page > 400:
            break
    raise RuntimeError('Unverified empty source')


def count_source_decks(source_path):
    """準確來源總數 = (最後頁-1)*第1頁數量 + 最後頁數量。"""
    total_pages = detect_total_pages(source_path)
    first = _count_decks_on_page(source_path, 1) or 0
    last = _count_decks_on_page(source_path, total_pages) or 0 if total_pages else 0
    if total_pages <= 1:
        exact = last or first
    else:
        exact = first * (total_pages - 1) + last
    return {
        "pages": total_pages,
        "per_page": first,
        "last_page_count": last,
        "total": exact,
    }


# ── 列表頁 UPSERT（輕量） ──
def upsert_deck_from_list(cursor, deck_info, source):
    """列表欄位 UPSERT，回傳 deck_id；例外由呼叫端處理。"""
    cursor.execute("""
        INSERT INTO imported_decks
            (deck_code, name, deck_date, title, image_url, tags, source,
             source_url, deck_name, event_name, report_text, images_json)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (deck_code) DO UPDATE SET
            name = EXCLUDED.name,
            deck_date = EXCLUDED.deck_date,
            title = EXCLUDED.title,
            image_url = EXCLUDED.image_url,
            tags = EXCLUDED.tags,
            source = EXCLUDED.source,
            source_url = EXCLUDED.source_url,
            deck_name = EXCLUDED.deck_name,
            event_name = EXCLUDED.event_name,
            report_text = EXCLUDED.report_text,
            images_json = EXCLUDED.images_json
        RETURNING id, (xmax=0) AS inserted
    """, (
        deck_info["code"], deck_info["title"], deck_info["date"],
        deck_info["title"], deck_info["image_url"],
        json.dumps(deck_info["tags"], ensure_ascii=False),
        source,
        deck_info["source_url"], deck_info["deck_name"],
        deck_info["event_name"], deck_info["report_text"],
        json.dumps(deck_info["images"], ensure_ascii=False),
    ))
    row = cursor.fetchone()
    return row


def crawl_list_page(source_path, page_num, code_collector=None, *, state=None):
    state = state or update_state
    label = f'{source_path}#{page_num}'
    url = f'{BASE_URL}/{source_path}?path={source_path}&page={page_num}'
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
                            row = upsert_deck_from_list(cur, decks[code], source_path.lower())
                            inserted = row['inserted']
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
        code_collector.extend(accepted)
    inserted = sum(accepted.values())
    errors = len(failed) or int(not decks)
    state.increment(pages_done=1, decks_found=len(accepted), decks_new=inserted, decks_failed=errors)
    return len(decks), inserted, errors


# ── 詳情 API（增量） ──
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


def deck_needs_detail_refresh(cursor, deck_id):
    """增量策略：卡片資料缺失（card_list 空）或超過 DETAIL_REFRESH_DAYS
    天未更新 → 需要重抓詳情。"""
    cursor.execute(
        "SELECT card_list, updated_at FROM imported_decks WHERE id = %s",
        (deck_id,),
    )
    row = cursor.fetchone()
    if not row:
        return True
    if not _has_populated_card_list(row.get('card_list')):
        return True
    updated_at = row.get('updated_at')
    if updated_at is None:
        return True
    cursor.execute("SELECT CURRENT_TIMESTAMP - %s > %s * interval '1 day' AS stale",
                   (updated_at, int(DETAIL_REFRESH_DAYS)))
    return bool(cursor.fetchone()['stale'])


def process_deck_detail(deck_code, *, state=None):
    """抓取一份牌組詳情並寫入 deck_cards / card_list / search index。
    回傳 'new' / 'failed'。
    並行 worker 對 id_mapping 做 INSERT..ON CONFLICT 時可能死鎖（40P01），
    以一致鎖序（variant 排序）降低發生率，殘留情況重試整個交易。"""
    state = state or update_state
    deck_cards_api = fetch_deck_from_api(deck_code)
    if not deck_cards_api:
        state.increment(details_failed=1)
        state.update(message=f"詳情失敗：{deck_code}")
        return 'failed'

    prefetched = prefetch_variants(c.get('variant_id') for c in deck_cards_api)
    for attempt in range(1, 4):
        conn = database.get_db_connection()
        if not conn:
            state.increment(details_failed=1)
            return 'failed'
        try:
            cursor = conn.cursor()
            # 確保列表列存在（若詳情先於列表處理）
            cursor.execute(
                "INSERT INTO imported_decks (deck_code) VALUES (%s) ON CONFLICT (deck_code) DO NOTHING",
                (deck_code,),
            )
            # Serialize refreshes of one deck before deleting and re-adding its counts.
            cursor.execute("SELECT id FROM imported_decks WHERE deck_code = %s FOR UPDATE", (deck_code,))
            row = cursor.fetchone()
            if not row:
                state.increment(details_failed=1)
                return 'failed'
            deck_id = row['id']

            cursor.execute("DELETE FROM deck_cards WHERE deck_id = %s", (deck_id,))
            cursor.execute("DELETE FROM deck_search_index WHERE deck_id = %s", (deck_id,))

            names = {}
            card_list, matched, unmatched = resolve_and_write_deck_cards(
                cursor, deck_id, deck_cards_api, resolved_names=names, prefetched=prefetched
            )

            if unmatched or not matched:
                raise ValueError('Unresolved or invalid deck details')
            # A Hub-only hit need not exist in id_mapping. Prefer the actual resolved row.
            # 同名異圖要累加張數（UNIQUE(deck_id, card_name) + DO NOTHING 會吃掉第 2 個異圖）
            index_rows = []
            for item in card_list:
                vid = item.get('id')
                qty = item.get('c', 1)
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
            cursor.execute(
                "UPDATE imported_decks SET card_list = %s, updated_at = (now() AT TIME ZONE 'UTC') WHERE id = %s",
                (card_list_json, deck_id),
            )
            conn.commit()
            state.increment(details_done=1, cards_total=len(card_list))
            return 'new'
        except Exception as e:
            conn.rollback()
            # 死鎖（40P01）：短暫等待後重試整個交易
            if getattr(e, 'pgcode', None) in ('40P01','40001') and attempt < 3:
                print(f"[DeckUpdater] deadlock for {deck_code}, retry {attempt}", flush=True)
                time.sleep(attempt * 1.5)
                continue
            state.increment(details_failed=1)
            print(f"[DeckUpdater] detail DB error for {deck_code}: {e}", flush=True)
            return 'failed'
        finally:
            conn.close()

    state.increment(details_failed=1)
    return 'failed'


def resolve_and_write_deck_cards(cursor, deck_id, deck_cards_api, *, resolved_names=None, prefetched=None):
    """解析 ptcgtw 卡片列表，透過 Hub / id_mapping 查 local_card_id，寫入 deck_cards。
    同時回傳 card_list（用於 imported_decks.card_list 欄位）。
    回傳: (card_list, matched_count, unmatched_count)
    """
    card_list = []
    matched = 0
    unmatched = 0
    for card in sorted(deck_cards_api, key=lambda c: normalized_id(c.get('variant_id')) or 0):
        vid = normalized_id(card.get('variant_id'))
        if vid is None:
            unmatched += 1
            continue
        # 「張數」（繁中）與「張数」（舊日文 key）兼容
        qty = int(card.get("張數", card.get("張数", 1)))

        if qty < 1:
            raise ValueError('Invalid quantity')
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
    failed = inserted = updated = unchanged = 0
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = {}
        for path, page in pages:
            page_codes = []
            futures[jobs.submit(pool, crawl_list_page, path, page, page_codes, state=state)] = page_codes
        for future in as_completed(futures):
            try:
                found, new, errors = future.result()
            except Exception:
                failed += 1
            else:
                failed += errors or int(not found or found != len(futures[future]))
                inserted += new
                collector.update(futures[future])
    # The same deck may straddle moving page boundaries. Its list and its detail
    # are separate work units, but count each key only once within each stage.
    updated = len(collector) - inserted
    state.update(decks_found=len(collector))
    codes = sorted(set(explicit_codes or []))
    pending = 0
    if collector:
        conn = database.get_db_connection()
        try:
            codes = _collect_detail_codes(conn.cursor(), collector)
            unchanged = len(collector) - len(codes)
            state.update(decks_skipped=unchanged)
        except Exception:
            failed += len(collector)
        finally:
            if conn:
                conn.close()
        pending = max(0, len(codes) - DETAIL_FETCH_CAP)
        codes = codes[:DETAIL_FETCH_CAP]
    elif pages and not failed:
        failed = 1  # a successful page without any committed codes is not complete
    state.update(total_details=len(codes) + pending)
    if codes:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [jobs.submit(pool, process_deck_detail, code, state=state) for code in codes]
            for future in as_completed(futures):
                try:
                    success = future.result() == 'new'
                except Exception:
                    success = False
                    state.increment(details_failed=1)
                if success:
                    updated += 1
                else:
                    failed += 1
    return jobs.result(inserted=inserted, updated=updated, unchanged=unchanged, failed=failed, pending=pending,
                       message=f'新增 {inserted}，更新 {updated}，失敗 {failed}，待處理 {pending}')


def _backfill_codes(limit, stale_days):
    conn = database.get_db_connection()
    try:
        cur = conn.cursor()
        extra = "OR updated_at < CURRENT_TIMESTAMP - %s * interval '1 day'" if stale_days else ''
        cur.execute(f"""SELECT deck_code FROM imported_decks WHERE COALESCE(card_list,'') IN ('','[]') {extra}
                     ORDER BY updated_at ASC NULLS FIRST,deck_code LIMIT %s""",
                    (stale_days, limit) if stale_days else (limit,))
        return [r['deck_code'] for r in cur.fetchall()]
    finally:
        if conn:
            conn.close()


def _gap_pages(totals, limit):
    # Independent committed cursors survive changing source sizes and restarts.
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
    state = UpdateState()  # this instance belongs exclusively to this run
    state.reset(mode, 0)
    update_state = state  # compatibility progress only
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
        for mode in ('daily', 'gap_fill'):
            row = _db.one(conn, """SELECT finished_at,summary_json FROM update_job_runs
                WHERE pipeline=%s AND status IN ('succeeded','no_change') ORDER BY finished_at DESC LIMIT 1""",
                'jp_decks.' + mode)
            if row:
                summary = json.loads(row['summary_json'])
                if mode == 'daily':
                    status.update(last_run=row['finished_at'], last_summary=summary)
                else:
                    status['gap_fill'] = {'last_run': row['finished_at'], 'summary': summary}
    return status
