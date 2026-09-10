"""Strictly validate a personal-installer receipt against frozen release assets."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE_ROOT / "src"))

from il18_screen.windows_personal_update import (  # noqa: E402
    validate_release_receipt_bytes,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--checksums", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--installer-name", required=True)
    parser.add_argument("--installer-size", type=int, required=True)
    parser.add_argument("--installer-sha256", required=True)
    return parser


def main() -> int:
    args = _parser().parse_args()
    validate_release_receipt_bytes(
        args.receipt.read_bytes(),
        version=args.version,
        installer_name=args.installer_name,
        installer_size=args.installer_size,
        installer_sha256=args.installer_sha256,
        sha256sums=args.checksums.read_bytes(),
    )
    print("KYNO_PERSONAL_INSTALLER_RECEIPT_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
