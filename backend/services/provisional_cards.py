"""
未發售卡：admin 上傳圖片 → AI 結構化 → 臨時入 cards。
Only unique, rule-equivalent official printings can promote an active draft card.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import contextmanager
from typing import Any

import config
import database
from services import workspace
from services.card_identity import _db
from services.card_identity import CardIdentityHub
from services.card_identity.keys import make_jp_pivot_key
from services.card_identity.hooks import try_hub
from services.crawler import ledger, images


def normalize_card_name(value: str | None) -> str:
    text = re.sub(r"\s+", "", str(value or ""))
    text = text.replace("（", "(").replace("）", ")")
    return text.lower()


def _parse_json_object(text: str) -> dict:
    raw = str(text or "").strip()
    if not raw:
        return {}
    raw = raw.replace("```json", "```").strip()
    if "```" in raw:
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
    match = re.search(r"\{.*\}", raw, re.S)
    if match:
        raw = match.group(0)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def extract_from_image(image_bytes: bytes, mime: str = "image/jpeg") -> dict:
    import base64
    from services.ai_assistant.client import chat_completion

    encoded = base64.b64encode(image_bytes).decode("ascii")
    prompt = (
        "這是一張尚未正式收錄資料庫的寶可夢 TCG 卡片圖。"
        "請只輸出 JSON，不要解釋。欄位："
        '{"name":"中文名或圖上主標題","japanese_name":"日文名若有",'
        '"english_name":"英文名若有","card_type":"Pokémon|Trainer|Energy",'
        '"sub_type":"Basic|Stage 1|Stage 2|Item|Supporter|Stadium|Tool|Special|Basic Energy",'
        '"hp":0,"element_type":"Grass|Fire|Water|Lightning|Psychic|Fighting|Darkness|Metal|Fairy|Dragon|Colorless",'
        '"rarity":"","set_code":"","set_number":"","description":"訓練家或能量效果",'
        '"skills":[{"type":"ability|attack","name":"","cost":["Fire"],"damage":"","effect":""}]}'
        "cost 用英文屬性。看不到的欄位用空字串或 0。"
    )
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
        ],
    }]
    content = chat_completion(messages, temperature=0.1, role="vision")
    parsed = _parse_json_object(content)
    if not parsed:
        raise ValueError("AI 未能從圖片抽出卡牌資料")
    parsed["raw_ai_text"] = content
    return parsed


def _next_temp_id(cursor) -> str:
    token = uuid.uuid4().hex[:10]
    return f"prov_{token}"


def save_provisional(parsed: dict, image_filename: str, created_by: str | None = None, approve: bool = True) -> dict:
    with ledger.connection(write=True) as conn:
        return insert_provisional(conn, parsed, image_filename, created_by, approve)


def insert_provisional(conn, parsed, image_filename, created_by, approve=True, temp_id=None):
    from services.crawler.crawler import validate_card, write_card
    cursor = conn.cursor()
    temp_id = temp_id or _next_temp_id(cursor)
    skills = validate_card(parsed)
    card_type, name = parsed['card_type'], parsed['name'].strip()
    status = "approved" if approve else "pending"
    cursor.execute(
        """
        INSERT INTO provisional_cards (
            temp_card_id, name, japanese_name, english_name, card_type, sub_type,
            hp, element_type, skills_json, rarity, set_code, set_number,
            description, image_file, raw_ai_json, status, created_by
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        RETURNING id
        """,
        (
            temp_id,
            name,
            parsed.get("japanese_name") or "",
            parsed.get("english_name") or "",
            card_type,
            parsed.get("sub_type") or "",
            int(parsed.get("hp") or 0) or None,
            parsed.get("element_type") or "",
            json.dumps(skills, ensure_ascii=False),
            parsed.get("rarity") or "",
            parsed.get("set_code") or "",
            str(parsed.get("set_number") or ""),
            parsed.get("description") or "",
            image_filename,
            json.dumps(parsed, ensure_ascii=False),
            status,
            created_by or "",
        ),
    )
    if not cursor.fetchone():
        raise RuntimeError('Missing provisional row')
    if approve:
        row = {k: parsed.get(k) for k in ('name','card_type','sub_type','hp','element_type','rarity',
                                          'set_code','set_number','japanese_name','description')}
        row.update(card_id=temp_id, image_file=image_filename, image_status='ready', skills=skills,
                   source='provisional', set_name=parsed.get('set_name') or parsed.get('set_code') or '臨時卡')
        write_card(conn, row)
    else:
        row = _db.one(conn, 'SELECT * FROM provisional_cards WHERE temp_card_id=%s', temp_id)
        if _db.has_table(conn, 'card_printings'):
            CardIdentityHub(conn).upsert_card_record({**row, 'card_id': temp_id}, region='prov')
    return {
        "temp_card_id": temp_id,
        "name": name,
        "card_type": card_type,
        "status": status,
        "image_file": image_filename,
        "parsed": parsed,
    }


def list_provisional(limit: int = 100) -> list[dict]:
    conn = database.get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM provisional_cards
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get("created_at"):
                item["created_at"] = str(item["created_at"])
            rows.append(item)
        return rows
    except Exception as exc:
        # 唔可以靜默吞錯：壞 query 同「冇資料」必須分得開。
        print(f">>> [Provisional] list_provisional failed: {exc}", flush=True)
        return []
    finally:
        conn.close()


def add_with_image(form, raw, actor):
    """Validate provenance before creating a new immutable blob. No client-supplied identity keys."""
    from services.crawler.crawler import validate_card, write_card
    mode = form.get('mode')
    key = (form.get('card_id') or '').strip()
    if (mode not in ('new', 'variant') or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', key)
            or key.isdecimal() or key.lower().startswith('jp')):
        raise ValueError('Invalid mode or reserved card ID')
    filename = images.filename(key)
    try:
        with ledger.connection(write=True) as conn:
            if _db.one(conn, 'SELECT 1 FROM cards WHERE card_id=%s', key):
                raise ValueError('Card ID already exists')
            if mode == 'variant':
                source = _db.one(conn, """SELECT * FROM cards WHERE card_id=%s AND source='official'
                    AND replaced_by IS NULL AND card_id ~ '^[0-9]+$' FOR SHARE""", form.get('source_card_id'))
                if not source or not source['set_code'] or not source['set_number']:
                    raise ValueError('Missing official source printing')
                card = dict(source, card_id=key, source='variant', image_file=filename, image_url='', image_status='ready')
            else:
                card = {k: (form.get(k) or '').strip() for k in ('name','japanese_name','english_name','sub_type','card_type','element_type',
                         'set_number','set_code','set_name','description','rarity')}
                card['hp'] = int(form.get('hp') or 0)
                card['skills'] = json.loads(form.get('skills_data') or '[]')
                card['description'] = card['description'] or form.get('skill_text', '')
            validate_card(card)
            images.publish(raw, os.path.join(config.IMAGE_FOLDER, filename))
            if mode == 'variant':
                write_card(conn, card)
            else:
                insert_provisional(conn, card, filename, actor, temp_id=key)
    except BaseException:
        images.discard(config.IMAGE_FOLDER, filename)
        raise
    return filename


def _refresh(payload, replacements):
    """Copy-on-read; never modify a nested snapshot or replace an unrelated object ID."""
    if isinstance(payload, str):
        try:
            nested = json.loads(payload)
        except ValueError:
            return payload, 0
        if not isinstance(nested, (list, dict)):
            return payload, 0
        value, count = _refresh(nested, replacements)
        return (json.dumps(value, ensure_ascii=False), count) if count else (payload, 0)
    if isinstance(payload, list):
        items = [_refresh(item, replacements) for item in payload]
        return [v for v, _ in items], sum(n for _, n in items)
    if not isinstance(payload, dict):
        return payload, 0
    out = dict(payload)
    keys = ('card_id','local_card_id','local_tw_card_id','id')
    for key in keys:
        old = str(payload.get(key) or '')
        if old in replacements:
            card = replacements[old]
            for k in keys:
                if str(out.get(k)) == old:
                    out[k] = card['card_id']
            for k in ('logic', 'logic_json', 'predicates', 'logical_card_key', 'printing_id', 'image', 'imageUrl'):
                out.pop(k, None)
            out.update(card, skills=card.get('skills_json') or [], language='tw',
                       image_url='/images/' + card['image_file'] if card.get('image_file') else card.get('image_url') or '')
            return out, 1
    count = 0
    for k, item in payload.items():
        if isinstance(item, (list, dict)) or k in ('content','deck','cards','content_json'):
            out[k], delta = _refresh(item, replacements)
            count += delta
    return out, count


def resolve_snapshot(conn, payload, *, policy='original'):
    if policy == 'original':
        return payload
    if policy != 'current':
        raise ValueError('Invalid redirect policy')
    rows = _db.rows(conn, '''SELECT d.source_id,c.* FROM card_redirects d JOIN cards c ON c.card_id=d.target_id
        WHERE c.source='official' AND c.replaced_by IS NULL AND strpos(%s,d.source_id)>0''',
        json.dumps(payload, ensure_ascii=False))
    return _refresh(payload, {r.pop('source_id'): r for r in rows})[0]


def _pivot(card):
    return make_jp_pivot_key(card.get('set_code'), card.get('set_number'))


def _rules(card):
    skills = card.get('skills_json') or []
    if isinstance(skills, str):
        skills = json.loads(skills)
    effect = (card.get('description') or '').strip()
    kind = card.get('card_type')
    if not isinstance(skills, list) or not kind or not card.get('sub_type'):
        return None
    if kind == 'Pokémon' and not (card.get('hp') and card.get('element_type') and skills):
        return None
    if not effect and not any(isinstance(s, dict) and (s.get('damage') or s.get('effect') or s.get('text'))
                              for s in skills):
        return None
    return ledger.digest([kind, card['sub_type'], card.get('hp') or 0, card.get('element_type') or '', skills, effect])


def _index(cur, ids):
    if ids:
        cur.execute('DELETE FROM deck_search_index WHERE deck_id=ANY(%s)', (ids,))
        cur.execute('''INSERT INTO deck_search_index(deck_id,card_name,count)
            SELECT d.deck_id,c.name,sum(d.quantity) FROM deck_cards d JOIN cards c ON d.local_card_id=c.card_id
            WHERE d.deck_id=ANY(%s) GROUP BY d.deck_id,c.name''', (ids,))


# Only these keyed references can be changed/reverted. Published decks and timeline are not projections.
_REFS = {'deck_cards': ('id','local_card_id'), 'id_mapping': ('external_variant_id','local_card_id'),
         'limitless_deck_cards': ('id','local_tw_card_id'), 'card_role_tags': ('id','card_id')}


def _advance_draft(cur, draft, value, action):
    info = workspace.inspect_content(value, legacy=False)
    original = workspace.inspect_content(draft['content'], legacy=draft['card_count'] is None)
    if info['read_only'] or info['card_count'] != original['card_count']:
        raise ValueError('Unsafe draft projection')
    workspace.baseline(cur, draft)
    _, snapshot = workspace.advance(cur, draft, name=draft['name'], parent=draft['parent_id'], order=draft['sort_order'],
                                    content=value, count=info['card_count'], action=action, source='promotion', promotion=True)
    return snapshot['id']


def _project(conn, temp, official, evidence):
    cur = conn.cursor()
    old, new = temp['temp_card_id'], official['card_id']
    before = {'temporary': temp, 'drafts': {}, 'refs': {}, 'tags': [], 'aliases': [], 'bindings': []}
    after = {'official': official, 'drafts': {}}
    count = 0
    for draft in _db.rows(conn, """SELECT * FROM user_workspace
            WHERE item_type='deck' AND deleted_at IS NULL AND strpos(content,%s)>0 ORDER BY id FOR UPDATE""", old):
        info = workspace.inspect_content(draft['content'], legacy=draft['card_count'] is None)
        # Never rewrite explicit printing references, sourceRef, damaged or ambiguous drafts.
        if info['read_only'] or not isinstance(info['content'], list) or any(
                'printingId' in line or 'printing_id' in line for line in info['content']):
            continue
        # Only direct card references, not an ID inside an unrelated note.
        cards = info['content']
        delta = 0
        for index, card in enumerate(cards):
            if str(card.get('card_id') or card.get('id')) == old:
                cards[index], changed = _refresh(card, {old: official})
                delta += changed
        if delta:
            key = draft['id']
            # The global promotion ledger must not retain another copy of a
            # user's private deck after the account and its snapshots are gone.
            before['drafts'][key] = {k: draft[k] for k in ('promotion_revision','revision')}
            tid = _advance_draft(cur, draft, workspace.encode(cards), '轉正')
            after['drafts'][key] = {'timeline_id': tid}
            count += delta
    cur.execute('''DELETE FROM card_role_tags t USING card_role_tags o WHERE t.card_id=%s AND o.card_id=%s
        AND t.role=o.role AND t.params IS NOT DISTINCT FROM o.params RETURNING t.*''', (old, new))
    before['tags'] = cur.fetchall()
    affected = []
    for table, (pk, col) in _REFS.items():
        cur.execute(f'UPDATE {table} SET {col}=%s WHERE {col}=%s RETURNING *', (new, old))
        changed = cur.fetchall()
        before['refs'][table] = [r[pk] for r in changed]
        if table == 'deck_cards':
            _index(cur, list({r['deck_id'] for r in changed}))
        if table == 'limitless_deck_cards':
            affected = [r['deck_id'] for r in changed if r['deck_id'] is not None]
    cur.execute('DELETE FROM card_role_label_progress WHERE card_id IN (%s,%s)', (old, new))
    if _db.has_table(conn, 'ai_embeddings'):
        cur.execute('''DELETE FROM ai_embeddings WHERE (source_type='card' AND language='tw' AND source_id IN (%s,%s))
            OR (source_type='meta_deck' AND source_id=ANY(%s)) OR strpos(metadata::text,%s)>0''', (old,new,affected,old))
    cur.execute("UPDATE cards SET source='replaced',replaced_by=%s WHERE card_id=%s AND source='provisional'", (new, old))
    if cur.rowcount != 1:
        raise ValueError('Missing provisional projection')
    cur.execute("UPDATE provisional_cards SET status='replaced',replaced_by=%s WHERE temp_card_id=%s", (new,old))
    hub = CardIdentityHub(conn)
    hub.upsert_card_record(official)
    before['aliases'] = list(_db.rows(conn, 'SELECT * FROM external_card_aliases WHERE printing_id=%s', 'prov:'+old))
    before['bindings'] = list(_db.rows(conn, 'SELECT * FROM card_locale_bindings WHERE printing_id=%s OR tw_card_id=%s',
                                      'prov:'+old, old))
    if not hub.replace_provisional_identity(old, new):
        raise RuntimeError('Cannot redirect provisional printing')
    cur.execute("INSERT INTO card_redirects(source_id,target_id,reason) VALUES(%s,%s,'promotion')", (old,new))
    cur.execute('''UPDATE mapping_decisions SET target_id=%s,version=version+1,decided_at=CURRENT_TIMESTAMP
                   WHERE target_id=%s RETURNING source,external_key,version''', (new,old))
    before['decisions'] = cur.fetchall()
    cur.execute('''INSERT INTO card_promotions(temp_id,official_id,evidence,before_state,after_state,actor,source)
                   VALUES(%s,%s,%s,%s,%s,'system:promotion-v1','official_tw')''',
                (old,new,json.dumps(evidence),json.dumps(before,default=str),json.dumps(after,default=str)))
    return count


def promote(conn, official_id):
    result = {'replaced': 0, 'remapped': 0}
    official = _db.one(conn, """SELECT * FROM cards WHERE card_id=%s AND source='official' AND replaced_by IS NULL
                              AND card_id ~ '^[0-9]+$' FOR UPDATE""", str(official_id))
    if not official:
        return result
    pivot = _pivot(official)
    fingerprint = _rules(official)
    names = {normalize_card_name(official.get(k)) for k in ('name','japanese_name')} - {''}
    # Only lock rows selected by normalized name or printing, never the whole pending queue.
    candidates = list(_db.rows(conn, r"""SELECT * FROM provisional_cards p
        WHERE status IN ('approved','pending') AND replaced_by IS NULL AND (
          (upper(set_code)=upper(%s) AND ltrim(split_part(set_number,'/',1),'0')=ltrim(split_part(%s,'/',1),'0'))
          OR EXISTS (SELECT 1 FROM unnest(ARRAY[p.name,p.japanese_name,p.english_name]) n
              WHERE lower(regexp_replace(translate(n,'（）','()'),'\s','','g'))=ANY(%s)))
        ORDER BY temp_card_id FOR UPDATE""", official['set_code'], official['set_number'], sorted(names)))
    if not candidates:
        return result
    owners = [r for r in _db.rows(conn, """SELECT set_code,set_number FROM cards WHERE source='official'
                AND replaced_by IS NULL AND upper(set_code)=upper(%s)""", official['set_code']) if _pivot(r) == pivot]
    unique = len(owners) == 1 and sum(_pivot(r) == pivot for r in candidates) == 1
    for row in candidates:
        key = row['temp_card_id']
        if not (unique and pivot and fingerprint and row['status'] == 'approved' and _pivot(row) == pivot
                and normalize_card_name(row['name']) == normalize_card_name(official['name'])
                and _rules(row) == fingerprint):
            conn.cursor().execute("UPDATE provisional_cards SET status='review_required' WHERE temp_card_id=%s", (key,))
            continue
        result['remapped'] += _project(conn, row, official, {'printing': pivot, 'rules_hash': fingerprint,
                                                              'policy': 'unique-approved-v1'})
        result['replaced'] += 1
    return result


def replace_if_official_match(official_name, official_card_id):
    """Legacy entry point. Supplied name is never evidence. Pre-008 databases fail closed."""
    with ledger.connection(write=True) as conn:
        if not _db.has_table(conn, 'card_promotions'):
            return {'replaced': 0, 'remapped': 0}
        return promote(conn, official_card_id)


def reverse_promotion(conn, promotion_id, actor):
    """Compensating transaction; refuse to overwrite edits made after promotion."""
    if not str(actor or '').strip():
        raise ValueError('Operator required')
    with _db.savepoint(conn):
        row = _db.one(conn, 'SELECT * FROM card_promotions WHERE id=%s AND reversed_at IS NULL FOR UPDATE', promotion_id)
        if not row:
            return False
        before = json.loads(row['before_state']) if isinstance(row['before_state'], str) else row['before_state']
        after = json.loads(row['after_state']) if isinstance(row['after_state'], str) else row['after_state']
        old, new = row['temp_id'], row['official_id']
        cur = conn.cursor()
        for key, draft in sorted(before['drafts'].items()):
            projected = after['drafts'][key]
            if isinstance(projected, dict):
                current = _db.one(conn, '''SELECT w.*,prev.content_json AS original FROM user_workspace w
                    JOIN user_workspace_timeline t ON t.id=%s AND t.item_id=w.id AND t.user_id=w.user_id
                         AND t.revision=w.revision AND t.content_json=w.content
                    JOIN user_workspace_timeline prev ON prev.item_id=w.id AND prev.user_id=w.user_id
                         AND prev.revision=w.revision-1
                    WHERE w.id=%s AND w.item_type='deck' AND w.deleted_at IS NULL AND w.promotion_revision=%s
                         AND w.revision=%s FOR UPDATE OF w''', projected['timeline_id'], key,
                         draft['promotion_revision']+1, draft['revision']+1)
            else:
                # Pre-010 ledger: match the exact post-image and untouched cut-over revision only.
                current = _db.one(conn, '''SELECT w.*, %s::text AS original FROM user_workspace w
                    WHERE id=%s AND item_type='deck' AND deleted_at IS NULL AND content=%s
                    AND promotion_revision=%s AND revision=1 FOR UPDATE''', draft['content'], key,
                    projected, draft['promotion_revision']+1)
            if not current:
                raise ValueError('Draft edited since promotion')
            _advance_draft(cur, current, current['original'], '撤回轉正')
        for table, (pk, col) in _REFS.items():
            ids = before['refs'][table]
            if not ids:
                continue
            cur.execute(f'UPDATE {table} SET {col}=%s WHERE {col}=%s AND {pk}=ANY(%s) RETURNING *', (old,new,ids))
            if cur.rowcount != len(ids):
                raise ValueError('Reference changed since promotion')
            if table == 'deck_cards':
                _index(cur, list({r['deck_id'] for r in cur.fetchall()}))
        for tag in before['tags']:
            cur.execute('INSERT INTO card_role_tags SELECT * FROM jsonb_populate_record(NULL::card_role_tags,%s)',
                        (json.dumps(tag),))
        cur.execute('DELETE FROM card_role_label_progress WHERE card_id IN (%s,%s)', (old,new))
        if _db.has_table(conn, 'ai_embeddings'):
            cur.execute("""DELETE FROM ai_embeddings WHERE (source_type='card' AND language='tw' AND source_id IN (%s,%s))
                         OR (source_type='meta_deck' AND source_id IN (SELECT deck_id FROM limitless_deck_cards
                         WHERE local_tw_card_id=%s AND deck_id IS NOT NULL)) OR strpos(metadata::text,%s)>0""",
                        (old,new,old,old))
        for decision in before['decisions']:
            cur.execute('''UPDATE mapping_decisions SET target_id=%s,version=version+1,decided_at=CURRENT_TIMESTAMP
                        WHERE source=%s AND external_key=%s AND version=%s AND target_id=%s''',
                        (old,decision['source'],decision['external_key'],decision['version'],new))
            if cur.rowcount != 1:
                raise ValueError('Decision changed since promotion')
        cur.execute("DELETE FROM card_redirects WHERE source_id=%s AND target_id=%s AND reason='promotion'", (old,new))
        if cur.rowcount != 1:
            raise ValueError('Redirect changed since promotion')
        cur.execute("UPDATE cards SET source='provisional',replaced_by=NULL WHERE card_id=%s AND replaced_by=%s RETURNING *", (old,new))
        card = cur.fetchone()
        if not card:
            raise ValueError('Card changed since promotion')
        cur.execute("UPDATE provisional_cards SET status='review_required',replaced_by=NULL WHERE temp_card_id=%s", (old,))
        cur.execute("DELETE FROM external_card_aliases WHERE source='provisional' AND external_key=%s", (old,))
        hub = CardIdentityHub(conn)
        identity = hub.upsert_card_record(card, region='prov')
        for alias in before['aliases']:
            hub.bind_alias(alias['source'], alias['external_key'], **identity,
                           **{key:alias[key] for key in ('locale','display_name','set_code','set_number','extra_json','confidence')})
        for binding in before['bindings']:
            same_prov = binding.get('printing_id') == 'prov:' + old
            logical = identity['logical_card_key'] if same_prov else binding.get('logical_card_key')
            printing = identity['printing_id'] if same_prov else binding.get('printing_id')
            cur.execute('''UPDATE card_locale_bindings SET tw_card_id=%s,tw_name=%s,tw_set_code=%s,tw_set_number=%s,
                            logical_card_key=%s,printing_id=%s,updated_at=CURRENT_TIMESTAMP
                            WHERE id=%s AND reviewed_at IS NOT DISTINCT FROM %s''',
                        (binding['tw_card_id'],binding['tw_name'],binding['tw_set_code'],binding['tw_set_number'],
                         logical,printing,binding['id'],binding['reviewed_at']))
            if cur.rowcount != 1:
                raise ValueError('Binding changed since promotion')
        cur.execute('UPDATE card_promotions SET reversed_at=CURRENT_TIMESTAMP,reversed_by=%s WHERE id=%s', (actor,promotion_id))
    return True
