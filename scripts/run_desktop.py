"""Run the public source checkout with per-user or explicitly isolated settings."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE_ROOT / "src"))

from il18_screen.application_settings import bootstrap_application_settings  # noqa: E402
from il18_screen.desktop_distribution import (  # noqa: E402
    initialize_runtime_root,
    release_defaults_root,
)
from il18_screen.gui import main  # noqa: E402


def run() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--research-root", type=Path)
    args = parser.parse_args()
    default_state = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share")))
    runtime = (args.runtime_root or default_state / "KYNO").expanduser().resolve()
    initialize_runtime_root(runtime, release_defaults_root())
    bootstrap_application_settings(runtime, research_root=args.research_root)
    os.chdir(runtime)
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
