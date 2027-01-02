"""Owner-controlled links. A public read always goes through the live link;
release history is a separate, owner-only management resource.
"""
import re
import secrets
import string
import uuid

from . import deck_contract as contract
from .deck_persistence import build_public_deck_search_params, serialize_deck_content
from .workspace import Problem, baseline, encode, fields, inspect_content, readable, require, text, version


def _code():
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))


def _key(code):
    return code.upper() if re.fullmatch('[a-zA-Z0-9]{6}', code) else code


def _new_link(store, row, content, public, release):
    for _ in range(10):
        code = _code()
        created = store.one('''INSERT INTO decks(id,name,content,is_public,user_id,source_item_id,current_release_id)
                      SELECT %s,%s,%s,%s,%s,%s,%s WHERE NOT EXISTS (SELECT FROM decks WHERE upper(id)=%s)
                      ON CONFLICT (id) DO NOTHING RETURNING *''',
                      code, row['name'], content, int(public), store.owner, row['id'], release, code)
        if created:
            return created
    raise Problem(503, 'share_code_unavailable')


def publish(store, item_id, data):
    fields(data, 'base_revision', 'is_public', 'mode', 'share_id', 'base_share_revision')
    public = data.get('is_public')
    require(type(public) is bool, 'invalid_is_public')
    mode = data.get('mode', 'create')
    require(mode in ('create', 'new', 'update'), 'invalid_mode')
    row = store.target(item_id, data, deck=True)
    store.parent(row['parent_id'], item_id)
    if mode == 'update':
        # Use the same exact-key/unique-fold rule as reads and revocation. An
        # exact lowercase legacy key must never update a different modern link.
        code = _link(store, text(data.get('share_id'), 'share_id'), owned=True)['id']
        previous = store.one('''SELECT * FROM decks WHERE id=%s AND user_id=%s AND source_item_id=%s
                                AND revoked_at IS NULL FOR UPDATE''', code, store.owner, item_id)
        require(previous, 'not_found', 404)
        expected = version(data, 'base_share_revision')
        require(expected == previous['share_revision'], 'share_conflict', 409,
                current_share_revision=previous['share_revision'])
    else:
        require('share_id' not in data and 'base_share_revision' not in data, 'unexpected_share')
        if mode == 'create':
            require(not store.one('SELECT 1 FROM decks WHERE user_id=%s AND source_item_id=%s', store.owner, item_id),
                    'choose_update_or_new', 409)
    deck = readable(row)
    baseline(store.cur, row)
    # Never publish submitted display fields, notes, sourceRef, or rule flags.
    # The exact private input remains in its source revision, not the public API.
    faces = {}
    report = store.validate(store.conn, deck, fmt='standard', faces=faces)
    require(report['ok'], 'standard_validation_failed', 422, validation=report)
    doc = contract.to_deck_v2(deck, title=row['name'], fmt='standard', rules_version=report['rules_version'],
                              keep_fields=())
    doc['sourceRef'] = None
    cards = [faces[line['printingId']] for line in doc['lines'] for _ in range(line['qty'])]
    content = serialize_deck_content(cards)
    release = str(uuid.uuid4())
    if mode == 'update':
        link = store.one('''UPDATE decks SET name=%s,content=%s,current_release_id=%s,is_public=%s,
                            share_revision=share_revision+1
                            WHERE id=%s AND user_id=%s AND source_item_id=%s AND share_revision=%s
                              AND revoked_at IS NULL RETURNING *''',
                         row['name'], content, release, int(public), code, store.owner, item_id, expected)
        require(link, 'share_conflict', 409)
    else:
        link = _new_link(store, row, content, public, release)
    store.cur.execute('''INSERT INTO deck_releases
        (id,share_id,user_id,item_id,source_revision,share_revision,name,content,document,validation)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (release, link['id'], store.owner, item_id, row['revision'], link['share_revision'],
         row['name'], content, encode(doc), encode(report)))
    return dict(id=link['id'], share_id=link['id'], release_id=release, item_id=item_id,
                source_revision=row['revision'], share_revision=link['share_revision'], is_public=public,
                card_count=report['total_cards'], rules_version=report['rules_version'])


def revoke(store, code, data):
    fields(data, 'base_revision')
    expected = version(data)
    old = _link(store, code, owned=True, include_revoked=True)
    row = store.one('''UPDATE decks SET revoked_at=clock_timestamp(),is_public=0,share_revision=share_revision+1
                       WHERE id=%s AND user_id=%s AND share_revision=%s AND revoked_at IS NULL RETURNING *''',
                    old['id'], store.owner, expected)
    require(row, 'share_conflict', 409, current_share_revision=old['share_revision'])
    return dict(share_id=row['id'], share_revision=row['share_revision'], revoked=True)


def links(store, item_id):
    store.target(item_id, deck=True)
    store.cur.execute('''SELECT d.id AS share_id,d.share_revision,d.current_release_id AS release_id,
                          r.source_revision,d.is_public=1 AS is_public,d.revoked_at IS NOT NULL AS revoked
                        FROM decks d JOIN deck_releases r ON r.id=d.current_release_id
                        WHERE d.source_item_id=%s AND d.user_id=%s ORDER BY d.created_at,d.id''',
                      (item_id, store.owner))
    return dict(success=True, shares=store.cur.fetchall())


def history(store, code):
    link = _link(store, code, owned=True, include_revoked=True)
    # Visibility belongs to the live code, NOT each historical release. Older
    # versions do not store visibility, and are never individually addressable.
    result = dict(success=True, share_id=link['id'], share_revision=link['share_revision'],
                  is_public=link['is_public'] == 1 and link['revoked_at'] is None,
                  revoked=link['revoked_at'] is not None, release_id=link['current_release_id'],
                  legacy=link['current_release_id'] is None, releases=[])
    if result['legacy']:
        # Owner preview only. Don't invent a release, expose arbitrary fields
        # from a legacy payload, or prevent revocation of a damaged deck.
        info = inspect_content(link['content'])
        result['name'] = link['name']
        if not info['read_only']:
            rows = contract.normalize_deck_entries(info['content'])['entries']
            if all(row['printingId'] for row in rows):
                result['legacy_deck'] = [dict(printingId=row['printingId'], qty=row['qty'],
                                              name=row['card'].get('name') or row['card'].get('card_name'))
                                         for row in rows]
        return result
    store.cur.execute('''SELECT id AS release_id,item_id,source_revision,share_revision,created_at,name,
                           content,document,validation FROM deck_releases
                         WHERE user_id=%s AND share_id=%s AND item_id=%s ORDER BY share_revision DESC''',
                      (store.owner, link['id'], link['source_item_id']))
    releases = store.cur.fetchall()
    for row in releases:
        row['deck'] = inspect_content(row.pop('content'), legacy=False)['content']
    result['releases'] = releases
    return result


# Never fall back to a mutable projection for a dangling or mismatched pointer.
_VISIBLE = '''FROM decks d LEFT JOIN deck_releases r ON r.id=d.current_release_id AND r.share_id=d.id
                 AND r.user_id=d.user_id AND r.item_id=d.source_item_id
              WHERE (d.current_release_id IS NULL OR r.id IS NOT NULL) AND d.revoked_at IS NULL'''
_COLUMNS = '''SELECT d.id,d.is_public,d.user_id,d.share_revision,d.current_release_id AS release_id,
              COALESCE(r.name,d.name) AS name,COALESCE(r.content,d.content) AS content,
              COALESCE(r.created_at,d.created_at) AS created_at'''
# Even a valid foreign key can point back to an older, private revision of
# this same code. Never present that snapshot under a newer public decision.
_CURRENT = ' AND (d.current_release_id IS NULL OR r.share_revision=d.share_revision)'


def _link(store, code, *, owned=False, include_revoked=False, admin=False):
    # Older, non-six-character keys remain readable verbatim. Never truncate a
    # supplied code or select a source document by name.
    if owned:
        query = 'SELECT d.* FROM decks d WHERE d.user_id=%s' + ('' if include_revoked else ' AND d.revoked_at IS NULL')
        params = [store.owner]
    else:
        query = _COLUMNS + ', r.document,r.validation,r.source_revision ' + _VISIBLE
        params = []
        if not admin:
            query += _CURRENT + ' AND (d.is_public=1 OR d.user_id=%s)'
            params.append(store.owner)
    if re.fullmatch('[a-zA-Z0-9]{6}', code):
        # An exact old key always wins. Only case-fold if the entire namespace
        # (including private and revoked keys) contains a single match.
        query += ''' AND (d.id=%s OR (upper(d.id)=%s AND NOT EXISTS
                  (SELECT FROM decks other WHERE upper(other.id)=upper(d.id) AND other.id<>d.id)))'''
        row = store.one(query, *params, code, _key(code))
    else:
        row = store.one(query + ' AND d.id=%s', *params, code)
    require(row, 'not_found', 404)
    return row


def detail(store, code, policy='original', admin=False):
    require(policy in ('original', 'current'), 'invalid_redirect_policy')
    row = _link(store, code, admin=admin)
    info = inspect_content(row['content'], legacy=not row['release_id'])
    deck = info['content']
    if policy == 'current' and not info['read_only'] and not row['release_id']:
        from .provisional_cards import resolve_snapshot
        deck = resolve_snapshot(store.conn, deck, policy=policy)
    result = dict(id=row['id'], name=row['name'], is_public=row['is_public'] == 1,
                  share_revision=row['share_revision'], release_id=row['release_id'],
                  card_count=info['card_count'], read_only=info['read_only'], classification=info['classification'])
    if info['read_only']:
        result['raw_content'] = row['content']
    if admin:
        return dict(success=True, deck=dict(result, content=deck, user_id=row['user_id'], created_at=row['created_at']))
    if row['release_id']:
        result.update(document=row['document'], validation=row['validation'], source_revision=row['source_revision'])
    return dict(success=True, **result, deck=deck, owner_id=row['user_id'])


def listing(store, query, admin=False, show_all=False):
    sql = _COLUMNS + ' ' + _VISIBLE
    if not admin:
        sql += _CURRENT
    if not (admin and show_all):
        sql += ' AND d.is_public=1'
    args = ()
    if query:
        # Search exactly what a player can read. A stale projection must not
        # let a public search match text belonging to an earlier private deck.
        if admin:
            sql += ' AND (d.name LIKE %s OR d.content LIKE %s OR d.content LIKE %s)'
        else:
            sql += ''' AND (COALESCE(r.name,d.name) LIKE %s OR COALESCE(r.content,d.content) LIKE %s
                            OR COALESCE(r.content,d.content) LIKE %s)'''
        args = build_public_deck_search_params(query)
    sql += ' ORDER BY COALESCE(r.created_at,d.created_at) DESC, d.id LIMIT %s'
    store.cur.execute(sql, (*args, 100 if admin else 50 if query else 20))
    results = []
    for row in store.cur.fetchall():
        info = inspect_content(row['content'], legacy=not row['release_id'])
        preview = []
        if not info['read_only']:
            for entry in contract.normalize_deck_entries(info['content'])['entries']:
                preview.extend([entry['card'].get('image_url', '')] * min(4 - len(preview), entry['qty']))
                if len(preview) == 4:
                    break
        item = dict(id=row['id'], name=row['name'], count=info['card_count'], preview_images=preview,
                    created_at=row['created_at'], release_id=row['release_id'], read_only=info['read_only'])
        if admin:
            item.update(is_public=row['is_public'] == 1, user_id=row['user_id'])
        results.append(item)
    return dict(success=True, decks=results) if admin else results
