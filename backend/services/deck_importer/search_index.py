"""
deck_search_index 寫入共用 helper（Phase 1 + Wave 4.3 絕對覆寫與分代暫存）。

欄位名稱以 database.py 為準：deck_search_index(deck_id, card_name, count)。
"""
from __future__ import annotations

from typing import Iterable

DECK_SEARCH_INDEX_UPSERT_SQL = (
    "INSERT INTO deck_search_index (deck_id, card_name, count) VALUES (%s, %s, %s) "
    "ON CONFLICT (deck_id, card_name) DO UPDATE "
    "SET count = deck_search_index.count + EXCLUDED.count"
)

DECK_SEARCH_INDEX_SET_SQL = (
    "INSERT INTO deck_search_index (deck_id, card_name, count) VALUES (%s, %s, %s) "
    "ON CONFLICT (deck_id, card_name) DO UPDATE "
    "SET count = EXCLUDED.count"
)

DECK_SEARCH_INDEX_STAGING_SET_SQL = (
    "INSERT INTO deck_search_index_staging (generation, deck_id, card_name, count) "
    "VALUES (%s, %s, %s, %s) "
    "ON CONFLICT (generation, deck_id, card_name) DO UPDATE "
    "SET count = EXCLUDED.count"
)


def _safe_count(value, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        count = int(value)
    except (TypeError, ValueError):
        return default
    return count if count > 0 else default


def strict_positive_count(value) -> int:
    """Strictly require a positive integer card quantity (never turn 0 or negative into 1)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid quantity: {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"Invalid fractional quantity: {value!r}")
    text = str(value).strip()
    if not text or not text.lstrip('-').isdecimal():
        raise ValueError(f"Invalid quantity: {value!r}")
    count = int(text)
    if count <= 0:
        raise ValueError(f"Quantity must be positive: {count}")
    return count


def aggregate_search_index_rows(rows: Iterable, *, strict: bool = False) -> list[tuple]:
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
        qty = strict_positive_count(count) if strict else _safe_count(count)
        key = (deck_id, name)
        totals[key] = totals.get(key, 0) + qty
    return [(deck_id, name, count) for (deck_id, name), count in totals.items()]


def write_search_index_rows(cursor, rows: Iterable) -> int:
    """聚合後寫入 deck_search_index，回傳實際執行嘅 INSERT 數。"""
    aggregated = aggregate_search_index_rows(rows)
    for row in aggregated:
        cursor.execute(DECK_SEARCH_INDEX_UPSERT_SQL, row)
    return len(aggregated)


def replace_deck_search_index(cursor, deck_id: int, rows: Iterable, *, strict: bool = True) -> int:
    """以絕對總數原子替換單副牌嘅 deck_search_index，不累計舊值且不接受非正張數。"""
    filtered = [(deck_id, r[1], r[2]) for r in (rows or ()) if r and len(r) >= 3]
    aggregated = aggregate_search_index_rows(filtered, strict=strict)
    cursor.execute("DELETE FROM deck_search_index WHERE deck_id = %s", (deck_id,))
    for row in aggregated:
        cursor.execute(DECK_SEARCH_INDEX_SET_SQL, row)
    return len(aggregated)


def write_staging_rows(cursor, generation: int, rows: Iterable, *, strict: bool = True) -> int:
    """以絕對總數寫入 deck_search_index_staging 指定世代。"""
    aggregated = aggregate_search_index_rows(rows, strict=strict)
    for deck_id, card_name, count in aggregated:
        cursor.execute(DECK_SEARCH_INDEX_STAGING_SET_SQL, (generation, deck_id, card_name, count))
    return len(aggregated)
