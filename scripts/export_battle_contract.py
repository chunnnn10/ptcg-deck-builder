#!/usr/bin/env python3
"""Export the offline battle card contract (ptcg-hub-v1) from PostgreSQL.

Usage:
    python scripts/export_battle_contract.py
    python scripts/export_battle_contract.py --output-dir /app/data/battle-contract/ptcg-hub-v1
    python scripts/export_battle_contract.py --if-missing --skip-if-empty
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from export_battle_contract import main


if __name__ == '__main__':
    raise SystemExit(main())
