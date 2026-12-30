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
