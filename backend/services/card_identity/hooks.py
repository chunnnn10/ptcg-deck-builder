"""Best-effort adapters for legacy transactions; never migrate or commit here."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Concatenate, ParamSpec, TypeVar

from . import _db
from .hub import CardIdentityHub, Identity

logger = logging.getLogger(__name__)
T = TypeVar('T')
P = ParamSpec('P')


def try_hub(conn: _db.Connection | None, operation: Callable[Concatenate[CardIdentityHub, P], T],
            *args: P.args, **kwargs: P.kwargs) -> T | None:
    """Treat a pre-006 DB as a miss. Roll back *only* the optional read/write on error.

    Keep the savepoint outside the callback: even a failed SELECT leaves a PostgreSQL
    transaction aborted. Required operations (e.g. admin backfill) must not use this.
    """
    if conn is None:
        return None
    try:
        with _db.savepoint(conn):
            if _db.has_table(conn, 'card_printings'):
                return operation(CardIdentityHub(conn), *args, **kwargs)
    except Exception as exc:
        logger.warning('Skipping optional identity hook %s: %s',
                       getattr(operation, '__qualname__', type(operation).__name__), exc)
    return None


def local_identity(hub: CardIdentityHub, card_id: str) -> Identity | None:
    """Seed just the referenced legacy printing on a partially backfilled installation."""
    printing = hub.get_printing_for_card_id(card_id)
    if printing:
        return {'logical_card_key': printing['logical_card_key'], 'printing_id': printing['printing_id']}
    card = _db.one(hub.conn, 'SELECT * FROM cards WHERE card_id=%s', card_id)
    if not card or card.get('replaced_by') or card.get('source') == 'replaced':
        return None
    provisional = card.get('source') == 'provisional' or str(card_id).startswith('prov_')
    return hub.upsert_card_record(card, region='prov' if provisional else 'tw')


def enqueue(conn, stage, key, version, payload=None):
    """Coalesce superseded work without publishing a message before its owner commits."""
    import json
    conn.cursor().execute('''INSERT INTO identity_outbox(stage,entity_id,input_version,payload)
        VALUES(%s,%s,%s,%s) ON CONFLICT(stage,entity_id) DO UPDATE SET
        input_version=excluded.input_version,payload=excluded.payload,done_at=NULL,
        updated_at=CURRENT_TIMESTAMP,last_error=NULL''', (stage, str(key), str(version), json.dumps(payload or {})))


def deliver(conn, stage, key, operation):
    """The acknowledgement and ALL consumer effects share the same transaction."""
    error = None
    try:
        with _db.savepoint(conn):
            operation()
    except Exception as exc:
        error = str(exc).replace('\x00', '')[:1000] or type(exc).__name__
        logger.warning('Pending %s:%s: %s', stage, key, error)
    conn.cursor().execute('''UPDATE identity_outbox SET attempts=attempts+1,last_error=%s,
        updated_at=CURRENT_TIMESTAMP, done_at=CASE WHEN %s THEN CURRENT_TIMESTAMP END
        WHERE stage=%s AND entity_id=%s''', (error, error is None, stage, str(key)))
    return error is None


def reconcile(*, stages=None, ids=None, limit=500):
    """One short transaction per key. A stale delivery can only process the latest version."""
    from services.crawler.ledger import connection
    from services import update_jobs as jobs
    from services.crawler import jp_crawler, crawler
    from services import provisional_cards, card_locale_bindings
    stages = stages or ['jp', 'tw', 'promotion', 'mapping']
    with connection() as conn:
        cur = conn.cursor()
        sql = '''SELECT stage,entity_id FROM identity_outbox WHERE done_at IS NULL AND stage=ANY(%s)'''
        args = [stages]
        if ids is not None:
            sql += ' AND entity_id=ANY(%s)'
            args.append(list(map(str, ids)))
        cur.execute(sql + ' ORDER BY updated_at,stage,entity_id LIMIT %s', (*args, limit))
        keys = cur.fetchall()
    errors = []
    for key in keys:
        jobs.checkpoint()
        stage, entity = key['stage'], key['entity_id']
        with connection(write=True) as conn:
            event = _db.one(conn, '''SELECT * FROM identity_outbox WHERE stage=%s AND entity_id=%s
                AND done_at IS NULL FOR UPDATE SKIP LOCKED''', stage, entity)
            if not event:
                continue
            if stage == 'jp':
                row = _db.one(conn, 'SELECT * FROM jp_cards WHERE card_id=%s FOR UPDATE', entity)
                ok = jp_crawler.sync_official(conn, row)
            else:
                def apply():
                    if stage == 'tw':
                        crawler.sync_identity(conn, entity, event['payload'].get('old_uid'))
                    elif stage == 'promotion':
                        provisional_cards.promote(conn, entity)
                    elif stage == 'mapping':
                        card_locale_bindings.reproject(conn, event['payload'])
                    else:
                        raise ValueError('Unknown outbox stage')
                ok = deliver(conn, stage, entity, apply)
            if not ok:
                errors.append(f'{stage}:{entity}')
    return jobs.result(updated=len(keys)-len(errors), failed=len(errors), failed_ids=errors)
