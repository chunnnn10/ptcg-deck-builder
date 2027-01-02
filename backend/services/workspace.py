"""One transaction per owner command. No Flask, implicit commit or fallback writes.

The users row serializes namespace changes (including moves of *different*
folders and account deletion). Individual documents also have a SQL revision
fence: background card promotions don't need the namespace lock. Legacy TEXT is
never normalized in place. Only the server can append a numbered snapshot.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import closing

import database
from . import deck_contract as contract

MAX_TREE_DEPTH = 128


class Problem(Exception):
    def __init__(self, status, code, **extra):
        super().__init__(code)
        self.status = status
        self.body = dict(success=False, error=code, **extra)


def require(condition, code='invalid_request', status=400, **extra):
    if not condition:
        raise Problem(status, code, **extra)


def text(value, field, limit=128):
    require(isinstance(value, str) and value.strip() and len(value) <= limit and '\0' not in value,
            'invalid_' + field)
    return value


def version(data, field='base_revision'):
    n = data.get(field)
    require(type(n) is int and 0 < n < 2**63, 'invalid_' + field)
    return n


def fields(data, *allowed):
    require(not data.keys() - {'request_id', *allowed}, 'unexpected_fields')


def encode(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))
        raw.encode('utf8')
        # PostgreSQL text and the jsonb ACK cannot contain a NUL. Escaped
        # backslash pairs, e.g. the literal six-character text \u0000, are OK.
        if r'\u0000' in raw.replace('\\\\', ''):
            raise ValueError('NUL')
        return raw
    except (ValueError, RecursionError, TypeError) as exc:
        raise Problem(400, 'invalid_json') from exc


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def decode(raw):
    """Strict even for already stored JSON (no NaN/overflow/duplicate keys/surrogates)."""
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
        encode(value)
        return value
    except (ValueError, TypeError, RecursionError, Problem) as exc:
        raise Problem(422, 'invalid_json') from exc


def inspect_content(raw, *, legacy=True):
    """Lossless read/upgrade inventory. Mixed legacy rows need human confirmation."""
    try:
        content = decode(raw)
    except Problem:
        return dict(content=None, raw_content=raw, read_only=True, classification='damaged_json', card_count=None)
    norm = contract.normalize_deck_entries(content)
    kind = norm['representation']
    if norm['errors'] or not (isinstance(content, list) or
                              isinstance(content, dict) and content.get('schemaVersion') == 2):
        kind = 'malformed'
    elif norm['ambiguous']:
        kind = 'ambiguous'
    elif isinstance(content, dict):
        kind = 'deck_v2'
    elif content:
        # A plain list of cards with no weights is an instance list, even
        # where the same printing is present only once.
        weighted = [any(q in c for q in contract.QTY_FIELDS) and
                    not any(c.get(k) is not None for k in contract.INSTANCE_ID_FIELDS) for c in content]
        kind = 'lines' if all(weighted) else 'mixed' if any(weighted) else 'instances'
    if norm['total'] > 10000:
        kind = 'expansion_limit'
    blocked = kind in ('malformed', 'ambiguous', 'expansion_limit') or (legacy and kind == 'mixed')
    result = dict(content=content, read_only=blocked, classification=kind,
                  card_count=None if blocked else norm['total'], warnings=norm['warnings'] + norm['ambiguous'])
    if blocked:
        result['raw_content'] = raw
    return result


def legacy_inventory(conn):
    """Read-only preflight, usable before 010. Yield IDs/diagnostics, never credentials or deck text."""
    with conn.cursor() as cur:
        cur.execute('''SELECT 'workspace' AS kind,id,content,false AS unowned_private
                       FROM user_workspace WHERE item_type='deck'
                       UNION ALL SELECT 'timeline',id,content_json,false FROM user_workspace_timeline
                       UNION ALL SELECT 'share',d.id,d.content,u.id IS NULL AND d.is_public IS DISTINCT FROM 1
                         FROM decks d LEFT JOIN users u ON u.id=d.user_id''')
        for row in cur:
            info = inspect_content(row['content'])
            yield dict(kind=row['kind'], id=row['id'], classification=info['classification'],
                       read_only=info['read_only'], card_count=info['card_count'], unowned_private=row['unowned_private'])


def readable(row, key='content'):
    legacy = row['card_count'] is None or row.get('revision') is None
    info = inspect_content(row[key], legacy=legacy)
    require(not info['read_only'], 'read_only_content', 422, classification=info['classification'])
    require(legacy or row['card_count'] == info['card_count'], 'revision_integrity', 409)
    return info['content']


def _item(row, detail=False):
    item = {key: row[key] for key in ('id', 'name', 'parent_id', 'sort_order', 'revision', 'card_count')}
    item['type'] = row['item_type']
    for key in ('created_at', 'updated_at'):
        item[key] = str(row[key]) if row[key] else None
    if item['type'] == 'deck' and (detail or row['card_count'] is None):
        info = inspect_content(row['content'], legacy=row['card_count'] is None)
        if detail:
            # Do not silently replace the stored count with the decoded count.
            # readable() rejects that mismatch on write; expose the original
            # bytes for inspection rather than offering an unsaveable editor.
            if not info['read_only'] and row['card_count'] is not None and row['card_count'] != info['card_count']:
                info.update(read_only=True, classification='revision_integrity', raw_content=row['content'], card_count=None)
            item.update(info)
        else:
            item.update({k: info[k] for k in ('read_only', 'classification', 'card_count')})
    return item


def _entry(row):
    entry = {k: row[k] for k in ('id', 'item_id', 'revision', 'action', 'source', 'name', 'parent_id',
                                 'sort_order', 'item_type', 'is_deleted', 'card_count')}
    entry['created_at'] = str(row['created_at']) if row['created_at'] else None
    return entry


def append_snapshot(cur, row, action, source):
    cur.execute('''INSERT INTO user_workspace_timeline
        (id,item_id,user_id,revision,name,parent_id,sort_order,item_type,content_json,card_count,
         is_deleted,created_at,action,source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
        (str(uuid.uuid4()), row['id'], row['user_id'], row['revision'], row['name'], row['parent_id'],
         row['sort_order'], row['item_type'], row['content'], row['card_count'], row['deleted_at'] is not None,
         row['updated_at'], action, source))
    return _entry(cur.fetchone())


def baseline(cur, row):
    """Also cover rows imported after upgrade; never bless drift as the stored revision."""
    require(row['content'] is not None, 'read_only_content', 422)
    cur.execute('''SELECT * FROM user_workspace_timeline WHERE item_id=%s AND user_id=%s AND revision=%s''',
                (row['id'], row['user_id'], row['revision']))
    saved = cur.fetchone()
    if not saved and row['revision'] == 1 and row['card_count'] is None:
        append_snapshot(cur, row, '舊檔基準', 'legacy')
        return
    require(saved and not saved.get('is_deleted') and saved['content_json'] == row['content'] and
            all(saved[k] == row[k] for k in ('item_type', 'name', 'parent_id', 'sort_order', 'card_count')),
            'revision_integrity', 409)


def advance(cur, row, *, name, parent, order, content, count, action, source, delete=False, promotion=False):
    """row was read under FOR UPDATE and matched against the caller's base_revision."""
    cur.execute('''UPDATE user_workspace SET name=%s,parent_id=%s,sort_order=%s,content=%s,card_count=%s,
                     updated_at=clock_timestamp(),revision=revision+1,promotion_revision=promotion_revision+%s,
                     deleted_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END
                   WHERE id=%s AND user_id=%s AND revision=%s AND item_type=%s AND deleted_at IS NULL
                   RETURNING *''', (name, parent, order, content, count, int(promotion), delete,
                                   row['id'], row['user_id'], row['revision'], row['item_type']))
    updated = cur.fetchone()
    require(updated, 'revision_conflict', 409)
    return updated, append_snapshot(cur, updated, action, source)


class Store:
    def __init__(self, conn, owner, validate):
        self.conn = conn
        self.cur = conn.cursor()
        self.owner = owner
        self.validate = validate

    def one(self, sql, *args):
        self.cur.execute(sql, args)
        return self.cur.fetchone()

    def command(self, fn, path, body):
        require(isinstance(body, dict))
        key = text(body.get('request_id'), 'request_id')
        fingerprint = hashlib.sha256(encode([path, body]).encode()).hexdigest()
        require(self.one('SELECT id FROM users WHERE id=%s FOR UPDATE', self.owner), 'not_found', 404)
        old = self.one('''SELECT payload_hash,result_json FROM workspace_requests
                          WHERE user_id=%s AND operation=%s AND request_id=%s''', self.owner, fn.__name__, key)
        if old:
            require(old['payload_hash'] == fingerprint, 'request_id_reused', 409)
            result = old['result_json']
            if 'item' in result:
                self.target(result['item']['id'])  # never ACK a delayed save on a deleted subtree
            return result
        result = dict(success=True, request_id=key, **fn(self, *path, body))
        self.cur.execute('''INSERT INTO workspace_requests(user_id,operation,request_id,payload_hash,result_json)
                            VALUES (%s,%s,%s,%s,%s)''', (self.owner, fn.__name__, key, fingerprint, encode(result)))
        return result

    def target(self, item_id, data=None, *, deck=False):
        row = self.one('''SELECT * FROM user_workspace WHERE id=%s AND user_id=%s AND deleted_at IS NULL'''
                       + (' FOR UPDATE' if data is not None else ''), item_id, self.owner)
        require(row, 'not_found', 404)
        require(row['item_type'] in ('deck', 'folder'), 'invalid_type')
        require(not deck or row['item_type'] == 'deck', 'not_a_deck')
        if data is not None:
            require(version(data) == row['revision'], 'revision_conflict', 409, current_revision=row['revision'])
        return row

    def parent(self, parent_id, item_id=None):
        if parent_id is None:
            return 0
        text(parent_id, 'parent_id')
        # UNION (not ALL) also terminates on pre-existing cycles.
        self.cur.execute('''WITH RECURSIVE parents AS (
              SELECT id,parent_id,item_type FROM user_workspace WHERE id=%s AND user_id=%s AND deleted_at IS NULL
              UNION SELECT w.id,w.parent_id,w.item_type FROM user_workspace w JOIN parents p ON w.id=p.parent_id
                WHERE w.user_id=%s AND w.deleted_at IS NULL)
            SELECT * FROM parents''', (parent_id, self.owner, self.owner))
        chain = self.cur.fetchall()
        require(chain, 'not_found', 404)
        require(all(p['item_type'] == 'folder' for p in chain), 'parent_not_folder')
        require(any(p['parent_id'] is None for p in chain) and all(p['id'] != item_id for p in chain),
                'invalid_ancestry')
        require(len(chain) < MAX_TREE_DEPTH, 'tree_too_deep')
        return len(chain)

    def check_height(self, item_id, parent_depth):
        # The parent can fit while a grandchild would disappear from the tree.
        # Exclude the old incoming edge, allowing a move out of a legacy cycle.
        too_deep = self.one('''WITH RECURSIVE children(id,depth) AS (
            SELECT %s::varchar, %s+1
            UNION ALL SELECT w.id, c.depth+1 FROM user_workspace w JOIN children c ON w.parent_id=c.id
              WHERE w.user_id=%s AND w.deleted_at IS NULL AND w.id<>%s AND c.depth<=%s)
            SELECT 1 FROM children WHERE depth>%s LIMIT 1''',
            item_id, parent_depth, self.owner, item_id, MAX_TREE_DEPTH, MAX_TREE_DEPTH)
        require(not too_deep, 'tree_too_deep')

    def checked(self, content):
        info = inspect_content(encode(content), legacy=False)
        require(info['classification'] != 'expansion_limit', 'expansion_limit', 422)
        report = self.validate(self.conn, content, fmt='standard')
        require(report['structure_ok'] and not info['read_only'], 'invalid_content', 422,
                classification=info['classification'], validation=report)
        return report


def run(fn, owner, path, validate, *, write=False, body=None):
    conn = database.get_db_connection()
    require(conn, 'database_unavailable', 503)
    with closing(conn):
        try:
            store = Store(conn, owner, validate)
            if write:
                result = store.command(fn, path, body)
                conn.commit()
            else:
                store.cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                result = fn(store, *path)
            return result
        except BaseException:
            conn.rollback()
            raise


def tree(store):
    store.cur.execute('''SELECT id,name,parent_id,item_type,revision,card_count,sort_order,created_at,updated_at,
                       CASE WHEN card_count IS NULL THEN content END AS content
                       FROM user_workspace WHERE user_id=%s AND deleted_at IS NULL ORDER BY sort_order,created_at,id''',
                      (store.owner,))
    nodes = {r['id']: dict(_item(r), children=[]) for r in store.cur.fetchall()}
    roots = []
    for node in nodes.values():
        parent = node['parent_id']
        seen = {node['id']}
        while parent is not None:
            if (parent not in nodes or nodes[parent]['type'] != 'folder' or parent in seen or
                    len(seen) >= MAX_TREE_DEPTH):
                # Surface old orphans/cycles, never hide them or follow a foreign ID.
                node['invalid_parent'] = True
                break
            seen.add(parent)
            parent = nodes[parent]['parent_id']
    for node in nodes.values():
        if node.get('invalid_parent'):
            node['parent_id'] = None
        (roots if node['parent_id'] is None else nodes[node['parent_id']]['children']).append(node)
    return dict(success=True, workspace=roots)


def get_item(store, item_id):
    item = _item(store.target(item_id), True)
    # Reopening a tab can precede (or outlive a failed) tree request. Give it
    # exactly the same orphan semantics without disclosing a foreign parent ID.
    if item['parent_id'] is not None:
        try:
            store.parent(item['parent_id'], item_id)
        except Problem as error:
            if error.body['error'] not in ('not_found', 'invalid_ancestry', 'parent_not_folder',
                                           'invalid_parent_id', 'tree_too_deep'):
                raise
            item.update(invalid_parent=True, parent_id=None)
    return dict(success=True, item=item)


def _ack(row, snapshot, validation=None):
    result = dict(item=_item(row, True), revision=row['revision'], timeline=snapshot)
    if validation is not None:
        result['validation'] = validation
    return result


def create(store, data):
    fields(data, 'name', 'type', 'content', 'parent_id')
    name = text(data.get('name'), 'name', 256).strip()
    kind, parent = data.get('type', 'deck'), data.get('parent_id')
    require(kind in ('deck', 'folder'), 'invalid_type')
    require(kind == 'deck' or 'content' not in data, 'folder_content')
    store.parent(parent)
    content = data.get('content', [])
    report = store.checked(content) if kind == 'deck' else None
    row = store.one('''INSERT INTO user_workspace (id,user_id,name,parent_id,item_type,content,card_count,sort_order)
        SELECT %s,%s,%s,%s,%s,%s,%s,LEAST(2147483647,COALESCE(MAX(sort_order),-1)::bigint+1) FROM user_workspace
        WHERE user_id=%s AND parent_id IS NOT DISTINCT FROM %s AND deleted_at IS NULL RETURNING *''',
        str(uuid.uuid4()), store.owner, name, parent, kind, encode(content), report['total_cards'] if report else 0,
        store.owner, parent)
    return _ack(row, append_snapshot(store.cur, row, '建立', 'workspace'), report)


def _change(store, item_id, data, action, *, snapshot=None):
    row = store.target(item_id, data, deck=snapshot is not None)
    name = text(data['name'], 'name', 256).strip() if 'name' in data else row['name']
    parent = data.get('parent_id', row['parent_id'])
    depth = store.parent(parent, item_id)
    if row['item_type'] == 'folder' and parent != row['parent_id']:
        store.check_height(item_id, depth)
    order = data.get('sort_order', row['sort_order'])
    if 'sort_order' in data:
        require(type(order) is int and 0 <= order < 2**31 - 1, 'invalid_sort_order')
    source = 'workspace'
    report = None
    raw, count = row['content'], 0
    if row['item_type'] == 'deck':
        previous = readable(row)
        if snapshot is not None:
            old = _snapshot(store, item_id, snapshot)
            require(not old['is_deleted'] and old['item_type'] in ('deck', None), 'invalid_snapshot', 422)
            content, raw = readable(old, 'content_json'), old['content_json']
            source = 'timeline_restore'
        else:
            content = data.get('content', previous)
            if 'content' in data:
                raw = encode(content)
                action = text(data.get('timeline_action', action), 'timeline_action', 120)
                source = text(data.get('timeline_source', 'editor'), 'timeline_source', 80)
        report = store.checked(content)
        count = report['total_cards']
    else:
        require('content' not in data, 'folder_content')
    baseline(store.cur, row)
    saved, entry = advance(store.cur, row, name=name, parent=parent, order=order, content=raw, count=count,
                           action=action, source=source)
    result = _ack(saved, entry, report)
    if snapshot is not None:
        result.update(content=content, restored_from=snapshot)
    return result


def update(store, item_id, data):
    fields(data, 'base_revision', 'name', 'content', 'parent_id', 'sort_order', 'timeline_action', 'timeline_source')
    require(data.keys() & {'name', 'content', 'parent_id', 'sort_order'}, 'empty_update')
    require('content' in data or not data.keys() & {'timeline_action', 'timeline_source'}, 'missing_content')
    return _change(store, item_id, data, '編輯牌組' if 'content' in data else '改名' if 'name' in data else '移動')


def move(store, item_id, data):
    fields(data, 'base_revision', 'parent_id', 'sort_order')
    require('parent_id' in data, 'missing_parent_id')
    return _change(store, item_id, data, '移動')


def timeline(store, item_id):
    item = store.target(item_id)
    store.cur.execute('''SELECT id,item_id,revision,action,source,name,parent_id,sort_order,item_type,
                            is_deleted,card_count,created_at,
                            CASE WHEN revision IS NULL OR card_count IS NULL THEN content_json END AS content_json
                         FROM user_workspace_timeline WHERE item_id=%s AND user_id=%s
                         ORDER BY revision DESC NULLS LAST,created_at DESC,id''', (item_id, store.owner))
    entries = []
    for row in store.cur.fetchall():
        entry = _entry(row)
        if row['revision'] is None or row['card_count'] is None:
            info = inspect_content(row['content_json'])
            entry.update({k: info[k] for k in ('card_count', 'read_only', 'classification')})
        entries.append(entry)
    return dict(success=True, revision=item['revision'], timeline=entries)


def _snapshot(store, item_id, timeline_id):
    entry = store.one('''SELECT * FROM user_workspace_timeline WHERE id=%s AND item_id=%s AND user_id=%s''',
                      timeline_id, item_id, store.owner)
    require(entry, 'not_found', 404)
    return entry


def snapshot_detail(store, item_id, timeline_id):
    store.target(item_id)
    row = _snapshot(store, item_id, timeline_id)
    legacy = row['revision'] is None or row['card_count'] is None
    info = inspect_content(row['content_json'], legacy=legacy)
    # As with the live document, never present a count mismatch as a valid
    # empty snapshot. readable() rejects this exact revision on restore.
    if not legacy and not info['read_only'] and row['card_count'] != info['card_count']:
        info.update(read_only=True, classification='revision_integrity', raw_content=row['content_json'], card_count=None)
    return dict(success=True, timeline={**_entry(row), **info})


def restore(store, item_id, timeline_id, data):
    fields(data, 'base_revision')
    return _change(store, item_id, data, '還原版本', snapshot=timeline_id)


def _subtree(store, item_id, *, lock=False):
    store.cur.execute('''WITH RECURSIVE subtree(id) AS (
         SELECT id FROM user_workspace WHERE id=%s AND user_id=%s AND deleted_at IS NULL
         UNION SELECT c.id FROM user_workspace c JOIN subtree s ON s.id=c.parent_id
               WHERE c.user_id=%s AND c.deleted_at IS NULL)
         SELECT w.* FROM user_workspace w JOIN subtree USING (id) ORDER BY w.id'''
         + (' FOR UPDATE OF w' if lock else ''), (item_id, store.owner, store.owner))
    rows = store.cur.fetchall()
    store.cur.execute('''SELECT id AS share_id,source_item_id,share_revision,is_public=1 AS is_public
                         FROM decks WHERE user_id=%s AND source_item_id=ANY(%s) AND revoked_at IS NULL ORDER BY id''',
                      (store.owner, [r['id'] for r in rows]))
    return rows, store.cur.fetchall()


def delete_preview(store, item_id):
    root = store.target(item_id)
    rows, active = _subtree(store, item_id)
    return dict(success=True, base_revision=root['revision'], active_shares=active,
                descendant_revisions={r['id']: r['revision'] for r in rows if r['id'] != item_id})


def delete(store, item_id, data):
    fields(data, 'base_revision', 'descendant_revisions')
    root = store.target(item_id, data)
    store.parent(root['parent_id'], item_id)
    rows, active = _subtree(store, item_id, lock=True)
    require(not active, 'active_shares', 409, active_shares=active)
    expected = data.get('descendant_revisions', {})
    require(isinstance(expected, dict) and all(type(n) is int for n in expected.values()), 'invalid_descendants')
    require(expected == {r['id']: r['revision'] for r in rows if r['id'] != item_id}, 'subtree_conflict', 409)
    deleted = {}
    parents = {r['parent_id'] for r in rows}
    for row in rows:
        count = 0
        if row['item_type'] == 'deck':
            count = contract.total_cards(readable(row))
        require(row['item_type'] == 'folder' or row['id'] not in parents, 'invalid_tree')
        baseline(store.cur, row)
        saved, _ = advance(store.cur, row, name=row['name'], parent=row['parent_id'], order=row['sort_order'],
                           content=row['content'], count=count, action='刪除', source='workspace', delete=True)
        deleted[row['id']] = saved['revision']
    return dict(revision=deleted[item_id], deleted_ids=list(deleted), deleted_revisions=deleted)
