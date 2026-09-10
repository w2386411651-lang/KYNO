# ruff: noqa: E501

from __future__ import annotations

import csv
import html
import importlib.util
import json
import math
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .af3_importer import AF3PoseRecord, _matrix_value, discover_af3_poses
from .backends.biopython_backend import BiopythonValidationBackend
from .backends.gemmi_backend import ChainRecord, GemmiBackend, ResidueRef
from .excel_reports import write_horizontal_contact_workbooks, xlsxwriter_version
from .models import Candidate
from .numbering import AnarciiBackend
from .optional_backends import FreeSASABackend
from .priority_packages import write_priority_review_packages

ProgressCallback = Callable[[int, int, str, float], None]
NOT_AVAILABLE = "not_available"
DEFAULT_CONTACT_TIERS = (4.0, 4.5, 5.0)


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _read_summary(record: AF3PoseRecord) -> dict[str, Any]:
    if not record.summary_path:
        return {}
    try:
        value = json.loads(Path(record.summary_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _identify_chains(
    records: list[ChainRecord],
    target_sequence: str,
    *,
    minimum_identity: float = 0.90,
    minimum_full_length_coverage: float = 0.80,
    minimum_observed_coverage: float = 0.90,
    minimum_matched_residues: int = 20,
) -> tuple[ChainRecord, ChainRecord, ChainRecord, str]:
    if len(records) < 3:
        raise ValueError(f"三链Fab模式至少需要3条蛋白质链，实际为{len(records)}条")
    ranked: list[tuple[float, float, float, int, ChainRecord]] = []
    for record in records:
        alignment = BiopythonValidationBackend.align_sequences(target_sequence, record.sequence)
        observed_coverage = len(alignment.pairs) / len(record.sequence) if record.sequence else 0.0
        ranked.append(
            (
                alignment.identity,
                max(alignment.coverage, observed_coverage),
                alignment.coverage,
                len(alignment.pairs),
                record,
            )
        )
    identity, _best_coverage, full_coverage, matched, target = max(
        ranked, key=lambda item: item[:4]
    )
    observed_coverage = matched / len(target.sequence) if target.sequence else 0.0
    full_length_supported = full_coverage >= minimum_full_length_coverage
    truncated_supported = (
        observed_coverage >= minimum_observed_coverage and matched >= minimum_matched_residues
    )
    if identity < minimum_identity or not (full_length_supported or truncated_supported):
        raise ValueError(
            "未找到与配置靶序列相符的结构链"
            f"（最佳identity={identity:.3f}, 全长coverage={full_coverage:.3f}, "
            f"结构片段coverage={observed_coverage:.3f}, 匹配残基={matched}）"
        )
    partners = [record for record in records if record.auth_chain != target.auth_chain]
    if len(partners) != 2:
        raise ValueError(
            f"三链Fab模式要求靶链之外恰好有重链和轻链两条蛋白链，实际检测到{len(partners)}条"
        )
    by_name = {record.auth_chain: record for record in partners}
    if "B" in by_name and "C" in by_name:
        return target, by_name["B"], by_name["C"], "af3_input_order_B_heavy_C_light"
    return target, partners[0], partners[1], "structure_chain_order_heavy_then_light"


def _target_residue_mapping(
    target_sequence: str, target: ChainRecord
) -> tuple[dict[ResidueRef, int], str]:
    alignment = BiopythonValidationBackend.align_sequences(target_sequence, target.sequence)
    observed_to_target = {observed: reference + 1 for reference, observed in alignment.pairs}
    index_by_ref = {residue: index for index, residue in enumerate(target.residues)}
    mapping = {
        residue: observed_to_target[index]
        for residue, index in index_by_ref.items()
        if index in observed_to_target
    }
    exact_starts: list[int] = []
    start = target_sequence.find(target.sequence)
    while start >= 0:
        exact_starts.append(start)
        start = target_sequence.find(target.sequence, start + 1)
    if len(exact_starts) > 1:
        status = "ambiguous_repeated_subsequence"
    elif len(mapping) != len(target.residues):
        status = "sequence_alignment_with_missing_or_variant_residues"
    else:
        status = "unique_sequence_alignment"
    return mapping, status


def _target_positions(mapping: dict[ResidueRef, int], residues: frozenset[ResidueRef]) -> set[int]:
    return {mapping[residue] for residue in residues if residue in mapping}


def _structure_residue_ids(residues: frozenset[ResidueRef]) -> set[str]:
    return {residue.auth_label for residue in residues}


def _pymol_residue_numbers(residues: frozenset[ResidueRef]) -> set[str]:
    return {f"{residue.auth_number}{residue.insertion_code}" for residue in residues}


def _contact_tiers(settings: dict[str, Any], default_cutoff: float) -> tuple[float, ...]:
    configured = settings.get("contact_distance_tiers_angstrom", DEFAULT_CONTACT_TIERS)
    if not isinstance(configured, list):
        configured = list(DEFAULT_CONTACT_TIERS)
    values: set[float] = set()
    for raw_value in configured:
        try:
            value = round(float(raw_value), 3)
        except (TypeError, ValueError):
            continue
        if value > 0:
            values.add(value)
    values.add(round(default_cutoff, 3))
    return tuple(sorted(values))


def _tier_label(cutoff: float) -> str:
    return f"{cutoff:.1f}".replace(".", "_") + "A"


def _contact_mapping_rows(
    record: AF3PoseRecord,
    target: ChainRecord,
    heavy: ChainRecord,
    light: ChainRecord,
    cutoff: float,
    target_mapping: dict[ResidueRef, int],
    target_heavy: Any,
    target_light: Any,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    residues = target_heavy.left_residues | target_light.left_residues
    for residue in sorted(residues):
        heavy_contact = residue in target_heavy.left_residues
        light_contact = residue in target_light.left_residues
        partner = (
            "heavy_and_light"
            if heavy_contact and light_contact
            else ("heavy" if heavy_contact else "light")
        )
        rows.append(
            {
                "candidate_id": record.candidate_id,
                "seed": record.seed,
                "sample": record.sample,
                "contact_threshold_angstrom": cutoff,
                "target_chain": target.auth_chain,
                "target_structure_residue_id": residue.auth_label,
                "target_structure_residue_name": residue.residue_name,
                "target_structure_amino_acid": residue.amino_acid,
                "target_full_length_position": target_mapping.get(residue, NOT_AVAILABLE),
                "contacted_by": partner,
                "heavy_chain": heavy.auth_chain,
                "light_chain": light.auth_chain,
            }
        )
    return rows


def _contact_review_row(
    record: AF3PoseRecord,
    target: ChainRecord,
    heavy: ChainRecord,
    light: ChainRecord,
    cutoff: float,
    target_mapping: dict[ResidueRef, int],
    target_heavy: Any,
    target_light: Any,
) -> dict[str, Any]:
    residues = sorted(target_heavy.left_residues | target_light.left_residues)

    def structure_number(residue: ResidueRef) -> str:
        return f"{residue.auth_number}{residue.insertion_code}"

    def partner_label(residue: ResidueRef) -> str:
        in_heavy = residue in target_heavy.left_residues
        in_light = residue in target_light.left_residues
        if in_heavy and in_light:
            return "重链+轻链"
        return "重链" if in_heavy else "轻链"

    structure_one = [f"{structure_number(residue)}:{residue.amino_acid}" for residue in residues]
    structure_three = [
        f"{structure_number(residue)}:{residue.residue_name}" for residue in residues
    ]
    full_one = [
        f"{target_mapping.get(residue, NOT_AVAILABLE)}:{residue.amino_acid}" for residue in residues
    ]
    full_three = [
        f"{target_mapping.get(residue, NOT_AVAILABLE)}:{residue.residue_name}"
        for residue in residues
    ]
    correspondence = [
        f"{structure_number(residue)}:{residue.amino_acid}→"
        f"{target_mapping.get(residue, NOT_AVAILABLE)}:{residue.amino_acid}"
        for residue in residues
    ]
    partner_details = [
        f"{structure_number(residue)}:{residue.amino_acid}({partner_label(residue)})"
        for residue in residues
    ]
    return {
        "候选名称": record.candidate_id,
        "原始模型文件": Path(record.model_path).name,
        "seed": record.seed,
        "sample": record.sample,
        "距离阈值_A": cutoff,
        "接触残基数": len(residues),
        "靶链": target.auth_chain,
        "重链": heavy.auth_chain,
        "轻链": light.auth_chain,
        "结构编号_单字母": "; ".join(structure_one),
        "结构编号_三字母": "; ".join(structure_three),
        "原始全长编号_单字母": "; ".join(full_one),
        "原始全长编号_三字母": "; ".join(full_three),
        "结构到全长编号对应": "; ".join(correspondence),
        "由哪条抗体链接触": "; ".join(partner_details),
    }


def _chain_contact_positions(chain: ChainRecord, residues: frozenset[ResidueRef]) -> set[int]:
    index_by_ref = {residue: index + 1 for index, residue in enumerate(chain.residues)}
    return {index_by_ref[residue] for residue in residues if residue in index_by_ref}


def _cdr_metrics(
    candidate_id: str,
    heavy: ChainRecord,
    light: ChainRecord,
    heavy_contacts: frozenset[ResidueRef],
    light_contacts: frozenset[ResidueRef],
) -> dict[str, Any]:
    empty = {
        "cdr_status": NOT_AVAILABLE,
        "heavy_chain_type": NOT_AVAILABLE,
        "light_chain_type": NOT_AVAILABLE,
        "cdr1_contact_count": NOT_AVAILABLE,
        "cdr2_contact_count": NOT_AVAILABLE,
        "cdr3_contact_count": NOT_AVAILABLE,
        "total_cdr_contact_fraction": NOT_AVAILABLE,
        "framework_contact_fraction": NOT_AVAILABLE,
    }
    if importlib.util.find_spec("anarcii") is None:
        return empty
    try:
        backend = AnarciiBackend()
        numbered = []
        for suffix, chain in (("H", heavy), ("L", light)):
            candidate = Candidate(f"{candidate_id}_{suffix}", chain.sequence, "", 0)
            numbered.append(backend.number(candidate, "imgt"))
        heavy_numbering, light_numbering = numbered
        if heavy_numbering.status != "numbered" or light_numbering.status != "numbered":
            return empty
        if heavy_numbering.chain_type != "H" or light_numbering.chain_type not in {"K", "L"}:
            return empty
        contacted = {
            "H": _chain_contact_positions(heavy, heavy_contacts),
            "L": _chain_contact_positions(light, light_contacts),
        }
        counts = {"CDR1": 0, "CDR2": 0, "CDR3": 0}
        cdr_total = 0
        framework_total = 0
        for label, result in (("H", heavy_numbering), ("L", light_numbering)):
            for position in contacted[label]:
                region = next(
                    (
                        name
                        for name, (start, end) in result.regions.items()
                        if start <= position <= end
                    ),
                    "",
                )
                if region in counts:
                    counts[region] += 1
                    cdr_total += 1
                elif region.startswith("FR"):
                    framework_total += 1
        denominator = cdr_total + framework_total
        return {
            "cdr_status": "available",
            "heavy_chain_type": heavy_numbering.chain_type,
            "light_chain_type": light_numbering.chain_type,
            "cdr1_contact_count": counts["CDR1"],
            "cdr2_contact_count": counts["CDR2"],
            "cdr3_contact_count": counts["CDR3"],
            "total_cdr_contact_fraction": cdr_total / denominator if denominator else None,
            "framework_contact_fraction": (framework_total / denominator if denominator else None),
        }
    except Exception:
        return empty


def _pairwise_jaccard(values: list[set[int]]) -> float | None:
    scores: list[float] = []
    for left_index, left in enumerate(values):
        for right in values[left_index + 1 :]:
            union = left | right
            scores.append(len(left & right) / len(union) if union else 1.0)
    return sum(scores) / len(scores) if scores else None


def _pose_grade(
    row: dict[str, Any], *, high_iptm: float = 0.65, possible_iptm: float = 0.45
) -> str:
    if row.get("analysis_status") != "success":
        return "F5_invalid_or_failed"
    pair_iptm = row.get("fab_interface_iptm")
    contacts = int(row.get("target_contact_residue_count") or 0)
    has_clash = row.get("has_clash") is True
    if isinstance(pair_iptm, float) and pair_iptm >= high_iptm and contacts >= 5 and not has_clash:
        return "F1_high_confidence_fab_interface"
    if isinstance(pair_iptm, float) and pair_iptm >= possible_iptm and contacts >= 3:
        return "F2_possible_fab_interface"
    if contacts > 0:
        return "F3_weak_or_one_sided_interface"
    return "F4_uncertain"


def _candidate_grade(
    rows: list[dict[str, Any]], minimum_high_confidence_poses: int = 2
) -> tuple[str, str]:
    successes = [row for row in rows if row.get("analysis_status") == "success"]
    if not successes:
        return "F5_invalid_or_failed", "所有结构姿势均未能完成三链分析。"
    grades = [str(row["pose_grade"]) for row in successes]
    high = grades.count("F1_high_confidence_fab_interface")
    possible = grades.count("F2_possible_fab_interface")
    if high >= min(minimum_high_confidence_poses, len(successes)):
        return (
            "F1_high_confidence_fab_interface",
            f"{high}个姿势重复支持较高置信度的靶蛋白-Fab界面。",
        )
    if high or possible:
        return (
            "F2_possible_fab_interface",
            f"{high + possible}个姿势支持可能的靶蛋白-Fab界面，但重复性或置信度不足。",
        )
    if any(grade == "F3_weak_or_one_sided_interface" for grade in grades):
        return "F3_weak_or_one_sided_interface", "检测到接触，但界面较弱或主要由单条抗体链贡献。"
    return "F4_uncertain", "界面置信度或有效接触不足，当前结构位置不可稳定解释。"


def _pml(
    model_path: Path,
    output_path: Path,
    target_chain: str,
    heavy_chain: str,
    light_chain: str,
    target_structure_positions: set[str],
) -> None:
    selections = "+".join(sorted(target_structure_positions)) or "none"
    content = f'''reinitialize
load "{model_path.as_posix()}", fab_complex
hide everything, all
remove solvent
select target_chain, fab_complex and chain {target_chain} and polymer.protein
select antibody_heavy, fab_complex and chain {heavy_chain} and polymer.protein
select antibody_light, fab_complex and chain {light_chain} and polymer.protein
select target_interface, target_chain and resi {selections}
show cartoon, target_chain or antibody_heavy or antibody_light
color gray70, target_chain
color magenta, antibody_heavy
color violet, antibody_light
show sticks, target_interface
color orange, target_interface
label target_interface and name CA, "%s%s" % (resn, resi)
set label_color, yellow, target_interface
set label_size, 14, target_interface
set cartoon_transparency, 0.10, target_chain
orient target_interface
zoom target_interface, 12
'''
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")


def _report(
    rows: list[dict[str, Any]],
    output_path: Path,
    contact_distance: float,
    contact_tiers: tuple[float, ...],
) -> None:
    table_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['candidate_id']))}</td>"
        f"<td>{html.escape(str(row['classification']))}</td>"
        f"<td>{row['pose_count']}</td><td>{row['successful_pose_count']}</td>"
        f"<td>{html.escape(str(row['best_fab_interface_iptm']))}</td>"
        f"<td>{html.escape(str(row['best_target_contact_residue_count']))}</td>"
        f'<td class="contacts">{html.escape(str(row["representative_structure_contact_residues"]))}</td>'
        f'<td class="contacts">{html.escape(str(row["representative_full_length_contact_residues"]))}</td>'
        f"<td>{html.escape(str(row['pose_interface_consistency']))}</td>"
        f"<td>{html.escape(str(row['chinese_conclusion']))}</td></tr>"
        for row in rows
    )
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>靶蛋白＋Fab三链分析报告</title>
<style>body{{font:15px/1.55 "Microsoft YaHei",sans-serif;background:#f5f7fb;color:#172033;margin:0}}
main{{max-width:1200px;margin:30px auto;padding:0 22px}}.notice{{background:#fff7ed;border-left:4px solid #f97316;padding:13px 16px;margin:16px 0}}
table{{width:100%;border-collapse:collapse;background:white}}th,td{{padding:10px;border:1px solid #dbe3ee;text-align:left;vertical-align:top}}th{{background:#eef3f8}}.contacts{{min-width:190px;font-family:Consolas,monospace;font-size:13px}}</style></head><body><main>
<h1>自定义靶蛋白＋抗体重链＋轻链分析</h1>
<div class="notice">F1–F4 只表示预测结构对界面的支持程度，不等于实验结合、亲和力或药效。</div>
<p>重原子接触阈值：{contact_distance:g} Å；同时输出 {", ".join(f"{value:g}" for value in contact_tiers)} Å 接触残基。未运行的可选指标显示 not_available。</p>
<table><thead><tr><th>候选</th><th>分类</th><th>姿势数</th><th>成功</th><th>最佳界面ipTM</th><th>最大靶残基数</th><th>代表模型：结构编号接触残基</th><th>代表模型：全长编号接触残基</th><th>姿势一致性</th><th>中文结论</th></tr></thead><tbody>{table_rows}</tbody></table>
</main></body></html>"""
    output_path.write_text(document, encoding="utf-8")


def _contact_only_summaries(
    pose_rows: list[dict[str, Any]], output_dir: Path
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in pose_rows:
        groups[str(row.get("candidate_id") or "UNMAPPED")].append(row)
    summaries: list[dict[str, Any]] = []
    for candidate_id, rows in sorted(groups.items()):
        successes = [row for row in rows if row.get("analysis_status") == "success"]
        representative = max(
            successes,
            key=lambda row: int(row.get("target_contact_residue_count") or 0),
            default=rows[0],
        )
        summaries.append(
            {
                "candidate_id": candidate_id,
                "classification": "DISTANCE_ONLY_not_graded",
                "pose_count": len(rows),
                "successful_pose_count": len(successes),
                "failed_pose_count": len(rows) - len(successes),
                "best_target_contact_residue_count": max(
                    (int(row.get("target_contact_residue_count") or 0) for row in successes),
                    default=0,
                ),
                "representative_model": Path(str(representative.get("model_path", ""))).name,
                "representative_structure_contact_residues": representative.get(
                    "target_contact_structure_residue_labels", NOT_AVAILABLE
                ),
                "representative_full_length_contact_residues": representative.get(
                    "target_contact_full_length_residue_labels", NOT_AVAILABLE
                ),
                "chinese_conclusion": "仅完成重原子距离与接触氨基酸测试，未进行置信度或等级评分。",
                "manual_review_pymol": str(output_dir / "pymol" / f"{candidate_id}.pml"),
                "aligned_structure_path": str(representative.get("model_path", "")),
            }
        )
    return summaries


def _contact_only_report(
    summaries: list[dict[str, Any]],
    output_path: Path,
    contact_distance: float,
    completed: int,
    total: int,
) -> None:
    table_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['candidate_id']))}</td>"
        f"<td>{row['pose_count']}</td>"
        f"<td>{row['successful_pose_count']}</td>"
        f"<td>{html.escape(str(row['best_target_contact_residue_count']))}</td>"
        f"<td>{html.escape(str(row['representative_structure_contact_residues']))}</td>"
        f"<td>{html.escape(str(row['representative_full_length_contact_residues']))}</td>"
        f"<td>{html.escape(str(row['representative_model']))}</td></tr>"
        for row in summaries
    )
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>接触距离快速测试</title>
<style>body{{font:15px/1.55 "Microsoft YaHei",sans-serif;background:#f5f7fb;color:#172033;margin:0}}main{{max-width:1200px;margin:30px auto;padding:0 22px}}.notice{{background:#eff6ff;border-left:4px solid #2563eb;padding:13px 16px;margin:16px 0}}table{{width:100%;border-collapse:collapse;background:white}}th,td{{padding:10px;border:1px solid #dbe3ee;text-align:left;vertical-align:top}}th{{background:#eef3f8}}</style></head><body><main>
<h1>接触距离与氨基酸快速测试</h1>
<div class="notice">已处理 {completed}/{total} 个模型。当前重原子距离阈值为 {contact_distance:g} Å。本模式只计算靶蛋白与抗体重链、轻链的几何接触，不运行ANARCII、FreeSASA、置信度评分或候选分级；接触不等于实验证实结合。</div>
<p>适合人工核对的横向结果见 <code>接触氨基酸_人工核对.csv</code>；另外生成 <code>接触氨基酸横向表_PyMOL结构编号.xlsx</code> 和 <code>接触氨基酸横向表_原始全长编号.xlsx</code>，每个距离阈值单独一个工作表。逐残基对应表见 <code>target_contact_residue_mapping.csv</code>，模型是否成功见 <code>距离测试状态.csv</code>。</p>
<table><thead><tr><th>候选</th><th>模型数</th><th>成功</th><th>最多接触残基数</th><th>结构编号接触残基</th><th>全长编号接触残基</th><th>代表模型</th></tr></thead><tbody>{table_rows}</tbody></table>
</main></body></html>"""
    output_path.write_text(document, encoding="utf-8")


def _write_contact_only_outputs(
    output_dir: Path,
    pose_rows: list[dict[str, Any]],
    contact_mapping_rows: list[dict[str, Any]],
    contact_review_rows: list[dict[str, Any]],
    contact_distance: float,
    total: int,
) -> list[dict[str, Any]]:
    pose_fields = sorted({key for row in pose_rows for key in row}) or ["candidate_id"]
    _write_csv(output_dir / "距离测试状态.csv", pose_rows, pose_fields)
    _write_csv(
        output_dir / "target_contact_residue_mapping.csv",
        contact_mapping_rows,
        [
            "candidate_id",
            "seed",
            "sample",
            "contact_threshold_angstrom",
            "target_chain",
            "target_structure_residue_id",
            "target_structure_residue_name",
            "target_structure_amino_acid",
            "target_full_length_position",
            "contacted_by",
            "heavy_chain",
            "light_chain",
        ],
    )
    review_fields = list(contact_review_rows[0]) if contact_review_rows else ["候选名称"]
    _write_csv(
        output_dir / "接触氨基酸_人工核对.csv",
        contact_review_rows,
        review_fields,
    )
    write_horizontal_contact_workbooks(output_dir, contact_review_rows)
    summaries = _contact_only_summaries(pose_rows, output_dir)
    summary_fields = list(summaries[0]) if summaries else ["candidate_id"]
    _write_csv(output_dir / "candidate_summary.csv", summaries, summary_fields)
    _contact_only_report(
        summaries,
        output_dir / "report.html",
        contact_distance,
        len(pose_rows),
        total,
    )
    return summaries


def analyse_fab_contacts_only(
    af3_results: Path,
    candidate_manifest: Path,
    target_sequence: str,
    output_dir: Path,
    *,
    settings: dict[str, Any] | None = None,
    pose_records: list[AF3PoseRecord] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Quickly report target-heavy/light contacts without optional or scoring work."""
    output_dir.mkdir(parents=True, exist_ok=True)
    settings = settings or {}
    structure_settings = settings.get("structure", {})
    target_settings = settings.get("target", {})
    contact_distance = float(structure_settings.get("contact_distance_angstrom", 4.5))
    contact_tiers = _contact_tiers(structure_settings, contact_distance)
    if pose_records is None:
        pose_records = discover_af3_poses(af3_results, candidate_manifest)
    pose_rows: list[dict[str, Any]] = []
    contact_mapping_rows: list[dict[str, Any]] = []
    contact_review_rows: list[dict[str, Any]] = []
    started = time.monotonic()

    for index, record in enumerate(pose_records, 1):
        row: dict[str, Any] = {
            **record.safe_dict(),
            "analysis_mode": "fab_contacts_only",
            "analysis_status": "failed",
            "analysis_message": "",
            "contact_distance_angstrom": contact_distance,
        }
        try:
            if record.import_status != "imported":
                raise ValueError(record.import_message or "候选ID映射失败")
            structure = GemmiBackend.read(Path(record.model_path))
            target, heavy, light, mapping_method = _identify_chains(
                GemmiBackend.chain_records(structure),
                target_sequence,
                minimum_identity=float(target_settings.get("minimum_sequence_identity", 0.90)),
                minimum_full_length_coverage=float(
                    target_settings.get("minimum_sequence_coverage", 0.80)
                ),
                minimum_observed_coverage=float(
                    target_settings.get("minimum_observed_sequence_coverage", 0.90)
                ),
                minimum_matched_residues=int(
                    target_settings.get("minimum_mapping_matched_residues", 20)
                ),
            )
            target_mapping, mapping_status = _target_residue_mapping(target_sequence, target)
            contacts_by_tier = {
                cutoff: (
                    GemmiBackend.contacts(structure, target.auth_chain, heavy.auth_chain, cutoff),
                    GemmiBackend.contacts(structure, target.auth_chain, light.auth_chain, cutoff),
                )
                for cutoff in contact_tiers
            }
            target_heavy, target_light = contacts_by_tier[round(contact_distance, 3)]
            default_residues = target_heavy.left_residues | target_light.left_residues
            default_review = _contact_review_row(
                record,
                target,
                heavy,
                light,
                contact_distance,
                target_mapping,
                target_heavy,
                target_light,
            )
            for cutoff, (tier_heavy, tier_light) in contacts_by_tier.items():
                contact_mapping_rows.extend(
                    _contact_mapping_rows(
                        record,
                        target,
                        heavy,
                        light,
                        cutoff,
                        target_mapping,
                        tier_heavy,
                        tier_light,
                    )
                )
                contact_review_rows.append(
                    _contact_review_row(
                        record,
                        target,
                        heavy,
                        light,
                        cutoff,
                        target_mapping,
                        tier_heavy,
                        tier_light,
                    )
                )
            row.update(
                {
                    "analysis_status": "success",
                    "chain_mapping_method": mapping_method,
                    "target_chain": target.auth_chain,
                    "heavy_chain": heavy.auth_chain,
                    "light_chain": light.auth_chain,
                    "target_contact_residue_count": len(default_residues),
                    "target_contact_structure_residue_labels": default_review["结构编号_单字母"],
                    "target_contact_full_length_residue_labels": default_review[
                        "原始全长编号_单字母"
                    ],
                    "target_contact_structure_to_full_length": default_review["结构到全长编号对应"],
                    "target_full_length_mapping_status": mapping_status,
                    "heavy_contact_residue_count": len(target_heavy.right_residues),
                    "light_contact_residue_count": len(target_light.right_residues),
                    "target_heavy_atom_pair_count": target_heavy.atom_pair_count,
                    "target_light_atom_pair_count": target_light.atom_pair_count,
                    "minimum_target_heavy_distance": target_heavy.minimum_distance,
                    "minimum_target_light_distance": target_light.minimum_distance,
                    "pymol_script_path": str(output_dir / "pymol" / f"{record.candidate_id}.pml"),
                }
            )
            _pml(
                Path(record.model_path),
                output_dir / "pymol" / f"{record.candidate_id}.pml",
                target.auth_chain,
                heavy.auth_chain,
                light.auth_chain,
                _pymol_residue_numbers(default_residues),
            )
        except Exception as exc:
            row["analysis_message"] = f"{type(exc).__name__}: {exc}"
        pose_rows.append(row)

        # Persist after every model so users can inspect partial results immediately.
        _write_contact_only_outputs(
            output_dir,
            pose_rows,
            contact_mapping_rows,
            contact_review_rows,
            contact_distance,
            len(pose_records),
        )
        if progress_callback is not None:
            elapsed = time.monotonic() - started
            eta = elapsed / index * (len(pose_records) - index)
            progress_callback(index, len(pose_records), record.candidate_id or "UNMAPPED", eta)

    summaries = _contact_only_summaries(pose_rows, output_dir)
    tool_status = {
        "analysis_mode": "fab_contacts_only",
        "Gemmi": "available",
        "Biopython": "available",
        "XlsxWriter": xlsxwriter_version(),
        "ANARCII": "not_run_contact_only_mode",
        "FreeSASA": "not_run_contact_only_mode",
        "confidence_scoring": "not_run_contact_only_mode",
        "candidate_grading": "not_run_contact_only_mode",
        "contact_distance_angstrom": contact_distance,
        "contact_distance_tiers_angstrom": list(contact_tiers),
    }
    (output_dir / "tool_status.json").write_text(
        json.dumps(tool_status, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    successful = sum(row["analysis_status"] == "success" for row in pose_rows)
    return {
        "analysis_mode": "fab_contacts_only",
        "pose_count": len(pose_rows),
        "successful_pose_count": successful,
        "failed_pose_count": len(pose_rows) - successful,
        "candidate_count": len(summaries),
        "contact_distance_angstrom": contact_distance,
        "output_dir": str(output_dir),
    }


def analyse_fab_results(
    af3_results: Path,
    candidate_manifest: Path,
    target_sequence: str,
    output_dir: Path,
    *,
    run_freesasa: bool = False,
    settings: dict[str, Any] | None = None,
    pose_records: list[AF3PoseRecord] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Analyse existing AF3 target+heavy+light predictions without a reference epitope."""
    output_dir.mkdir(parents=True, exist_ok=True)
    settings = settings or {}
    structure_settings = settings.get("structure", {})
    confidence_settings = settings.get("confidence", {})
    consensus_settings = settings.get("consensus", {})
    contact_distance = float(structure_settings.get("contact_distance_angstrom", 4.5))
    contact_tiers = _contact_tiers(structure_settings, contact_distance)
    high_iptm = float(confidence_settings.get("high_interface_iptm", 0.65))
    possible_iptm = float(confidence_settings.get("possible_interface_iptm", 0.45))
    minimum_high_poses = int(consensus_settings.get("minimum_high_confidence_poses", 2))
    if pose_records is None:
        pose_records = discover_af3_poses(af3_results, candidate_manifest)
    pose_rows: list[dict[str, Any]] = []
    contact_mapping_rows: list[dict[str, Any]] = []
    contact_review_rows: list[dict[str, Any]] = []
    started = time.monotonic()
    for index, record in enumerate(pose_records, 1):
        row: dict[str, Any] = {
            **record.safe_dict(),
            "analysis_mode": "custom_target_fab",
            "analysis_status": "failed",
            "analysis_message": "",
        }
        try:
            if record.import_status != "imported":
                raise ValueError(record.import_message or "候选ID映射失败")
            structure = GemmiBackend.read(Path(record.model_path))
            target_settings = settings.get("target", {})
            target, heavy, light, mapping_method = _identify_chains(
                GemmiBackend.chain_records(structure),
                target_sequence,
                minimum_identity=float(target_settings.get("minimum_sequence_identity", 0.90)),
                minimum_full_length_coverage=float(
                    target_settings.get("minimum_sequence_coverage", 0.80)
                ),
                minimum_observed_coverage=float(
                    target_settings.get("minimum_observed_sequence_coverage", 0.90)
                ),
                minimum_matched_residues=int(
                    target_settings.get("minimum_mapping_matched_residues", 20)
                ),
            )
            target_mapping, mapping_status = _target_residue_mapping(target_sequence, target)
            contacts_by_tier = {
                cutoff: (
                    GemmiBackend.contacts(structure, target.auth_chain, heavy.auth_chain, cutoff),
                    GemmiBackend.contacts(structure, target.auth_chain, light.auth_chain, cutoff),
                )
                for cutoff in contact_tiers
            }
            target_heavy, target_light = contacts_by_tier[round(contact_distance, 3)]
            default_residues = target_heavy.left_residues | target_light.left_residues
            target_positions = _target_positions(target_mapping, default_residues)
            target_structure_ids = _structure_residue_ids(default_residues)
            target_structure_positions = _pymol_residue_numbers(default_residues)
            tier_metrics: dict[str, Any] = {}
            for cutoff, (tier_heavy, tier_light) in contacts_by_tier.items():
                tier_residues = tier_heavy.left_residues | tier_light.left_residues
                label = _tier_label(cutoff)
                tier_metrics.update(
                    {
                        f"target_contact_residue_count_within_{label}": len(tier_residues),
                        f"target_contact_full_length_positions_within_{label}": ";".join(
                            map(str, sorted(_target_positions(target_mapping, tier_residues)))
                        ),
                        f"target_contact_structure_residue_ids_within_{label}": ";".join(
                            sorted(_structure_residue_ids(tier_residues))
                        ),
                    }
                )
                contact_mapping_rows.extend(
                    _contact_mapping_rows(
                        record,
                        target,
                        heavy,
                        light,
                        cutoff,
                        target_mapping,
                        tier_heavy,
                        tier_light,
                    )
                )
                contact_review_rows.append(
                    _contact_review_row(
                        record,
                        target,
                        heavy,
                        light,
                        cutoff,
                        target_mapping,
                        tier_heavy,
                        tier_light,
                    )
                )
            default_review = _contact_review_row(
                record,
                target,
                heavy,
                light,
                contact_distance,
                target_mapping,
                target_heavy,
                target_light,
            )
            summary = _read_summary(record)
            chain_ids = record.chain_ids or tuple(
                item.auth_chain for item in GemmiBackend.chain_records(structure)
            )
            heavy_iptm = _matrix_value(
                summary.get("chain_pair_iptm"), chain_ids, target.auth_chain, heavy.auth_chain
            )
            light_iptm = _matrix_value(
                summary.get("chain_pair_iptm"), chain_ids, target.auth_chain, light.auth_chain
            )
            heavy_pae = _matrix_value(
                summary.get("chain_pair_pae_min"), chain_ids, target.auth_chain, heavy.auth_chain
            )
            light_pae = _matrix_value(
                summary.get("chain_pair_pae_min"), chain_ids, target.auth_chain, light.auth_chain
            )
            pair_values = [value for value in (heavy_iptm, light_iptm) if value is not None]
            sasa: Any = NOT_AVAILABLE
            if run_freesasa:
                sasa_result = FreeSASABackend.calculate_interface_groups(
                    structure,
                    {target.auth_chain},
                    {heavy.auth_chain, light.auth_chain},
                    output_dir,
                    f"{record.candidate_id}_{record.seed}_{record.sample}",
                )
                sasa = (
                    sasa_result.delta_sasa_total
                    if sasa_result.status == "success"
                    else NOT_AVAILABLE
                )
            row.update(
                {
                    "analysis_status": "success",
                    "chain_mapping_method": mapping_method,
                    "target_chain": target.auth_chain,
                    "heavy_chain": heavy.auth_chain,
                    "light_chain": light.auth_chain,
                    "target_heavy_iptm": heavy_iptm,
                    "target_light_iptm": light_iptm,
                    "fab_interface_iptm": max(pair_values) if pair_values else None,
                    "target_heavy_pae_min": heavy_pae,
                    "target_light_pae_min": light_pae,
                    "target_contact_residue_count": len(default_residues),
                    "target_contact_structure_residue_count": len(default_residues),
                    "target_contact_positions": ";".join(map(str, sorted(target_positions))),
                    "target_contact_full_length_positions": ";".join(
                        map(str, sorted(target_positions))
                    ),
                    "target_contact_structure_residue_ids": ";".join(sorted(target_structure_ids)),
                    "target_contact_structure_residue_labels": default_review["结构编号_单字母"],
                    "target_contact_full_length_residue_labels": default_review[
                        "原始全长编号_单字母"
                    ],
                    "target_contact_structure_to_full_length": default_review["结构到全长编号对应"],
                    "target_full_length_mapping_status": mapping_status,
                    "heavy_contact_residue_count": len(target_heavy.right_residues),
                    "light_contact_residue_count": len(target_light.right_residues),
                    "target_heavy_atom_pair_count": target_heavy.atom_pair_count,
                    "target_light_atom_pair_count": target_light.atom_pair_count,
                    "minimum_target_heavy_distance": target_heavy.minimum_distance,
                    "minimum_target_light_distance": target_light.minimum_distance,
                    "delta_sasa_total": sasa,
                    **tier_metrics,
                    **_cdr_metrics(
                        record.candidate_id,
                        heavy,
                        light,
                        target_heavy.right_residues,
                        target_light.right_residues,
                    ),
                }
            )
            row["pose_grade"] = _pose_grade(row, high_iptm=high_iptm, possible_iptm=possible_iptm)
            _pml(
                Path(record.model_path),
                output_dir / "pymol" / f"{record.candidate_id}.pml",
                target.auth_chain,
                heavy.auth_chain,
                light.auth_chain,
                target_structure_positions,
            )
        except Exception as exc:
            row["analysis_message"] = f"{type(exc).__name__}: {exc}"
            row["pose_grade"] = "F5_invalid_or_failed"
        pose_rows.append(row)
        if progress_callback is not None:
            elapsed = time.monotonic() - started
            eta = elapsed / index * (len(pose_records) - index)
            progress_callback(index, len(pose_records), record.candidate_id or "UNMAPPED", eta)

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in pose_rows:
        groups[str(row.get("candidate_id") or "UNMAPPED")].append(row)
    summaries: list[dict[str, Any]] = []
    for candidate_id, rows in sorted(groups.items()):
        successes = [row for row in rows if row["analysis_status"] == "success"]
        classification, conclusion = _candidate_grade(rows, minimum_high_poses)
        representative = max(
            successes,
            key=lambda row: (
                float(row.get("fab_interface_iptm") or -1.0),
                int(row.get("target_contact_residue_count") or 0),
            ),
            default=rows[0],
        )
        interface_sets = [
            {int(value) for value in str(row["target_contact_positions"]).split(";") if value}
            for row in successes
        ]
        iptms = [
            float(row["fab_interface_iptm"])
            for row in successes
            if isinstance(row.get("fab_interface_iptm"), (int, float))
            and not math.isnan(float(row["fab_interface_iptm"]))
        ]
        summaries.append(
            {
                "candidate_id": candidate_id,
                "classification": classification,
                "pose_count": len(rows),
                "successful_pose_count": len(successes),
                "failed_pose_count": len(rows) - len(successes),
                "target_supporting_pose_count": sum(
                    row.get("pose_grade")
                    in {
                        "F1_high_confidence_fab_interface",
                        "F2_possible_fab_interface",
                    }
                    for row in successes
                ),
                "representative_seed": representative.get("seed", ""),
                "representative_sample": representative.get("sample", ""),
                "best_fab_interface_iptm": max(iptms) if iptms else NOT_AVAILABLE,
                "best_target_contact_residue_count": max(
                    (int(row["target_contact_residue_count"]) for row in successes),
                    default=0,
                ),
                "representative_structure_contact_residues": representative.get(
                    "target_contact_structure_residue_labels", NOT_AVAILABLE
                ),
                "representative_full_length_contact_residues": representative.get(
                    "target_contact_full_length_residue_labels", NOT_AVAILABLE
                ),
                "pose_interface_consistency": _pairwise_jaccard(interface_sets)
                if len(interface_sets) > 1
                else NOT_AVAILABLE,
                "chinese_conclusion": conclusion,
                "manual_review_pymol": str(output_dir / "pymol" / f"{candidate_id}.pml"),
                "pymol_script_path": str(output_dir / "pymol" / f"{candidate_id}.pml"),
                "aligned_structure_path": str(representative.get("model_path", "")),
            }
        )

    review_locations = write_priority_review_packages(output_dir, summaries, pose_rows)
    for summary in summaries:
        summary["按等级查看文件夹"] = review_locations.get(
            str(summary.get("candidate_id", "")), "未收录（F4/F5默认不复制）"
        )
    pose_fields = sorted({key for row in pose_rows for key in row})
    summary_fields = list(summaries[0]) if summaries else ["candidate_id", "classification"]
    _write_csv(output_dir / "pose_results.csv", pose_rows, pose_fields)
    _write_csv(
        output_dir / "target_contact_residue_mapping.csv",
        contact_mapping_rows,
        [
            "candidate_id",
            "seed",
            "sample",
            "contact_threshold_angstrom",
            "target_chain",
            "target_structure_residue_id",
            "target_structure_residue_name",
            "target_structure_amino_acid",
            "target_full_length_position",
            "contacted_by",
            "heavy_chain",
            "light_chain",
        ],
    )
    review_fields = list(contact_review_rows[0]) if contact_review_rows else ["候选名称"]
    _write_csv(
        output_dir / "接触氨基酸_人工核对.csv",
        contact_review_rows,
        review_fields,
    )
    write_horizontal_contact_workbooks(output_dir, contact_review_rows)
    _write_csv(output_dir / "candidate_summary.csv", summaries, summary_fields)
    chinese_summaries = [
        {
            "候选编号": row["candidate_id"],
            "计算分级": row["classification"],
            "模型总数": row["pose_count"],
            "成功模型数": row["successful_pose_count"],
            "支持界面模型数": row["target_supporting_pose_count"],
            "最佳Fab界面ipTM": row["best_fab_interface_iptm"],
            "最多靶蛋白接触残基数": row["best_target_contact_residue_count"],
            "代表模型结构编号接触残基": row["representative_structure_contact_residues"],
            "代表模型全长编号接触残基": row["representative_full_length_contact_residues"],
            "多模型界面位置一致性": row["pose_interface_consistency"],
            "中文结论": row["chinese_conclusion"],
            "PyMOL复核脚本": row["pymol_script_path"],
        }
        for row in summaries
    ]
    chinese_fields = list(chinese_summaries[0]) if chinese_summaries else ["候选编号"]
    _write_csv(output_dir / "候选汇总_中文.csv", chinese_summaries, chinese_fields)
    scoring_rules = [
        {
            "分级": "F1_high_confidence_fab_interface",
            "程序判定细则": (
                f"至少{minimum_high_poses}个模型同时满足：最佳靶-Fab chain-pair ipTM≥"
                f"{high_iptm:g}、靶蛋白接触残基≥5、AF3未报告clash"
            ),
            "可解释为": "多个预测模型重复支持较高置信度的几何界面",
            "不可解释为": "已经实验证实结合、亲和力或药效",
        },
        {
            "分级": "F2_possible_fab_interface",
            "程序判定细则": (
                f"至少一个模型达到F1；或chain-pair ipTM≥{possible_iptm:g}且靶蛋白接触残基≥3"
            ),
            "可解释为": "存在值得复核的预测界面",
            "不可解释为": "稳定结合",
        },
        {
            "分级": "F3_weak_or_one_sided_interface",
            "程序判定细则": "存在重原子接触，但未达到F1/F2",
            "可解释为": "弱界面、单链主导或低置信度接触",
            "不可解释为": "不结合",
        },
        {
            "分级": "F4_uncertain",
            "程序判定细则": "结构可读取但没有足够的可解释界面证据",
            "可解释为": "当前预测不能给出稳定位置",
            "不可解释为": "实验中不结合",
        },
        {
            "分级": "F5_invalid_or_failed",
            "程序判定细则": "候选映射、靶链识别、结构读取或关键计算失败",
            "可解释为": "本次计算无效",
            "不可解释为": "候选本身无效",
        },
    ]
    _write_csv(output_dir / "评分细则.csv", scoring_rules, list(scoring_rules[0]))
    category_files = {
        "F1_high_confidence_fab_interface": "priority_candidates.csv",
        "F2_possible_fab_interface": "possible_candidates.csv",
        "F3_weak_or_one_sided_interface": "weak_interface_candidates.csv",
        "F4_uncertain": "uncertain_candidates.csv",
        "F5_invalid_or_failed": "failed_candidates.csv",
    }
    for grade, filename in category_files.items():
        _write_csv(
            output_dir / filename,
            [row for row in summaries if row["classification"] == grade],
            summary_fields,
        )
    _report(summaries, output_dir / "report.html", contact_distance, contact_tiers)
    tool_status = {
        "analysis_mode": "custom_target_fab",
        "Gemmi": "available",
        "Biopython": "available",
        "XlsxWriter": xlsxwriter_version(),
        "ANARCII": "available" if importlib.util.find_spec("anarcii") else NOT_AVAILABLE,
        "FreeSASA": (
            "available" if run_freesasa and FreeSASABackend.available() else NOT_AVAILABLE
        ),
        "contact_distance_angstrom": contact_distance,
    }
    (output_dir / "tool_status.json").write_text(
        json.dumps(tool_status, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    successful = sum(row["analysis_status"] == "success" for row in pose_rows)
    return {
        "analysis_mode": "custom_target_fab",
        "pose_count": len(pose_rows),
        "successful_pose_count": successful,
        "failed_pose_count": len(pose_rows) - successful,
        "candidate_count": len(summaries),
        "output_dir": str(output_dir),
    }
