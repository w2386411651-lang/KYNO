from __future__ import annotations

import csv
import json
import re
import shutil
from pathlib import Path
from typing import Any


def _copy_if_present(source_value: object, destination: Path) -> str:
    source = Path(str(source_value or ""))
    if not source.is_file():
        return ""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return destination.name


def _detail_text(summary: dict[str, Any], files: dict[str, str]) -> str:
    metrics = (
        (
            "代表模型",
            summary.get("representative_seed", ""),
            summary.get("representative_sample", ""),
        ),
        ("最佳界面 ipTM", summary.get("best_fab_interface_iptm", "not_available"), ""),
        (
            "最大靶蛋白接触残基数",
            summary.get("best_target_contact_residue_count", "not_available"),
            "",
        ),
        ("多模型界面一致性", summary.get("pose_interface_consistency", "not_available"), ""),
    )
    lines = [
        f"原始候选名称：{summary.get('candidate_name') or summary.get('candidate_id', '')}",
        f"内部序列编号：{summary.get('candidate_id', '')}",
        f"计算等级：{summary.get('classification', '')}",
        f"中文结论：{summary.get('chinese_conclusion', '')}",
        "",
        "主要指标：",
    ]
    for label, value, extra in metrics:
        suffix = f"；sample={extra}" if extra else ""
        lines.append(f"- {label}：{value}{suffix}")
    lines.extend(
        [
            "",
            "本候选文件：",
            f"- 对齐结构：{files.get('aligned', '未生成')}",
            f"- PyMOL复核脚本：{files.get('pymol', '未生成')}",
            f"- 代表姿势记录：{files.get('pose', '未生成')}",
            "",
            "本文件夹仅用于人工复核。F1/F2/F3 是计算分级，不是实验结合或亲和力结论。",
        ]
    )
    return "\n".join(lines) + "\n"


def _candidate_folder_token(summary: dict[str, Any]) -> str:
    candidate_id = str(summary.get("candidate_id", ""))
    candidate_name = str(summary.get("candidate_name") or candidate_id)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", candidate_name).strip("_.-")
    return safe_name or candidate_id


def write_priority_review_packages(
    output_dir: Path,
    summaries: list[dict[str, Any]],
    pose_rows: list[dict[str, Any]],
) -> dict[str, str]:
    """Create non-empty, candidate-by-candidate review folders for useful grades only."""
    supported = {
        "F1_high_confidence_fab_interface",
        "F2_possible_fab_interface",
        "F3_weak_or_one_sided_interface",
    }
    eligible = [item for item in summaries if str(item.get("classification", "")) in supported]
    if not eligible:
        return {}
    root = output_dir / "按等级查看"
    root.mkdir(parents=True, exist_ok=True)
    (root / "README_如何看.txt").write_text(
        "本目录只收录 F1/F2/F3 候选。\n"
        "F4/F5 默认不复制，以免低信息量文件干扰人工复核。\n"
        "每个候选子文件夹包含：对齐结构、PyMOL脚本、代表姿势记录和中文说明。\n",
        encoding="utf-8",
    )
    locations: dict[str, str] = {}
    token_owners: dict[tuple[str, str], str] = {}
    for summary in eligible:
        candidate_id = str(summary.get("candidate_id", ""))
        classification = str(summary.get("classification", ""))
        if not candidate_id:
            continue
        candidate_token = _candidate_folder_token(summary)
        token_key = (classification, candidate_token.casefold())
        existing_owner = token_owners.get(token_key)
        if existing_owner is not None and existing_owner != candidate_id:
            raise ValueError(
                f"候选名称重复，不能安全生成复核目录：{candidate_token}。"
                "请先统一候选名称；程序不会追加短哈希或合并不同候选。"
            )
        token_owners[token_key] = candidate_id
        candidate_dir = root / classification / candidate_token
        candidate_dir.mkdir(parents=True, exist_ok=True)
        aligned = _copy_if_present(
            summary.get("aligned_structure_path"),
            candidate_dir / f"{candidate_token}_对齐结构.cif",
        )
        pymol = _copy_if_present(
            summary.get("pymol_script_path"),
            candidate_dir / f"{candidate_token}_PyMOL复核.pml",
        )
        matching = [item for item in pose_rows if item.get("candidate_id") == candidate_id]
        representative = next(
            (
                item
                for item in matching
                if str(item.get("seed", "")) == str(summary.get("representative_seed", ""))
                and str(item.get("sample", "")) == str(summary.get("representative_sample", ""))
            ),
            matching[0] if matching else None,
        )
        pose_name = ""
        if representative is not None:
            pose_name = f"{candidate_token}_代表姿势记录.json"
            (candidate_dir / pose_name).write_text(
                json.dumps(representative, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
        files = {"aligned": aligned, "pymol": pymol, "pose": pose_name}
        (candidate_dir / f"{candidate_token}_说明.txt").write_text(
            _detail_text(summary, files), encoding="utf-8"
        )
        locations[candidate_id] = str(candidate_dir.resolve())

    for classification in sorted({str(item["classification"]) for item in eligible}):
        rows = [item for item in eligible if item.get("classification") == classification]
        grade_dir = root / classification
        fields = sorted({key for row in rows for key in row})
        with (grade_dir / "本级候选汇总.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    index_rows = [
        {
            "candidate_name": str(item.get("candidate_name", "")),
            "candidate_id": str(item.get("candidate_id", "")),
            "classification": str(item.get("classification", "")),
            "chinese_conclusion": str(item.get("chinese_conclusion", "")),
            "candidate_review_folder": locations.get(str(item.get("candidate_id", "")), ""),
        }
        for item in eligible
    ]
    with (root / "候选文件对应表.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(index_rows[0]))
        writer.writeheader()
        writer.writerows(index_rows)
    return locations
