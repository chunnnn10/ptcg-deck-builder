"""Transactional local identity service. No network, schema changes or implicit commits.

Use one hub per connection/transaction. All lookups return None on a miss. Legacy IDs
are strings, aliases are scoped by source and Live codes exclude the quantity.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, TypedDict

from .. import card_locale_bindings as bindings
from ..card_name_overrides import tw_name_candidates
from . import _db
from .keys import (BASIC_ENERGIES, basic_for_card, classify_basic_energy, compute_logical_card_key,
                   format_ptcgl_line, make_jp_pivot_key, make_printing_id, normalize_set_code,
                   normalize_set_number, parse_ptcgl_line, rules_fingerprint)
from .rules import Card, card_types, decoded, integer, marks, subtype, supertype, text


class Identity(TypedDict):
    logical_card_key: str
    printing_id: str


class LiveCode(TypedDict):
    en_name: str
    ptcgl_set: str
    ptcgl_num: str
    ptcgl_code: str
    method: str


_DEFAULTS = {'tw': 'official_tw', 'jp': 'official_jp', 'en': 'limitless_en', 'prov': 'provisional'}
_SOURCES = {'official_tw': 'tw_official', 'official_jp': 'jp_official'}
_LOCALES = {'tw': 'zh-TW', 'jp': 'ja', 'en': 'en', 'prov': 'zh-TW'}
_PRIORITY = """CASE source_system WHEN 'official_tw' THEN 0 WHEN 'official_jp' THEN 1
               WHEN 'tcgdex' THEN 2 WHEN 'limitless_jp' THEN 3 ELSE 4 END, printing_id"""


def _external_key(source: str, raw: str | int) -> str:
    key = text(raw)
    if source == 'ptcgtw_variant':
        return key.removeprefix('v_')
    if source == 'ptcgl_code' and (line := parse_ptcgl_line('1 ' + key)):
        return make_jp_pivot_key(line['ptcgl_set'], line['ptcgl_num'])
    if source in ('limitless_en', 'limitless_jp', 'ptcgl_code') and ':' in key and not key.startswith('translation/'):
        return make_jp_pivot_key(*key.split(':', 1))
    return key


def live_from_alias(alias: Card, method: str) -> LiveCode | None:
    """Understand structured aliases and manually supplied 'Name SET NUM' aliases."""
    code = text(alias.get('external_key'))
    if code.startswith('translation/'):
        return None
    parsed = parse_ptcgl_line('1 ' + code)
    if not parsed:
        name = text(alias.get('display_name') or alias.get('en_name') or alias.get('canonical_en_name'))
        set_code = alias.get('set_code') or alias.get('en_set_code') or alias.get('ptcgl_set')
        number = alias.get('set_number') or alias.get('en_set_number') or alias.get('ptcgl_num')
        if not set_code and ':' in code and '/' not in code:
            set_code, number = code.split(':', 1)
        if not (name and set_code and number):
            return None
        parsed = parse_ptcgl_line(f'1 {name} {normalize_set_code(set_code)} {normalize_set_number(number)}')
    if not parsed:
        return None
    return {'en_name': parsed['en_name'], 'ptcgl_set': parsed['ptcgl_set'], 'ptcgl_num': parsed['ptcgl_num'],
            'ptcgl_code': format_ptcgl_line(**parsed).split(' ', 1)[1], 'method': method}


def basic_live_code(key: str) -> LiveCode | None:
    basic = BASIC_ENERGIES.get(key.split('::')[-1]) if key.startswith('energy::basic::') else None
    return live_from_alias({'external_key': basic.ptcgl_code}, 'basic_energy') if basic and basic.ptcgl_code else None


def legacy_at_pivot(conn: _db.Connection, table: str, code: str, number: str) -> Iterable[dict]:
    """Normalize legacy padding/promos in Python, scoped to one indexed set."""
    if table not in ('cards', 'jp_cards'):
        raise ValueError('Unknown legacy table')
    pivot = make_jp_pivot_key(code, number)
    if not pivot or not _db.has_table(conn, table):
        return
    for row in _db.rows(conn, f'SELECT * FROM {table} WHERE UPPER(set_code)=%s ORDER BY card_id', normalize_set_code(code)):
        if table == 'cards' and (row.get('source') in ('provisional', 'replaced') or row.get('replaced_by')):
            continue
        if normalize_set_number(row['set_number']) == normalize_set_number(number):
            yield row


class CardIdentityHub:
    """Phase 2B entry point. Supply a psycopg2 or sqlite3 connection, not a cursor."""

    def __init__(self, conn: _db.Connection):
        self.conn = conn

    def _write(self, sql: str, *args: Any) -> None:
        _db.execute(self.conn.cursor(), sql, args).close()

    def _one(self, sql: str, *args: Any) -> dict | None:
        return _db.one(self.conn, sql, *args)

    def get_printing_for_card_id(self, card_id: str | None) -> dict | None:
        """Find an exact current printing by legacy ID or printing ID (no sibling fallback)."""
        if not card_id:
            return None
        return self._one(f'''SELECT * FROM card_printings WHERE legacy_card_id=%s OR printing_id=%s
                             ORDER BY {_PRIORITY} LIMIT 1''', text(card_id), text(card_id))

    def _pivot(self, pivot: str, *, physical_only: bool = False) -> dict | None:
        if not pivot:
            return None
        exact = self._one(f'''SELECT * FROM card_printings WHERE jp_pivot_key=%s AND region IN ('jp','tw')
                            ORDER BY {_PRIORITY} LIMIT 1''', pivot)
        if exact or physical_only:
            return exact
        # Merged TW sets may not share JP numbering. A verified deck slot can
        # still pin that JP pivot to the exact local TW printing via its alias.
        return self._one('''SELECT p.* FROM external_card_aliases a JOIN card_printings p
                            ON p.printing_id=a.printing_id WHERE a.source='limitless_jp' AND a.external_key=%s''', pivot)

    def _alias(self, source: str, external_key: str) -> dict | None:
        key = _external_key(source, external_key)
        return self._one('SELECT * FROM external_card_aliases WHERE source=%s AND external_key=%s', source, key)

    def upsert_card_record(self, card: Card, *, region: str | None = None, source_system: str | None = None,
                           logical_card_key: str | None = None, aliases: Iterable[Card] = ()) -> Identity:
        """Atomically record one full legacy/API card plus optional bind_alias keyword dicts.

        TW rules establish the canonical content key. JP/TCGDex translations join by
        pivot, not by comparing translated attack names. Pass an explicit key for EN.
        """
        region = (region or card.get('region') or 'tw').lower()
        source = source_system or card.get('source_system') or _DEFAULTS[region]
        code, number = normalize_set_code(card.get('set_code')), text(card.get('set_number'))
        raw = text(card.get('card_id') or card.get('temp_card_id') or card.get('id') or card.get('legacy_card_id'))
        pid = make_printing_id(region, source, raw, code, number)
        pivot = make_jp_pivot_key(code, number) if region in ('jp', 'tw') else ''
        with _db.savepoint(self.conn):
            if region == 'prov' and raw:
                promoted = self._alias('provisional', raw)
                if promoted and text(promoted['printing_id']).startswith('tw:'):
                    # A stale legacy snapshot must not resurrect a retired printing.
                    return {'logical_card_key': promoted['logical_card_key'], 'printing_id': promoted['printing_id']}
            anchor = self._pivot(pivot, physical_only=True)
            previous = self._one('SELECT * FROM card_printings WHERE printing_id=%s', pid)
            if previous and previous['source_system'].startswith('official_') and source != previous['source_system']:
                raise ValueError('A fallback cannot take ownership of an official printing')
            key = logical_card_key or card.get('logical_card_key')
            if not key and anchor and source != 'official_tw':
                # A JP sibling may already belong to a TW group whose TW art has a
                # different pivot. Replaying a JP crawl must not split that group.
                if (source != 'official_jp' or anchor['source_system'] == 'official_tw'
                        or self._tw(anchor['logical_card_key'])):
                    key = anchor['logical_card_key']
            key = key or compute_logical_card_key(card)
            self._logical(card, key, region, source)
            image = text(card.get('local_image_path') or card.get('image_file'))
            url = text(card.get('image_url'))
            if image.startswith(('https://', 'http://')):
                url, image = url or image, ''
            self._write('''INSERT INTO card_printings
                (printing_id,logical_card_key,region,source_system,set_code,set_number,normalized_number,
                 jp_pivot_key,regulation_mark,rarity,artist,image_url,local_image_path,is_provisional,legacy_card_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (printing_id) DO UPDATE SET
                    logical_card_key=excluded.logical_card_key, source_system=excluded.source_system,
                    set_code=excluded.set_code, set_number=excluded.set_number, normalized_number=excluded.normalized_number,
                    jp_pivot_key=excluded.jp_pivot_key, regulation_mark=excluded.regulation_mark,
                    rarity=excluded.rarity, artist=COALESCE(NULLIF(excluded.artist,''),card_printings.artist),
                    image_url=COALESCE(NULLIF(excluded.image_url,''),card_printings.image_url),
                    local_image_path=COALESCE(NULLIF(excluded.local_image_path,''),card_printings.local_image_path),
                    updated_at=CURRENT_TIMESTAMP''', pid, key, region, source, code, number, normalize_set_number(number),
                        pivot, text(card.get('regulation_mark')), text(card.get('rarity')), text(card.get('artist')),
                        url, image, region == 'prov', raw)
            if previous and previous['logical_card_key'] != key:
                self._redirect(previous['logical_card_key'], key, pid, pid)
                if source == 'official_tw' and pivot and previous['jp_pivot_key'] == pivot:
                    self._merge_translation(previous['logical_card_key'], key)
            if anchor and anchor['logical_card_key'] != key and anchor['source_system'] != 'official_tw':
                self._merge_translation(anchor['logical_card_key'], key)
            name = text(card.get('name'))
            locale = 'en' if source == 'limitless_jp' else _LOCALES[region]
            external = make_jp_pivot_key(code, number) if source.startswith('limitless_') else raw
            if source == 'admin_variant':
                return {'logical_card_key': key, 'printing_id': pid}
            if external:
                self.bind_alias(_SOURCES.get(source, source), external, key, pid, locale=locale,
                                display_name=name, set_code=code, set_number=number)
            if region in ('jp', 'tw') and pivot:
                jp_name = name if locale == 'ja' else text(card.get('japanese_name'))
                if source == 'tcgdex' and (official := self._one('''SELECT a.display_name FROM external_card_aliases a
                        JOIN card_printings p ON p.printing_id=a.printing_id
                        WHERE p.jp_pivot_key=%s AND a.source='jp_official' ORDER BY p.printing_id LIMIT 1''', pivot)):
                    jp_name = official['display_name']
                self._bind_locale('jp', code, number, jp_name, key, pid)
            elif region == 'prov' or (region == 'en' and source != 'limitless_en'):
                self._bind_locale(region, code, number, name, key, pid)
            if source == 'official_tw':
                self._fill_missing_tw(key, pid, raw, card)
            for alias in aliases:
                self.bind_alias(**{'logical_card_key': key, 'printing_id': pid, **alias})
            return {'logical_card_key': key, 'printing_id': pid}

    def _logical(self, card: Card, key: str, region: str, source: str) -> None:
        name = text(card.get('name'))
        jp = name if region == 'jp' and source != 'limitless_jp' else text(card.get('japanese_name'))
        tw = name if region in ('tw', 'prov') else text(card.get('chinese_name'))
        en = name if region == 'en' or source == 'limitless_jp' else text(card.get('english_name'))
        basic = basic_for_card(card)
        kind = 'energy' if basic else supertype(card)
        label = ('Basic Energy' if basic else 'Special Energy') if kind == 'energy' else subtype(card)
        types = card_types(card) if kind == 'pokemon' else []
        fingerprint = rules_fingerprint(card) if kind == 'pokemon' and region != 'en' else ''
        self._write('''INSERT INTO logical_cards
            (logical_card_key,card_supertype,card_subtype,canonical_jp_name,canonical_tw_name,canonical_en_name,
             hp,element_type,stage,rules_fingerprint,processed_card_id,metadata_json)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (logical_card_key) DO UPDATE SET
              canonical_jp_name=CASE WHEN %s AND excluded.canonical_jp_name<>'' THEN excluded.canonical_jp_name
                                  ELSE COALESCE(NULLIF(logical_cards.canonical_jp_name,''),excluded.canonical_jp_name) END,
              canonical_tw_name=COALESCE(NULLIF(logical_cards.canonical_tw_name,''),excluded.canonical_tw_name),
              canonical_en_name=COALESCE(NULLIF(logical_cards.canonical_en_name,''),excluded.canonical_en_name),
              processed_card_id=COALESCE(excluded.processed_card_id,logical_cards.processed_card_id),
              updated_at=CURRENT_TIMESTAMP''', key, kind, label, jp, tw, en, integer(card.get('hp')) or None,
                    types[0] if types else basic.element.title() if basic else '', label if kind == 'pokemon' else '',
                    fingerprint, card.get('processed_card_id'), json.dumps(decoded(card.get('metadata_json')) or {}),
                    source == 'official_jp')
        if source == 'official_jp' and 'processed_card_id' in card and not card['processed_card_id']:
            self._write('UPDATE logical_cards SET processed_card_id=NULL WHERE logical_card_key=%s AND processed_card_id=%s',
                        key, text(card.get('card_id')))
        self._add_marks(key, marks(card))

    def _add_marks(self, key: str, observed: list[str]) -> None:
        if observed:
            # The INSERT ON CONFLICT above locks the logical row until the transaction ends.
            row = self._one('SELECT regulation_marks FROM logical_cards WHERE logical_card_key=%s', key)
            old = decoded(row['regulation_marks']) or []
            combined = sorted(set(old).union(observed))
            if old != combined:
                self._write('UPDATE logical_cards SET regulation_marks=%s WHERE logical_card_key=%s',
                            json.dumps(combined), key)

    def _merge_translation(self, old: str, new: str) -> None:
        """TW arriving after JP: move a foreign-only group, never fold two TW rule sets."""
        if self._one("SELECT 1 FROM card_printings WHERE logical_card_key=%s AND source_system='official_tw'", old):
            return
        prev = self._one('SELECT * FROM logical_cards WHERE logical_card_key=%s', old)
        if not prev:
            return
        self._write('''UPDATE logical_cards SET canonical_jp_name=COALESCE(NULLIF(canonical_jp_name,''),%s),
                       canonical_en_name=COALESCE(NULLIF(canonical_en_name,''),%s),
                       processed_card_id=COALESCE(processed_card_id,%s) WHERE logical_card_key=%s''',
                    prev['canonical_jp_name'], prev['canonical_en_name'], prev['processed_card_id'], new)
        self._add_marks(new, decoded(prev['regulation_marks']) or [])
        for table in ('card_printings', 'external_card_aliases', 'card_locale_bindings'):
            self._write(f'UPDATE {table} SET logical_card_key=%s WHERE logical_card_key=%s', new, old)
        self._write('DELETE FROM logical_cards WHERE logical_card_key=%s', old)

    def _redirect(self, old: str, new: str, old_pid: str, new_pid: str) -> None:
        for table in ('external_card_aliases', 'card_locale_bindings'):
            self._write(f'''UPDATE {table} SET logical_card_key=%s, printing_id=%s, updated_at=CURRENT_TIMESTAMP
                            WHERE printing_id=%s''', new, new_pid, old_pid)
        if old_pid != new_pid:
            self._write('DELETE FROM card_printings WHERE printing_id=%s', old_pid)
        if old != new and not self._one('SELECT 1 FROM card_printings WHERE logical_card_key=%s', old):
            self._merge_translation(old, new)

    def bind_alias(self, source: str, external_key: str | int, logical_card_key: str,
                   printing_id: str | None = None, *, locale: str = '', display_name: str = '',
                   set_code: str = '', set_number: str = '', extra_json: Card | str | None = None,
                   confidence: float = 1.0) -> None:
        """Attach provider ID to a logical card, optionally pinning the exact printing.

        Limitless keys are SET:NUM. For Live use SET:NUM + English fields or a full
        quantity-free code. A mismatched printing/key pair is rejected, not silently moved.
        """
        external = _external_key(source, external_key)
        if not external:
            raise ValueError('Missing external key')
        if printing_id and not self._one('SELECT 1 FROM card_printings WHERE printing_id=%s AND logical_card_key=%s',
                                         printing_id, logical_card_key):
            raise ValueError('Alias must point to a printing of the specified logical card')
        set_code, set_number = normalize_set_code(set_code), text(set_number)
        if source in ('limitless_en', 'ptcgl_code'):
            parsed = parse_ptcgl_line('1 ' + text(external_key))
            if parsed:
                display_name, set_code, set_number = parsed['en_name'], parsed['ptcgl_set'], parsed['ptcgl_num']
            elif not set_code and ':' in external and '/' not in external:
                set_code, set_number = external.split(':', 1)
            locale = locale or 'en'
        self._write('''INSERT INTO external_card_aliases
            (source,external_key,logical_card_key,printing_id,locale,display_name,set_code,set_number,extra_json,confidence)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (source,external_key) DO UPDATE SET
              logical_card_key=excluded.logical_card_key, printing_id=excluded.printing_id,
              locale=excluded.locale, display_name=COALESCE(NULLIF(excluded.display_name,''),external_card_aliases.display_name),
              set_code=excluded.set_code, set_number=excluded.set_number, extra_json=excluded.extra_json,
              confidence=excluded.confidence, updated_at=CURRENT_TIMESTAMP''', source, external, logical_card_key,
                    printing_id, locale, display_name, set_code, set_number, json.dumps(decoded(extra_json) or {}), confidence)
        if source in ('limitless_en', 'ptcgl_code'):
            if external.startswith('translation/'):
                # No international print yet: a namespaced binding, never an EN set code.
                jp_code, jp_number = external.removeprefix('translation/').split(':', 1)
                self._bind_locale('en', 'JP:' + jp_code, jp_number, display_name, logical_card_key, printing_id)
            else:
                self._bind_locale('en', set_code, set_number, display_name, logical_card_key, printing_id)

    def _bind_locale(self, lang: str, code: str, number: str, name: str, key: str, pid: str | None) -> None:
        source_key = bindings.source_key(lang, code, number)
        if not source_key:
            return
        pivot = make_jp_pivot_key(code, number) if lang == 'jp' else ''
        tw = self._tw(key, pivot, pid) or {}
        bindings.upsert_binding(self.conn.cursor(), key=source_key, source_lang=lang, source_set_code=code,
                                source_set_number=number, source_name=name, tw_card_id=tw.get('legacy_card_id'),
                                tw_name=tw.get('name', ''), tw_set_code=tw.get('set_code', ''),
                                tw_set_number=tw.get('set_number', ''), method='identity_hub', logical_card_key=key,
                                printing_id=tw.get('printing_id') or pid)

    def _fill_missing_tw(self, key: str, pid: str, raw: str, card: Card) -> None:
        self._write('''UPDATE card_locale_bindings SET printing_id=%s, tw_card_id=%s, tw_name=%s,
                     tw_set_code=%s, tw_set_number=%s, updated_at=CURRENT_TIMESTAMP
                     WHERE logical_card_key=%s AND COALESCE(tw_card_id,'')=''
                     AND status NOT IN ('approved','rejected')''', pid, raw, text(card.get('name')),
                    text(card.get('set_code')), text(card.get('set_number')), key)

    def link_reviewed_bindings(self) -> None:
        """Attach hub IDs to pre-006 admin approvals, never changing the reviewed target."""
        self._write('''UPDATE card_locale_bindings SET (logical_card_key, printing_id) = (
                        SELECT logical_card_key, printing_id FROM card_printings
                        WHERE source_system='official_tw' AND legacy_card_id=card_locale_bindings.tw_card_id
                        ORDER BY printing_id LIMIT 1)
                       WHERE status='approved' AND tw_card_id IS NOT NULL AND printing_id IS NULL
                         AND EXISTS (SELECT 1 FROM card_printings
                            WHERE source_system='official_tw' AND legacy_card_id=card_locale_bindings.tw_card_id)''')

    def link_english_printing(self, *, jp_set_code: str, jp_set_number: str, en_set_code: str,
                              en_set_number: str, en_name: str, jp_name: str = '',
                              tw_card_id: str | None = None, confidence: float = 1.0) -> Identity | None:
        """Record one verified JP↔EN pair; don't invent a card or steal an unrelated EN ID."""
        pivot = make_jp_pivot_key(jp_set_code, jp_set_number)
        en_key = make_jp_pivot_key(en_set_code, en_set_number)
        anchor = self._pivot(pivot) or self.get_printing_for_card_id(tw_card_id)
        if not (anchor and pivot and en_key and text(en_name)):
            return None
        key = anchor['logical_card_key']
        en_pid = make_printing_id('en', 'limitless_en', set_code=en_set_code, set_number=en_set_number)
        existing = self._one('SELECT logical_card_key FROM card_printings WHERE printing_id=%s', en_pid)
        if existing and existing['logical_card_key'] != key:
            return None
        with _db.savepoint(self.conn):
            origin = anchor['printing_id']
            self.bind_alias('limitless_jp', pivot, key, origin, locale='ja', display_name=jp_name,
                            set_code=jp_set_code, set_number=jp_set_number, confidence=confidence)
            self._bind_locale('jp', jp_set_code, jp_set_number, jp_name, key, origin)
            en = self.upsert_card_record({'name': text(en_name), 'set_code': en_set_code,
                                          'set_number': normalize_set_number(en_set_number)},
                                         region='en', logical_card_key=key)
            self.bind_alias('ptcgl_code', en_key, key, origin, locale='en', display_name=en_name,
                            set_code=en_set_code, set_number=normalize_set_number(en_set_number),
                            confidence=confidence, extra_json={'jp_pivot_key': pivot})
            return en

    def resolve_to_logical(self, card_id: str | None = None, source: str | None = None,
                           external_key: str | int | None = None, set_code: str | None = None,
                           set_number: str | None = None, jp_name: str | None = None,
                           tw_name: str | None = None, en_name: str | None = None) -> str | None:
        """Resolve an ID, provider alias, JP pivot or an unambiguous exact localized name."""
        match = self.get_printing_for_card_id(card_id)
        if not match and card_id:
            match = self._alias('provisional', card_id)  # retired ID after promotion
        if not match and source and external_key is not None:
            match = self._alias(source, text(external_key))
        if not match:
            match = self._pivot(make_jp_pivot_key(set_code, set_number))
        if match:
            return match['logical_card_key']
        for name in tw_name_candidates(tw_name, jp_name, en_name):
            found = list(_db.rows(self.conn, '''SELECT logical_card_key FROM logical_cards
                      WHERE canonical_tw_name=%s OR canonical_en_name=%s OR canonical_jp_name=%s
                      UNION SELECT logical_card_key FROM external_card_aliases WHERE display_name=%s LIMIT 2''',
                                   name, name, name, name))
            if len(found) == 1:
                return found[0]['logical_card_key']
        return None

    def _tw(self, key: str, pivot: str = '', pid: str | None = None) -> dict | None:
        return self._one('''SELECT p.*, p.legacy_card_id AS card_id, COALESCE(NULLIF(a.display_name,''),
                          l.canonical_tw_name) AS name, l.card_supertype, l.card_subtype
                          FROM card_printings p JOIN logical_cards l ON l.logical_card_key=p.logical_card_key
                          LEFT JOIN external_card_aliases a ON a.source='tw_official' AND a.printing_id=p.printing_id
                          WHERE p.logical_card_key=%s AND p.region='tw' AND p.source_system='official_tw'
                          ORDER BY CASE WHEN p.printing_id=%s THEN 0 WHEN p.jp_pivot_key=%s AND %s<>'' THEN 1 ELSE 2 END,
                                   p.printing_id LIMIT 1''', key, pid, pivot, pivot)

    def resolve_to_tw_printing(self, logical_card_key: str | None = None, jp_set_code: str | None = None,
                                jp_set_number: str | None = None, external_source: str | None = None,
                                external_key: str | int | None = None, jp_name: str | None = None,
                                en_name: str | None = None) -> dict | None:
        """Return a TW printing with `card_id` (legacy ID) and `name`, or None.

        Reviewed bindings win. Exact alias/pivot beats a sibling; ambiguous names never
        choose arbitrarily between two rule sets.
        """
        alias = self._alias(external_source, text(external_key)) if external_source and external_key is not None else None
        if external_source == 'ptcgtw_variant' and alias and float(alias.get('confidence') or 0) < .95:
            return None
        pivot = make_jp_pivot_key(jp_set_code, jp_set_number)
        review = bindings.source_key('jp', jp_set_code, jp_set_number)
        if external_source in ('limitless_jp', 'limitless_en') and ':' in text(external_key):
            code, num = text(external_key).split(':', 1)
            if external_source == 'limitless_jp':
                pivot = make_jp_pivot_key(code, num)
            review = bindings.source_key('jp' if external_source == 'limitless_jp' else 'en', code, num)
        if alias and alias['source'] in ('limitless_en', 'ptcgl_code'):
            review = bindings.source_key('en', alias['set_code'], alias['set_number'])
        if alias and external_source == 'limitless_en':
            # The Live alias pins the JP/TW origin, while limitless_en pins the EN printing.
            alias = self._alias('ptcgl_code', alias['external_key']) or alias
        if alias and alias.get('printing_id'):
            origin = self.get_printing_for_card_id(alias['printing_id'])
            pivot = pivot or (origin or {}).get('jp_pivot_key', '')
            review = review or (bindings.source_key('jp', *pivot.split(':', 1)) if pivot else None)
        if review:
            decision = self._one('SELECT status,tw_card_id FROM card_locale_bindings WHERE source_key=%s', review)
            if decision and decision['status'] == 'rejected':
                return None
            if decision and decision['status'] == 'approved':
                tw = self.get_printing_for_card_id(decision['tw_card_id'])
                if tw:
                    return self._tw(tw['logical_card_key'], pid=tw['printing_id'])
                if _db.has_table(self.conn, 'cards'):
                    return self._one('SELECT * FROM cards WHERE card_id=%s', decision['tw_card_id'])
                return None
        anchor = alias or self._pivot(pivot)
        key = (anchor or {}).get('logical_card_key') or logical_card_key
        if key:
            result = self._tw(key, pivot, (anchor or {}).get('printing_id'))
            if result:
                return result
        if pivot:
            # A partial backfill can make a shared name look unique. Prefer the
            # exact legacy JP number over a name-only hit for different rules.
            legacy = list(legacy_at_pivot(self.conn, 'cards', *pivot.split(':', 1)))
            if len(legacy) == 1:
                return legacy[0]
        if not key and (jp_name or en_name):
            key = self.resolve_to_logical(jp_name=jp_name, en_name=en_name)
            if key:
                return self._tw(key)
        return None

    @staticmethod
    def live_reference(raw: str | None) -> str:
        """A bare legacy Live ID denotes TW, never an arbitrary matching locale."""
        cid = text(raw)
        if not cid or ':' in cid:
            return cid
        return ('jp:' if cid.startswith('jp') else 'prov:' if cid.startswith('prov_') else 'tw:') + cid

    def live_pivot_conflict(self, pivot: str) -> bool:
        if not pivot:
            return False
        rows = _db.rows(self.conn, """SELECT DISTINCT logical_card_key FROM card_printings
                             WHERE jp_pivot_key=%s AND region IN ('tw','jp') LIMIT 2""", pivot)
        return len(list(rows)) > 1

    def resolve_to_ptcgl(self, tw_card_id: str | None = None, logical_card_key: str | None = None,
                         jp_set_code: str | None = None, jp_set_number: str | None = None,
                         tw_name: str | None = None, card_type: str | None = None,
                         *, allow_name_fallback: bool = True) -> LiveCode | None:
        """Local-only Live lookup. A known printing never borrows a code on name alone."""
        basic = classify_basic_energy(tw_name, card_type)
        if basic and basic.ptcgl_code:
            return basic_live_code('energy::basic::' + basic.element)
        ref = tw_card_id if allow_name_fallback else self.live_reference(tw_card_id)
        printing = self.get_printing_for_card_id(ref)
        if not printing and tw_card_id and not jp_set_code and _db.has_table(self.conn, 'cards'):
            legacy = self._one('SELECT * FROM cards WHERE card_id=%s', text(tw_card_id)) or {}
            jp_set_code, jp_set_number = legacy.get('set_code'), legacy.get('set_number')
            basic = basic_for_card(legacy)
            if basic and basic.ptcgl_code:
                return basic_live_code('energy::basic::' + basic.element)
        pivot = (printing or {}).get('jp_pivot_key') or make_jp_pivot_key(jp_set_code, jp_set_number)
        if not printing and not logical_card_key and self.live_pivot_conflict(pivot):
            return None
        key = (printing or {}).get('logical_card_key') or logical_card_key or (self._pivot(pivot) or {}).get('logical_card_key')
        if not key and tw_card_id:
            key = self.resolve_to_logical(card_id=ref)
        if allow_name_fallback and not key and tw_name and not pivot:
            key = self.resolve_to_logical(tw_name=tw_name)
        if key:
            builtin = basic_live_code(key)
            if builtin:
                return builtin
        if key:
            aliases = _db.rows(self.conn, '''SELECT a.*, p.jp_pivot_key, l.canonical_en_name FROM external_card_aliases a
                JOIN logical_cards l ON l.logical_card_key=a.logical_card_key
                LEFT JOIN card_printings p ON p.printing_id=a.printing_id
                WHERE a.source IN ('ptcgl_code','limitless_en') AND a.logical_card_key=%s
                ORDER BY CASE WHEN a.printing_id=%s THEN 0 WHEN %s<>'' AND p.jp_pivot_key=%s THEN 1 ELSE 2 END,
                    CASE WHEN a.source='ptcgl_code' THEN 0 ELSE 1 END, a.confidence DESC, a.external_key''',
                               key, (printing or {}).get('printing_id'), pivot, pivot)
            for alias in aliases:
                method = 'sibling'
                if printing and alias['printing_id'] == printing['printing_id']:
                    method = 'printing'
                elif pivot and alias['jp_pivot_key'] == pivot:
                    method = 'jp_pivot'
                live = live_from_alias(alias, method)
                if live:
                    return live
        return self._legacy_live(key, pivot)

    def _legacy_live(self, key: str | None, pivot: str) -> LiveCode | None:
        """Support partial backfills. An exact JP mapping outranks a same-rule reprint."""
        if not (key or pivot) or not _db.has_table(self.conn, 'limitless_card_mapping'):
            return None
        pivots = {pivot} if pivot else set()
        if key:
            pivots.update(p['jp_pivot_key'] for p in self.get_printings_for_logical(key) if p['jp_pivot_key'])
        if pivots and key:
            # A slot shared by different rules cannot prove a legacy match.
            ph = ','.join(['%s'] * len(pivots))
            conflicts = {row['jp_pivot_key'] for row in _db.rows(self.conn, f"""
                SELECT DISTINCT jp_pivot_key FROM card_printings WHERE jp_pivot_key IN ({ph})
                    AND logical_card_key<>%s AND region IN ('tw','jp')""", *sorted(pivots), key)}
            pivots.difference_update(conflicts)
        if not pivots:
            return None
        sets = sorted({p.split(':', 1)[0] for p in pivots})
        placeholders = ','.join(['%s'] * len(sets))
        candidates = []
        for row in _db.rows(self.conn, f'SELECT * FROM limitless_card_mapping WHERE UPPER(jp_set_code) IN ({placeholders})', *sets):
            candidate = make_jp_pivot_key(row['jp_set_code'], row['jp_set_number'])
            if candidate in pivots and (live := live_from_alias(row, 'limitless_card_mapping')):
                priority = (candidate != pivot, -float(row.get('confidence') or 0), live['ptcgl_code'])
                candidates.append((priority, live))
        return min(candidates, key=lambda pair: pair[0])[1] if candidates else None

    def get_printings_for_logical(self, logical_card_key: str, region: str | None = None) -> list[dict]:
        """All variants, stable order, optionally restricted to tw/jp/en/prov."""
        sql = 'SELECT * FROM card_printings WHERE logical_card_key=%s'
        args = [logical_card_key]
        if region:
            sql += ' AND region=%s'
            args.append(region)
        return list(_db.rows(self.conn, sql + ' ORDER BY ' + _PRIORITY, *args))

    def get_variants_for_card_id(self, card_id: str) -> list[dict]:
        """All same-rule printings, including the requested card and foreign siblings."""
        key = self.resolve_to_logical(card_id=card_id)
        return self.get_printings_for_logical(key) if key else []

    def replace_provisional_identity(self, provisional_card_id: str, official_card_id: str) -> bool:
        """Retire a provisional printing; keep its old ID and provider aliases resolvable."""
        official = self.get_printing_for_card_id(official_card_id)
        if not official or official['source_system'] != 'official_tw':
            return False
        prior = self.get_printing_for_card_id(provisional_card_id)
        if prior and prior['region'] != 'prov':
            return False
        key, pid = official['logical_card_key'], official['printing_id']
        with _db.savepoint(self.conn):
            if prior:
                self._redirect(prior['logical_card_key'], key, prior['printing_id'], pid)
            self.bind_alias('provisional', provisional_card_id, key, pid, locale='zh-TW')
            tw = self._tw(key, pid=pid)
            self._write('''UPDATE card_locale_bindings SET tw_card_id=%s, tw_name=%s, tw_set_code=%s,
                            tw_set_number=%s, logical_card_key=%s, printing_id=%s, updated_at=CURRENT_TIMESTAMP
                            WHERE tw_card_id=%s OR (source_lang='prov' AND printing_id=%s AND COALESCE(tw_card_id,'')='')''',
                        official_card_id, tw['name'], tw['set_code'], tw['set_number'], key, pid, provisional_card_id, pid)
        return True
