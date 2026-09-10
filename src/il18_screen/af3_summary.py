"""Compact, dependency-free summaries for AlphaFold 3 server projects."""

# ruff: noqa: E501 -- the embedded remote Python script is intentionally self-contained.

from __future__ import annotations

import json
import math
import re
import statistics
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .af3_scoring_profiles import (
    FIXED75_MIN_SUPPORTING_SEEDS,
    FIXED75_SCORING_CONTRACT,
    FIXED75_SCORING_CONTRACT_VERSION,
    FIXED75_VHH_PROFILE,
    STANDARD_AF3_PROFILE,
    local_score_sort_key,
    normalize_af3_scoring_profile,
    score_af3_confidence_payloads,
)

_SUMMARY_SUFFIX = "_summary_confidences.json"
_SAMPLE_PATTERN = re.compile(r"seed-(?P<seed>[^_\\/]+)_sample-(?P<sample>\d+)", re.I)


@dataclass(frozen=True)
class Af3CandidateSummary:
    rank: int
    candidate_name: str
    model_count: int
    ptm: float | None
    iptm: float | None
    pair_iptm_min: float | None
    iptm_mean: float | None
    iptm_std: float | None
    status: str
    top_model_path: str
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


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _pair_iptm_min(value: Any) -> float | None:
    values: list[float] = []
    if isinstance(value, list):
        for row_index, row in enumerate(value):
            if not isinstance(row, list):
                continue
            for column_index, raw in enumerate(row):
                parsed = _number(raw)
                if row_index != column_index and parsed is not None:
                    values.append(parsed)
    elif isinstance(value, dict):
        for left, row in value.items():
            if not isinstance(row, dict):
                continue
            for right, raw in row.items():
                parsed = _number(raw)
                if str(left) != str(right) and parsed is not None:
                    values.append(parsed)
    return min(values) if values else None


def _candidate_roots(root: Path) -> list[Path]:
    units = root / "units"
    if units.is_dir():
        return sorted(
            candidate
            for unit in units.iterdir()
            if unit.is_dir()
            for candidate in unit.iterdir()
            if candidate.is_dir()
        )
    return sorted(path for path in root.iterdir() if path.is_dir()) if root.is_dir() else []


def _model_path(summary_path: Path) -> Path:
    name = summary_path.name
    prefix = name[: -len(_SUMMARY_SUFFIX)]
    return summary_path.with_name(prefix + "_model.cif")


def _confidence_path(summary_path: Path) -> Path:
    name = summary_path.name
    prefix = name[: -len(_SUMMARY_SUFFIX)]
    return summary_path.with_name(prefix + "_confidences.json")


def summarize_af3_results(
    root: Path,
    *,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> list[Af3CandidateSummary]:
    """Return one ranked row per candidate from compact confidence JSON files."""

    resolved_root = root.resolve()
    scoring_profile = normalize_af3_scoring_profile(scoring_profile)
    rows: list[Af3CandidateSummary] = []
    for candidate_root in _candidate_roots(resolved_root):
        summaries: dict[str, tuple[Path, dict[str, Any]]] = {}
        best_copy: tuple[Path, dict[str, Any]] | None = None
        for path in sorted(candidate_root.rglob(f"*{_SUMMARY_SUFFIX}")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            if all(
                value is None
                for value in (
                    _number(payload.get("ptm")),
                    _number(payload.get("iptm")),
                    _pair_iptm_min(payload.get("chain_pair_iptm")),
                )
            ):
                continue
            match = _SAMPLE_PATTERN.search(path.as_posix())
            if match is None:
                if path.parent == candidate_root:
                    best_copy = (path, payload)
                continue
            sample_key = f"{match.group('seed').casefold()}:{match.group('sample')}"
            summaries.setdefault(sample_key, (path, payload))
        sample_values = list(summaries.values())
        model_count = len(sample_values) or (1 if best_copy is not None else 0)
        if scoring_profile == FIXED75_VHH_PROFILE:
            scoreable_samples = [
                item for item in sample_values if _confidence_path(item[0]).is_file()
            ]
            samples = scoreable_samples or (
                [best_copy]
                if best_copy is not None and _confidence_path(best_copy[0]).is_file()
                else sample_values or ([best_copy] if best_copy is not None else [])
            )
        else:
            samples = sample_values or ([best_copy] if best_copy is not None else [])
        parsed_samples: list[dict[str, Any]] = []
        for item in samples:
            if item is None:
                continue
            path, payload = item
            parsed = {
                "path": path,
                "ptm": _number(payload.get("ptm")),
                "iptm": _number(payload.get("iptm")),
                "pair_iptm_min": _pair_iptm_min(payload.get("chain_pair_iptm")),
            }
            if scoring_profile == FIXED75_VHH_PROFILE:
                confidence_path = _confidence_path(path)
                try:
                    confidence_payload = json.loads(
                        confidence_path.read_text(encoding="utf-8")
                    )
                except (OSError, UnicodeError, json.JSONDecodeError):
                    confidence_payload = {}
                if not isinstance(confidence_payload, dict):
                    confidence_payload = {}
                parsed.update(
                    score_af3_confidence_payloads(
                        payload,
                        confidence_payload,
                        profile_id=scoring_profile,
                    )
                )
            if any(
                parsed[key] is not None for key in ("ptm", "iptm", "pair_iptm_min")
            ):
                parsed_samples.append(parsed)
        if not parsed_samples:
            continue
        if scoring_profile == FIXED75_VHH_PROFILE:
            ordered = sorted(
                parsed_samples,
                key=lambda item: local_score_sort_key(
                    item,
                    item["path"].as_posix(),
                ),
            )
        else:
            ordered = sorted(
                parsed_samples,
                key=lambda item: (
                    item["pair_iptm_min"] is None,
                    -(item["pair_iptm_min"] or float("-inf")),
                    -(item["iptm"] or float("-inf")),
                    item["path"].as_posix().casefold(),
                ),
            )
        top = ordered[0]
        independent_seed_count: int | None = None
        supporting_seed_count: int | None = None
        candidate_review_tier = str(top.get("review_tier") or "")
        candidate_scoring_status = str(top.get("scoring_status") or "")
        candidate_scoring_message = str(top.get("scoring_message") or "")
        if scoring_profile == FIXED75_VHH_PROFILE:
            seed_support: dict[str, bool] = {}
            for parsed_item in parsed_samples:
                match = _SAMPLE_PATTERN.search(parsed_item["path"].as_posix())
                if match is None:
                    continue
                seed = match.group("seed").casefold()
                supported = (
                    parsed_item.get("scoring_status") in {"success", "needs_review"}
                    and parsed_item.get("confidence_tier")
                    in {"A_高置信目标界面", "B_局部目标支持"}
                )
                seed_support[seed] = seed_support.get(seed, False) or supported
            independent_seed_count = len(seed_support)
            supporting_seed_count = sum(seed_support.values())
            if candidate_scoring_status == "success" and (
                independent_seed_count < FIXED75_MIN_SUPPORTING_SEEDS
                or supporting_seed_count < FIXED75_MIN_SUPPORTING_SEEDS
            ):
                candidate_scoring_status = "needs_review"
                candidate_review_tier = "P_待多种子复核"
                candidate_scoring_message = (
                    f"独立 seed {independent_seed_count} 个，支持 seed "
                    f"{supporting_seed_count} 个；至少需要 "
                    f"{FIXED75_MIN_SUPPORTING_SEEDS} 个支持 seed"
                )
        iptms = [float(item["iptm"]) for item in parsed_samples if item["iptm"] is not None]
        rows.append(
            Af3CandidateSummary(
                rank=0,
                candidate_name=candidate_root.name,
                model_count=model_count,
                ptm=top["ptm"],
                iptm=top["iptm"],
                pair_iptm_min=top["pair_iptm_min"],
                iptm_mean=round(statistics.fmean(iptms), 6) if iptms else None,
                iptm_std=(
                    round(statistics.pstdev(iptms), 6)
                    if len(iptms) > 1
                    else 0.0
                    if iptms
                    else None
                ),
                status="success",
                top_model_path=_model_path(top["path"]).relative_to(resolved_root).as_posix(),
                scoring_profile=scoring_profile,
                vhh_chain_id=str(top.get("vhh_chain_id") or ""),
                scaffold_chain_id=str(top.get("scaffold_chain_id") or ""),
                local_interface_score=_number(top.get("local_interface_score")),
                confidence_tier=str(top.get("confidence_tier") or ""),
                review_tier=candidate_review_tier,
                vhh_chain_ptm=_number(top.get("vhh_chain_ptm")),
                scaffold_chain_ptm=_number(top.get("scaffold_chain_ptm")),
                pair_iptm_local=_number(top.get("pair_iptm_local")),
                vhh_mean_plddt=_number(top.get("vhh_mean_plddt")),
                best_target_copy=(
                    int(top["best_target_copy"])
                    if top.get("best_target_copy") is not None
                    else None
                ),
                best_target_pae_p10=_number(top.get("best_target_pae_p10")),
                best_target_contact_top10_mean=_number(
                    top.get("best_target_contact_top10_mean")
                ),
                best_target_contact_max=_number(top.get("best_target_contact_max")),
                best_target_contact_pairs_ge_0_2=(
                    int(top["best_target_contact_pairs_ge_0_2"])
                    if top.get("best_target_contact_pairs_ge_0_2") is not None
                    else None
                ),
                linker_contact_top10_mean=_number(top.get("linker_contact_top10_mean")),
                target_contact_specificity=_number(top.get("target_contact_specificity")),
                best_target_contact_target_residue_count=(
                    int(top["best_target_contact_target_residue_count"])
                    if top.get("best_target_contact_target_residue_count") is not None
                    else None
                ),
                best_target_contact_vhh_residue_count=(
                    int(top["best_target_contact_vhh_residue_count"])
                    if top.get("best_target_contact_vhh_residue_count") is not None
                    else None
                ),
                scaffold_geometry_status=str(top.get("scaffold_geometry_status") or ""),
                scaffold_overall_ca_rmsd_angstrom=_number(
                    top.get("scaffold_overall_ca_rmsd_angstrom")
                ),
                scaffold_max_centroid_distance_error_angstrom=_number(
                    top.get("scaffold_max_centroid_distance_error_angstrom")
                ),
                independent_seed_count=independent_seed_count,
                supporting_seed_count=supporting_seed_count,
                scoring_status=candidate_scoring_status,
                scoring_message=candidate_scoring_message,
            )
        )
    if scoring_profile == FIXED75_VHH_PROFILE:
        ordered_rows = sorted(
            rows,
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
        ordered_rows = sorted(
            rows,
            key=lambda row: (
                row.pair_iptm_min is None,
                -(row.pair_iptm_min or float("-inf")),
                -(row.iptm or float("-inf")),
                row.candidate_name.casefold(),
            ),
        )
    return [replace(row, rank=index) for index, row in enumerate(ordered_rows, start=1)]


def write_af3_batch_summary(
    root: Path,
    output_dir: Path,
    *,
    scoring_profile: str = STANDARD_AF3_PROFILE,
) -> Path:
    """Write the compact machine-readable project summary."""

    scoring_profile = normalize_af3_scoring_profile(scoring_profile)
    rows = summarize_af3_results(root, scoring_profile=scoring_profile)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "af3_batch_summary.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": (
                    FIXED75_SCORING_CONTRACT_VERSION
                    if scoring_profile == FIXED75_VHH_PROFILE
                    else 1
                ),
                "scoring_contract_version": (
                    FIXED75_SCORING_CONTRACT_VERSION
                    if scoring_profile == FIXED75_VHH_PROFILE
                    else None
                ),
                "ranking_metric": (
                    "local_interface_score"
                    if scoring_profile == FIXED75_VHH_PROFILE
                    else "pair_iptm_min"
                ),
                "scoring_profile": scoring_profile,
                "candidate_count": len(rows),
                "candidates": [asdict(row) for row in rows],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def render_remote_af3_summary_python() -> str:
    """Return a dependency-free script for compact server-side summarisation."""

    contract_json = json.dumps(FIXED75_SCORING_CONTRACT, separators=(",", ":"))
    template = r'''
import heapq
import json
import math
import pathlib
import re
import statistics
import sys

FIXED75 = json.loads(__FIXED75_CONTRACT__)

root = pathlib.Path(sys.argv[1]).resolve()
destination = pathlib.Path(sys.argv[2]).resolve()
scoring_profile = sys.argv[3] if len(sys.argv) > 3 else "standard"
if scoring_profile not in {"standard", "fixed75_vhh"}:
    scoring_profile = "standard"
suffix = "_summary_confidences.json"
sample_pattern = re.compile(r"seed-(?P<seed>[^_/]+)_sample-(?P<sample>\d+)", re.I)

def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None

def pair_min(value):
    values = []
    if isinstance(value, list):
        for left, row in enumerate(value):
            if not isinstance(row, list):
                continue
            for right, raw in enumerate(row):
                parsed = number(raw)
                if left != right and parsed is not None:
                    values.append(parsed)
    elif isinstance(value, dict):
        for left, row in value.items():
            if not isinstance(row, dict):
                continue
            for right, raw in row.items():
                parsed = number(raw)
                if str(left) != str(right) and parsed is not None:
                    values.append(parsed)
    return min(values) if values else None

def matrix_number(value, left, right):
    try:
        return number(value[left][right])
    except (IndexError, TypeError):
        return None

def list_number(value, index):
    try:
        return number(value[index])
    except (IndexError, TypeError):
        return None

def matrix_values(matrix, rows, columns):
    if not isinstance(matrix, list):
        return []
    values = []
    for row_index in rows:
        try:
            row = matrix[row_index]
        except (IndexError, TypeError):
            continue
        if not isinstance(row, list):
            continue
        for column_index in columns:
            try:
                parsed = number(row[column_index])
            except (IndexError, TypeError):
                parsed = None
            if parsed is not None:
                values.append(parsed)
    return values

def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100.0
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight

def top_mean(values, count=10):
    if not values:
        return None
    chosen = heapq.nlargest(min(count, len(values)), values)
    return statistics.fmean(chosen)

def local_pae_confidence(value):
    parsed = number(value)
    return None if parsed is None else max(0.0, min(1.0, 1.0 - parsed / 30.0))

def score_sort_key(item):
    status_priority = {
        "success": 0,
        "needs_review": 1,
        "rejected": 2,
        "not_available": 3,
    }.get(str(item.get("scoring_status") or ""), 4)
    score = number(item.get("local_interface_score"))
    pair = number(item.get("pair_iptm_local"))
    return (
        status_priority,
        score is None,
        -(score if score is not None else float("-inf")),
        -(pair if pair is not None else float("-inf")),
        item["path"].as_posix().casefold(),
    )

def unavailable(message):
    return {
        "scoring_profile": "fixed75_vhh",
        "scoring_status": "not_available",
        "scoring_message": message,
        "local_interface_score": None,
        "confidence_tier": "not_available",
        "review_tier": "not_available",
    }

def square_matrix_error(matrix, size, label, minimum=None, maximum=None):
    if not isinstance(matrix, list) or len(matrix) != size:
        return f"{label} 矩阵维度必须为 {size}×{size}"
    for row in matrix:
        if not isinstance(row, list) or len(row) != size:
            return f"{label} 矩阵维度必须为 {size}×{size}"
        for raw in row:
            value = number(raw)
            if value is None:
                return f"{label} 矩阵包含无效数值"
            if minimum is not None and value < minimum:
                return f"{label} 矩阵包含越界数值"
            if maximum is not None and value > maximum:
                return f"{label} 矩阵包含越界数值"
    return ""

def boolean_flag(value):
    if isinstance(value, bool):
        return value
    parsed = number(value)
    if parsed == 0.0:
        return False
    if parsed == 1.0:
        return True
    return None

def contact_residue_sets(matrix, binder, target, residue_ids):
    binder_residues = set()
    target_residues = set()
    threshold = float(FIXED75["contact_probability_threshold"])
    for binder_index in binder:
        for target_index in target:
            value = matrix_number(matrix, binder_index, target_index)
            if value is not None and value >= threshold:
                binder_residues.add(residue_ids[binder_index])
                target_residues.add(residue_ids[target_index])
    return binder_residues, target_residues

def review_tier(metrics):
    pair = number(metrics.get("pair_iptm_local"))
    pae = number(metrics.get("best_target_pae_p10"))
    contact = number(metrics.get("best_target_contact_top10_mean"))
    score = number(metrics.get("local_interface_score"))
    binder_ptm = number(metrics.get("vhh_chain_ptm"))
    contact_pairs = int(metrics.get("best_target_contact_pairs_ge_0_2") or 0)
    specificity = number(metrics.get("target_contact_specificity"))
    target_residues = int(metrics.get("best_target_contact_target_residue_count") or 0)
    binder_residues = int(metrics.get("best_target_contact_vhh_residue_count") or 0)
    if (
        pair is not None and pae is not None and contact is not None
        and pair >= 0.60 and pae <= 10.0 and contact >= 0.25
        and binder_ptm is not None
        and binder_ptm >= float(FIXED75["minimum_vhh_chain_ptm"])
        and specificity is not None
        and specificity >= float(FIXED75["minimum_target_contact_specificity"])
        and target_residues >= int(FIXED75["minimum_high_target_contact_residues"])
        and binder_residues >= int(FIXED75["minimum_vhh_contact_residues"])
    ):
        return "A_高置信目标界面"
    if (
        score is not None and score >= 0.45 and contact_pairs >= 5
        and target_residues >= int(FIXED75["minimum_target_contact_residues"])
        and binder_residues >= int(FIXED75["minimum_vhh_contact_residues"])
    ):
        return "B_局部目标支持"
    rescue_signal = (
        (pair is not None and pair >= 0.15)
        or (contact is not None and contact >= 0.10)
        or (pae is not None and pae <= 20.0)
    )
    if (
        binder_ptm is not None
        and binder_ptm >= float(FIXED75["minimum_vhh_chain_ptm"])
        and contact_pairs >= 5 and specificity is not None
        and specificity >= float(FIXED75["minimum_target_contact_specificity"])
        and rescue_signal
    ):
        return "C_目标区复核"
    if binder_ptm is not None and binder_ptm >= float(FIXED75["minimum_vhh_chain_ptm"]):
        return "D_界面低置信"
    return "E_VHH折叠低置信"

def fixed75_score(summary, confidence):
    chain_ids = confidence.get("token_chain_ids")
    residue_ids = confidence.get("token_res_ids")
    pae = confidence.get("pae")
    contacts = confidence.get("contact_probs")
    if not all(isinstance(value, list) and value for value in (chain_ids, residue_ids, pae, contacts)):
        return unavailable("缺少完整 confidences JSON")
    if len(chain_ids) != len(residue_ids):
        return unavailable("token 链与残基编号长度不一致")
    token_count = len(chain_ids)
    error = square_matrix_error(pae, token_count, "PAE", minimum=0.0)
    if error:
        return unavailable(error)
    error = square_matrix_error(contacts, token_count, "接触概率", minimum=0.0, maximum=1.0)
    if error:
        return unavailable(error)
    order = []
    for value in chain_ids:
        value = str(value)
        if value not in order:
            order.append(value)
    scaffold_chain = str(FIXED75["scaffold_chain"])
    if len(order) != 2 or scaffold_chain not in order:
        return unavailable(f"需要且仅允许固定底座 {scaffold_chain}＋一条单 VHH 蛋白链")
    binder_chain = next(chain_id for chain_id in order if chain_id != scaffold_chain)
    if not binder_chain.strip():
        return unavailable("单 VHH 蛋白链 ID 不能为空")
    binder_position = order.index(binder_chain)
    scaffold_position = order.index(scaffold_chain)
    resolved_residue_ids = []
    for raw in residue_ids:
        try:
            resolved = int(raw)
        except (TypeError, ValueError):
            return unavailable("token 残基编号必须为正整数")
        if resolved < 1:
            return unavailable("token 残基编号必须为正整数")
        resolved_residue_ids.append(resolved)
    binder_indices = []
    binder_by_residue = {}
    scaffold_by_residue = {}
    for index, (chain_id, residue_id) in enumerate(zip(chain_ids, resolved_residue_ids)):
        if str(chain_id) == binder_chain:
            binder_indices.append(index)
            binder_by_residue.setdefault(residue_id, []).append(index)
        elif str(chain_id) == scaffold_chain:
            scaffold_by_residue.setdefault(residue_id, []).append(index)
    if not binder_indices or not scaffold_by_residue:
        return unavailable("靶链或 VHH 链没有可评分 token")
    binder_residues = set(binder_by_residue)
    if (
        len(binder_residues) < int(FIXED75["minimum_vhh_length"])
        or binder_residues != set(range(1, max(binder_residues) + 1))
        or any(len(values) != 1 for values in binder_by_residue.values())
    ):
        return unavailable("VHH 链必须从 1 开始连续覆盖且不少于 70 aa")
    if set(scaffold_by_residue) != set(range(1, 290)) or any(len(values) != 1 for values in scaffold_by_residue.values()):
        return unavailable("固定底座 R 必须完整覆盖残基 1-289")
    chain_ptm = summary.get("chain_ptm")
    if not isinstance(chain_ptm, list) or len(chain_ptm) != len(order):
        return unavailable("缺少完整 VHH/R chain pTM")
    binder_ptm = list_number(chain_ptm, binder_position)
    scaffold_ptm = list_number(chain_ptm, scaffold_position)
    if any(value is None or not 0.0 <= value <= 1.0 for value in (binder_ptm, scaffold_ptm)):
        return unavailable("VHH/R chain pTM 无效")
    pair_matrix = summary.get("chain_pair_iptm")
    error = square_matrix_error(pair_matrix, len(order), "chain-pair ipTM", minimum=0.0, maximum=1.0)
    if error:
        return unavailable("缺少完整 VHH-R " + error)
    pair_values = [
        matrix_number(pair_matrix, binder_position, scaffold_position),
        matrix_number(pair_matrix, scaffold_position, binder_position),
    ]
    if any(value is None or not 0.0 <= value <= 1.0 for value in pair_values):
        return unavailable("缺少完整 VHH-R chain-pair ipTM")
    pair = min(pair_values)
    has_clash = boolean_flag(summary.get("has_clash"))
    if has_clash is None:
        return unavailable("缺少有效 has_clash 标志")
    atom_chains = confidence.get("atom_chain_ids")
    atom_plddts = confidence.get("atom_plddts")
    if not isinstance(atom_chains, list) or not isinstance(atom_plddts, list) or not atom_chains or len(atom_chains) != len(atom_plddts):
        return unavailable("缺少有效 VHH 原子 pLDDT")
    vhh_plddts = []
    for chain, raw in zip(atom_chains, atom_plddts):
        parsed = number(raw)
        if parsed is None or not 0.0 <= parsed <= 100.0:
            return unavailable("缺少有效 VHH 原子 pLDDT")
        if str(chain) == binder_chain:
            vhh_plddts.append(parsed)
    if not vhh_plddts:
        return unavailable("缺少有效 VHH 原子 pLDDT")
    vhh_mean_plddt = statistics.fmean(vhh_plddts)
    def region(start, end):
        return [index for residue in range(start, end + 1) for index in scaffold_by_residue.get(residue, ())]
    copies = []
    for copy_index, segment in enumerate(FIXED75["target_segments"], start=1):
        start, end = segment
        target = region(start, end)
        pae_values = matrix_values(pae, binder_indices, target) + matrix_values(pae, target, binder_indices)
        contact_values = matrix_values(contacts, binder_indices, target)
        binder_contacts, target_contacts = contact_residue_sets(
            contacts, binder_indices, target, resolved_residue_ids
        )
        pae_p10 = percentile(pae_values, 10.0)
        contact_top10 = top_mean(contact_values)
        copies.append({
            "copy": copy_index,
            "selection": 0.60 * (contact_top10 or 0.0) + 0.40 * (local_pae_confidence(pae_p10) or 0.0),
            "pae_p10": pae_p10,
            "contact_top10": contact_top10,
            "contact_max": max(contact_values) if contact_values else None,
            "contact_pairs": sum(value >= float(FIXED75["contact_probability_threshold"]) for value in contact_values),
            "target_residues": len(target_contacts),
            "binder_residues": len(binder_contacts),
        })
    best = max(copies, key=lambda item: item["selection"])
    linker = [index for start, end in FIXED75["linker_segments"] for index in region(start, end)]
    linker_top10 = top_mean(matrix_values(contacts, binder_indices, linker))
    pae_conf = local_pae_confidence(best["pae_p10"])
    score = max(0.0, min(1.0,
        float(FIXED75["pair_iptm_weight"]) * (pair or 0.0)
        + float(FIXED75["binder_ptm_weight"]) * (binder_ptm or 0.0)
        + float(FIXED75["target_contact_weight"]) * (best["contact_top10"] or 0.0)
        + float(FIXED75["local_pae_weight"]) * (pae_conf or 0.0)
        - float(FIXED75["linker_contact_penalty"]) * (linker_top10 or 0.0)
    ))
    target_contact = float(best["contact_top10"] or 0.0)
    linker_contact = float(linker_top10 or 0.0)
    specificity = target_contact / (target_contact + linker_contact) if target_contact + linker_contact > 0 else None
    result = {
        "scoring_profile": "fixed75_vhh", "scoring_status": "success", "scoring_message": "",
        "vhh_chain_id": binder_chain, "scaffold_chain_id": scaffold_chain,
        "local_interface_score": score,
        "vhh_chain_ptm": binder_ptm, "scaffold_chain_ptm": scaffold_ptm,
        "pair_iptm_local": pair,
        "vhh_mean_plddt": vhh_mean_plddt,
        "best_target_copy": best["copy"], "best_target_pae_p10": best["pae_p10"],
        "best_target_contact_top10_mean": best["contact_top10"],
        "best_target_contact_max": best["contact_max"],
        "best_target_contact_pairs_ge_0_2": best["contact_pairs"],
        "best_target_contact_target_residue_count": best["target_residues"],
        "best_target_contact_vhh_residue_count": best["binder_residues"],
        "linker_contact_top10_mean": linker_top10,
        "target_contact_specificity": specificity,
        "scaffold_geometry_status": "not_available",
        "scaffold_overall_ca_rmsd_angstrom": None,
        "scaffold_max_centroid_distance_error_angstrom": None,
    }
    result["confidence_tier"] = review_tier(result)
    reasons = []
    if has_clash:
        reasons.append("AF3 标记显著原子碰撞")
    if binder_ptm < float(FIXED75["minimum_vhh_chain_ptm"]):
        reasons.append(f'VHH chain pTM 低于 {float(FIXED75["minimum_vhh_chain_ptm"]):.2f}')
    if vhh_mean_plddt < float(FIXED75["minimum_vhh_mean_plddt"]):
        reasons.append(f'VHH 平均 pLDDT 低于 {float(FIXED75["minimum_vhh_mean_plddt"]):.0f}')
    if specificity is None or specificity < float(FIXED75["minimum_target_contact_specificity"]):
        reasons.append(f'目标区接触特异性低于 {float(FIXED75["minimum_target_contact_specificity"]):.2f}')
    if best["target_residues"] < int(FIXED75["minimum_target_contact_residues"]):
        reasons.append("目标区独立接触残基少于 3 个")
    if best["binder_residues"] < int(FIXED75["minimum_vhh_contact_residues"]):
        reasons.append("VHH 独立接触残基少于 3 个")
    if reasons:
        result["scoring_status"] = "rejected"
        result["scoring_message"] = "；".join(reasons)
        result["review_tier"] = "E_质量门槛未通过"
    else:
        result["scoring_status"] = "needs_review"
        result["scoring_message"] = "缺少固定底座几何验证，不能自动进入 A/B"
        result["review_tier"] = "P_待底座几何验证"
    return result

units = root / "units"
if units.is_dir():
    candidate_roots = sorted(
        candidate
        for unit in units.iterdir() if unit.is_dir()
        for candidate in unit.iterdir() if candidate.is_dir()
    )
else:
    candidate_roots = (
        sorted(path for path in root.iterdir() if path.is_dir())
        if root.is_dir()
        else []
    )

rows = []
for candidate_root in candidate_roots:
    samples = {}
    best_copy = None
    for path in sorted(candidate_root.rglob("*" + suffix)):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if all(value is None for value in (
            number(payload.get("ptm")),
            number(payload.get("iptm")),
            pair_min(payload.get("chain_pair_iptm")),
        )):
            continue
        match = sample_pattern.search(path.as_posix())
        if match is None:
            if path.parent == candidate_root:
                best_copy = (path, payload)
            continue
        key = match.group("seed").casefold() + ":" + match.group("sample")
        samples.setdefault(key, (path, payload))
    sample_values = list(samples.values())
    model_count = len(sample_values) or (1 if best_copy is not None else 0)
    if scoring_profile == "fixed75_vhh":
        scoreable_samples = [
            item
            for item in sample_values
            if item[0].with_name(item[0].name[:-len(suffix)] + "_confidences.json").is_file()
        ]
        best_copy_has_confidence = (
            best_copy is not None
            and best_copy[0].with_name(best_copy[0].name[:-len(suffix)] + "_confidences.json").is_file()
        )
        selected = scoreable_samples or (
            [best_copy]
            if best_copy_has_confidence
            else sample_values or ([best_copy] if best_copy is not None else [])
        )
    else:
        selected = sample_values or ([best_copy] if best_copy is not None else [])
    parsed = []
    for item in selected:
        if item is None:
            continue
        path, payload = item
        model = {
            "path": path,
            "ptm": number(payload.get("ptm")),
            "iptm": number(payload.get("iptm")),
            "pair_iptm_min": pair_min(payload.get("chain_pair_iptm")),
        }
        if scoring_profile == "fixed75_vhh":
            confidence_name = path.name[:-len(suffix)] + "_confidences.json"
            try:
                confidence = json.loads(path.with_name(confidence_name).read_text(encoding="utf-8"))
            except Exception:
                confidence = {}
            if not isinstance(confidence, dict):
                confidence = {}
            model.update(fixed75_score(payload, confidence))
        if any(model[key] is not None for key in ("ptm", "iptm", "pair_iptm_min")):
            parsed.append(model)
    if not parsed:
        continue
    if scoring_profile == "fixed75_vhh":
        ordered = sorted(parsed, key=score_sort_key)
    else:
        ordered = sorted(parsed, key=lambda item: (
            item["pair_iptm_min"] is None,
            -(item["pair_iptm_min"] if item["pair_iptm_min"] is not None else float("-inf")),
            -(item["iptm"] if item["iptm"] is not None else float("-inf")),
            item["path"].as_posix().casefold(),
        ))
    top = ordered[0]
    iptms = [float(item["iptm"]) for item in parsed if item["iptm"] is not None]
    model_name = top["path"].name[:-len(suffix)] + "_model.cif"
    row = {
        "rank": 0,
        "candidate_name": candidate_root.name,
        "model_count": model_count,
        "ptm": top["ptm"],
        "iptm": top["iptm"],
        "pair_iptm_min": top["pair_iptm_min"],
        "iptm_mean": round(statistics.fmean(iptms), 6) if iptms else None,
        "iptm_std": (
            round(statistics.pstdev(iptms), 6)
            if len(iptms) > 1
            else (0.0 if iptms else None)
        ),
        "status": "success",
        "top_model_path": (top["path"].with_name(model_name)).relative_to(root).as_posix(),
        "scoring_profile": scoring_profile,
    }
    for key in (
        "vhh_chain_id", "scaffold_chain_id", "local_interface_score",
        "confidence_tier", "review_tier", "vhh_chain_ptm",
        "scaffold_chain_ptm", "pair_iptm_local", "vhh_mean_plddt",
        "best_target_copy", "best_target_pae_p10",
        "best_target_contact_top10_mean", "best_target_contact_max",
        "best_target_contact_pairs_ge_0_2", "linker_contact_top10_mean",
        "target_contact_specificity", "best_target_contact_target_residue_count",
        "best_target_contact_vhh_residue_count", "scaffold_geometry_status",
        "scaffold_overall_ca_rmsd_angstrom",
        "scaffold_max_centroid_distance_error_angstrom",
        "scoring_status", "scoring_message",
    ):
        row[key] = top.get(key)
    if scoring_profile == "fixed75_vhh":
        seed_support = {}
        for item in parsed:
            match = sample_pattern.search(item["path"].as_posix())
            if match is None:
                continue
            seed = match.group("seed").casefold()
            supported = (
                item.get("scoring_status") in {"success", "needs_review"}
                and item.get("confidence_tier")
                in {"A_高置信目标界面", "B_局部目标支持"}
            )
            seed_support[seed] = seed_support.get(seed, False) or supported
        independent_seed_count = len(seed_support)
        supporting_seed_count = sum(seed_support.values())
        row["independent_seed_count"] = independent_seed_count
        row["supporting_seed_count"] = supporting_seed_count
        if row.get("scoring_status") == "success" and (
            independent_seed_count < int(FIXED75["minimum_supporting_seeds"])
            or supporting_seed_count < int(FIXED75["minimum_supporting_seeds"])
        ):
            row["scoring_status"] = "needs_review"
            row["review_tier"] = "P_待多种子复核"
            row["scoring_message"] = (
                f"独立 seed {independent_seed_count} 个，支持 seed "
                f"{supporting_seed_count} 个；至少需要 "
                f'{int(FIXED75["minimum_supporting_seeds"])} 个支持 seed'
            )
    rows.append(row)

if scoring_profile == "fixed75_vhh":
    rows.sort(key=lambda row: (
        {"success": 0, "needs_review": 1, "rejected": 2, "not_available": 3}.get(
            str(row.get("scoring_status") or ""), 4
        ),
        row.get("local_interface_score") is None,
        -(row.get("local_interface_score") if row.get("local_interface_score") is not None else float("-inf")),
        -(row.get("pair_iptm_local") if row.get("pair_iptm_local") is not None else float("-inf")),
        row["candidate_name"].casefold(),
    ))
else:
    rows.sort(key=lambda row: (
        row["pair_iptm_min"] is None,
        -(row["pair_iptm_min"] if row["pair_iptm_min"] is not None else float("-inf")),
        -(row["iptm"] if row["iptm"] is not None else float("-inf")),
        row["candidate_name"].casefold(),
    ))
for rank, row in enumerate(rows, start=1):
    row["rank"] = rank
payload = {
    "schema_version": int(FIXED75["contract_version"]) if scoring_profile == "fixed75_vhh" else 1,
    "scoring_contract_version": (
        int(FIXED75["contract_version"]) if scoring_profile == "fixed75_vhh" else None
    ),
    "ranking_metric": "local_interface_score" if scoring_profile == "fixed75_vhh" else "pair_iptm_min",
    "scoring_profile": scoring_profile,
    "candidate_count": len(rows),
    "candidates": rows,
}
destination.mkdir(parents=True, exist_ok=True)
summary_path = destination / "af3_batch_summary.json"
temporary = summary_path.with_suffix(".json.tmp")
temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
temporary.replace(summary_path)
print(json.dumps(payload, ensure_ascii=False))
'''
    return template.replace("__FIXED75_CONTRACT__", repr(contract_json))
