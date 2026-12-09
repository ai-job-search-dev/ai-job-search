#!/usr/bin/env python3
"""Records CLI entry point: `python tools/records.py <status|publish|watch>`.

Works from any working directory: the repo root and tools/ are put on sys.path
so `records` resolves to the package beside this file.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT / "tools", ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from records.cli import main  # noqa: E402  (path setup above)

if __name__ == "__main__":
    sys.exit(main())
