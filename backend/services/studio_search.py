"""Read-only local search and printing evidence for Studio catalogue responses."""
import re
from collections import defaultdict
from contextlib import closing
from unicodedata import normalize

from .card_identity import _db
from .card_identity.hooks import try_hub
from .deck_contract import regulation_marks


class CatalogUnavailable(Exception):
    """A failed lookup is not an empty result."""


def attach_printing_marks(conn, rows, language=None):
    """Attach official TW evidence, not a verdict about the current format.

    Match validate_deck_for_format's printing IDs, never a name, set pivot or
    variant suggestion. Studio qualifies even unprefixed legacy JP numbers.
    Keep the face's own regulation_mark separate (including pre-Hub TW cards).
    """
    by_id = defaultdict(list)
    for row in rows:
        row.update(regulation_marks=[], legality_verified=False)
        # A cached Dex face has a display ID, not a local catalogue printing.
        pid = row.get('card_id')
        if not pid or row.get('source') == 'tcgdex':
            continue
        if ':' not in pid:
            if (language or row['language']) == 'jp' or pid.startswith('jp'):
                pid = 'jp:' + pid
            else:
                pid = ('prov:' if pid.startswith('prov_') else 'tw:') + pid
        by_id[pid].append(row)
    if not by_id:
        return

    def lookup(hub):
        marks = defaultdict(set)
        placeholders = ','.join(['%s'] * len(by_id))
        for item in _db.rows(hub.conn, f"""
            SELECT DISTINCT p.printing_id, s.regulation_mark
              FROM card_printings p JOIN logical_cards l USING (logical_card_key)
              JOIN card_printings s ON s.logical_card_key = l.logical_card_key
             WHERE p.printing_id IN ({placeholders}) AND s.source_system = 'official_tw'
               AND NOT s.is_provisional AND s.regulation_mark <> ''
        """, *by_id):
            marks[item['printing_id']].update(regulation_marks(item))
        return marks

    for pid, marks in (try_hub(conn, lookup) or {}).items():
        for row in by_id[pid]:
            row.update(regulation_marks=sorted(marks), legality_verified=bool(marks))


def _contains(text):
    # Card IDs often contain underscores. These aren't SQL wildcards.
    return '%' + text.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'


def search_local(connect, cross_language_filter, language, query, full_payload,
                 card_type, element, stage, regulation):
    """Return rows, standard marks and whether to try the existing cross-language fallback.

    Only the two known catalogues and the trusted identity service contribute SQL.
    Free the read connection before any remote fallback or image handling.
    """
    table, alias = {'tw': ('cards', 'japanese_name'), 'jp': ('jp_cards', 'chinese_name')}[language]
    query = normalize('NFKC', query.strip())
    if not (query or card_type or element or stage or regulation in ('standard', 'expanded')):
        return [], [], False
    conn = connect()
    if not conn:
        raise CatalogUnavailable('database_unavailable')
    with closing(conn):
        cursor = conn.cursor()
        fields = '*' if full_payload else (
            f'card_id, image_file, card_type, name, sub_type, hp, element_type, rarity, {alias}, '
            'set_code, set_number, set_name, regulation_mark')
        conditions = ["card_id NOT LIKE 'placeholder::%%'"]
        params, ranking, marks = [], [], []
        if language == 'tw':
            # A custom provisional ID need not start with prov_. Its native
            # mark cannot stand in for an official pre-Hub TW card's mark.
            if not full_payload:
                fields += ', source'
            conditions.extend(["COALESCE(source, 'official') <> 'replaced'", 'replaced_by IS NULL'])
        if card_type in ('Item', 'Pokémon Tool', 'Supporter', 'Stadium'):
            conditions.append("card_type = 'Trainer' AND sub_type = %s")
            params.append(card_type)
        elif card_type:
            conditions.append('card_type = %s')
            params.append(card_type)
        if element:
            conditions.append('element_type = %s')
            params.append(element)
        if stage:
            conditions.append("sub_type LIKE %s ESCAPE '!'")
            params.append(_contains(stage))
        if regulation in ('standard', 'expanded'):
            cursor.execute('SELECT mark FROM regulation_settings WHERE is_standard = TRUE')
            marks = [r['mark'] for r in cursor.fetchall() if r['mark']]
            if not marks:
                raise CatalogUnavailable('regulation_unavailable')
            operator = 'IN' if regulation == 'standard' else 'NOT IN'
            conditions.append(f"COALESCE(regulation_mark, '') {operator} ({','.join(['%s'] * len(marks))})")
            params.extend(marks)

        order = 'card_id'
        fallback = False
        if query:
            terms = ['name', alias, 'card_id', 'image_file', 'set_number',
                     "REPLACE(REPLACE(name, '<', ''), '>', '')"]
            clause = ' OR '.join(f"LOWER({field}) LIKE LOWER(%s) ESCAPE '!'" for field in terms)
            params.extend([_contains(query)] * len(terms))
            # Both SV3 066 and SV3-066 should find 66 and 066/108, not just a PNG filename.
            number = re.fullmatch(r'([A-Za-z][A-Za-z0-9-]*)[\s#-]+(\d{1,5})(?:/\d+)?', query)
            if number:
                clause += (" OR (LOWER(set_code) = LOWER(%s) AND "
                           "LTRIM(SPLIT_PART(set_number, '/', 1), '0') = %s)")
                params.extend([number[1], number[2].lstrip('0')])
            script = r'[\u3040-\u30ff]' if language == 'tw' else r'[\u3400-\u9fff]'
            if re.search(script, query) and not re.search(r'[%_\\]', query):
                extra, ids, hub_match = cross_language_filter(conn, query, language)
                clause += extra
                params.extend(ids)
                fallback = not hub_match
            conditions.append(f'({clause})')
            # Rank before limiting, so an exact card number cannot disappear behind 50 partial hits.
            order = (f'CASE WHEN card_id = %s THEN 0 WHEN LOWER(card_id) = LOWER(%s) THEN 1 '
                     f'WHEN LOWER(name) = LOWER(%s) THEN 2 WHEN LOWER({alias}) = LOWER(%s) THEN 3 '
                     'ELSE 4 END, card_id')
            ranking = [query] * 4
        cursor.execute(f"SELECT {fields} FROM {table} WHERE {' AND '.join(conditions)} ORDER BY {order} LIMIT 50",
                       params + ranking)
        rows = cursor.fetchall()
        attach_printing_marks(conn, rows, language)
        return rows, marks, fallback
