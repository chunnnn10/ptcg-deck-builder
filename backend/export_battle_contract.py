"""Export the offline battle card contract from PostgreSQL.

Used by container startup (`backend/start.sh`), `scripts/export_battle_contract.py`,
and post-card-sync hooks so `/battle` uses the full card database instead of
falling back to the 303-card evaluation fixture.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from battle_engine.catalog import FILES as CONTRACT_FILES, VERSION as CONTRACT_VERSION
from services.card_identity import _db
from services.card_identity.battle_export import Contract, export_contract_from_db, save_contract

logger = logging.getLogger(__name__)
DEFAULT_CONTRACT_DIR = ROOT_DIR / 'data' / 'battle-contract' / CONTRACT_VERSION


def _auto_export_enabled() -> bool:
    raw = os.environ.get('PTCG_BATTLE_CONTRACT_AUTO_EXPORT')
    if raw is None:
        return True
    return raw.strip().lower() not in ('0', 'false', 'no', 'off')


def default_contract_dir() -> Path:
    configured = (os.environ.get('PTCG_BATTLE_CONTRACT_DIR') or '').strip()
    return Path(configured) if configured else DEFAULT_CONTRACT_DIR


def is_valid_contract_dir(path: str | Path, *, verify_sha256: bool = True) -> bool:
    """Return True if path holds a valid, non-empty ptcg-hub-v1 contract."""
    root = Path(path)
    manifest_path = root / 'cards-manifest.json'
    if not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_bytes())
    except (OSError, ValueError):
        return False
    if (not isinstance(manifest, dict) or manifest.get('schema_version') != CONTRACT_VERSION
            or not isinstance(manifest.get('files'), list)
            or sorted(manifest['files']) != sorted(CONTRACT_FILES)):
        return False
    counts = manifest.get('counts')
    if not isinstance(counts, dict) or int(counts.get('logical_cards') or 0) <= 0:
        return False
    hashes = manifest.get('sha256') if verify_sha256 else None
    for filename in CONTRACT_FILES:
        file_path = root / filename
        if not file_path.is_file():
            return False
        if verify_sha256:
            if not isinstance(hashes, dict):
                return False
            try:
                digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
            except OSError:
                return False
            if hashes.get(filename) != digest:
                return False
    return True


def is_contract_current(path: str | Path, docs: Contract) -> bool:
    """Return True if on-disk files already match the newly generated contract."""
    root = Path(path)
    manifest_path = root / 'cards-manifest.json'
    if not manifest_path.is_file():
        return False
    expected_manifest = docs.get('cards-manifest.json')
    try:
        existing_manifest = json.loads(manifest_path.read_bytes())
    except (OSError, ValueError):
        return False
    if existing_manifest != expected_manifest:
        return False
    expected_hashes = expected_manifest.get('sha256') if isinstance(expected_manifest, dict) else None
    if not isinstance(expected_hashes, dict):
        return False
    for filename in CONTRACT_FILES:
        file_path = root / filename
        if not file_path.is_file():
            return False
        try:
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        except OSError:
            return False
        if expected_hashes.get(filename) != digest:
            return False
    return True


def export_battle_contract(
    output_dir: str | Path | None = None,
    *,
    if_missing: bool = False,
    skip_if_empty: bool = False,
    allow_empty: bool = False,
    conn=None,
) -> dict:
    """Export the full card contract from PostgreSQL to output_dir.

    Never overwrites an existing valid contract with a 0-card export unless
    allow_empty=True is explicitly requested.
    """
    target = Path(output_dir) if output_dir is not None else default_contract_dir()
    if if_missing and is_valid_contract_dir(target):
        manifest = json.loads((target / 'cards-manifest.json').read_bytes())
        return {
            'exported': False,
            'changed': False,
            'reason': 'already_exists',
            'output_dir': str(target),
            'counts': manifest.get('counts', {}),
        }

    owns_conn = conn is None
    if owns_conn:
        import config
        import database
        if not getattr(config, 'DATABASE_URL', ''):
            if skip_if_empty:
                return {
                    'exported': False,
                    'changed': False,
                    'reason': 'database_not_configured',
                    'output_dir': str(target),
                    'counts': {},
                }
            raise RuntimeError('DATABASE_URL is not configured')
        conn = database.get_db_connection()
        if not conn:
            raise RuntimeError('Failed to connect to PostgreSQL database')

    try:
        if not (_db.has_table(conn, 'card_printings') and _db.has_table(conn, 'logical_cards')):
            if skip_if_empty:
                return {
                    'exported': False,
                    'changed': False,
                    'reason': 'schema_not_migrated',
                    'output_dir': str(target),
                    'counts': {},
                }
            raise RuntimeError('Identity hub tables missing; apply Migration 006 first')

        docs = export_contract_from_db(conn, output_dir=None)
    finally:
        if owns_conn:
            try:
                conn.close()
            except Exception:
                pass

    manifest = docs['cards-manifest.json']
    counts = dict(manifest.get('counts') or {})
    if int(counts.get('logical_cards') or 0) == 0 and not allow_empty:
        if skip_if_empty:
            return {
                'exported': False,
                'changed': False,
                'reason': 'empty_db',
                'output_dir': str(target),
                'counts': counts,
            }
        raise RuntimeError(
            'Refusing to export empty battle contract (0 logical cards in database). '
            'Pass --allow-empty to override.'
        )

    if is_contract_current(target, docs):
        return {
            'exported': False,
            'changed': False,
            'reason': 'up_to_date',
            'output_dir': str(target),
            'counts': counts,
        }

    save_contract(docs, target)
    return {
        'exported': True,
        'changed': True,
        'reason': 'exported',
        'output_dir': str(target),
        'counts': counts,
    }


def refresh_contract_best_effort(output_dir: str | Path | None = None, *, conn=None) -> dict:
    """Best-effort post-sync refresh; never raises or writes during unconfigured tests."""
    if not _auto_export_enabled():
        return {'exported': False, 'changed': False, 'reason': 'disabled'}
    configured = (os.environ.get('PTCG_BATTLE_CONTRACT_DIR') or '').strip()
    if output_dir is None and not configured and not DEFAULT_CONTRACT_DIR.is_dir():
        return {'exported': False, 'changed': False, 'reason': 'not_provisioned'}
    try:
        result = export_battle_contract(output_dir=output_dir, skip_if_empty=True, conn=conn)
        if result.get('changed'):
            counts = result.get('counts') or {}
            logger.info(
                'Refreshed battle contract at %s (%s logical cards, %s printings)',
                result['output_dir'], counts.get('logical_cards', 0), counts.get('printings', 0),
            )
        return result
    except Exception as exc:
        logger.warning('Best-effort battle contract refresh failed: %s', exc, exc_info=True)
        return {'exported': False, 'changed': False, 'reason': 'error', 'error': str(exc)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Export the offline battle card contract (ptcg-hub-v1) from PostgreSQL.'
    )
    parser.add_argument(
        '-o', '--output-dir',
        default=None,
        help='Target directory (defaults to PTCG_BATTLE_CONTRACT_DIR or <repo>/data/battle-contract/ptcg-hub-v1).',
    )
    parser.add_argument(
        '--if-missing',
        action='store_true',
        help='Skip export when a valid non-empty contract already exists at the target path.',
    )
    parser.add_argument(
        '--skip-if-empty',
        action='store_true',
        help='Exit 0 without overwriting if the database has no cards or is not configured yet.',
    )
    parser.add_argument(
        '--allow-empty',
        action='store_true',
        help='Allow exporting a 0-card contract.',
    )
    parser.add_argument(
        '-q', '--quiet',
        action='store_true',
        help='Suppress informational stdout messages.',
    )
    args = parser.parse_args(argv)
    try:
        result = export_battle_contract(
            output_dir=args.output_dir,
            if_missing=args.if_missing,
            skip_if_empty=args.skip_if_empty,
            allow_empty=args.allow_empty,
        )
    except Exception as exc:
        print(f'ERROR: failed to export battle contract: {exc}', file=sys.stderr)
        return 1

    if not args.quiet:
        reason = result['reason']
        counts = result.get('counts') or {}
        target = result['output_dir']
        if reason == 'exported':
            print(
                f"Exported battle contract -> {target} "
                f"({counts.get('logical_cards', 0)} logical cards, {counts.get('printings', 0)} printings)"
            )
        elif reason in ('up_to_date', 'already_exists'):
            print(
                f"Battle contract already {reason} at {target} "
                f"({counts.get('logical_cards', 0)} logical cards, {counts.get('printings', 0)} printings)"
            )
        else:
            print(f'Skipped battle contract export ({reason}): {target}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
