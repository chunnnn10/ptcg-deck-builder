"""Local operator CLI; no configuration imports on the opt-out startup path."""
import argparse
from contextlib import closing, redirect_stdout
import json
import os
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('export', help='Export a new local public card snapshot')
    export.add_argument('--output', required=True, help='New file in a trusted directory')
    commands.add_parser('ingest-if-configured', help='Bootstrap only an empty catalogue')
    args = parser.parse_args(argv)
    if args.command == 'ingest-if-configured':
        path = os.environ.get('PTCG_CATALOG_SEED_FILE', '')
        sha256 = os.environ.get('PTCG_CATALOG_SEED_SHA256', '')
        if not path and not sha256:
            return 0
        if not path or not sha256:
            print('Set both PTCG_CATALOG_SEED_FILE and PTCG_CATALOG_SEED_SHA256', file=sys.stderr)
            return 1

    from services import catalog_seed
    try:
        # The shared connector prints driver diagnostics (possibly DSN details).
        with redirect_stdout(None):
            import database
            conn = database.get_db_connection()
        if not conn:
            raise catalog_seed.SeedError('Database unavailable')
        with closing(conn):
            if args.command == 'export':
                result = catalog_seed.export_snapshot(conn, args.output)
            else:
                result = catalog_seed.ingest_snapshot(conn, path, sha256)
    except catalog_seed.SeedError as exc:
        print(f'catalog_seed: {exc}', file=sys.stderr)
        return 1
    except Exception as exc:
        # No database values, file contents, paths or credentials in startup logs.
        print(f'catalog_seed: {args.command} failed ({type(exc).__name__})', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
