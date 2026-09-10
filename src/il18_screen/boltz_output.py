"""Safe, opt-in cleanup of completed Boltz prediction outputs."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_MODEL_INDEX = re.compile(r"(?:^|_)model_(\d+)(?:[._]|$)", re.IGNORECASE)


@dataclass(frozen=True)
class BoltzCleanupResult:
    removed_file_count: int
    removed_directory_count: int
    manifest_path: Path | None


def _is_non_top_model_file(path: Path) -> bool:
    match = _MODEL_INDEX.search(path.name)
    return match is not None and int(match.group(1)) > 0


def compact_boltz_output(
    output_dir: Path,
    *,
    retain_top_model_only: bool,
    remove_processed: bool,
) -> BoltzCleanupResult:
    """Remove only explicitly requested, reproducible Boltz output artifacts."""

    if not retain_top_model_only and not remove_processed:
        return BoltzCleanupResult(0, 0, None)
    output_dir = output_dir.resolve()
    if not output_dir.is_dir():
        raise FileNotFoundError(f"Boltz-2 输出目录不存在：{output_dir}")

    removed_files: list[str] = []
    removed_directories: list[str] = []
    if retain_top_model_only:
        for path in sorted(output_dir.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if _is_non_top_model_file(path):
                removed_files.append(path.relative_to(output_dir).as_posix())
                path.unlink()

    if remove_processed:
        processed_directories = sorted(
            (
                path
                for path in output_dir.rglob("processed")
                if path.is_dir() and not path.is_symlink()
            ),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        for path in processed_directories:
            removed_directories.append(path.relative_to(output_dir).as_posix())
            shutil.rmtree(path)

    manifest_path = output_dir / "kyno_output_cleanup.json"
    manifest_path.write_text(
        json.dumps(
            {
                "tool": "KYNO",
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "retain_top_model_only": retain_top_model_only,
                "remove_processed": remove_processed,
                "removed_file_count": len(removed_files),
                "removed_directory_count": len(removed_directories),
                "removed_files": removed_files,
                "removed_directories": removed_directories,
                "retained_scientific_core": [
                    "model_0 structure",
                    "model_0 confidence and residue-confidence files",
                    "candidate-level affinity files when present",
                    "run logs and original inputs",
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return BoltzCleanupResult(
        removed_file_count=len(removed_files),
        removed_directory_count=len(removed_directories),
        manifest_path=manifest_path,
    )


def render_remote_cleanup_python(
    *,
    retain_top_model_only: bool,
    remove_processed: bool,
) -> str:
    """Render a dependency-free script with the same conservative cleanup rules."""

    return f"""import json
import pathlib
import re
import shutil
import sys
from datetime import datetime

root = pathlib.Path(sys.argv[1]).resolve()
retain_top = {retain_top_model_only!r}
remove_processed = {remove_processed!r}
pattern = re.compile(r"(?:^|_)model_(\\d+)(?:[._]|$)", re.IGNORECASE)
removed_files = []
removed_directories = []
if retain_top:
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        match = pattern.search(path.name)
        if match is not None and int(match.group(1)) > 0:
            removed_files.append(path.relative_to(root).as_posix())
            path.unlink()
if remove_processed:
    directories = sorted(
        (
            path
            for path in root.rglob("processed")
            if path.is_dir() and not path.is_symlink()
        ),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for path in directories:
        removed_directories.append(path.relative_to(root).as_posix())
        shutil.rmtree(path)
manifest = {{
    "tool": "KYNO",
    "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    "retain_top_model_only": retain_top,
    "remove_processed": remove_processed,
    "removed_file_count": len(removed_files),
    "removed_directory_count": len(removed_directories),
    "removed_files": removed_files,
    "removed_directories": removed_directories,
    "retained_scientific_core": [
        "model_0 structure",
        "model_0 confidence and residue-confidence files",
        "candidate-level affinity files when present",
        "run logs and original inputs",
    ],
}}
(root / "kyno_output_cleanup.json").write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2) + "\\n",
    encoding="utf-8",
)
print(
    f"KYNO output cleanup: {{len(removed_files)}} files, "
    f"{{len(removed_directories)}} directories removed"
)
"""
