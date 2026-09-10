from __future__ import annotations

import csv
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_RUN_FOLDER_LENGTH = 48
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MAX_DESCRIPTION_FILENAME_LENGTH = 64
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


@dataclass(frozen=True)
class RunWorkspace:
    root: Path
    raw_dir: Path
    extracted_dir: Path
    results_dir: Path
    review_dir: Path
    metadata_path: Path
    readme_path: Path


def _validate_run_id(run_id: str) -> str:
    normalized = run_id.strip()
    if not normalized or not _RUN_ID_PATTERN.fullmatch(normalized):
        raise ValueError("run_id 只能包含字母、数字、点、短横线和下划线，且不能包含路径分隔符")
    return normalized


def compact_run_id(run_id: str) -> str:
    """Return a deterministic, Windows-friendly storage name for a run."""
    normalized = _validate_run_id(run_id)
    if len(normalized) <= _MAX_RUN_FOLDER_LENGTH:
        return normalized
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:10]
    prefix_length = _MAX_RUN_FOLDER_LENGTH - len(digest) - 2
    prefix = normalized[:prefix_length].rstrip("_.-") or "run"
    return f"{prefix}--{digest}"


def description_filename(description: str) -> str | None:
    """Build a readable, deterministic and Windows-safe filename for a run note."""
    normalized = re.sub(r"\s+", " ", description.strip())
    if not normalized:
        return None
    safe_name = _INVALID_FILENAME_CHARS.sub("_", normalized).strip(" .") or "批次说明"
    if safe_name.upper() in _WINDOWS_RESERVED_NAMES:
        safe_name = f"批次说明_{safe_name}"
    if len(safe_name) > _MAX_DESCRIPTION_FILENAME_LENGTH:
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
        prefix_length = _MAX_DESCRIPTION_FILENAME_LENGTH - len(digest) - 2
        prefix = safe_name[:prefix_length].rstrip(" ._-") or "批次说明"
        safe_name = f"{prefix}--{digest}"
    return f"{safe_name}.txt"


def run_paths(workspace_root: Path, run_id: str) -> RunWorkspace:
    safe_run_id = compact_run_id(run_id)
    root = workspace_root.resolve() / "runs" / safe_run_id
    return RunWorkspace(
        root=root,
        raw_dir=root / "input" / "raw",
        extracted_dir=root / "input" / "extracted",
        results_dir=root / "results",
        review_dir=root / "review",
        metadata_path=root / "run.yaml",
        readme_path=root / "README.md",
    )


def initialize_run(
    workspace_root: Path,
    run_id: str,
    backend: str,
    description: str = "",
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    backend_name = backend.strip().lower()
    if backend_name not in {"af3", "boltz", "structures", "other"}:
        raise ValueError("backend 必须是 af3、boltz、structures 或 other")

    display_name = _validate_run_id(run_id)
    paths = run_paths(workspace_root, display_name)
    if paths.root.exists():
        raise FileExistsError(f"批次目录已经存在：{paths.root}")

    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    normalized_description = description.strip()
    note_filename = description_filename(normalized_description)
    metadata = {
        "run_id": paths.root.name,
        "display_name": display_name,
        "name_compacted": paths.root.name != display_name,
        "backend": backend_name,
        "description": normalized_description,
        "description_file": f"results/{note_filename}" if note_filename else "not_provided",
        "created_at": created_at,
        "paths": {
            "raw": "input/raw",
            "extracted": "input/extracted",
            "results": "results",
            "review": "review",
        },
        "shared": {
            "reference": "not_configured",
            "candidate_manifest": (
                "input/extracted/af3_candidates_manifest.csv"
                if backend_name == "af3"
                else "not_configured"
            ),
            "analysis_config": "not_configured",
        },
        "status": "created",
    }

    result = {
        "run_id": paths.root.name,
        "requested_run_id": display_name,
        "backend": backend_name,
        "run_dir": str(paths.root),
        "directories": [
            str(paths.raw_dir),
            str(paths.extracted_dir),
            str(paths.results_dir),
            str(paths.review_dir),
        ],
        "description_file": str(paths.results_dir / note_filename) if note_filename else "",
        "dry_run": dry_run,
    }
    if dry_run:
        return result

    for directory in (
        paths.raw_dir,
        paths.extracted_dir,
        paths.results_dir,
        paths.review_dir,
    ):
        directory.mkdir(parents=True, exist_ok=False)

    paths.metadata_path.write_text(
        yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    paths.readme_path.write_text(
        _run_readme(
            paths.root.name,
            backend_name,
            description.strip(),
            display_name=display_name,
        ),
        encoding="utf-8",
    )
    if note_filename:
        (paths.results_dir / note_filename).write_text(
            (
                f"批次编号：{display_name}\n"
                f"数据类型：{backend_name}\n"
                f"创建时间：{created_at}\n\n"
                f"批次说明：\n{normalized_description}\n"
            ),
            encoding="utf-8-sig",
        )
    _update_run_name_index(
        workspace_root,
        storage_run_id=paths.root.name,
        display_name=display_name,
        backend=backend_name,
        created_at=created_at,
    )
    return result


def _update_run_name_index(
    workspace_root: Path,
    *,
    storage_run_id: str,
    display_name: str,
    backend: str,
    created_at: str,
) -> None:
    index_path = workspace_root / "run_name_index.csv"
    fieldnames = [
        "storage_run_id",
        "display_name",
        "backend",
        "created_at",
        "run_dir",
    ]
    rows: list[dict[str, str]] = []
    if index_path.is_file():
        with index_path.open(encoding="utf-8-sig", newline="") as handle:
            rows = [
                row for row in csv.DictReader(handle) if row.get("storage_run_id") != storage_run_id
            ]
    rows.append(
        {
            "storage_run_id": storage_run_id,
            "display_name": display_name,
            "backend": backend,
            "created_at": created_at,
            "run_dir": str((workspace_root / "runs" / storage_run_id).resolve()),
        }
    )
    with index_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: row["created_at"]))


def _run_readme(
    run_id: str,
    backend: str,
    description: str,
    *,
    display_name: str | None = None,
) -> str:
    input_flag = "--af3-results" if backend == "af3" else "--boltz-results"
    analyse_command = "analyse-af3" if backend == "af3" else "analyse-boltz"
    candidate_manifest = (
        "input/extracted/af3_candidates_manifest.csv"
        if backend == "af3"
        else "<candidate_manifest.csv>"
    )
    if backend == "structures":
        command_block = (
            "本批次由图形程序的“直接结构文件（PDB/CIF）”模式生成；"
            "结构清单见 input/extracted/prepared_structures_manifest.csv。"
        )
    elif backend == "other":
        command_block = "请在 run.yaml 中记录本批次实际使用的分析命令。"
    else:
        command_block = f"""```powershell
il18-screen {analyse_command} `
  --reference <reference.cif> `
  {input_flag} input/extracted `
  --candidate-manifest {candidate_manifest} `
  --config <analysis_config.yaml> `
  --output-dir results `
  --resume --validate-with-biopython --run-freesasa
```"""

    summary = description or "尚未填写"
    visible_name = display_name or run_id
    storage_note = (
        f"- 磁盘短目录：`{run_id}`（完整批次名已保留在 run.yaml 和 run_name_index.csv）\n"
        if visible_name != run_id
        else ""
    )
    return f"""# {visible_name}

- 后端：`{backend}`
- 用途：{summary}
{storage_note}- `input/raw/`：原始输入，只归档，不直接修改。
- `input/extracted/`：程序提取的最小分析输入。
- `results/`：CSV、HTML、对齐结构和 PyMOL 脚本。
- `review/`：人工复核截图、笔记或补充报告。
- `run.yaml`：批次元数据和公共文件相对路径。

## 分析命令

{command_block}
"""
