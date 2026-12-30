"""
搜尋加速：無空窗原子重建 deck_search_index（從 imported_decks / deck_cards / id_mapping / cards）。

Wave 4.3 (P0-11 + P1-14):
- 禁止先 DELETE + commit 造成讀者看到空索引或與增量更新雙計。
- 建立新 generation 寫入 deck_search_index_staging（以絕對總數覆寫，絕不累加），
  期間舊版 deck_search_index 完全保持可讀。
- 追平重建期間發生變更的新增/修改牌組，驗證每副每張卡名總數等於明細且無非正張數，
  再於單一交易內原子切換並清理舊 staging。
- 嚴格唯讀解析：絕不寫入 id_mapping 或觸發外部網路請求。
- 失敗保留舊版可讀並回傳非零退出碼。
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
import database
from services import update_jobs as jobs
from services.card_identity import _db
from services.deck_importer.card_resolver import normalized_id, resolve_variant
from services.deck_importer.search_index import (
    DECK_SEARCH_INDEX_SET_SQL,
    aggregate_search_index_rows,
    strict_positive_count,
    write_staging_rows,
)


def rebuild():
    return jobs.run('jp_decks.rebuild', 'decks:all', _rebuild)


def _deck_index_entries(cursor, deck_row, card_names, mapping):
    """Compute exact (deck_id, card_name, qty) entries for one deck without writing mapping."""
    deck_id = deck_row['id']
    raw = deck_row.get('card_list')
    if not raw or raw == '[]':
        return []
    try:
        cl = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(cl, list) or not cl:
        return []

    entries = []
    for item in cl:
        if not isinstance(item, dict):
            continue
        vid = item.get('id')
        if vid is None:
            continue
        try:
            qty = strict_positive_count(item.get('c', 1))
        except ValueError:
            continue
        key = normalized_id(vid)
        cache_key = key if key is not None else str(vid)
        if cache_key not in mapping:
            resolved = resolve_variant(cursor, vid, write_mapping=False)
            lid = resolved.get('local_card_id') if isinstance(resolved, dict) else None
            mapping[cache_key] = lid
            if lid and lid not in card_names and isinstance(resolved, dict) and resolved.get('card_row'):
                card_names[lid] = resolved['card_row'].get('name', '')
        lid = mapping.get(cache_key)
        if lid and lid in card_names and card_names[lid]:
            entries.append((deck_id, card_names[lid], qty))
    return aggregate_search_index_rows(entries, strict=True)


def _load_card_names(cursor):
    try:
        cursor.execute(
            "SELECT card_id, name FROM cards "
            "WHERE replaced_by IS NULL AND COALESCE(source, 'official') <> 'replaced'"
        )
    except Exception:
        # Minimal SQLite unit test fixture without source/replaced_by columns.
        cursor.execute("SELECT card_id, name FROM cards")
    return {r['card_id']: r['name'] for r in cursor.fetchall()}


def _has_staging_tables(conn):
    if not isinstance(getattr(conn, 'server_version', None), int):
        return False
    return (
        _db.has_table(conn, 'deck_search_index_staging')
        and _db.has_table(conn, 'deck_search_index_state')
    )


def _rebuild_with_staging(conn, *, batch_hook=None):
    cursor = conn.cursor()
    cursor.execute("SELECT active_generation FROM deck_search_index_state WHERE id = 1")
    state_row = cursor.fetchone()
    next_gen = int((state_row or {}).get('active_generation') or 0) + 1
    cursor.execute("DELETE FROM deck_search_index_staging WHERE generation >= %s", (next_gen,))
    conn.commit()

    card_names = _load_card_names(cursor)
    mapping = {}
    seen_generations = {}
    expected_by_deck = {}
    last_id = 0
    batch_size = 500
    total = 0

    while True:
        jobs.checkpoint()
        cursor.execute(
            """
            SELECT id, card_list, detail_generation
            FROM imported_decks
            WHERE id > %s
            ORDER BY id ASC
            LIMIT %s
            """,
            (last_id, batch_size),
        )
        rows = cursor.fetchall()
        if not rows:
            break
        stage_batch = []
        for row in rows:
            deck_id = row['id']
            last_id = deck_id
            seen_generations[deck_id] = int(row.get('detail_generation') or 0)
            deck_entries = _deck_index_entries(cursor, row, card_names, mapping)
            expected_by_deck[deck_id] = {(name): count for _, name, count in deck_entries}
            stage_batch.extend(deck_entries)
            total += 1
        if stage_batch:
            write_staging_rows(cursor, next_gen, stage_batch, strict=True)
        conn.commit()
        if batch_hook is not None:
            batch_hook(next_gen, total)

    # Atomic catch-up, verification, and swap in ONE single transaction.
    # Live readers never see an empty deck_search_index thanks to PostgreSQL MVCC.
    jobs.checkpoint()
    cursor.execute("SELECT active_generation FROM deck_search_index_state WHERE id = 1 FOR UPDATE")
    card_names = _load_card_names(cursor)

    cursor.execute("SELECT id, card_list, detail_generation FROM imported_decks ORDER BY id ASC FOR SHARE")
    current_rows = cursor.fetchall()
    current_ids = set()
    for row in current_rows:
        deck_id = row['id']
        current_ids.add(deck_id)
        cur_gen = int(row.get('detail_generation') or 0)
        if deck_id not in seen_generations or seen_generations[deck_id] != cur_gen:
            cursor.execute(
                "DELETE FROM deck_search_index_staging WHERE generation = %s AND deck_id = %s",
                (next_gen, deck_id),
            )
            deck_entries = _deck_index_entries(cursor, row, card_names, mapping)
            expected_by_deck[deck_id] = {name: count for _, name, count in deck_entries}
            if deck_entries:
                write_staging_rows(cursor, next_gen, deck_entries, strict=True)
            seen_generations[deck_id] = cur_gen

    removed_ids = [did for did in list(expected_by_deck) if did not in current_ids]
    if removed_ids:
        cursor.execute(
            "DELETE FROM deck_search_index_staging WHERE generation = %s AND deck_id = ANY(%s)",
            (next_gen, removed_ids),
        )
        for did in removed_ids:
            expected_by_deck.pop(did, None)

    # Verify staging totals match per-deck per-card expected totals before swap.
    cursor.execute(
        "SELECT deck_id, card_name, count FROM deck_search_index_staging WHERE generation = %s",
        (next_gen,),
    )
    actual_by_deck = {}
    for row in cursor.fetchall():
        cnt = int(row['count'])
        if cnt <= 0:
            raise RuntimeError(f"Non-positive staging count for deck {row['deck_id']}")
        actual_by_deck.setdefault(row['deck_id'], {})[row['card_name']] = cnt

    expected_non_empty = {did: counts for did, counts in expected_by_deck.items() if counts}
    if actual_by_deck != expected_non_empty:
        raise RuntimeError("Staging search index verification mismatch")

    cursor.execute("DELETE FROM deck_search_index")
    cursor.execute(
        """
        INSERT INTO deck_search_index (deck_id, card_name, count)
        SELECT deck_id, card_name, count
        FROM deck_search_index_staging
        WHERE generation = %s
        """,
        (next_gen,),
    )
    cursor.execute(
        "UPDATE deck_search_index_state SET active_generation = %s, rebuilt_at = CURRENT_TIMESTAMP WHERE id = 1",
        (next_gen,),
    )
    cursor.execute("DELETE FROM deck_search_index_staging WHERE generation <= %s", (next_gen,))
    conn.commit()
    return jobs.result(updated=len(current_ids), generation=next_gen, indexed_decks=len(actual_by_deck))


def _rebuild_single_transaction(conn):
    """Fallback atomic rebuild for minimal SQLite test fixtures without 009 staging tables."""
    cursor = conn.cursor()
    card_names = _load_card_names(cursor)
    cursor.execute("SELECT id, card_list FROM imported_decks WHERE card_list IS NOT NULL AND card_list != '[]'")
    rows = cursor.fetchall()
    mapping = {}
    aggregated = []
    for row in rows:
        aggregated.extend(_deck_index_entries(cursor, row, card_names, mapping))
    cursor.execute("DELETE FROM deck_search_index")
    for deck_id, card_name, count in aggregated:
        cursor.execute(DECK_SEARCH_INDEX_SET_SQL, (deck_id, card_name, count))
    conn.commit()
    return jobs.result(updated=len(rows))


def _rebuild(*, batch_hook=None):
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('DB connection failed')
    try:
        if _has_staging_tables(conn):
            return _rebuild_with_staging(conn, batch_hook=batch_hook)
        return _rebuild_single_transaction(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    if not rebuild()['success']:
        raise SystemExit(1)
