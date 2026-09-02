#!/usr/bin/env python3
"""Shifa Clinic Suite - development launcher.

    python run.py                 start the desktop application
    python run.py --report        print start-up timings, no window
    python run.py --safe-mode     skip optional modules and the LAN server
    python run.py --offline       do not advertise or browse the LAN
    python run.py --demo          seed demo data on a first-run install

For an installed build use the ``shifa`` console script or the packaged
executable instead.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


if __name__ == "__main__":
    from shifa.bootstrap import main

    raise SystemExit(main())
