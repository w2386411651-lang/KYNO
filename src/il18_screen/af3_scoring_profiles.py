"""Reusable, opt-in scoring profiles for AlphaFold 3 confidence outputs.

AlphaFold's native confidence values are never replaced.  Profiles only change
how KYNO ranks models for a specific downstream workflow.  The fixed-scaffold
profile is intentionally defined in one place so it cannot leak into unrelated
target-specific or general protein jobs.
"""

from __future__ import annotations

import heapq
import itertools
import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import gemmi
import numpy as np

Af3ScoringProfileId = Literal["standard", "fixed75_vhh"]
Fixed75GeometryStatus = Literal["passed", "failed", "not_available"]

STANDARD_AF3_PROFILE: Af3ScoringProfileId = "standard"
FIXED75_VHH_PROFILE: Af3ScoringProfileId = "fixed75_vhh"

AF3_SCORING_PROFILE_LABELS: dict[Af3ScoringProfileId, str] = {
    STANDARD_AF3_PROFILE: "标准 AF3（通用）",
    FIXED75_VHH_PROFILE: "75 aa 固定底座＋VHH",
}
AF3_SCORING_PROFILE_ORDER: tuple[Af3ScoringProfileId, ...] = (
    STANDARD_AF3_PROFILE,
    FIXED75_VHH_PROFILE,
)


@dataclass(frozen=True)
class Af3ScoringProfile:
    profile_id: Af3ScoringProfileId
    label: str
    scaffold_chain: str
    target_segments: tuple[tuple[int, int], ...]
    linker_segments: tuple[tuple[int, int], ...]
    pair_iptm_weight: float = 0.35
    binder_ptm_weight: float = 0.20
    target_contact_weight: float = 0.25
    local_pae_weight: float = 0.20
    linker_contact_penalty: float = 0.10


@dataclass(frozen=True)
class Fixed75GeometryAssessment:
    """Independent fixed-scaffold geometry gate for one predicted model."""

    status: Fixed75GeometryStatus
    overall_ca_rmsd_angstrom: float | None
    max_centroid_distance_error_angstrom: float | None
    message: str


FIXED75_VHH_SCORING_PROFILE = Af3ScoringProfile(
    profile_id=FIXED75_VHH_PROFILE,
    label=AF3_SCORING_PROFILE_LABELS[FIXED75_VHH_PROFILE],
    scaffold_chain="R",
    target_segments=((1, 75), (108, 182), (215, 289)),
    linker_segments=((76, 107), (183, 214)),
)

FIXED75_MAX_SCAFFOLD_RMSD_ANGSTROM = 2.0
FIXED75_MAX_CENTROID_DISTANCE_ERROR_ANGSTROM = 2.0
FIXED75_LINKER_LENGTH = 32
FIXED75_MIN_VHH_LENGTH = 70
FIXED75_MIN_VHH_CHAIN_PTM = 0.70
FIXED75_MIN_VHH_MEAN_PLDDT = 70.0
FIXED75_MIN_TARGET_CONTACT_SPECIFICITY = 0.80
FIXED75_CONTACT_PROBABILITY_THRESHOLD = 0.20
FIXED75_MIN_TARGET_CONTACT_RESIDUES = 3
FIXED75_MIN_VHH_CONTACT_RESIDUES = 3
FIXED75_MIN_HIGH_TARGET_CONTACT_RESIDUES = 5
FIXED75_MIN_SUPPORTING_SEEDS = 2
FIXED75_BINDER_CHAIN_RESOLUTION = "sole_non_scaffold_chain"
FIXED75_SCORING_CONTRACT_VERSION = 3
_STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")

FIXED75_SCORING_CONTRACT: dict[str, object] = {
    "contract_version": FIXED75_SCORING_CONTRACT_VERSION,
    "binder_chain_resolution": FIXED75_BINDER_CHAIN_RESOLUTION,
    "scaffold_chain": FIXED75_VHH_SCORING_PROFILE.scaffold_chain,
    "target_segments": FIXED75_VHH_SCORING_PROFILE.target_segments,
    "linker_segments": FIXED75_VHH_SCORING_PROFILE.linker_segments,
    "pair_iptm_weight": FIXED75_VHH_SCORING_PROFILE.pair_iptm_weight,
    "binder_ptm_weight": FIXED75_VHH_SCORING_PROFILE.binder_ptm_weight,
    "target_contact_weight": FIXED75_VHH_SCORING_PROFILE.target_contact_weight,
    "local_pae_weight": FIXED75_VHH_SCORING_PROFILE.local_pae_weight,
    "linker_contact_penalty": FIXED75_VHH_SCORING_PROFILE.linker_contact_penalty,
    "max_scaffold_rmsd_angstrom": FIXED75_MAX_SCAFFOLD_RMSD_ANGSTROM,
    "max_centroid_distance_error_angstrom": (
        FIXED75_MAX_CENTROID_DISTANCE_ERROR_ANGSTROM
    ),
    "minimum_vhh_length": FIXED75_MIN_VHH_LENGTH,
    "minimum_vhh_chain_ptm": FIXED75_MIN_VHH_CHAIN_PTM,
    "minimum_vhh_mean_plddt": FIXED75_MIN_VHH_MEAN_PLDDT,
    "minimum_target_contact_specificity": FIXED75_MIN_TARGET_CONTACT_SPECIFICITY,
    "contact_probability_threshold": FIXED75_CONTACT_PROBABILITY_THRESHOLD,
    "minimum_target_contact_residues": FIXED75_MIN_TARGET_CONTACT_RESIDUES,
    "minimum_vhh_contact_residues": FIXED75_MIN_VHH_CONTACT_RESIDUES,
    "minimum_high_target_contact_residues": FIXED75_MIN_HIGH_TARGET_CONTACT_RESIDUES,
    "minimum_supporting_seeds": FIXED75_MIN_SUPPORTING_SEEDS,
}


LOCAL_SCORE_FIELDS: tuple[str, ...] = (
    "scoring_profile",
    "vhh_chain_id",
    "scaffold_chain_id",
    "local_interface_score",
    "confidence_tier",
    "review_tier",
    "vhh_chain_ptm",
    "scaffold_chain_ptm",
    "pair_iptm_local",
    "vhh_mean_plddt",
    "best_target_copy",
    "best_target_pae_p10",
    "best_target_contact_top10_mean",
    "best_target_contact_max",
    "best_target_contact_pairs_ge_0_2",
    "best_target_contact_target_residue_count",
    "best_target_contact_vhh_residue_count",
    "linker_contact_top10_mean",
    "target_contact_specificity",
    "scaffold_geometry_status",
    "scaffold_overall_ca_rmsd_angstrom",
    "scaffold_max_centroid_distance_error_angstrom",
    "independent_seed_count",
    "supporting_seed_count",
)


def normalize_af3_scoring_profile(value: object) -> Af3ScoringProfileId:
    text = str(value or "").strip().casefold()
    return FIXED75_VHH_PROFILE if text == FIXED75_VHH_PROFILE else STANDARD_AF3_PROFILE


def af3_scoring_profile_label(profile_id: object) -> str:
    return AF3_SCORING_PROFILE_LABELS[normalize_af3_scoring_profile(profile_id)]


def get_af3_scoring_profile(profile_id: object) -> Af3ScoringProfile | None:
    resolved = normalize_af3_scoring_profile(profile_id)
    return FIXED75_VHH_SCORING_PROFILE if resolved == FIXED75_VHH_PROFILE else None


def score_af3_confidence_payloads(
    summary: dict[str, Any],
    confidence: dict[str, Any],
    *,
    profile_id: object,
    scaffold_geometry: Fixed75GeometryAssessment | None = None,
) -> dict[str, Any]:
    """Calculate workflow-local confidence metrics from native AF3 JSON.

    This is a confidence/triage score, not affinity, binding probability, or an
    experimental conclusion.  Missing or incompatible inputs return an explicit
    status instead of fabricated zeroes.
    """

    profile = get_af3_scoring_profile(profile_id)
    if profile is None:
        return {"scoring_profile": STANDARD_AF3_PROFILE}

    token_chain_ids = confidence.get("token_chain_ids")
    token_res_ids = confidence.get("token_res_ids")
    pae = confidence.get("pae")
    contact_probs = confidence.get("contact_probs")
    if (
        not isinstance(token_chain_ids, list)
        or not token_chain_ids
        or not isinstance(token_res_ids, list)
        or not token_res_ids
        or not isinstance(pae, list)
        or not pae
        or not isinstance(contact_probs, list)
        or not contact_probs
    ):
        return _unavailable(profile, "缺少完整 confidences JSON")
    if len(token_chain_ids) != len(token_res_ids):
        return _unavailable(profile, "token 链与残基编号长度不一致")

    token_count = len(token_chain_ids)
    pae_error = _square_matrix_error(
        pae,
        token_count,
        label="PAE",
        minimum=0.0,
    )
    if pae_error:
        return _unavailable(profile, pae_error)
    contact_error = _square_matrix_error(
        contact_probs,
        token_count,
        label="接触概率",
        minimum=0.0,
        maximum=1.0,
    )
    if contact_error:
        return _unavailable(profile, contact_error)

    chain_order = _unique_in_order(str(value) for value in token_chain_ids)
    if len(chain_order) != 2 or profile.scaffold_chain not in chain_order:
        return _unavailable(
            profile,
            f"需要且仅允许固定底座 {profile.scaffold_chain}＋一条单 VHH 蛋白链",
        )
    binder_chain = next(
        chain_id for chain_id in chain_order if chain_id != profile.scaffold_chain
    )
    if not binder_chain.strip():
        return _unavailable(profile, "单 VHH 蛋白链 ID 不能为空")
    binder_position = chain_order.index(binder_chain)
    scaffold_position = chain_order.index(profile.scaffold_chain)
    resolved_residue_ids: list[int] = []
    for raw_residue_id in token_res_ids:
        try:
            residue_id = int(raw_residue_id)
        except (TypeError, ValueError):
            return _unavailable(profile, "token 残基编号必须为正整数")
        if residue_id < 1:
            return _unavailable(profile, "token 残基编号必须为正整数")
        resolved_residue_ids.append(residue_id)

    binder_indices = []
    binder_indices_by_residue: dict[int, list[int]] = {}
    scaffold_indices_by_residue: dict[int, list[int]] = {}
    for index, (chain_id, residue_id) in enumerate(
        zip(token_chain_ids, resolved_residue_ids, strict=True)
    ):
        resolved_chain = str(chain_id)
        if resolved_chain == binder_chain:
            binder_indices.append(index)
            binder_indices_by_residue.setdefault(residue_id, []).append(index)
            continue
        if resolved_chain == profile.scaffold_chain:
            scaffold_indices_by_residue.setdefault(residue_id, []).append(index)
    if not binder_indices or not scaffold_indices_by_residue:
        return _unavailable(profile, "靶链或 VHH 链没有可评分 token")
    if any(len(indices) != 1 for indices in binder_indices_by_residue.values()):
        return _unavailable(profile, "VHH 链存在重复残基 token")
    binder_residues = set(binder_indices_by_residue)
    if (
        len(binder_residues) < FIXED75_MIN_VHH_LENGTH
        or binder_residues != set(range(1, max(binder_residues) + 1))
    ):
        return _unavailable(profile, "VHH 链必须从 1 开始连续覆盖且不少于 70 aa")
    if (
        set(scaffold_indices_by_residue) != set(range(1, 290))
        or any(len(indices) != 1 for indices in scaffold_indices_by_residue.values())
    ):
        return _unavailable(profile, "固定底座 R 必须完整覆盖残基 1-289")

    chain_ptm = summary.get("chain_ptm")
    if not isinstance(chain_ptm, list) or len(chain_ptm) != len(chain_order):
        return _unavailable(profile, "缺少完整 VHH/R chain pTM")
    binder_ptm = _list_number(chain_ptm, binder_position)
    scaffold_ptm = _list_number(chain_ptm, scaffold_position)
    if not _unit_interval(binder_ptm) or not _unit_interval(scaffold_ptm):
        return _unavailable(profile, "VHH/R chain pTM 无效")

    pair_matrix = summary.get("chain_pair_iptm")
    pair_error = _square_matrix_error(
        pair_matrix,
        len(chain_order),
        label="chain-pair ipTM",
        minimum=0.0,
        maximum=1.0,
    )
    if pair_error:
        return _unavailable(profile, f"缺少完整 VHH-R {pair_error}")
    pair_values = (
        _matrix_number(pair_matrix, binder_position, scaffold_position),
        _matrix_number(pair_matrix, scaffold_position, binder_position),
    )
    if not all(_unit_interval(value) for value in pair_values):
        return _unavailable(profile, "缺少完整 VHH-R chain-pair ipTM")
    pair_iptm = min(float(value) for value in pair_values if value is not None)

    has_clash = _boolean_flag(summary.get("has_clash"))
    if has_clash is None:
        return _unavailable(profile, "缺少有效 has_clash 标志")
    vhh_mean_plddt = _validated_mean_chain_plddt(confidence, binder_chain)
    if vhh_mean_plddt is None:
        return _unavailable(profile, "缺少有效 VHH 原子 pLDDT")

    copy_metrics: list[dict[str, Any]] = []
    for copy_index, (start, end) in enumerate(profile.target_segments, start=1):
        target_indices = _indices_for_residue_range(scaffold_indices_by_residue, start, end)
        if not target_indices:
            continue
        pae_values = _bidirectional_values(pae, binder_indices, target_indices)
        contact_values = _matrix_values(contact_probs, binder_indices, target_indices)
        contact_binder_residues, contact_target_residues = _contact_residue_sets(
            contact_probs,
            binder_indices,
            target_indices,
            resolved_residue_ids,
            threshold=FIXED75_CONTACT_PROBABILITY_THRESHOLD,
        )
        pae_p10 = _percentile(pae_values, 10.0)
        contact_top10 = _top_mean(contact_values, 10)
        local_pae = _local_pae_confidence(pae_p10)
        selection_score = 0.60 * (contact_top10 or 0.0) + 0.40 * (local_pae or 0.0)
        copy_metrics.append(
            {
                "copy": copy_index,
                "selection_score": selection_score,
                "pae_p10": pae_p10,
                "contact_top10_mean": contact_top10,
                "contact_max": max(contact_values) if contact_values else None,
                "contact_pairs_ge_0_2": sum(
                    value >= FIXED75_CONTACT_PROBABILITY_THRESHOLD
                    for value in contact_values
                ),
                "contact_target_residue_count": len(contact_target_residues),
                "contact_vhh_residue_count": len(contact_binder_residues),
            }
        )
    if not copy_metrics:
        return _unavailable(profile, "固定底座目标区残基不完整")
    best = max(copy_metrics, key=lambda item: float(item["selection_score"]))

    linker_indices = [
        index
        for start, end in profile.linker_segments
        for index in _indices_for_residue_range(scaffold_indices_by_residue, start, end)
    ]
    linker_contacts = _matrix_values(contact_probs, binder_indices, linker_indices)
    linker_top10 = _top_mean(linker_contacts, 10)

    local_pae = _local_pae_confidence(best["pae_p10"])
    local_score = (
        profile.pair_iptm_weight * (pair_iptm or 0.0)
        + profile.binder_ptm_weight * (binder_ptm or 0.0)
        + profile.target_contact_weight * (best["contact_top10_mean"] or 0.0)
        + profile.local_pae_weight * (local_pae or 0.0)
        - profile.linker_contact_penalty * (linker_top10 or 0.0)
    )
    local_score = max(0.0, min(1.0, local_score))
    target_contact = float(best["contact_top10_mean"] or 0.0)
    linker_contact = float(linker_top10 or 0.0)
    specificity = (
        target_contact / (target_contact + linker_contact)
        if target_contact + linker_contact > 0.0
        else None
    )
    result = {
        "scoring_profile": profile.profile_id,
        "vhh_chain_id": binder_chain,
        "scaffold_chain_id": profile.scaffold_chain,
        "scoring_status": "success",
        "scoring_message": "",
        "local_interface_score": local_score,
        "vhh_chain_ptm": binder_ptm,
        "scaffold_chain_ptm": scaffold_ptm,
        "pair_iptm_local": pair_iptm,
        "vhh_mean_plddt": vhh_mean_plddt,
        "best_target_copy": int(best["copy"]),
        "best_target_pae_p10": best["pae_p10"],
        "best_target_contact_top10_mean": best["contact_top10_mean"],
        "best_target_contact_max": best["contact_max"],
        "best_target_contact_pairs_ge_0_2": int(best["contact_pairs_ge_0_2"]),
        "best_target_contact_target_residue_count": int(
            best["contact_target_residue_count"]
        ),
        "best_target_contact_vhh_residue_count": int(best["contact_vhh_residue_count"]),
        "linker_contact_top10_mean": linker_top10,
        "target_contact_specificity": specificity,
        "scaffold_geometry_status": (
            scaffold_geometry.status if scaffold_geometry is not None else "not_available"
        ),
        "scaffold_overall_ca_rmsd_angstrom": (
            scaffold_geometry.overall_ca_rmsd_angstrom
            if scaffold_geometry is not None
            else None
        ),
        "scaffold_max_centroid_distance_error_angstrom": (
            scaffold_geometry.max_centroid_distance_error_angstrom
            if scaffold_geometry is not None
            else None
        ),
    }
    result["confidence_tier"] = _review_tier(result)
    gate_reasons = _quality_gate_reasons(result, has_clash=has_clash)
    if scaffold_geometry is not None and scaffold_geometry.status == "failed":
        gate_reasons.append(scaffold_geometry.message or "固定底座几何未通过")
    if gate_reasons:
        result["scoring_status"] = "rejected"
        result["scoring_message"] = "；".join(gate_reasons)
        result["review_tier"] = "E_质量门槛未通过"
    elif scaffold_geometry is None or scaffold_geometry.status == "not_available":
        result["scoring_status"] = "needs_review"
        result["scoring_message"] = (
            scaffold_geometry.message
            if scaffold_geometry is not None and scaffold_geometry.message
            else "缺少固定底座几何验证，不能自动进入 A/B"
        )
        result["review_tier"] = "P_待底座几何验证"
    else:
        result["review_tier"] = result["confidence_tier"]
    return result


def assess_fixed75_scaffold_geometry(
    model_path: Path,
    reference_mmcif: str,
    *,
    max_rmsd_angstrom: float = FIXED75_MAX_SCAFFOLD_RMSD_ANGSTROM,
    max_centroid_distance_error_angstrom: float = (
        FIXED75_MAX_CENTROID_DISTANCE_ERROR_ANGSTROM
    ),
) -> Fixed75GeometryAssessment:
    """Compare the three R target copies with the validated fixed template."""

    try:
        prediction = gemmi.read_structure(str(model_path))
        reference = gemmi.read_structure_string(reference_mmcif)
        predicted_copies = _fixed75_copy_coordinates(prediction, chain_id="R")
        reference_copies = _fixed75_copy_coordinates(reference, chain_id="R")
        reference_all = np.concatenate(reference_copies)
        reference_distances = _centroid_distances(reference_copies)
        candidates: list[tuple[float, float]] = []
        for permutation in itertools.permutations(predicted_copies):
            predicted_all = np.concatenate(permutation)
            overall_rmsd, rotation, translation = _superpose(
                reference_all,
                predicted_all,
            )
            transformed = tuple(array @ rotation + translation for array in permutation)
            predicted_distances = _centroid_distances(transformed)
            maximum_distance_error = max(
                abs(predicted_distances[index] - reference_distances[index])
                for index in range(len(reference_distances))
            )
            candidates.append((overall_rmsd, maximum_distance_error))
        overall_rmsd, distance_error = min(candidates)
        passed = (
            overall_rmsd <= max_rmsd_angstrom
            and distance_error <= max_centroid_distance_error_angstrom
        )
        message = (
            ""
            if passed
            else (
                "固定底座几何未通过："
                f"RMSD {overall_rmsd:.3f} Å，质心距离误差 {distance_error:.3f} Å"
            )
        )
        return Fixed75GeometryAssessment(
            status="passed" if passed else "failed",
            overall_ca_rmsd_angstrom=overall_rmsd,
            max_centroid_distance_error_angstrom=distance_error,
            message=message,
        )
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        return Fixed75GeometryAssessment(
            status="not_available",
            overall_ca_rmsd_angstrom=None,
            max_centroid_distance_error_angstrom=None,
            message=f"固定底座几何无法验证：{type(exc).__name__}: {exc}",
        )


def fixed75_reference_mmcif_from_input_payload(
    payload: object,
) -> tuple[str | None, str]:
    """Return the strict fixed75 reference from an R plus single-VHH input."""

    if not isinstance(payload, dict):
        return None, "缺少 AF3 输入 JSON"
    rows = payload.get("sequences")
    if not isinstance(rows, list):
        return None, "AF3 输入缺少 sequences"
    protein_rows: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None, "AF3 输入 sequences 中存在无效实体"
        protein = row.get("protein")
        if not isinstance(protein, dict) or len(row) != 1:
            return None, "fixed75 输入只允许两个蛋白实体"
        chain_id = protein.get("id")
        if not isinstance(chain_id, str) or not chain_id.strip():
            return None, "fixed75 蛋白链 ID 必须是非空字符串"
        chain_id = chain_id.strip()
        if chain_id in protein_rows:
            return None, f"fixed75 输入包含重复蛋白链 {chain_id}"
        protein_rows[chain_id] = protein
    if len(protein_rows) != 2 or "R" not in protein_rows:
        return None, "AF3 输入必须且仅包含 R 底座与一条单 VHH 蛋白链"
    binder_chain = next(chain_id for chain_id in protein_rows if chain_id != "R")
    binder_sequence = protein_rows[binder_chain].get("sequence")
    if not isinstance(binder_sequence, str):
        return None, f"VHH 链 {binder_chain} 缺少蛋白序列"
    binder_sequence = "".join(binder_sequence.split()).upper()
    if len(binder_sequence) < FIXED75_MIN_VHH_LENGTH:
        return None, f"VHH 链 {binder_chain} 少于 {FIXED75_MIN_VHH_LENGTH} aa"
    if set(binder_sequence) - _STANDARD_AMINO_ACIDS:
        return None, f"VHH 链 {binder_chain} 含有非标准氨基酸字符"
    receptor = protein_rows["R"]
    sequence = str(receptor.get("sequence") or "")
    if len(sequence) != 289:
        return None, "AF3 输入 R 序列必须为 289 aa"
    target_sequences = [
        sequence[start - 1 : end]
        for start, end in FIXED75_VHH_SCORING_PROFILE.target_segments
    ]
    if len(set(target_sequences)) != 1 or any(len(value) != 75 for value in target_sequences):
        return None, "AF3 输入 R 的三个 75 aa 目标区序列必须完全一致"
    linker_sequences = [
        sequence[start - 1 : end]
        for start, end in FIXED75_VHH_SCORING_PROFILE.linker_segments
    ]
    if any(value != "G" * FIXED75_LINKER_LENGTH for value in linker_sequences):
        return None, "AF3 输入 R 必须使用两个 G32 linker"
    templates = receptor.get("templates")
    if not isinstance(templates, list) or len(templates) != 1:
        return None, "AF3 输入 R 必须包含唯一固定模板"
    template = templates[0]
    if not isinstance(template, dict):
        return None, "AF3 输入 R 模板格式无效"
    query_indices = template.get("queryIndices")
    template_indices = template.get("templateIndices")
    expected = [
        index
        for start, end in FIXED75_VHH_SCORING_PROFILE.target_segments
        for index in range(start - 1, end)
    ]
    if query_indices != expected or template_indices != expected:
        return None, "AF3 输入 R 模板必须且仅映射三个 75 aa 目标区"
    mmcif = template.get("mmcif")
    if not isinstance(mmcif, str) or not mmcif.strip():
        return None, "AF3 输入 R 模板缺少 mmCIF"
    try:
        _fixed75_copy_coordinates(gemmi.read_structure_string(mmcif), chain_id="R")
    except (ValueError, RuntimeError, IndexError) as exc:
        return None, f"AF3 输入 R 模板坐标无效：{exc}"
    return mmcif, ""


def local_score_sort_key(metrics: dict[str, Any], candidate_name: str = "") -> tuple[Any, ...]:
    score = _number(metrics.get("local_interface_score"))
    pair = _number(metrics.get("pair_iptm_local"))
    status = str(metrics.get("scoring_status") or "")
    status_priority = {
        "success": 0,
        "needs_review": 1,
        "rejected": 2,
        "not_available": 3,
    }.get(status, 4)
    return (
        status_priority,
        score is None,
        -(score if score is not None else float("-inf")),
        -(pair if pair is not None else float("-inf")),
        candidate_name.casefold(),
    )


def _review_tier(metrics: dict[str, Any]) -> str:
    pair = _number(metrics.get("pair_iptm_local"))
    pae = _number(metrics.get("best_target_pae_p10"))
    contact = _number(metrics.get("best_target_contact_top10_mean"))
    score = _number(metrics.get("local_interface_score"))
    binder_ptm = _number(metrics.get("vhh_chain_ptm"))
    contact_pairs = int(metrics.get("best_target_contact_pairs_ge_0_2") or 0)
    specificity = _number(metrics.get("target_contact_specificity"))
    target_residues = int(metrics.get("best_target_contact_target_residue_count") or 0)
    binder_residues = int(metrics.get("best_target_contact_vhh_residue_count") or 0)
    if (
        pair is not None
        and pae is not None
        and contact is not None
        and pair >= 0.60
        and pae <= 10.0
        and contact >= 0.25
        and binder_ptm is not None
        and binder_ptm >= FIXED75_MIN_VHH_CHAIN_PTM
        and specificity is not None
        and specificity >= FIXED75_MIN_TARGET_CONTACT_SPECIFICITY
        and target_residues >= FIXED75_MIN_HIGH_TARGET_CONTACT_RESIDUES
        and binder_residues >= FIXED75_MIN_VHH_CONTACT_RESIDUES
    ):
        return "A_高置信目标界面"
    if (
        score is not None
        and score >= 0.45
        and contact_pairs >= 5
        and target_residues >= FIXED75_MIN_TARGET_CONTACT_RESIDUES
        and binder_residues >= FIXED75_MIN_VHH_CONTACT_RESIDUES
    ):
        return "B_局部目标支持"
    rescue_signal = (
        (pair is not None and pair >= 0.15)
        or (contact is not None and contact >= 0.10)
        or (pae is not None and pae <= 20.0)
    )
    if (
        binder_ptm is not None
        and binder_ptm >= FIXED75_MIN_VHH_CHAIN_PTM
        and contact_pairs >= 5
        and specificity is not None
        and specificity >= FIXED75_MIN_TARGET_CONTACT_SPECIFICITY
        and rescue_signal
    ):
        return "C_目标区复核"
    if binder_ptm is not None and binder_ptm >= FIXED75_MIN_VHH_CHAIN_PTM:
        return "D_界面低置信"
    return "E_VHH折叠低置信"


def _quality_gate_reasons(metrics: dict[str, Any], *, has_clash: bool) -> list[str]:
    reasons: list[str] = []
    binder_ptm = _number(metrics.get("vhh_chain_ptm"))
    binder_plddt = _number(metrics.get("vhh_mean_plddt"))
    specificity = _number(metrics.get("target_contact_specificity"))
    target_residues = int(metrics.get("best_target_contact_target_residue_count") or 0)
    binder_residues = int(metrics.get("best_target_contact_vhh_residue_count") or 0)
    if has_clash:
        reasons.append("AF3 标记显著原子碰撞")
    if binder_ptm is not None and binder_ptm < FIXED75_MIN_VHH_CHAIN_PTM:
        reasons.append(f"VHH chain pTM 低于 {FIXED75_MIN_VHH_CHAIN_PTM:.2f}")
    if binder_plddt is not None and binder_plddt < FIXED75_MIN_VHH_MEAN_PLDDT:
        reasons.append(f"VHH 平均 pLDDT 低于 {FIXED75_MIN_VHH_MEAN_PLDDT:.0f}")
    if specificity is None or specificity < FIXED75_MIN_TARGET_CONTACT_SPECIFICITY:
        reasons.append(
            f"目标区接触特异性低于 {FIXED75_MIN_TARGET_CONTACT_SPECIFICITY:.2f}"
        )
    if target_residues < FIXED75_MIN_TARGET_CONTACT_RESIDUES:
        reasons.append("目标区独立接触残基少于 3 个")
    if binder_residues < FIXED75_MIN_VHH_CONTACT_RESIDUES:
        reasons.append("VHH 独立接触残基少于 3 个")
    return reasons


def _fixed75_copy_coordinates(
    structure: gemmi.Structure,
    *,
    chain_id: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(structure) == 0:
        raise ValueError("结构中没有模型")
    chain = structure[0].find_chain(chain_id)
    if chain is None:
        raise ValueError(f"结构缺少链 {chain_id}")
    copies: list[np.ndarray] = []
    for start, end in FIXED75_VHH_SCORING_PROFILE.target_segments:
        coordinates: list[tuple[float, float, float]] = []
        for residue in chain:
            residue_number = residue.seqid.num
            if residue_number is None or not start <= residue_number <= end:
                continue
            atom = residue.find_atom("CA", "*")
            if atom is not None:
                coordinates.append((atom.pos.x, atom.pos.y, atom.pos.z))
        if len(coordinates) != 75:
            raise ValueError(f"链 {chain_id} 的 {start}-{end} 区域没有 75 个 Cα")
        copies.append(np.asarray(coordinates, dtype=np.float64))
    return copies[0], copies[1], copies[2]


def _superpose(
    fixed: np.ndarray,
    moving: np.ndarray,
) -> tuple[float, np.ndarray, np.ndarray]:
    if fixed.shape != moving.shape or fixed.ndim != 2 or fixed.shape[1] != 3:
        raise ValueError("底座坐标维度不一致")
    fixed_centroid = fixed.mean(axis=0)
    moving_centroid = moving.mean(axis=0)
    fixed_centered = fixed - fixed_centroid
    moving_centered = moving - moving_centroid
    covariance = moving_centered.T @ fixed_centered
    left, _singular_values, right = np.linalg.svd(covariance)
    rotation = left @ right
    if np.linalg.det(rotation) < 0:
        left[:, -1] *= -1
        rotation = left @ right
    translation = fixed_centroid - moving_centroid @ rotation
    transformed = moving @ rotation + translation
    rmsd = float(np.sqrt(np.mean(np.sum((transformed - fixed) ** 2, axis=1))))
    return rmsd, rotation, translation


def _centroid_distances(copies: tuple[np.ndarray, ...]) -> tuple[float, float, float]:
    centroids = tuple(array.mean(axis=0) for array in copies)
    return (
        float(np.linalg.norm(centroids[0] - centroids[1])),
        float(np.linalg.norm(centroids[0] - centroids[2])),
        float(np.linalg.norm(centroids[1] - centroids[2])),
    )


def _unavailable(profile: Af3ScoringProfile, message: str) -> dict[str, Any]:
    return {
        "scoring_profile": profile.profile_id,
        "scoring_status": "not_available",
        "scoring_message": message,
        "local_interface_score": None,
        "confidence_tier": "not_available",
        "review_tier": "not_available",
    }


def _unique_in_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _indices_for_residue_range(
    indices: dict[int, list[int]], start: int, end: int
) -> list[int]:
    return [index for residue in range(start, end + 1) for index in indices.get(residue, ())]


def _matrix_values(matrix: Any, rows: list[int], columns: list[int]) -> list[float]:
    if not isinstance(matrix, list):
        return []
    values: list[float] = []
    for row_index in rows:
        try:
            row = matrix[row_index]
        except (IndexError, TypeError):
            continue
        if not isinstance(row, list):
            continue
        for column_index in columns:
            try:
                value = _number(row[column_index])
            except (IndexError, TypeError):
                value = None
            if value is not None:
                values.append(value)
    return values


def _square_matrix_error(
    matrix: Any,
    size: int,
    *,
    label: str,
    minimum: float | None = None,
    maximum: float | None = None,
) -> str:
    if not isinstance(matrix, list) or len(matrix) != size:
        return f"{label} 矩阵维度必须为 {size}×{size}"
    for row in matrix:
        if not isinstance(row, list) or len(row) != size:
            return f"{label} 矩阵维度必须为 {size}×{size}"
        for raw_value in row:
            value = _number(raw_value)
            if value is None:
                return f"{label} 矩阵包含无效数值"
            if minimum is not None and value < minimum:
                return f"{label} 矩阵包含越界数值"
            if maximum is not None and value > maximum:
                return f"{label} 矩阵包含越界数值"
    return ""


def _contact_residue_sets(
    matrix: Any,
    binder_indices: list[int],
    target_indices: list[int],
    residue_ids: list[int],
    *,
    threshold: float,
) -> tuple[set[int], set[int]]:
    binder_residues: set[int] = set()
    target_residues: set[int] = set()
    for binder_index in binder_indices:
        for target_index in target_indices:
            value = _matrix_number(matrix, binder_index, target_index)
            if value is None or value < threshold:
                continue
            binder_residues.add(residue_ids[binder_index])
            target_residues.add(residue_ids[target_index])
    return binder_residues, target_residues


def _bidirectional_values(matrix: Any, left: list[int], right: list[int]) -> list[float]:
    return _matrix_values(matrix, left, right) + _matrix_values(matrix, right, left)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _list_number(values: Any, index: int) -> float | None:
    try:
        return _number(values[index])
    except (IndexError, TypeError):
        return None


def _matrix_number(values: Any, row: int, column: int) -> float | None:
    try:
        return _number(values[row][column])
    except (IndexError, TypeError):
        return None


def _unit_interval(value: float | None) -> bool:
    return value is not None and 0.0 <= value <= 1.0


def _boolean_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    parsed = _number(value)
    if parsed == 0.0:
        return False
    if parsed == 1.0:
        return True
    return None


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile / 100.0
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _top_mean(values: list[float], count: int) -> float | None:
    if not values:
        return None
    selected = heapq.nlargest(min(max(1, count), len(values)), values)
    return statistics.fmean(selected)


def _local_pae_confidence(pae_p10: Any) -> float | None:
    value = _number(pae_p10)
    return None if value is None else max(0.0, min(1.0, 1.0 - value / 30.0))


def _validated_mean_chain_plddt(
    confidence: dict[str, Any], chain_id: str
) -> float | None:
    atom_chain_ids = confidence.get("atom_chain_ids")
    atom_plddts = confidence.get("atom_plddts")
    if (
        not isinstance(atom_chain_ids, list)
        or not isinstance(atom_plddts, list)
        or not atom_chain_ids
        or len(atom_chain_ids) != len(atom_plddts)
    ):
        return None
    values: list[float] = []
    for current_chain, raw in zip(atom_chain_ids, atom_plddts, strict=True):
        parsed = _number(raw)
        if parsed is None or not 0.0 <= parsed <= 100.0:
            return None
        if str(current_chain) == chain_id:
            values.append(parsed)
    return statistics.fmean(values) if values else None
