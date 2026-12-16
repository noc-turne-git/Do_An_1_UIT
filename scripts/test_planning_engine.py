"""Run from repository root: python scripts/test_planning_engine.py."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai.planning.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
