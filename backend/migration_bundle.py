"""The deployment and runtime use the same discovery and integrity checks (stdlib only)."""
import hashlib
import re
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent / 'migrations'
MIN_VERSION = 11


def migrations(directory=None):
    files = sorted((directory or DIRECTORY).glob('*.sql'))
    if len(files) < MIN_VERSION:
        raise RuntimeError('Incomplete migration bundle')
    bundle = {}
    for version, path in enumerate(files, 1):
        if not path.name.startswith(f'{version:03d}_'):
            raise RuntimeError(f'Missing or duplicate migration {version:03d}: {path.name}')
        sql = path.read_text(encoding='utf-8').strip()
        digest = hashlib.sha256(sql.encode()).hexdigest()
        # Standalone psql scripts can have an outer transaction. Never let a
        # COMMIT release the migrator lock or commit a half-installed schema.
        sql = re.sub(r'\A(?:\s*--[^\n]*\n)*\s*BEGIN;', '', sql, flags=re.I)
        sql = re.sub(r'COMMIT;\s*\Z', '', sql, flags=re.I)
        if not sql.strip() or re.search(r'(?im)^\s*(?:BEGIN|COMMIT|ROLLBACK)\s*;', sql):
            raise RuntimeError(f'Invalid migration transaction: {path.name}')
        bundle[path.name] = digest, sql
    return bundle


if __name__ == '__main__':
    for name, (digest, _) in migrations().items():
        print(digest, name)
