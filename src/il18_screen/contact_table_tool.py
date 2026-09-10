"""将已有接触结果 CSV 整理成横向 Excel 文档。

本模块只负责文档转换，不读取结构、不重新计算距离，也不参与批次分析。
科学分析仍由现有 workflow 完成；这里复用 ``excel_reports`` 的既有排版和
两套编号输出，作为 GUI 中的独立文档工具入口。
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .excel_reports import write_horizontal_contact_workbooks


def _first_value(row: dict[str, Any], names: Iterable[str]) -> Any:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return value
    return ""


def _normalise_row(row: dict[str, Any]) -> dict[str, Any]:
    """兼容当前中文列名及旧版/英文列名，统一给 Excel 导出器。"""
    return {
        "原始模型文件": _first_value(
            row, ("原始模型文件", "模型文件", "候选名称", "candidate_id", "model_path")
        ),
        "距离阈值_A": _first_value(
            row, ("距离阈值_A", "接触距离_A", "contact_threshold_angstrom", "distance")
        ),
        "结构编号_单字母": _first_value(
            row,
            (
                "结构编号_单字母",
                "PyMOL结构编号_单字母",
                "target_contact_structure_residue_labels",
            ),
        ),
        "原始全长编号_单字母": _first_value(
            row,
            (
                "原始全长编号_单字母",
                "原始全长序列编号_单字母",
                "target_contact_full_length_residue_labels",
            ),
        ),
    }


def load_contact_csv(path: Path) -> list[dict[str, Any]]:
    """读取 UTF-8/UTF-8 BOM/GBK CSV，并统一字段。"""
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    raise ValueError("CSV 没有表头，无法识别接触结果列")
                return [_normalise_row(dict(row)) for row in reader]
        except UnicodeDecodeError as exc:
            last_error = exc
    if last_error:
        raise ValueError("无法读取 CSV 编码（支持 UTF-8、UTF-8 BOM 和 GBK）") from last_error
    raise ValueError(f"无法读取文件：{path}")


def export_contact_csv(input_path: Path, output_dir: Path) -> dict[str, Path]:
    """读取一个接触结果 CSV，输出两份横向 Excel。"""
    rows = load_contact_csv(input_path)
    if not rows:
        raise ValueError("CSV 中没有数据行")
    if not any(row.get("距离阈值_A") not in (None, "") for row in rows):
        raise ValueError("没有找到可用的距离阈值列（例如“距离阈值_A”）")
    if not any(row.get("结构编号_单字母") or row.get("原始全长编号_单字母") for row in rows):
        raise ValueError("没有找到接触残基编号列，请选择“接触氨基酸_人工核对.csv”")
    return write_horizontal_contact_workbooks(output_dir, rows)
