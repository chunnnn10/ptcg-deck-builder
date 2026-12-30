"""JP/EN 來源卡 → 繁中卡 的本地綁定。

第一次可以打 TCGDex；結果寫入 card_locale_bindings。
之後同一 source_key（系列+編號，不是純卡名）只讀本地。
Admin 可批准、否決或手動改綁。
"""
from __future__ import annotations

import json

from .card_identity._db import as_dict, execute, has_table
from .card_identity.keys import normalize_set_code, normalize_set_number


def source_key(lang: str | None, set_code: str | None, set_number: str | None) -> str | None:
    lang = (lang or "jp").strip().lower() or "jp"
    code, number = normalize_set_code(set_code), normalize_set_number(set_number)
    if not code or number in ("", "0"):
        return None
    return f"{lang}|{code}|{number}"


def _row_to_dict(row) -> dict | None:
    if not row:
        return None
    item = dict(row)
    for key in ("created_at", "reviewed_at"):
        if item.get(key):
            item[key] = str(item[key])
    return item


def get_binding(cursor, key: str | None) -> dict | None:
    if not key:
        return None
    if not has_table(cursor.connection, 'card_locale_bindings'):
        return None
    execute(cursor, "SELECT * FROM card_locale_bindings WHERE source_key = %s", (key,))
    row = cursor.fetchone()
    return _row_to_dict(as_dict(cursor, row)) if row else None


def upsert_binding(
    cursor,
    *,
    key: str,
    source_lang: str = "jp",
    source_set_code: str = "",
    source_set_number: str = "",
    source_name: str = "",
    tw_card_id: str | None = None,
    tw_name: str = "",
    tw_set_code: str = "",
    tw_set_number: str = "",
    status: str = "pending",
    method: str = "auto",
    context: str = "",
    logical_card_key: str | None = None,
    printing_id: str | None = None,
) -> None:
    """Keep pre-006 calls valid and never undo a reviewed decision on an automatic refresh."""
    fields = ['source_key', 'source_lang', 'source_set_code', 'source_set_number', 'source_name',
              'tw_card_id', 'tw_name', 'tw_set_code', 'tw_set_number', 'status', 'method', 'context']
    values = [key, source_lang, source_set_code, source_set_number, source_name,
              tw_card_id, tw_name, tw_set_code, tw_set_number, status, method, context]
    if logical_card_key or printing_id:
        fields.extend(['logical_card_key', 'printing_id'])
        values.extend([logical_card_key, printing_id])
    updates = ', '.join(f"{col} = COALESCE(NULLIF(excluded.{col}, ''), card_locale_bindings.{col})"
                        for col in fields[4:])
    execute(cursor, f"""
        INSERT INTO card_locale_bindings ({', '.join(fields)})
        VALUES ({', '.join(['%s'] * len(fields))})
        ON CONFLICT (source_key) DO UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP
        WHERE COALESCE(card_locale_bindings.status, '') NOT IN ('approved', 'rejected')
    """, tuple(values))


def list_bindings(status: str | None = None, limit: int = 100) -> list[dict]:
    import database
    conn = database.get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        if status:
            cursor.execute(
                """
                SELECT * FROM card_locale_bindings
                WHERE status = %s
                ORDER BY updated_at DESC NULLS LAST, id DESC
                LIMIT %s
                """,
                (status, limit),
            )
        else:
            cursor.execute(
                """
                SELECT * FROM card_locale_bindings
                ORDER BY
                    CASE status WHEN 'pending' THEN 0 WHEN 'unresolved' THEN 1 ELSE 2 END,
                    updated_at DESC NULLS LAST
                LIMIT %s
                """,
                (limit,),
            )
        rows = [_row_to_dict(row) for row in cursor.fetchall()]
        for item in rows:
            tw_file = ""
            jp_file = ""
            if item.get("tw_card_id"):
                cursor.execute("SELECT image_file FROM cards WHERE card_id = %s", (item["tw_card_id"],))
                found = cursor.fetchone()
                if found:
                    tw_file = found.get("image_file") or ""
            cursor.execute(
                """
                SELECT image_file FROM jp_cards
                WHERE name = %s
                   OR (
                        LOWER(COALESCE(set_code,'')) = LOWER(%s)
                    AND split_part(COALESCE(set_number,''), '/', 1) = split_part(%s, '/', 1)
                   )
                ORDER BY CASE WHEN COALESCE(image_file,'') <> '' THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (item.get("source_name") or "", item.get("source_set_code") or "", item.get("source_set_number") or ""),
            )
            found = cursor.fetchone()
            if found:
                jp_file = found.get("image_file") or ""
            item["tw_image_url"] = f"/images/{tw_file}" if tw_file else ""
            item["jp_image_url"] = (jp_file if jp_file.startswith(("http://", "https://"))
                                    else f"/images_jp/{jp_file}" if jp_file else "")
        return rows
    except Exception:
        return []
    finally:
        conn.close()


def decide(conn, source, key, target, status, priority, confidence, evidence, actor):
    """The versioned decision is the serialization point, not the legacy projection."""
    from services.card_identity import hooks, _db
    row = _db.one(conn, '''INSERT INTO mapping_decisions AS d
        (source,external_key,target_id,status,priority,confidence,evidence,actor)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(source,external_key) DO UPDATE SET
        target_id=excluded.target_id,status=excluded.status,priority=excluded.priority,
        confidence=excluded.confidence,evidence=excluded.evidence,actor=excluded.actor,
        version=d.version+1,decided_at=CURRENT_TIMESTAMP
        WHERE d.priority<=excluded.priority AND (d.target_id,d.status,d.priority,d.confidence,d.evidence)
        IS DISTINCT FROM (excluded.target_id,excluded.status,excluded.priority,excluded.confidence,excluded.evidence)
        RETURNING *''', source, str(key), target, status, priority, confidence, json.dumps(evidence), actor)
    if row:
        hooks.enqueue(conn, 'mapping', source+':'+str(key), row['version'],
                      {k: row[k] for k in ('source','external_key','version')})
    else:
        row = _db.one(conn, 'SELECT * FROM mapping_decisions WHERE source=%s AND external_key=%s', source, str(key))
    return row


def _project_ll(conn, row):
    from services.card_identity import _db
    lang, code, number = row['external_key'].split('|')
    ids = [r['id'] for r in _db.rows(conn, '''SELECT id,set_number FROM limitless_deck_cards
             WHERE binding_source='limitless' AND language=%s AND upper(trim(set_code))=%s FOR UPDATE''', lang, code)
           if normalize_set_number(r['set_number']) == number]
    if ids:
        target = row['target_id'] if row['status'] == 'approved' else None
        conn.cursor().execute('UPDATE limitless_deck_cards SET local_tw_card_id=%s WHERE id=ANY(%s)', (target, ids))


def reproject(conn, payload):
    """Rebuild only affected materialized reads, never published JSON or workspace history."""
    from services.card_identity import _db
    from services.deck_importer.card_resolver import normalized_id, resolve_variant
    from services.provisional_cards import _index
    row = _db.one(conn, '''SELECT * FROM mapping_decisions WHERE source=%s AND external_key=%s
                        AND version=%s FOR UPDATE''', payload['source'], payload['external_key'], payload['version'])
    if not row:
        return
    if row['source'] == 'limitless':
        _project_ll(conn, row)
    elif row['source'] == 'ptcgtw_variant':
        vid = int(row['external_key'])
        cur = conn.cursor()
        for deck in _db.rows(conn, '''SELECT id,card_list FROM imported_decks WHERE card_list ~ %s
                                    ORDER BY id FOR UPDATE''', rf'"id"\s*:\s*"?(v_)?{vid}([^0-9]|$)'):
            entries = json.loads(deck['card_list'])
            if not any(normalized_id(e['id']) == vid for e in entries):
                continue
            cur.execute('DELETE FROM deck_cards WHERE deck_id=%s', (deck['id'],))
            for entry in entries:
                match = resolve_variant(cur, entry['id'], write_mapping=False)
                if match['local_card_id']:
                    cur.execute('INSERT INTO deck_cards(deck_id,local_card_id,quantity) VALUES(%s,%s,%s)',
                                (deck['id'], match['local_card_id'], int(entry['c'])))
            _index(cur, [deck['id']])


def review_binding(binding_id: int, *, action: str, tw_card_id: str | None = None, reviewer: str = '') -> tuple[bool, str]:
    from services.card_identity import _db, CardIdentityHub
    from services.card_identity.hooks import local_identity
    from services.crawler.ledger import connection
    if action not in ('approve', 'reject'):
        return False, '無效操作'
    try:
        with connection(write=True) as conn:
            row = _db.one(conn, 'SELECT * FROM card_locale_bindings WHERE id=%s FOR UPDATE', binding_id)
            if not row or row['source_lang'] not in ('jp','en'):
                raise ValueError('找不到可覆核的來源')
            key = source_key(row['source_lang'], row['source_set_code'], row['source_set_number'])
            if not key or key != row['source_key']:
                raise ValueError('來源印刷不一致')
            target, card, identity = None, {}, {}
            if action == 'approve':
                target = str(tw_card_id or row['tw_card_id'] or '')
                card = _db.one(conn, """SELECT * FROM cards WHERE card_id=%s AND source='official'
                                 AND replaced_by IS NULL FOR SHARE""", target)
                if not card:
                    raise ValueError('繁中卡不存在或已失效')
                identity = local_identity(CardIdentityHub(conn), target)
                if not identity:
                    raise ValueError('缺少卡牌身份')
            status = 'approved' if target else 'rejected'
            decision = decide(conn, 'limitless', key, target, status, 30, 1, {'binding_id': binding_id}, reviewer)
            conn.cursor().execute('''UPDATE card_locale_bindings SET status=%s,tw_card_id=%s,tw_name=%s,
                     tw_set_code=%s,tw_set_number=%s,method='admin',reviewed_at=CURRENT_TIMESTAMP,
                     reviewed_by=%s,logical_card_key=%s,printing_id=%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s''',
                     (status,target,card.get('name'),card.get('set_code'),card.get('set_number'),reviewer,
                      identity.get('logical_card_key'),identity.get('printing_id'),binding_id))
            _project_ll(conn, decision)
        return True, '已更新'
    except ValueError as exc:
        return False, str(exc)
    except Exception:
        import logging
        logging.exception('Binding review failed')
        return False, '無法更新綁定'
