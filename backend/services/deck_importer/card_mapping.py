"""
卡牌對照表建立腳本
透過 ptcgtw 單卡 API (mysqli_api_2.php) 批次查詢所有 variant_id，
用 set_name+set_no 匹配本地 cards 表的 set_code+set_number，
將對照寫入 id_mapping 表。

支援多 worker 併發，進度可透過 MappingState 查詢。
"""
import time
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
from services import update_http, update_jobs as jobs
from services.deck_importer.card_resolver import upsert_mapping, _find_by_set_number
from services.crawler import ledger

# ── ptcgtw API ──
PTCGTW_CARD_API = "https://ptcgtw.shop/index_function/api/mysqli_api_2.php"
API_PARAMS_TEMPLATE = "?type=%E5%96%AE%E5%8D%A1%E8%B3%87%E6%96%99&lan=0&format=json&variant_id="
BATCH_DELAY = .3
REQUEST_TIMEOUT = 15  # seconds

# ── 掃描範圍 ──
MIN_VARIANT_ID = 1
MAX_VARIANT_ID = 100000

# ── 全域狀態 ──
class MappingState:
    """全執行緒共用的狀態追蹤"""
    def __init__(self):
        self.running = False
        self.total = 0
        self.processed = 0
        self.matched = 0
        self.unmatched = 0
        self.errors = 0
        self.failed_ids = []
        self.message = "就緒"
        self.start_time = None
        self._lock = threading.Lock()

    def reset(self):
        with self._lock:
            self.running = True
            self.total = 0
            self.processed = 0
            self.matched = 0
            self.unmatched = 0
            self.errors = 0
            self.message = "初始化中..."
            self.start_time = time.time()

    def update(self, processed=None, matched=None, unmatched=None, errors=None, message=None):
        with self._lock:
            if processed is not None:
                self.processed = processed
            if matched is not None:
                self.matched = matched
            if unmatched is not None:
                self.unmatched = unmatched
            if errors is not None:
                self.errors = errors
            if message is not None:
                self.message = message

    def increment_matched(self):
        with self._lock:
            self.matched += 1
            self.processed += 1

    def increment_unmatched(self):
        with self._lock:
            self.unmatched += 1
            self.processed += 1

    def increment_errors(self, vid):
        with self._lock:
            self.failed_ids.append(vid)
            self.errors += 1
            self.processed += 1

    def finish(self):
        with self._lock:
            self.running = False
            self.message = "對照表更新完成"

    def to_dict(self):
        with self._lock:
            elapsed = ""
            if self.start_time:
                elapsed_sec = int(time.time() - self.start_time)
                elapsed = f"{elapsed_sec // 60}分{elapsed_sec % 60}秒"
            return {
                "running": self.running,
                "total": self.total,
                "processed": self.processed,
                "matched": self.matched,
                "unmatched": self.unmatched,
                "errors": self.errors,
                "failed_ids": self.failed_ids[:],
                "message": self.message,
                "elapsed": elapsed,
                "progress": round(self.processed / self.total * 100, 1) if self.total > 0 else 0
            }


# 全域實例
mapping_state = MappingState()


# ── 單卡查詢 ──
def fetch_ptcgtw_card(variant_id, session):
    """查詢單張 ptcgtw 卡牌資料"""
    url = f"{PTCGTW_CARD_API}{API_PARAMS_TEMPLATE}{variant_id}"
    resp = update_http.request(url, session=session, timeout=REQUEST_TIMEOUT, attempts=3)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, dict) or payload.get('success') is not True:
        raise ValueError('Unconfirmed mapping response')
    card = payload.get('data')
    if not card:
        return None
    if not isinstance(card, dict) or int(card.get('variant_id', variant_id)) != variant_id:
        raise ValueError('Wrong mapping response')
    return card


def match_local_card(cursor, set_name, set_no):
    match = _find_by_set_number(cursor, set_name, set_no)
    return match['card_id'] if match else None


def _checkpoint(cur, vid, state, seconds, error=None):
    cur.execute("""INSERT INTO mapping_scan(variant_id,state,retry_at,error)
        VALUES(%s,%s,CURRENT_TIMESTAMP+interval '1 second'*%s,%s) ON CONFLICT(variant_id) DO UPDATE SET
        state=excluded.state,retry_at=excluded.retry_at,error=excluded.error,checked_at=CURRENT_TIMESTAMP""",
        (vid,state,seconds,error))


def scan_id_range(start_id, end_id, worker_id, state):
    with ledger.connection() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT variant_id FROM mapping_scan WHERE variant_id BETWEEN %s AND %s
            AND retry_at>CURRENT_TIMESTAMP""", (start_id, end_id))
        skip = {r['variant_id'] for r in cur.fetchall()}
    session = requests.Session()
    try:
        for vid in range(start_id, end_id + 1):
            if vid in skip:
                continue
            jobs.checkpoint()
            try:
                card = fetch_ptcgtw_card(vid, session)
                with ledger.connection(write=True) as conn:
                    cur = conn.cursor()
                    local_id = card and match_local_card(cur, card.get('set_code') or card.get('set_name'), card.get('set_no'))
                    if local_id:
                        local_id = upsert_mapping(cur, vid, local_id, 'HIGH', 100, 'ptcgtw', card)
                    status = 'matched' if local_id else 'unmatched' if card else 'no_data'
                    _checkpoint(cur, vid, status, 30*86400 if local_id else 86400)
                    cur.execute("DELETE FROM crawler_retries WHERE source='mapping' AND item_id=%s", (str(vid),))
                if local_id:
                    state.increment_matched()
                else:
                    state.increment_unmatched()
            except Exception as exc:
                state.increment_errors(vid)
                with ledger.connection(write=True) as conn:
                    _checkpoint(conn.cursor(), vid, 'failed', 300, str(exc)[:500])
                    ledger.retry(conn.cursor(), 'mapping', 'ptcgtw', vid, exc)
            time.sleep(BATCH_DELAY)
        return len(skip)
    finally:
        session.close()


def mapping_stage(worker_count):
    global mapping_state
    state = MappingState()
    state.reset()
    mapping_state = state
    try:
        total = state.total = MAX_VARIANT_ID - MIN_VARIANT_ID + 1
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [jobs.submit(pool, scan_id_range, MIN_VARIANT_ID + i * total // worker_count,
                       MIN_VARIANT_ID + (i+1) * total // worker_count - 1, i+1, state) for i in range(worker_count)]
            skipped = sum(future.result() for future in as_completed(futures))
            state.processed += skipped
    finally:
        state.finish()
    return jobs.result(updated=state.matched, failed=state.errors, unchanged=skipped, quarantined=state.unmatched,
                       planned=total, message=state.message, report=state.to_dict())


def run_mapping(worker_count=5, **claim):
    workers = jobs.integer(worker_count, 'workers')
    # 100k IDs at the shared shop quota (2 requests/s) cannot fit a two-hour window.
    claim.setdefault('timeout', 24 * 3600)
    return jobs.run('jp_decks.mapping', 'decks:shop', lambda: mapping_stage(workers), background=True, params={'workers': workers}, **claim)


def get_mapping_status():
    return mapping_state.to_dict()
