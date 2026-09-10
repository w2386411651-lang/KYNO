"""Unified user-facing result packages for Boltz-2 and AlphaFold 3.

The prediction engines keep their native runtime layouts.  This module is the
single publishing boundary that turns either layout into the compact KYNO
result contract: ``predictions/`` plus a numeric ``scores.xlsx`` workbook.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import statistics
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import xlsxwriter  # type: ignore[import-untyped]

from .af3_scoring_profiles import (
    FIXED75_MIN_SUPPORTING_SEEDS,
    FIXED75_VHH_PROFILE,
    STANDARD_AF3_PROFILE,
    af3_scoring_profile_label,
    assess_fixed75_scaffold_geometry,
    fixed75_reference_mmcif_from_input_payload,
    local_score_sort_key,
    normalize_af3_scoring_profile,
    score_af3_confidence_payloads,
)
from .input_sequences import InputSequenceMap, resolve_prediction_input_sequences


@dataclass(frozen=True)
class PredictionScore:
    rank: int
    candidate_name: str
    source_tool: str
    best_model: str
    model_count: int
    ptm: float | None = None
    iptm: float | None = None
    pair_iptm: float | None = None
    iptm_mean: float | None = None
    iptm_std: float | None = None
    scoring_profile: str = STANDARD_AF3_PROFILE
    vhh_chain_id: str = ""
    scaffold_chain_id: str = ""
    local_interface_score: float | None = None
    confidence_tier: str = ""
    review_tier: str = ""
    vhh_chain_ptm: float | None = None
    scaffold_chain_ptm: float | None = None
    pair_iptm_local: float | None = None
    vhh_mean_plddt: float | None = None
    best_target_copy: int | None = None
    best_target_pae_p10: float | None = None
    best_target_contact_top10_mean: float | None = None
    best_target_contact_max: float | None = None
    best_target_contact_pairs_ge_0_2: int | None = None
    linker_contact_top10_mean: float | None = None
    target_contact_specificity: float | None = None
    best_target_contact_target_residue_count: int | None = None
    best_target_contact_vhh_residue_count: int | None = None
    scaffold_geometry_status: str = ""
    scaffold_overall_ca_rmsd_angstrom: float | None = None
    scaffold_max_centroid_distance_error_angstrom: float | None = None
    independent_seed_count: int | None = None
    supporting_seed_count: int | None = None
    scoring_status: str = ""
    scoring_message: str = ""
    status: str = "success"
    failure_reason: str = ""
    source_path: str = ""
    input_sequences: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PublishedPredictionPackage:
    destination: Path
    predictions_dir: Path
    scores_path: Path
    candidate_count: int
    model_count: int


_VISIBLE_HASH = re.compile(
    r"__[0-9a-f]{8}(?=(_model_\d+)?(?:[\\/.]|$))", re.IGNORECASE
)
_BOLTZ_CONFIDENCE = re.compile(
    r"^confidence_(?P<stem>.+)_model_(?P<model>\d+)\.json$", re.IGNORECASE
)
_AF3_MODEL = re.compile(r"^(?P<base>.+)_model(?:_(?P<model>\d+))?\.cif$", re.IGNORECASE)
_AF3_SAMPLE = re.compile(r"sample[-_](\d+)", re.IGNORECASE)
_SEED_DIRECTORY = re.compile(r"^seed[-_]", re.IGNORECASE)


_SUMMARY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("rank", "排名"),
    ("candidate_name", "候选名称"),
    ("source_tool", "来源工具"),
    ("best_model", "最佳模型"),
    ("model_count", "模型数"),
    ("ptm", "pTM"),
    ("iptm", "ipTM"),
    ("pair_iptm", "靶链-候选链ipTM"),
    ("iptm_mean", "ipTM均值"),
    ("iptm_std", "ipTM标准差"),
    ("status", "分析状态"),
    ("failure_reason", "失败原因"),
)

_MODEL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("candidate_name", "候选名称"),
    ("source_tool", "来源工具"),
    ("best_model", "模型"),
    ("ptm", "pTM"),
    ("iptm", "ipTM"),
    ("pair_iptm", "靶链-候选链ipTM"),
    ("status", "分析状态"),
    ("failure_reason", "失败原因"),
    ("source_path", "原始模型路径"),
)

_LOCAL_SUMMARY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("scoring_profile", "评分策略"),
    ("vhh_chain_id", "实际VHH链"),
    ("scaffold_chain_id", "实际底座链"),
    ("local_interface_score", "局部界面分"),
    ("confidence_tier", "单模型置信分级"),
    ("review_tier", "复核分级"),
    ("vhh_chain_ptm", "VHH链pTM"),
    ("scaffold_chain_ptm", "底座链pTM"),
    ("pair_iptm_local", "VHH-底座pair ipTM"),
    ("vhh_mean_plddt", "VHH平均pLDDT"),
    ("best_target_copy", "最佳75aa重复"),
    ("best_target_pae_p10", "目标区PAE P10"),
    ("best_target_contact_top10_mean", "目标区接触概率Top10均值"),
    ("best_target_contact_max", "目标区最大接触概率"),
    ("best_target_contact_pairs_ge_0_2", "目标区接触对数≥0.2"),
    ("best_target_contact_target_residue_count", "目标区独立接触残基数"),
    ("best_target_contact_vhh_residue_count", "VHH独立接触残基数"),
    ("linker_contact_top10_mean", "连接肽接触概率Top10均值"),
    ("target_contact_specificity", "目标区接触特异性"),
    ("scaffold_geometry_status", "固定底座几何状态"),
    ("scaffold_overall_ca_rmsd_angstrom", "固定底座Cα RMSD(Å)"),
    (
        "scaffold_max_centroid_distance_error_angstrom",
        "固定底座最大质心距离误差(Å)",
    ),
    ("independent_seed_count", "独立seed数"),
    ("supporting_seed_count", "支持seed数"),
    ("scoring_status", "局部评分状态"),
    ("scoring_message", "局部评分说明"),
)

_NUMERIC_KEYS = {
    "ptm", "iptm", "pair_iptm", "iptm_mean", "iptm_std",
    "local_interface_score", "vhh_chain_ptm", "scaffold_chain_ptm",
    "pair_iptm_local", "vhh_mean_plddt", "best_target_pae_p10",
    "best_target_contact_top10_mean", "best_target_contact_max",
    "linker_contact_top10_mean", "target_contact_specificity",
    "scaffold_overall_ca_rmsd_angstrom",
    "scaffold_max_centroid_distance_error_angstrom",
}
_INTEGER_KEYS = {
    "rank", "model_count", "best_target_copy", "best_target_contact_pairs_ge_0_2",
    "best_target_contact_target_residue_count", "best_target_contact_vhh_residue_count",
    "independent_seed_count", "supporting_seed_count",
}


def write_scores_workbook(
    destination: Path,
    *,
    summary_rows: list[PredictionScore],
    model_rows: list[PredictionScore],
    task_name: str,
    source_tool: str,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> Path:
    """Write the shared prediction workbook without any epitope-only fields."""

    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    workbook = xlsxwriter.Workbook(destination)
    try:
        formats = _workbook_formats(workbook)
        input_chain_ids = _input_chain_ids([*summary_rows, *model_rows])
        resolved_profile = normalize_af3_scoring_profile(scoring_profile)
        profile_columns = (
            _LOCAL_SUMMARY_COLUMNS if resolved_profile == FIXED75_VHH_PROFILE else ()
        )
        _write_score_sheet(
            workbook,
            "候选汇总",
            summary_rows,
            _SUMMARY_COLUMNS + profile_columns,
            formats,
            input_chain_ids=input_chain_ids,
        )
        _write_score_sheet(
            workbook,
            "全部模型",
            model_rows,
            _MODEL_COLUMNS + profile_columns,
            formats,
            input_chain_ids=input_chain_ids,
        )
        _write_metric_definitions(workbook, formats, scoring_profile=resolved_profile)
        _write_task_information(
            workbook,
            formats,
            task_name=task_name,
            source_tool=source_tool,
            candidate_count=len(summary_rows),
            model_count=len(model_rows),
            scoring_profile=resolved_profile,
        )
    finally:
        workbook.close()
    return destination


def publish_prediction_package(
    source_root: Path,
    destination: Path,
    *,
    source_tool: Literal["Boltz-2", "AlphaFold 3"],
    include_logs: bool = False,
    retain_top_model_only: bool = False,
    af3_result_mode: Literal["complete", "balanced", "minimal"] = "balanced",
    af3_scoring_profile: str = STANDARD_AF3_PROFILE,
) -> PublishedPredictionPackage:
    """Publish one engine-native task as the compact KYNO result contract."""

    source_root = source_root.resolve()
    destination = destination.resolve()
    if not source_root.is_dir():
        raise FileNotFoundError(f"预测任务目录不存在：{source_root}")
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"结果目录已存在且不为空：{destination}")
    destination.mkdir(parents=True, exist_ok=True)
    predictions_dir = destination / "predictions"
    predictions_dir.mkdir()

    if source_tool == "Boltz-2":
        prediction_roots = _prediction_roots(source_root)
        if not prediction_roots:
            raise FileNotFoundError("Boltz-2任务中没有找到predictions目录")
        root_namespaces = _prediction_root_namespaces(source_root, prediction_roots)
        summary_rows, model_rows = _boltz_scores(
            source_root,
            root_namespaces=root_namespaces,
        )
        for root in prediction_roots:
            _copy_clean_tree(
                root,
                predictions_dir / root_namespaces[root],
                retain_top_model_only=retain_top_model_only,
            )
    else:
        af3_scoring_profile = normalize_af3_scoring_profile(af3_scoring_profile)
        summary_rows, model_rows = _af3_scores(
            source_root,
            scoring_profile=af3_scoring_profile,
        )
        _copy_af3_predictions(source_root, predictions_dir, result_mode=af3_result_mode)

    input_sequences = resolve_prediction_input_sequences(
        source_root / "input",
        source_tool=source_tool,
    )
    summary_rows = _attach_input_sequences(summary_rows, input_sequences)
    model_rows = _attach_input_sequences(model_rows, input_sequences)

    if not summary_rows:
        raise ValueError(f"{source_tool}任务没有可用于评分的模型")
    if include_logs:
        for logs_dir in sorted(path for path in source_root.rglob("logs") if path.is_dir()):
            _copy_clean_tree(logs_dir, destination / "logs")

    scores_path = write_scores_workbook(
        destination / "scores.xlsx",
        summary_rows=summary_rows,
        model_rows=model_rows,
        task_name=destination.name,
        source_tool=source_tool,
        scoring_profile=(
            af3_scoring_profile if source_tool == "AlphaFold 3" else STANDARD_AF3_PROFILE
        ),
    )
    return PublishedPredictionPackage(
        destination=destination,
        predictions_dir=predictions_dir,
        scores_path=scores_path,
        candidate_count=len(summary_rows),
        model_count=len(model_rows),
    )


def clean_visible_name(value: str) -> str:
    """Remove only the legacy eight-character visible hash suffix."""

    return _VISIBLE_HASH.sub("", value)


def _attach_input_sequences(
    rows: list[PredictionScore],
    sequences_by_candidate: InputSequenceMap,
) -> list[PredictionScore]:
    if not sequences_by_candidate:
        return rows
    exact_matches: dict[str, list[tuple[tuple[str, str], ...]]] = {}
    basename_matches: dict[str, list[tuple[tuple[str, str], ...]]] = {}
    for name, chains in sequences_by_candidate.items():
        clean_name = clean_visible_name(name).replace("\\", "/")
        exact_matches.setdefault(clean_name.casefold(), []).append(chains)
        basename_matches.setdefault(clean_name.rsplit("/", 1)[-1].casefold(), []).append(
            chains
        )

    exact_lookup = {
        name: matches[0] for name, matches in exact_matches.items() if len(matches) == 1
    }
    basename_lookup = {
        name: matches[0]
        for name, matches in basename_matches.items()
        if len(matches) == 1
    }

    def input_sequences_for(candidate_name: str) -> tuple[tuple[str, str], ...]:
        clean_name = clean_visible_name(candidate_name).replace("\\", "/")
        exact = exact_lookup.get(clean_name.casefold())
        if exact is not None:
            return exact
        if "/" not in clean_name:
            return ()
        return basename_lookup.get(clean_name.rsplit("/", 1)[-1].casefold(), ())

    return [
        replace(
            row,
            input_sequences=input_sequences_for(row.candidate_name),
        )
        for row in rows
    ]


def _prediction_roots(source_root: Path) -> list[Path]:
    roots = sorted(path for path in source_root.rglob("predictions") if path.is_dir())
    return [
        path
        for path in roots
        if not any(parent.name == "predictions" for parent in path.parents)
    ]


def _prediction_root_namespaces(
    source_root: Path,
    roots: list[Path],
) -> dict[Path, Path]:
    if len(roots) == 1:
        return {roots[0]: Path()}

    namespaces: dict[Path, Path] = {}
    used: set[str] = set()
    for index, root in enumerate(roots, start=1):
        relative_parent = root.relative_to(source_root).parent
        seed_part = next(
            (
                clean_visible_name(part)
                for part in reversed(relative_parent.parts)
                if _SEED_DIRECTORY.match(part)
            ),
            "",
        )
        fallback = "__".join(clean_visible_name(part) for part in relative_parent.parts)
        base = seed_part or fallback or f"prediction_root_{index:02d}"
        namespace = base
        duplicate_index = 2
        while namespace.casefold() in used:
            namespace = f"{base}_{duplicate_index:02d}"
            duplicate_index += 1
        used.add(namespace.casefold())
        namespaces[root] = Path(namespace)
    return namespaces


def _copy_clean_tree(
    source: Path,
    destination: Path,
    *,
    retain_top_model_only: bool = False,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for path in sorted(source.rglob("*")):
        relative_parts = tuple(clean_visible_name(part) for part in path.relative_to(source).parts)
        target = destination.joinpath(*relative_parts)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not path.is_file() or path.is_symlink():
            continue
        if retain_top_model_only and _non_top_model_file(path.name):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_without_overwrite(path, target)


def _non_top_model_file(name: str) -> bool:
    match = re.search(r"(?:^|_)model_(\d+)(?:[._]|$)", name, re.IGNORECASE)
    return match is not None and int(match.group(1)) > 0


def _copy_without_overwrite(source: Path, destination: Path) -> None:
    if destination.exists():
        if destination.is_file() and _sha256(source) == _sha256(destination):
            return
        raise FileExistsError(f"清理短哈希后发生同名冲突：{destination.name}")
    shutil.copy2(source, destination)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pair_iptm(value: Any) -> float | None:
    if not isinstance(value, dict):
        return None
    values: list[float] = []
    for left, row in value.items():
        if not isinstance(row, dict):
            continue
        for right, raw in row.items():
            if str(left) == str(right):
                continue
            parsed = _number(raw)
            if parsed is not None:
                values.append(parsed)
    return min(values) if values else None


def _boltz_scores(
    source_root: Path,
    *,
    root_namespaces: dict[Path, Path] | None = None,
) -> tuple[list[PredictionScore], list[PredictionScore]]:
    root_namespaces = root_namespaces or {}
    grouped: dict[str, list[PredictionScore]] = {}
    for confidence_path in sorted(source_root.rglob("confidence_*_model_*.json")):
        match = _BOLTZ_CONFIDENCE.match(confidence_path.name)
        if match is None:
            continue
        try:
            payload = json.loads(confidence_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        model_index = int(match.group("model"))
        raw_candidate = confidence_path.parent.name or match.group("stem")
        candidate_name = clean_visible_name(raw_candidate)
        model_path = ""
        prediction_root = next(
            (root for root in root_namespaces if confidence_path.is_relative_to(root)),
            None,
        )
        namespace = (
            root_namespaces[prediction_root]
            if prediction_root is not None
            else Path()
        )
        for suffix in (".cif", ".pdb"):
            candidate = confidence_path.with_name(
                f"{match.group('stem')}_model_{model_index}{suffix}"
            )
            if candidate.is_file():
                model_path = (
                    Path("predictions")
                    / namespace
                    / candidate_name
                    / clean_visible_name(candidate.name)
                ).as_posix()
                break
        grouped.setdefault(candidate_name, []).append(
            PredictionScore(
                rank=0,
                candidate_name=candidate_name,
                source_tool="Boltz-2",
                best_model=f"model_{model_index}",
                model_count=1,
                ptm=_number(payload.get("ptm")),
                iptm=_number(payload.get("iptm")),
                pair_iptm=_pair_iptm(payload.get("pair_chains_iptm")),
                status="success" if model_path else "incomplete",
                failure_reason="" if model_path else "缺少结构文件",
                source_path=model_path,
            )
        )

    summaries: list[PredictionScore] = []
    models: list[PredictionScore] = []
    for candidate_name, candidate_models in grouped.items():
        ordered = sorted(
            candidate_models,
            key=lambda row: (
                row.best_model != "model_0",
                -(row.pair_iptm if row.pair_iptm is not None else float("-inf")),
                -(row.iptm if row.iptm is not None else float("-inf")),
            ),
        )
        iptms = [row.iptm for row in candidate_models if row.iptm is not None]
        top = ordered[0]
        summaries.append(
            PredictionScore(
                rank=0,
                candidate_name=candidate_name,
                source_tool="Boltz-2",
                best_model=top.best_model,
                model_count=len(candidate_models),
                ptm=top.ptm,
                iptm=top.iptm,
                pair_iptm=top.pair_iptm,
                iptm_mean=statistics.fmean(iptms) if iptms else None,
                iptm_std=statistics.pstdev(iptms) if iptms else None,
                status=top.status,
                failure_reason=top.failure_reason,
                source_path=top.source_path,
            )
        )
        models.extend(candidate_models)
    preserved = (
        _preserved_boltz_summaries(source_root)
        if len(root_namespaces) <= 1
        else []
    )
    ranked = _rank_summary_rows(preserved or summaries)
    return ranked, models


def _preserved_boltz_summaries(source_root: Path) -> list[PredictionScore]:
    candidates = [
        source_root / ".kyno_boltz_batch_summary.json",
        source_root / "boltz_batch_summary.json",
    ]
    summary_path = next((path for path in candidates if path.is_file()), None)
    if summary_path is None:
        return []
    try:
        payload = json.loads(summary_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("candidates") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    result: list[PredictionScore] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        candidate_name = clean_visible_name(str(raw.get("candidate_name", "")).strip())
        if not candidate_name:
            continue
        top_path = clean_visible_name(str(raw.get("top_model_path", "")).strip())
        model_match = re.search(r"model_(\d+)", top_path, re.IGNORECASE)
        result.append(
            PredictionScore(
                rank=0,
                candidate_name=candidate_name,
                source_tool="Boltz-2",
                best_model=(f"model_{model_match.group(1)}" if model_match else "model_0"),
                model_count=int(_number(raw.get("model_count")) or 0),
                ptm=_number(raw.get("ptm")),
                iptm=_number(raw.get("iptm")),
                pair_iptm=_number(raw.get("pair_iptm_min")),
                iptm_mean=_number(raw.get("iptm_mean")),
                iptm_std=_number(raw.get("iptm_std")),
                status=str(raw.get("status", "success")),
                source_path=(Path("predictions") / top_path).as_posix() if top_path else "",
            )
        )
    return result


def _rank_summary_rows(rows: list[PredictionScore]) -> list[PredictionScore]:
    ordered = sorted(
        rows,
        key=lambda row: (
            row.pair_iptm is None,
            -(row.pair_iptm if row.pair_iptm is not None else float("-inf")),
            -(row.iptm if row.iptm is not None else float("-inf")),
            row.candidate_name.casefold(),
        ),
    )
    return [
        PredictionScore(**{**row.__dict__, "rank": index})
        for index, row in enumerate(ordered, start=1)
    ]


def _af3_scores(
    source_root: Path,
    *,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> tuple[list[PredictionScore], list[PredictionScore]]:
    scoring_profile = normalize_af3_scoring_profile(scoring_profile)
    fixed75_references = (
        _fixed75_references_by_candidate(source_root)
        if scoring_profile == FIXED75_VHH_PROFILE
        else {}
    )
    grouped: dict[str, list[tuple[PredictionScore, bool]]] = {}
    for output_root in _af3_output_roots(source_root):
        for model_path in sorted(output_root.rglob("*.cif")):
            match = _AF3_MODEL.match(model_path.name)
            if match is None or any("template" in part.casefold() for part in model_path.parts):
                continue
            relative = model_path.relative_to(output_root)
            layout = _af3_layout(relative)
            if layout is None:
                continue
            candidate_name, canonical = layout
            summary_path = _af3_companion(model_path, "summary_confidences")
            try:
                payload = (
                    json.loads(summary_path.read_text(encoding="utf-8"))
                    if summary_path is not None
                    else {}
                )
            except (OSError, json.JSONDecodeError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            local_metrics: dict[str, Any] = {"scoring_profile": scoring_profile}
            if scoring_profile == FIXED75_VHH_PROFILE:
                confidence_path = _af3_companion(model_path, "confidences")
                try:
                    confidence_payload = (
                        json.loads(confidence_path.read_text(encoding="utf-8"))
                        if confidence_path is not None
                        else {}
                    )
                except (OSError, json.JSONDecodeError):
                    confidence_payload = {}
                if not isinstance(confidence_payload, dict):
                    confidence_payload = {}
                reference_mmcif = _fixed75_reference_for_candidate(
                    fixed75_references,
                    candidate_name,
                )
                geometry = (
                    assess_fixed75_scaffold_geometry(model_path, reference_mmcif)
                    if reference_mmcif is not None
                    else None
                )
                local_metrics = score_af3_confidence_payloads(
                    payload,
                    confidence_payload,
                    profile_id=scoring_profile,
                    scaffold_geometry=geometry,
                )
            sample_match = _AF3_SAMPLE.search(str(model_path))
            explicit_model = match.group("model")
            if sample_match is not None:
                model_label = f"sample_{sample_match.group(1)}"
            elif explicit_model is not None:
                model_label = f"model_{explicit_model}"
            else:
                model_label = "rank_1"
            canonical = canonical and sample_match is None and explicit_model is None
            published_path = Path("predictions").joinpath(
                *(clean_visible_name(part) for part in relative.parts)
            )
            grouped.setdefault(candidate_name, []).append(
                (
                    PredictionScore(
                        rank=0,
                        candidate_name=candidate_name,
                        source_tool="AlphaFold 3",
                        best_model=model_label,
                        model_count=1,
                        ptm=_number(payload.get("ptm", payload.get("pTM"))),
                        iptm=_number(payload.get("iptm", payload.get("ipTM"))),
                        pair_iptm=_pair_iptm_any(payload.get("chain_pair_iptm")),
                        status="success" if summary_path is not None else "incomplete",
                        failure_reason=(
                            "" if summary_path is not None else "缺少summary_confidences"
                        ),
                        source_path=published_path.as_posix(),
                        **{
                            key: value
                            for key, value in local_metrics.items()
                            if key in PredictionScore.__dataclass_fields__
                        },
                    ),
                    canonical,
                )
            )

    summaries: list[PredictionScore] = []
    models: list[PredictionScore] = []
    for candidate_name, entries in grouped.items():
        canonical_rows = [row for row, canonical in entries if canonical]
        sampled_rows = [row for row, canonical in entries if not canonical]
        counted_rows = sampled_rows or canonical_rows
        if not counted_rows:
            continue
        if scoring_profile == FIXED75_VHH_PROFILE:
            scoreable_rows = [
                row
                for row in sampled_rows
                if row.local_interface_score is not None
            ] or [
                row
                for row in canonical_rows
                if row.local_interface_score is not None
            ]
            top = min(
                scoreable_rows or counted_rows,
                key=lambda row: local_score_sort_key(
                    {
                        "local_interface_score": row.local_interface_score,
                        "pair_iptm_local": row.pair_iptm_local,
                        "scoring_status": row.scoring_status,
                    },
                    row.candidate_name,
                ),
            )
        else:
            top = canonical_rows[0] if canonical_rows else max(
                counted_rows,
                key=lambda row: (
                    row.pair_iptm if row.pair_iptm is not None else float("-inf"),
                    row.iptm if row.iptm is not None else float("-inf"),
                ),
            )
        iptms = [row.iptm for row in counted_rows if row.iptm is not None]
        independent_seed_count: int | None = None
        supporting_seed_count: int | None = None
        candidate_status = top.scoring_status
        candidate_tier = top.review_tier
        candidate_message = top.scoring_message
        if scoring_profile == FIXED75_VHH_PROFILE:
            seed_support: dict[str, bool] = {}
            for row in counted_rows:
                seed_match = re.search(r"seed[-_]([^_/\\]+)", row.source_path, re.I)
                if seed_match is None:
                    continue
                seed = seed_match.group(1).casefold()
                supported = (
                    row.scoring_status in {"success", "needs_review"}
                    and row.confidence_tier
                    in {"A_高置信目标界面", "B_局部目标支持"}
                )
                seed_support[seed] = seed_support.get(seed, False) or supported
            independent_seed_count = len(seed_support)
            supporting_seed_count = sum(seed_support.values())
            if candidate_status == "success" and (
                independent_seed_count < FIXED75_MIN_SUPPORTING_SEEDS
                or supporting_seed_count < FIXED75_MIN_SUPPORTING_SEEDS
            ):
                candidate_status = "needs_review"
                candidate_tier = "P_待多种子复核"
                candidate_message = (
                    f"独立 seed {independent_seed_count} 个，支持 seed "
                    f"{supporting_seed_count} 个；至少需要 "
                    f"{FIXED75_MIN_SUPPORTING_SEEDS} 个支持 seed"
                )
        summaries.append(
            replace(
                top,
                rank=0,
                candidate_name=candidate_name,
                model_count=len(counted_rows),
                iptm_mean=statistics.fmean(iptms) if iptms else None,
                iptm_std=statistics.pstdev(iptms) if iptms else None,
                independent_seed_count=independent_seed_count,
                supporting_seed_count=supporting_seed_count,
                scoring_status=candidate_status,
                review_tier=candidate_tier,
                scoring_message=candidate_message,
            )
        )
        models.extend(counted_rows)
    if scoring_profile == FIXED75_VHH_PROFILE:
        ordered = sorted(
            summaries,
            key=lambda row: local_score_sort_key(
                {
                    "local_interface_score": row.local_interface_score,
                    "pair_iptm_local": row.pair_iptm_local,
                    "scoring_status": row.scoring_status,
                },
                row.candidate_name,
            ),
        )
        ranked = [replace(row, rank=index) for index, row in enumerate(ordered, start=1)]
        return ranked, models
    return _rank_summary_rows(summaries), models


def _copy_af3_predictions(
    source_root: Path,
    destination: Path,
    *,
    result_mode: Literal["complete", "balanced", "minimal"] = "balanced",
) -> None:
    copied = 0
    for output_root in _af3_output_roots(source_root):
        for path in sorted(output_root.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if any("template" in part.casefold() for part in path.parts):
                continue
            lower_name = path.name.casefold()
            relative = path.relative_to(output_root)
            layout = _af3_layout(relative)
            atomic_commit = _af3_atomic_commit(relative)
            if layout is None and not atomic_commit:
                if result_mode != "complete":
                    continue
                canonical = False
            else:
                canonical = bool(layout and layout[1])
            if result_mode == "complete":
                allowed = True
            elif result_mode == "minimal":
                allowed = atomic_commit or (
                    canonical
                    and (
                        lower_name.endswith("_model.cif")
                        or lower_name.endswith("_summary_confidences.json")
                        or lower_name == "ranking_scores.csv"
                    )
                )
            else:
                allowed = (
                    atomic_commit
                    or lower_name.endswith(".cif")
                    or lower_name.endswith("_summary_confidences.json")
                    or lower_name == "ranking_scores.csv"
                    or (
                        canonical
                        and lower_name.endswith("_confidences.json")
                        and not lower_name.endswith("_summary_confidences.json")
                    )
                )
            if not allowed:
                continue
            target_parts = [clean_visible_name(part) for part in relative.parts]
            if atomic_commit and result_mode != "complete":
                # A partial package cannot satisfy the full server-side tree hash.
                # Keep the source proof, but do not present it as this package's
                # own verifiable COMMIT manifest.
                target_parts[-1] = "SOURCE_COMMIT.json"
            target = destination.joinpath(*target_parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_without_overwrite(path, target)
            copied += 1
    if copied == 0:
        raise FileNotFoundError("AlphaFold 3任务中没有找到最终模型和置信度文件")


def _af3_layout(relative: Path) -> tuple[str, bool] | None:
    """Recognize only legacy and queue-atomic AF3 prediction layouts."""

    parts = relative.parts
    if len(parts) >= 4 and parts[0] == "units" and parts[1].startswith("unit-"):
        if not parts[1][len("unit-") :] or not parts[2]:
            return None
        return (
            clean_visible_name(f"{parts[1]}/{parts[2]}"),
            len(parts) == 4,
        )
    if parts and parts[0] == "units":
        return None
    if len(parts) >= 2:
        return clean_visible_name(parts[0]), len(parts) == 2
    return None


def _af3_atomic_commit(relative: Path) -> bool:
    parts = relative.parts
    return (
        len(parts) == 3
        and parts[0] == "units"
        and parts[1].startswith("unit-")
        and bool(parts[1][len("unit-") :])
        and parts[2] == "COMMIT.json"
    )


def _af3_output_roots(source_root: Path) -> list[Path]:
    if source_root.name.casefold() == "output":
        return [source_root]
    direct = source_root / "output"
    if direct.is_dir():
        return [direct]
    return sorted(path for path in source_root.rglob("output") if path.is_dir())


def _fixed75_references_by_candidate(source_root: Path) -> dict[str, str]:
    input_root = source_root / "input"
    if not input_root.is_dir():
        return {}
    references: dict[str, str] = {}
    ambiguous: set[str] = set()
    for path in sorted(input_root.rglob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        rows = payload if isinstance(payload, list) else [payload]
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            reference, _message = fixed75_reference_mmcif_from_input_payload(row)
            if reference is None:
                continue
            name = str(row.get("name") or "").strip()
            candidate_name = name or (
                path.stem if len(rows) == 1 else f"{path.stem}_{index:04d}"
            )
            key = clean_visible_name(candidate_name).replace("\\", "/").casefold()
            existing = references.get(key)
            if existing is None:
                references[key] = reference
            elif existing != reference:
                ambiguous.add(key)
    for key in ambiguous:
        references.pop(key, None)
    return references


def _fixed75_reference_for_candidate(
    references: dict[str, str],
    candidate_name: str,
) -> str | None:
    clean_name = clean_visible_name(candidate_name).replace("\\", "/").casefold()
    exact = references.get(clean_name)
    if exact is not None:
        return exact
    basename = clean_name.rsplit("/", 1)[-1]
    matches = [
        reference
        for name, reference in references.items()
        if name.rsplit("/", 1)[-1] == basename
    ]
    return matches[0] if len(matches) == 1 else None


def _af3_companion(model_path: Path, label: str) -> Path | None:
    match = _AF3_MODEL.match(model_path.name)
    if match is None:
        return None
    base = match.group("base")
    model_index = match.group("model")
    candidates = []
    if model_index is not None:
        candidates.append(model_path.with_name(f"{base}_{label}_{model_index}.json"))
    candidates.append(model_path.with_name(f"{base}_{label}.json"))
    return next((path for path in candidates if path.is_file()), None)


def _pair_iptm_any(value: Any) -> float | None:
    if isinstance(value, dict):
        return _pair_iptm(value)
    if isinstance(value, list):
        values: list[float] = []
        for left, row in enumerate(value):
            if not isinstance(row, list):
                continue
            for right, raw in enumerate(row):
                if left == right:
                    continue
                parsed = _number(raw)
                if parsed is not None:
                    values.append(parsed)
        return min(values) if values else None
    return _number(value)


def _workbook_formats(workbook: xlsxwriter.Workbook) -> dict[str, object]:
    return {
        "title": workbook.add_format(
            {"bold": True, "font_size": 15, "font_color": "#0F4C5C"}
        ),
        "header": workbook.add_format(
            {
                "bold": True,
                "font_color": "#FFFFFF",
                "bg_color": "#0F4C5C",
                "align": "center",
                "valign": "vcenter",
                "border": 1,
            }
        ),
        "text": workbook.add_format({"border": 1, "valign": "vcenter"}),
        "integer": workbook.add_format(
            {"border": 1, "valign": "vcenter", "num_format": "0"}
        ),
        "number": workbook.add_format(
            {"border": 1, "valign": "vcenter", "num_format": "0.00000"}
        ),
    }


def _write_score_sheet(
    workbook: xlsxwriter.Workbook,
    sheet_name: str,
    rows: list[PredictionScore],
    columns: tuple[tuple[str, str], ...],
    formats: dict[str, object],
    *,
    input_chain_ids: tuple[str, ...] = (),
) -> None:
    columns = columns + tuple(
        (f"input_sequence:{chain_id}", f"链{chain_id}原始输入序列")
        for chain_id in input_chain_ids
    )
    sheet = workbook.add_worksheet(sheet_name)
    last_column = max(0, len(columns) - 1)
    sheet.merge_range(0, 0, 0, last_column, sheet_name, formats["title"])
    for column_index, (_key, heading) in enumerate(columns):
        sheet.write(1, column_index, heading, formats["header"])
        width = 14
        if heading in {"候选名称", "原始模型路径", "失败原因"}:
            width = 34
        elif heading.endswith("原始输入序列"):
            width = 48
        sheet.set_column(column_index, column_index, width)
    for row_index, row in enumerate(rows, start=2):
        for column_index, (key, _heading) in enumerate(columns):
            value = _score_value(row, key)
            if value is None or value == "":
                sheet.write_blank(row_index, column_index, None, formats["text"])
            elif key in _INTEGER_KEYS:
                if not isinstance(value, (int, float, str)):
                    raise TypeError(f"score field {key!r} is not an integer-compatible value")
                sheet.write_number(row_index, column_index, int(value), formats["integer"])
            elif key in _NUMERIC_KEYS:
                if not isinstance(value, (int, float, str)):
                    raise TypeError(f"score field {key!r} is not a numeric-compatible value")
                sheet.write_number(row_index, column_index, float(value), formats["number"])
            else:
                sheet.write(row_index, column_index, str(value), formats["text"])
    sheet.freeze_panes(2, 3 if len(columns) > 3 else 1)
    sheet.autofilter(1, 0, max(2, len(rows) + 1), last_column)


def _input_chain_ids(rows: list[PredictionScore]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                chain_id
                for row in rows
                for chain_id, _sequence in row.input_sequences
                if chain_id
            },
            key=str.casefold,
        )
    )


def _score_value(row: PredictionScore, key: str) -> object:
    if key.startswith("input_sequence:"):
        chain_id = key.partition(":")[2]
        return dict(row.input_sequences).get(chain_id, "not_available")
    return getattr(row, key)


def _write_metric_definitions(
    workbook: xlsxwriter.Workbook,
    formats: dict[str, object],
    *,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> None:
    sheet = workbook.add_worksheet("指标说明")
    sheet.write_row(0, 0, ["指标", "定义", "排序方向"], formats["header"])
    definitions: tuple[tuple[str, str, str], ...] = (
        ("pTM", "整体结构折叠和域间排布的预测置信度。", "越高越好"),
        ("ipTM", "复合物中不同链相对位置的预测置信度。", "越高越好"),
        ("靶链-候选链ipTM", "指定靶链与候选链之间的界面置信度。", "越高越好"),
        ("ipTM均值", "同一候选全部已计算模型的ipTM平均值。", "越高越好"),
        ("ipTM标准差", "同一候选不同模型之间的ipTM波动。", "越低越稳定"),
    )
    if scoring_profile == FIXED75_VHH_PROFILE:
        definitions += (
            (
                "局部界面分",
                "75 aa固定底座＋VHH工作流的KYNO复核分；综合VHH链pTM、"
                "VHH-底座pair ipTM、目标区局部PAE/接触概率，并惩罚连接肽接触。"
                "不是亲和力或结合概率。",
                "越高越优先复核",
            ),
            ("VHH链pTM", "只评价VHH链自身折叠的预测置信度。", "越高越好"),
            ("目标区PAE P10", "VHH与最佳75 aa重复之间双向PAE的第10百分位数。", "越低越好"),
            (
                "目标区接触概率Top10均值",
                "VHH与最佳75 aa重复之间最高10个token接触概率的均值。",
                "越高越好",
            ),
            ("目标区接触特异性", "目标区接触信号占目标区与连接肽接触信号之和的比例。", "越高越好"),
        )
    for row_index, values in enumerate(definitions, start=1):
        sheet.write_row(row_index, 0, values, formats["text"])
    sheet.set_column(0, 0, 22)
    sheet.set_column(1, 1, 58)
    sheet.set_column(2, 2, 16)
    sheet.freeze_panes(1, 0)


def _write_task_information(
    workbook: xlsxwriter.Workbook,
    formats: dict[str, object],
    *,
    task_name: str,
    source_tool: str,
    candidate_count: int,
    model_count: int,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> None:
    sheet = workbook.add_worksheet("任务信息")
    sheet.write_row(0, 0, ["项目", "内容"], formats["header"])
    rows = (
        ("任务名称", task_name),
        ("来源工具", source_tool),
        ("候选数量", candidate_count),
        ("模型数量", model_count),
        ("评分策略", af3_scoring_profile_label(scoring_profile)),
        ("生成时间", datetime.now().astimezone().isoformat(timespec="seconds")),
        ("数值格式", "数值单元格；Excel显示5位小数，底层保留原始浮点精度"),
        (
            "局部评分说明",
            (
                "75 aa固定底座＋VHH模式只用于候选复核排序，"
                "不修改AF3原始分数，也不等于亲和力或实验结合结论"
                if scoring_profile == FIXED75_VHH_PROFILE
                else "标准AF3模式按原始链间置信度排序"
            ),
        ),
        ("表位指标", "本文件未运行参考结构表位分析，因此不包含参考表位重叠字段"),
    )
    for row_index, (name, value) in enumerate(rows, start=1):
        sheet.write(row_index, 0, name, formats["text"])
        if isinstance(value, int):
            sheet.write_number(row_index, 1, value, formats["integer"])
        else:
            sheet.write(row_index, 1, str(value), formats["text"])
    sheet.set_column(0, 0, 18)
    sheet.set_column(1, 1, 72)
