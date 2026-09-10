"""通用结构文件预览与提取工具，并保留原有 AF3 快速提取接口。"""

from __future__ import annotations

import csv
import hashlib
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .af3_extract import ModelBundle, discover_model_bundles


@dataclass(frozen=True)
class Af3ExtractionPreview:
    model_count: int
    job_count: int
    primary_model_count: int


@dataclass(frozen=True)
class StructureFileRecord:
    """One recursively discovered CIF/PDB with reusable display metadata."""

    path: Path
    relative_path: str
    file_format: str
    seed_index: int | None
    role: str
    size_bytes: int


@dataclass(frozen=True)
class StructureFolderPreview:
    files: tuple[StructureFileRecord, ...]
    cif_count: int
    pdb_count: int
    template_count: int


@dataclass(frozen=True)
class CandidateModelZeroMatch:
    """One requested candidate mapped to its exact model_0 structure, if available."""

    candidate_id: str
    status: str
    source_path: Path | None
    relative_path: str | None
    model_index: int | None
    match_method: str
    match_score: int
    alternative_paths: tuple[Path, ...] = ()


_SEED_PATTERNS = (
    re.compile(r"(?:^|[_-])model[_-]?(\d+)(?:$|[_-])", re.IGNORECASE),
    re.compile(r"(?:^|[_-])seed[_-]?(\d+)(?:$|[_-])", re.IGNORECASE),
    re.compile(r"(?:^|[_-])sample[_-]?(\d+)(?:$|[_-])", re.IGNORECASE),
    re.compile(r"(?:^|[_-])ranked[_-]?(\d+)(?:$|[_-])", re.IGNORECASE),
)


def structure_seed_index(path: Path) -> int | None:
    """Read the user-facing model/seed index without assuming one producer."""

    searchable = path.stem + "_"
    for pattern in _SEED_PATTERNS:
        match = pattern.search(searchable)
        if match:
            return int(match.group(1))
    return None


def _is_template_path(relative: Path) -> bool:
    return any(part.casefold() in {"template", "templates"} for part in relative.parts)


def _normalise_candidate_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def parse_candidate_identifiers(text: str) -> tuple[str, ...]:
    """Read one ID per line from plain text or a pasted Excel column."""

    identifiers: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        identifier = raw_line.split("\t", maxsplit=1)[0].strip()
        normalised = _normalise_candidate_identifier(identifier)
        if not identifier or not normalised or normalised in seen:
            continue
        identifiers.append(identifier)
        seen.add(normalised)
    return tuple(identifiers)


def _candidate_match_score(relative: Path, candidate_id: str) -> tuple[int, str]:
    """Score only boundary-aware candidate name matches; never use a loose substring."""

    target = _normalise_candidate_identifier(candidate_id)
    if not target:
        return 0, "invalid_candidate_id"
    stem = _normalise_candidate_identifier(relative.stem)
    stripped_stem = re.sub(
        r"(?:_)?(?:model|seed|sample|ranked)_?0$", "", stem, flags=re.IGNORECASE
    )
    if stripped_stem == target:
        return 100, "filename_exact"

    for part in relative.parents:
        if str(part) == ".":
            continue
        if _normalise_candidate_identifier(part.name) == target:
            return 95, "folder_exact"

    bounded_target = f"_{target}_"
    for component in (*relative.parts[:-1], relative.stem):
        normalised = _normalise_candidate_identifier(str(component))
        if bounded_target in f"_{normalised}_":
            return 80, "field_exact"
    return 0, "not_matched"


def match_candidate_files(
    source: Path,
    candidate_ids: list[str],
    *,
    allowed_extensions: set[str] | None = None,
    model_zero_only: bool = False,
    excluded_directory: Path | None = None,
) -> tuple[CandidateModelZeroMatch, ...]:
    """Map requested IDs to one unambiguous matching file of any allowed type."""

    source = source.resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"输入目录不存在：{source}")
    excluded = excluded_directory.resolve() if excluded_directory is not None else None
    normalized_extensions = (
        {extension.casefold() for extension in allowed_extensions}
        if allowed_extensions
        else None
    )
    candidate_paths: list[tuple[Path, Path]] = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        if (
            normalized_extensions is not None
            and path.suffix.casefold() not in normalized_extensions
        ):
            continue
        resolved = path.resolve()
        if excluded is not None and (resolved == excluded or excluded in resolved.parents):
            continue
        relative = resolved.relative_to(source)
        if model_zero_only and (
            path.suffix.casefold() not in {".cif", ".pdb"}
            or _is_template_path(relative)
            or structure_seed_index(resolved) != 0
        ):
            continue
        candidate_paths.append((resolved, relative))

    results: list[CandidateModelZeroMatch] = []
    for candidate_id in candidate_ids:
        scored = [
            (*_candidate_match_score(relative, candidate_id), path, relative)
            for path, relative in candidate_paths
        ]
        # A field match is exact at its separators (for example, mdaf_0758 in
        # b2_il13_0730_mdaf_0758__6fc45edf_model_0).  It deliberately remains
        # lower-ranked than a whole filename/folder match, and ties are not
        # exported automatically.
        scored = [item for item in scored if item[0] >= 80]
        if not scored:
            results.append(
                CandidateModelZeroMatch(
                    candidate_id=candidate_id,
                    status="not_found",
                    source_path=None,
                    relative_path=None,
                    model_index=None,
                    match_method="not_found",
                    match_score=0,
                )
            )
            continue
        best_score = max(item[0] for item in scored)
        best = [item for item in scored if item[0] == best_score]
        best.sort(key=lambda item: item[3].as_posix().casefold())
        if len(best) > 1:
            results.append(
                CandidateModelZeroMatch(
                    candidate_id=candidate_id,
                    status="ambiguous",
                    source_path=None,
                    relative_path=None,
                    model_index=0 if model_zero_only else None,
                    match_method="multiple_exact_matches",
                    match_score=best_score,
                    alternative_paths=tuple(item[2] for item in best),
                )
            )
            continue
        score, method, path, relative = best[0]
        results.append(
            CandidateModelZeroMatch(
                candidate_id=candidate_id,
                status="matched",
                source_path=path,
                relative_path=relative.as_posix(),
                model_index=structure_seed_index(path),
                match_method=method,
                match_score=score,
            )
        )
    return tuple(results)


def match_candidate_model_zero_files(
    source: Path,
    candidate_ids: list[str],
    *,
    excluded_directory: Path | None = None,
) -> tuple[CandidateModelZeroMatch, ...]:
    """Map requested IDs to model_0 CIF/PDB files without falling back to model_1–4."""

    return match_candidate_files(
        source,
        candidate_ids,
        allowed_extensions={".cif", ".pdb"},
        model_zero_only=True,
        excluded_directory=excluded_directory,
    )


def export_candidate_model_zero_matches(
    matches: tuple[CandidateModelZeroMatch, ...],
    destination: Path,
    *,
    create_manifest: bool = True,
) -> dict[str, object]:
    """Export exact model_0 matches directly into one user-selected folder."""

    if not matches:
        raise ValueError("没有可导出的候选匹配结果")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    copied_count = 0
    matched_count = 0
    for match in matches:
        output: Path | None = None
        export_status = match.status
        if match.status == "matched" and match.source_path is not None:
            matched_count += 1
            proposed = destination / match.source_path.name
            source_hash = _file_hash(match.source_path)
            if proposed.exists() and _file_hash(proposed) == source_hash:
                output = proposed
                export_status = "already_present_same_content"
            else:
                output = proposed
                if output.exists():
                    raise FileExistsError(
                        f"目标文件夹已有同名但内容不同的文件：{output.name}。"
                        "请先整理重名文件，程序不会静默覆盖或追加短哈希。"
                    )
                shutil.copy2(match.source_path, output)
                copied_count += 1
                export_status = "copied"
        rows.append(
            {
                "candidate_id": match.candidate_id,
                "status": match.status,
                "match_method": match.match_method,
                "match_score": match.match_score,
                "model_index": match.model_index if match.model_index is not None else "",
                "source": str(match.source_path) if match.source_path else "",
                "relative_source": match.relative_path or "",
                "output": str(output) if output else "",
                "alternatives": ";".join(str(path) for path in match.alternative_paths),
                "export_status": export_status,
            }
        )
    manifest: Path | None = None
    if create_manifest:
        manifest = destination / "候选_model_0_匹配清单.csv"
        with manifest.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "candidate_id",
                    "status",
                    "match_method",
                    "match_score",
                    "model_index",
                    "source",
                    "relative_source",
                    "output",
                    "alternatives",
                    "export_status",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)
    return {
        "requested_count": len(matches),
        "matched_count": matched_count,
        "copied_count": copied_count,
        "output_dir": destination,
        "manifest": manifest,
    }


def scan_structure_files(
    source: Path,
    *,
    excluded_directory: Path | None = None,
) -> StructureFolderPreview:
    """Recursively inventory every CIF/PDB while marking templates explicitly."""

    source = source.resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"输入目录不存在：{source}")
    excluded = excluded_directory.resolve() if excluded_directory is not None else None
    records: list[StructureFileRecord] = []
    for path in source.rglob("*"):
        if not path.is_file() or path.suffix.casefold() not in {".cif", ".pdb"}:
            continue
        resolved = path.resolve()
        if excluded is not None and (resolved == excluded or excluded in resolved.parents):
            continue
        relative = resolved.relative_to(source)
        records.append(
            StructureFileRecord(
                path=resolved,
                relative_path=relative.as_posix(),
                file_format=path.suffix[1:].upper(),
                seed_index=structure_seed_index(path),
                role="template" if _is_template_path(relative) else "model",
                size_bytes=max(0, path.stat().st_size),
            )
        )
    records.sort(
        key=lambda item: (
            item.relative_path.casefold(),
            item.file_format,
        )
    )
    return StructureFolderPreview(
        files=tuple(records),
        cif_count=sum(record.file_format == "CIF" for record in records),
        pdb_count=sum(record.file_format == "PDB" for record in records),
        template_count=sum(record.role == "template" for record in records),
    )


def _generic_output_name(path: Path) -> str:
    return path.name


def export_selected_structure_files(
    records: list[StructureFileRecord],
    destination: Path,
    *,
    create_manifest: bool = True,
) -> dict[str, object]:
    """Copy exactly the selected inventory rows and write a traceable manifest."""

    if not records:
        raise ValueError("当前没有选中任何 CIF/PDB 文件")
    destination = destination.resolve()
    output_dir = destination / "selected_structures"
    output_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    copied = 0
    for record in records:
        output = output_dir / _generic_output_name(record.path)
        source_hash = _file_hash(record.path)
        if output.exists() and _file_hash(output) == source_hash:
            status = "已存在且内容相同"
        else:
            if output.exists():
                raise FileExistsError(
                    f"目标文件夹已有同名但内容不同的文件：{output.name}。"
                    "请先整理重名文件，程序不会静默覆盖或追加短哈希。"
                )
            shutil.copy2(record.path, output)
            status = "已复制"
            copied += 1
        rows.append(
            {
                "relative_source": record.relative_path,
                "source": str(record.path),
                "format": record.file_format,
                "seed": (
                    record.seed_index
                    if record.seed_index is not None
                    else "not_recognized"
                ),
                "role": record.role,
                "size_bytes": record.size_bytes,
                "sha256": source_hash,
                "output": str(output),
                "status": status,
            }
        )
    manifest: Path | None = None
    if create_manifest:
        manifest = destination / "结构文件导出清单.csv"
        with manifest.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "relative_source",
                    "source",
                    "format",
                    "seed",
                    "role",
                    "size_bytes",
                    "sha256",
                    "output",
                    "status",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)
    return {
        "selected_count": len(records),
        "copied_count": copied,
        "output_dir": output_dir,
        "manifest": manifest,
    }


def _sample_index(bundle: ModelBundle) -> int:
    match = re.search(r"(?:_model_|sample[-_])(\d+)", bundle.model.stem, re.IGNORECASE)
    if not match:
        match = re.search(r"sample[-_](\d+)", bundle.output_stem, re.IGNORECASE)
    return int(match.group(1)) if match else 0


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _output_name(path: Path) -> str:
    return f"af3_{path.name}"


def _primary_models(bundles: list[ModelBundle]) -> list[ModelBundle]:
    groups: dict[str, list[ModelBundle]] = defaultdict(list)
    for bundle in bundles:
        groups[bundle.job_name].append(bundle)
    return [
        min(group, key=lambda item: (_sample_index(item), str(item.model).lower()))
        for _job, group in sorted(groups.items())
    ]


def preview_af3_models(source: Path, destination: Path) -> Af3ExtractionPreview:
    if not source.is_dir():
        raise NotADirectoryError(f"结构预测输入目录不存在：{source}")
    bundles = discover_model_bundles(source, destination)
    primary = _primary_models(bundles)
    return Af3ExtractionPreview(
        model_count=len(bundles),
        job_count=len({bundle.job_name for bundle in bundles}),
        primary_model_count=len(primary),
    )


def _copy_model(source: Path, directory: Path) -> tuple[Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / _output_name(source)
    if destination.exists() and _file_hash(destination) == _file_hash(source):
        return destination, "已存在且内容相同"
    if destination.exists():
        raise FileExistsError(
            f"目标文件夹已有同名但内容不同的文件：{destination.name}。"
            "请先整理重名文件，程序不会静默覆盖或追加短哈希。"
        )
    shutil.copy2(source, destination)
    return destination, "已复制"


def extract_af3_model_cifs(source: Path, destination: Path) -> dict[str, object]:
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"结构预测输入目录不存在：{source}")
    if source == destination:
        raise ValueError("输入目录和输出目录不能相同")

    bundles = discover_model_bundles(source, destination)
    if not bundles:
        raise ValueError("没有识别到可快速整理的正式模型 CIF；可改用上方通用预览与选择导出")
    primary = _primary_models(bundles)
    primary_sources = {bundle.model.resolve() for bundle in primary}
    manifest_rows: list[dict[str, object]] = []

    for bundle in bundles:
        all_path, all_status = _copy_model(bundle.model, destination / "all_models")
        manifest_rows.append(
            {
                "job_name": bundle.job_name,
                "sample": _sample_index(bundle),
                "category": "all_models",
                "source": str(bundle.model),
                "output": str(all_path),
                "status": all_status,
            }
        )
        if bundle.model.resolve() in primary_sources:
            best_path, best_status = _copy_model(bundle.model, destination / "best_models")
            manifest_rows.append(
                {
                    "job_name": bundle.job_name,
                    "sample": _sample_index(bundle),
                    "category": "best_models",
                    "source": str(bundle.model),
                    "output": str(best_path),
                    "status": best_status,
                }
            )

    manifest = destination / "正式CIF快速整理清单.csv"
    with manifest.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["job_name", "sample", "category", "source", "output", "status"],
        )
        writer.writeheader()
        writer.writerows(manifest_rows)
    return {
        "model_count": len(bundles),
        "job_count": len({bundle.job_name for bundle in bundles}),
        "primary_model_count": len(primary),
        "all_models_dir": destination / "all_models",
        "best_models_dir": destination / "best_models",
        "manifest": manifest,
    }
