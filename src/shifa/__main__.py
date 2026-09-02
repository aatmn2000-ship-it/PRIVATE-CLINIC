"""``python -m shifa`` entry point."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from shifa.bootstrap import main as bootstrap_main

    return bootstrap_main(argv)


if __name__ == "__main__":
    sys.exit(main())
