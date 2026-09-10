"""Canonical, user-facing research workspace paths for KYNO."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .job_naming import parse_job_name


def default_nanobody_root(home: Path | None = None) -> Path:
    """Return the user's single nanobody research root."""

    user_home = (home or Path.home()).expanduser()
    return user_home / "Desktop" / "AWork" / "workspace" / "nanobody"


@dataclass(frozen=True)
class KynoJobPaths:
    root: Path
    input: Path
    server: Path
    results: Path
    reports: Path


@dataclass(frozen=True)
class KynoWorkspacePaths:
    """Stable paths below one canonical nanobody research root."""

    root: Path
    navigator: Path
    inbox_af3: Path
    inbox_b2: Path
    inbox_structures: Path
    prepared_af3: Path
    prepared_b2: Path
    local_results_b2: Path
    server_records_af3: Path
    server_records_b2: Path
    fallback_download_af3: Path
    fallback_download_b2: Path
    analysis_workspace: Path

    @classmethod
    def from_root(cls, root: Path) -> KynoWorkspacePaths:
        canonical_root = root.expanduser()
        navigator = canonical_root / "_kyno_workspace"
        return cls(
            root=canonical_root,
            navigator=navigator,
            inbox_af3=navigator / "inbox" / "af3",
            inbox_b2=navigator / "inbox" / "b2",
            inbox_structures=navigator / "inbox" / "structures",
            prepared_af3=navigator / "prepared" / "af3",
            prepared_b2=navigator / "prepared" / "b2",
            local_results_b2=navigator / "results" / "local-b2",
            server_records_af3=navigator / "server_records" / "af3",
            server_records_b2=navigator / "server_records" / "b2",
            fallback_download_af3=navigator / "downloads" / "af3",
            fallback_download_b2=navigator / "downloads" / "b2",
            analysis_workspace=navigator / "reports",
        )

    def job(self, name: str) -> KynoJobPaths:
        parts = parse_job_name(name)
        target_root = self.root / parts.rcsb
        if self.root.is_dir():
            for child in self.root.iterdir():
                if (
                    child.name.casefold() == parts.rcsb.casefold()
                    and child.is_dir()
                    and not child.is_symlink()
                ):
                    target_root = child
                    break
        job_root = target_root / name
        return KynoJobPaths(
            root=job_root,
            input=job_root / "input",
            server=job_root / "server",
            results=job_root / "results",
            reports=job_root / "reports",
        )

    def new_task_input_parent(self, name: str, *, engine: str) -> Path:
        """Return the canonical input parent for one newly prepared task."""

        if engine not in {"af3", "b2"}:
            raise ValueError(f"未知预测引擎：{engine}")
        try:
            parts = parse_job_name(name)
        except ValueError:
            return self.prepared_af3 if engine == "af3" else self.prepared_b2
        if parts.engine != engine:
            raise ValueError(
                f"任务名称声明的引擎是 {parts.engine}，当前准备引擎是 {engine}"
            )
        return self.job(name).input

    def new_task_results_parent(self, name: str, *, engine: str) -> Path:
        """Return the canonical results parent for one new local prediction."""

        if engine != "b2":
            raise ValueError(f"本地结果目录不支持预测引擎：{engine}")
        try:
            parts = parse_job_name(name)
        except ValueError:
            return self.local_results_b2
        if parts.engine != engine:
            raise ValueError(
                f"任务名称声明的引擎是 {parts.engine}，当前结果引擎是 {engine}"
            )
        return self.job(name).results

    def download_parent(self, name: str, *, engine: str) -> Path:
        if engine not in {"af3", "b2"}:
            raise ValueError(f"未知预测引擎：{engine}")
        try:
            parts = parse_job_name(name)
        except ValueError:
            return (
                self.fallback_download_af3
                if engine == "af3"
                else self.fallback_download_b2
            )
        if parts.engine != engine:
            raise ValueError(
                f"任务名称声明的引擎是 {parts.engine}，当前下载引擎是 {engine}"
            )
        return self.job(name).root.parent


def _shortcut_name(value: str) -> str:
    token = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return token or "location"


def _write_managed_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _write_folder_shortcut(path: Path, target: Path) -> None:
    _write_managed_text(
        path,
        "[InternetShortcut]\n"
        f"URL={target.resolve().as_uri()}\n"
        "IconFile=%SystemRoot%\\system32\\SHELL32.dll\n"
        "IconIndex=3\n",
    )


def ensure_workspace(
    paths: KynoWorkspacePaths,
    *,
    legacy_locations: Mapping[str, Path] | None = None,
) -> Path:
    """Create the lightweight navigator without moving or copying research data."""

    paths.root.mkdir(parents=True, exist_ok=True)
    for directory in (
        paths.navigator,
        paths.inbox_af3,
        paths.inbox_b2,
        paths.inbox_structures,
        paths.prepared_af3,
        paths.prepared_b2,
        paths.local_results_b2,
        paths.server_records_af3,
        paths.server_records_b2,
        paths.fallback_download_af3,
        paths.fallback_download_b2,
        paths.analysis_workspace,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    _write_folder_shortcut(paths.navigator / "00_all-projects.url", paths.root)
    project_names: list[str] = []
    for child in sorted(paths.root.iterdir(), key=lambda item: item.name.casefold()):
        if child == paths.navigator or not child.is_dir() or child.is_symlink():
            continue
        project_names.append(child.name)
        _write_folder_shortcut(
            paths.navigator / f"01_project_{_shortcut_name(child.name)}.url",
            child,
        )

    legacy_manifest: dict[str, str] = {}
    for label, location in sorted((legacy_locations or {}).items()):
        resolved = location.expanduser().resolve()
        if not resolved.exists():
            continue
        safe_label = _shortcut_name(label)
        legacy_manifest[safe_label] = str(resolved)
        _write_folder_shortcut(
            paths.navigator / f"99_legacy_{safe_label}.url",
            resolved,
        )

    _write_managed_text(
        paths.navigator / "README.txt",
        "KYNO 工作区入口\n\n"
        "新研究任务统一放在 nanobody 根目录内，并按 RCSB 与标准任务名归档。\n"
        "inbox 放待处理输入；prepared 放 KYNO 生成的提交包；results 放本机结果；"
        "reports 放分析报告。\n"
        "规范任务名：rcsb_yyyymmdd_mda或mdb或md范围_af3或b2_可选用途，全部小写。\n"
        "这里的 .url 文件只是文件夹入口，不会复制、移动或删除原数据。\n"
        "旧 KYINNO 结果仅作为兼容入口保留，后续迁移必须先生成清单并复核。\n",
    )
    _write_managed_text(
        paths.navigator / "workspace_manifest.json",
        json.dumps(
            {
                "schema_version": 1,
                "canonical_root": str(paths.root.resolve()),
                "projects": project_names,
                "legacy_locations": legacy_manifest,
                "data_policy": "links_only_no_copy_no_move",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )
    return paths.navigator
