"""Standalone source entry for the KYNO Windows update bridge."""

from __future__ import annotations

import sys
from pathlib import Path


def _main() -> int:
    source_root = Path(__file__).resolve().parents[1]
    source_package = source_root / "src"
    if str(source_package) not in sys.path:
        sys.path.insert(0, str(source_package))

    from il18_screen.windows_update_bridge import main

    return main()


if __name__ == "__main__":
    raise SystemExit(_main())
