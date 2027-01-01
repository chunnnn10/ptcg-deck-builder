"""Offline, insert-only bootstrap of an empty PostgreSQL catalogue.

The only wire schema is the allowlist below. Never run a general backfill here:
it also visits decks, reviewed mappings, provisional cards and other site data.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from psycopg2.extras import Json, RealDictCursor

from .card_identity import CardIdentityHub

FORMAT = 'ptcg-catalog-seed-v1'
MAX_BYTES = 256 * 1024 * 1024
MAX_LINE = 64 * 1024
MAX_CARDS = 150_000  # per region
MAX_SETS = 10_000

_SET = 'set_code set_name series sort_order'.split()
_CARD = '''card_id card_type name sub_type hp element_type weakness_type weakness_value
    resistance_type resistance_value retreat_cost skills_json rarity evolution_stage evolves_from
    set_code set_number set_name regulation_mark description flavor_text pokedex_number
    pokedex_category height weight artist image_url'''.split()
# This order is part of v1. TW printings must exist before the hub resolves JP pivots.
COLUMNS = {
    'expansion_sets': _SET,
    'jp_expansion_sets': _SET + ['pg_id', 'card_set_code'],
    'cards': _CARD + ['japanese_name', 'jp_id', 'source'],
    'jp_cards': _CARD + ['chinese_name', 'set_total', 'source_system'],
}
_INDEXES = ('logical_cards', 'card_printings', 'external_card_aliases', 'card_locale_bindings')
_TARGETS = (*COLUMNS, *_INDEXES)
_ORIGINS = {'cards': ('source', 'official', r'^[1-9][0-9]{0,8}$'),
            'jp_cards': ('source_system', 'official_jp', r'^jp[0-9]{1,9}$')}
_IMAGES = {
    'cards': re.compile(r'https://asia\.pokemon-card\.com/(?:tw|hk)/card-img/(?:tw|hk)([0-9]{1,12})\.(?:png|jpe?g|webp)'),
    'jp_cards': re.compile(r'https://(?:www\.)?pokemon-card\.com/(?:assets/images/)?card_images/'
                           r'(?:(?:large|small|middle)/)?[A-Za-z0-9_-]+/([0-9]{6,9})_[A-Za-z0-9_-]+\.(?:png|jpe?g|webp)'),
}


class SeedError(ValueError):
    """Only fixed diagnostics, never the input data, DSN or paths."""


def _require(ok, message='Invalid catalogue row'):
    if not ok:
        raise SeedError(message)


def _image_matches(table, row):
    match = _IMAGES[table].fullmatch(row['image_url'])
    return match and int(match[1]) == int(row['card_id'].removeprefix('jp'))


def _text(value, limit=512):
    return isinstance(value, str) and len(value) <= limit and '\0' not in value


def _skills(value):
    _require(isinstance(value, list) and len(value) <= 64, 'Invalid skills array')
    for skill in value:
        _require(isinstance(skill, dict) and skill, 'Invalid skill')
        for key, item in skill.items():
            if key in ('cost', 'energy_cost', 'energy'):
                _require(isinstance(item, list) and len(item) <= 64 and all(_text(s, 32) for s in item))
            elif key in ('effect', 'text', 'description'):
                _require(_text(item, 16384))
            elif key == 'damage' and type(item) is int:
                _require(0 <= item <= 99999)
            else:
                _require(key in ('name', 'type', 'damage') and _text(item), 'Invalid skill field')


def _validate(table, row):
    _require(isinstance(row, dict) and row.keys() == set(COLUMNS[table]), 'Unexpected catalogue columns')
    for key, value in row.items():
        if value is None:
            continue
        if key == 'skills_json':
            _skills(value)
        elif key in ('hp', 'retreat_cost', 'sort_order'):
            _require(type(value) is int and 0 <= value <= (2147483647 if key == 'sort_order' else 9999))
        else:
            _require(_text(value, 16384 if key in ('description', 'flavor_text') else 512))
    for key in ('set_code', 'pg_id', 'card_set_code'):
        if row.get(key):
            _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}', row[key]) and row[key].upper() != 'CUSTOM',
                     'Invalid set code')
    if table not in _ORIGINS:
        _require(row['set_code'], 'Missing set code')
        return
    field, source, pattern = _ORIGINS[table]
    _require(row[field] == source and re.fullmatch(pattern, row['card_id'] or '')
             and int(row['card_id'].removeprefix('jp')) > 0, 'Invalid official card ID/source')
    _require(row['card_type'] in ('Pokémon', 'Trainer', 'Energy') and (row['name'] or '').strip(),
             'Invalid card type or name')
    _require(not row.get('jp_id') or re.fullmatch(r'-?[0-9]{1,12}', row['jp_id']), 'Invalid JP reference')
    _require(not row['image_url'] or _image_matches(table, row), 'Invalid public image URL')


def _line(obj):
    data = (json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')) + '\n').encode()
    _require(len(data) <= MAX_LINE, 'Catalogue line too large')
    return data


def _check_counts(counts):
    _require(isinstance(counts, dict) and counts.keys() == COLUMNS.keys(), 'Unexpected catalogue tables')
    for table, n in counts.items():
        limit = MAX_CARDS if table in _ORIGINS else MAX_SETS
        _require(type(n) is int and 0 <= n <= limit, 'Invalid catalogue count')
    _require(counts['cards'] + counts['jp_cards'] > 0, 'No public cards')


def _selection(table):
    where = "upper(trim(coalesce(set_code,''))) <> 'CUSTOM'"
    params = ()
    if table in _ORIGINS:
        field, source, pattern = _ORIGINS[table]
        where += f' AND {field}=%s AND card_id ~ %s'
        params = (source, pattern)
        if table == 'cards':
            where += ' AND replaced_by IS NULL'
    return f'FROM public.{table} WHERE {where}', params


def _export(conn, out):
    digest = hashlib.sha256()

    def emit(obj):
        data = _line(obj)
        _require(out.tell() + len(data) <= MAX_BYTES, 'Catalogue file too large')
        out.write(data)
        digest.update(data)

    counts = {}
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cur.execute('SET LOCAL search_path = pg_catalog, public, pg_temp; SET LOCAL row_security = off')
        for table in COLUMNS:
            selection, params = _selection(table)
            cur.execute(f'SELECT count(*) AS n {selection}', params)
            counts[table] = cur.fetchone()['n']
    _check_counts(counts)
    emit({'format': FORMAT, 'counts': counts})
    for table, fields in COLUMNS.items():
        selection, params = _selection(table)
        with conn.cursor(name='catalog_seed', cursor_factory=RealDictCursor) as cur:
            cur.itersize = 128
            columns = ','.join(fields)
            # Bound even a single oversized text/JSONB value before fetching it
            # into Python. The independent count above makes any omission fatal.
            cur.execute(f'''SELECT {columns} {selection}
                AND octet_length(ROW({columns})::text) <= %s
                ORDER BY {fields[0]} COLLATE "C"''', (*params, MAX_LINE * 2))
            n = 0
            for row in cur:
                # No local paths, credentials, signed/query URLs or third-party hosts.
                if row.get('image_url') and not _image_matches(table, row):
                    row['image_url'] = None
                try:
                    _validate(table, row)
                    emit(row)
                except SeedError as exc:
                    raise SeedError(f'{table} row {n + 1}: {exc}') from None
                n += 1
            _require(n == counts[table], f'{table}: oversized row or inconsistent count')
    emit({'sha256': digest.hexdigest()})
    return {'status': 'exported', 'counts': counts, 'sha256': digest.hexdigest()}


def export_snapshot(conn, path):
    """Use a fresh connection. Publish only a finished, private file, never clobber."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.catalog-') as out:
        with conn:
            result = _export(conn, out)
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, path)  # atomic no-replace, including dangling symlinks
    return result


def _read_line(src):
    data = src.readline(MAX_LINE + 1)
    _require(data.endswith(b'\n') and len(data) <= MAX_LINE and src.tell() <= MAX_BYTES,
             'Truncated or oversized catalogue')
    return data


def _read_object(src, digest):
    data = _read_line(src)
    digest.update(data)
    try:
        obj = json.loads(data.decode('utf-8'))
        # Comparing canonical bytes also rejects duplicate keys.
        encoded = _line(obj)
    except (ValueError, RecursionError):
        raise SeedError('Invalid catalogue JSON') from None
    _require(data == encoded, 'Non-canonical catalogue JSON')
    return obj


def _verify_file(src, expected):
    info = os.fstat(src.fileno())
    _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_BYTES, 'Expected bounded regular file')
    # Authenticate before parsing. Recheck the exact bytes consumed below as well,
    # so an in-place change during startup cannot be committed.
    digest = hashlib.sha256()
    while chunk := src.read(1024 * 1024):
        _require(src.tell() <= MAX_BYTES, 'Catalogue file too large')
        digest.update(chunk)
    _require(digest.hexdigest() == expected, 'Catalogue SHA256 mismatch')
    src.seek(0)


def _load(conn, cur, src, expected):
    _verify_file(src, expected)
    digest = hashlib.sha256()
    header = _read_object(src, digest)
    _require(isinstance(header, dict) and header.keys() == {'format', 'counts'}
             and header['format'] == FORMAT, 'Unknown catalogue format')
    counts = header['counts']
    _check_counts(counts)
    hub = CardIdentityHub(conn)
    for table, fields in COLUMNS.items():
        # No identifiers from the input. Don't let expansion timestamp defaults
        # turn a local load into a claimed live check/change.
        extra = [] if table in _ORIGINS else ['last_updated', 'checked_at']
        columns = fields + extra
        sql = f'INSERT INTO public.{table} ({",".join(columns)}) VALUES ({",".join(["%s"] * len(columns))})'
        previous = ''
        for _ in range(counts[table]):
            row = _read_object(src, digest)
            _validate(table, row)
            key = row[fields[0]]
            _require(key > previous, 'Duplicate or unordered catalogue key')
            previous = key
            cur.execute(sql, [Json(row[k]) if k == 'skills_json' and row[k] is not None else row.get(k)
                              for k in columns])
            _require(cur.rowcount == 1, 'Catalogue insert not confirmed')
            if table in _ORIGINS:
                hub.upsert_card_record(row, region='tw' if table == 'cards' else 'jp')
    trailer = _read_line(src)
    _require(trailer == _line({'sha256': digest.hexdigest()}) and not src.read(1), 'Invalid catalogue checksum or EOF')
    digest.update(trailer)
    _require(digest.hexdigest() == expected, 'Catalogue changed while loading')
    total = counts['cards'] + counts['jp_cards']
    for table, n in {**counts, 'card_printings': total, 'external_card_aliases': total}.items():
        cur.execute(f'SELECT count(*) AS n FROM public.{table}')
        _require(cur.fetchone()['n'] == n, 'Incomplete catalogue or index')
    return {'status': 'ingested', 'counts': counts, 'sha256': expected}


def _occupied(cur):
    for table in _TARGETS:
        cur.execute(f'SELECT 1 FROM public.{table} LIMIT 1')
        if cur.fetchone():
            return True
    return False


def ingest_snapshot(conn, path, sha256):
    """All-or-nothing on a fresh connection, including all identity hub writes."""
    _require(re.fullmatch('[a-fA-F0-9]{64}', sha256), 'Invalid catalogue SHA256')
    skipped = {'status': 'skipped', 'reason': 'catalogue_not_empty'}
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cur.execute('SET LOCAL search_path = pg_catalog, public, pg_temp; SET LOCAL row_security = off')
        if _occupied(cur):  # Normal restarts need neither the file nor a writer lock.
            return skipped
        # Same domains/order as update_jobs.Coordinator.claim. Both cards and
        # decks can write hub tables. Block new claims and fence in-flight renewals.
        cur.execute("SET LOCAL lock_timeout = '10min'; SET LOCAL statement_timeout = '11min'")
        cur.execute('SELECT pg_advisory_xact_lock(41001, 1)')
        cur.execute('SELECT pg_advisory_xact_lock(41001, 2)')
        cur.execute("SET LOCAL lock_timeout = '10s'; SET LOCAL statement_timeout = '30s'")
        # A concurrent heartbeat may already hold a row lock. Re-read the DB
        # clock *after* that transaction, just like Coordinator._recover.
        cur.execute('''SELECT 1 FROM public.update_resource_leases
                       WHERE run_id IS NOT NULL ORDER BY scope FOR UPDATE''')
        cur.execute("""SELECT 1 FROM public.update_resource_leases
                       WHERE lease_until > clock_timestamp() AT TIME ZONE 'UTC' LIMIT 1""")
        _require(not cur.fetchone(), 'Update active; retry catalogue bootstrap later')
        targets = ','.join(f'public.{t}' for t in _TARGETS)
        cur.execute(f'LOCK TABLE {targets} IN SHARE ROW EXCLUSIVE MODE')
        if _occupied(cur):  # Fresh snapshot *after* waiting for all other writers.
            return skipped
        def open_local(name, flags):
            return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)

        with open(path, 'rb', opener=open_local) as src:
            return _load(conn, cur, src, sha256.lower())
