"""
deck_search_index 寫入共用 helper（Phase 1）。

deck_search_index 有 UNIQUE(deck_id, card_name)。同一副牌混放同名異圖（例如 2 張普卡 + 2 張 SAR
「寶可夢中心的大姐姐」）時，舊寫法逐行 `INSERT ... ON CONFLICT DO NOTHING` 會令第 2 個異圖嘅張數
直接蒸發（搜尋「張數 >= 4」就搵唔到呢副牌）。

修法（雙保險）：
1. 寫入前喺 Python 先按 (deck_id, card_name) 累加張數。
2. SQL 用 `ON CONFLICT (deck_id, card_name) DO UPDATE SET count = deck_search_index.count + EXCLUDED.count`，
   就算同一交易內分批寫入同一張牌都唔會掉張數。

欄位名稱以 database.py 為準：deck_search_index(deck_id, card_name, count)。
"""
from __future__ import annotations

from typing import Iterable

DECK_SEARCH_INDEX_UPSERT_SQL = (
    "INSERT INTO deck_search_index (deck_id, card_name, count) VALUES (%s, %s, %s) "
    "ON CONFLICT (deck_id, card_name) DO UPDATE "
    "SET count = deck_search_index.count + EXCLUDED.count"
)


def _safe_count(value, default: int = 1) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return default
    return count if count > 0 else default


def aggregate_search_index_rows(rows: Iterable) -> list[tuple]:
    """把 [(deck_id, card_name, count), ...] 按 (deck_id, card_name) 累加，保留首次出現次序。"""
    totals: dict = {}
    for row in rows or ():
        if not row or len(row) < 3:
            continue
        deck_id, card_name, count = row[0], row[1], row[2]
        if deck_id is None:
            continue
        name = (card_name or "").strip() if isinstance(card_name, str) else card_name
        if not name:
            continue
        key = (deck_id, name)
        totals[key] = totals.get(key, 0) + _safe_count(count)
    return [(deck_id, name, count) for (deck_id, name), count in totals.items()]


def write_search_index_rows(cursor, rows: Iterable) -> int:
    """聚合後寫入 deck_search_index，回傳實際執行嘅 INSERT 數。"""
    aggregated = aggregate_search_index_rows(rows)
    for row in aggregated:
        cursor.execute(DECK_SEARCH_INDEX_UPSERT_SQL, row)
    return len(aggregated)
