#!/usr/bin/env python3
"""NHL Forecaster entry point.

Run with the -I flag so Python never imports stray files from the current folder:

    python3 -I run.py status
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from nhlf.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
