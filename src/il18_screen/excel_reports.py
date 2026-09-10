from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

import xlsxwriter  # type: ignore[import-untyped]

STRUCTURE_WORKBOOK_NAME = "接触氨基酸横向表_PyMOL结构编号.xlsx"
FULL_LENGTH_WORKBOOK_NAME = "接触氨基酸横向表_原始全长编号.xlsx"


def _compact_contact_labels(value: object) -> list[str]:
    labels: list[str] = []
    for raw_item in str(value or "").split(";"):
        item = raw_item.strip()
        if not item:
            continue
        position, separator, amino_acid = item.partition(":")
        if not separator:
            labels.append(item.replace(" ", ""))
            continue
        position = position.strip()
        amino_acid = amino_acid.strip()
        if position == "not_available":
            labels.append(f"not_available_{amino_acid}")
        else:
            labels.append(f"{position}{amino_acid}")
    return labels


def _model_name(row: dict[str, Any]) -> str:
    raw_name = str(row.get("原始模型文件") or row.get("候选名称") or "未命名模型")
    return Path(raw_name).stem


def _distance_groups(
    review_rows: list[dict[str, Any]], label_field: str
) -> dict[float, list[tuple[str, list[str]]]]:
    groups: dict[float, list[tuple[str, list[str]]]] = defaultdict(list)
    for row in review_rows:
        raw_distance = row.get("距离阈值_A")
        if not isinstance(raw_distance, (str, int, float)):
            continue
        try:
            distance = round(float(raw_distance), 3)
        except (TypeError, ValueError):
            continue
        groups[distance].append((_model_name(row), _compact_contact_labels(row.get(label_field))))
    return dict(sorted(groups.items()))


def _write_workbook(
    path: Path,
    groups: dict[float, list[tuple[str, list[str]]]],
    numbering_label: str,
) -> None:
    temporary_path = path.with_name(f".{path.stem}.updating.xlsx")
    workbook = xlsxwriter.Workbook(temporary_path)
    title_format = workbook.add_format(
        {
            "bg_color": "#0F4C5C",
            "font_color": "#FFFFFF",
            "bold": True,
            "font_size": 12,
            "valign": "vcenter",
        }
    )
    distance_format = workbook.add_format(
        {
            "bg_color": "#E76F51",
            "font_color": "#FFFFFF",
            "bold": True,
            "font_size": 12,
            "align": "center",
            "valign": "vcenter",
            "num_format": "0.0",
        }
    )
    metadata_label_format = workbook.add_format(
        {"bg_color": "#EAF2F4", "font_color": "#183B45", "bold": True}
    )
    metadata_value_format = workbook.add_format({"bg_color": "#EAF2F4", "font_color": "#183B45"})
    header_format = workbook.add_format(
        {
            "bg_color": "#2A9D8F",
            "font_color": "#FFFFFF",
            "bold": True,
            "align": "center",
            "border": 1,
            "border_color": "#1F776D",
        }
    )
    model_format = workbook.add_format(
        {
            "bg_color": "#F7FAFB",
            "font_color": "#172033",
            "bottom": 1,
            "bottom_color": "#D9E3E7",
        }
    )
    contact_format = workbook.add_format(
        {
            "font_color": "#172033",
            "align": "center",
            "bottom": 1,
            "bottom_color": "#D9E3E7",
        }
    )
    empty_format = workbook.add_format(
        {"bg_color": "#FFF7ED", "font_color": "#9A3412", "italic": True}
    )

    if not groups:
        sheet = workbook.add_worksheet("无可用数据")
        sheet.hide_gridlines(2)
        sheet.write("A1", "当前没有成功映射的接触残基数据。", empty_format)
        sheet.set_column("A:A", 48)
    else:
        for distance, rows in groups.items():
            sheet = workbook.add_worksheet(f"{distance:.1f}Å")
            sheet.hide_gridlines(2)
            sheet.freeze_panes(4, 1)
            maximum_contacts = max((len(contacts) for _, contacts in rows), default=0)
            last_column = max(1, maximum_contacts)
            sheet.set_row(0, 25)
            sheet.set_row(1, 22)
            sheet.set_row(2, 22)
            sheet.set_row(3, 22)
            sheet.set_column(0, 0, 38)
            sheet.set_column(1, last_column, 13)
            sheet.write(0, 0, "接触距离阈值 (Å)", title_format)
            sheet.write_number(0, 1, distance, distance_format)
            if last_column >= 2:
                sheet.write_blank(0, 2, None, title_format)
                for column in range(2, last_column + 1):
                    sheet.write_blank(0, column, None, title_format)
            sheet.write(1, 0, "编号体系", metadata_label_format)
            sheet.write(1, 1, numbering_label, metadata_value_format)
            example = next((contacts[0] for _, contacts in rows if contacts), "无接触残基")
            sheet.write(2, 0, "单元格格式", metadata_label_format)
            sheet.write(
                2,
                1,
                f"残基编号＋氨基酸单字母，例如 {example}",
                metadata_value_format,
            )
            for column in range(2, last_column + 1):
                sheet.write_blank(1, column, None, metadata_value_format)
                sheet.write_blank(2, column, None, metadata_value_format)
            sheet.write(3, 0, "模型名称", header_format)
            for column in range(1, last_column + 1):
                sheet.write(3, column, f"接触残基{column}", header_format)
            for row_index, (model_name, contacts) in enumerate(rows, 4):
                sheet.write(row_index, 0, model_name, model_format)
                for column, contact in enumerate(contacts, 1):
                    sheet.write(row_index, column, contact, contact_format)
            sheet.autofilter(3, 0, 3 + len(rows), last_column)

    workbook.close()
    try:
        temporary_path.replace(path)
    except PermissionError:
        # A user may open the incremental workbook while analysis is still running.
        # Keep the last complete workbook instead of failing the scientific analysis.
        temporary_path.unlink(missing_ok=True)
        if not path.exists():
            raise


def write_horizontal_contact_workbooks(
    output_dir: Path, review_rows: list[dict[str, Any]]
) -> dict[str, Path]:
    """Write the confirmed horizontal contact layout in both numbering systems."""
    output_dir.mkdir(parents=True, exist_ok=True)
    structure_path = output_dir / STRUCTURE_WORKBOOK_NAME
    full_length_path = output_dir / FULL_LENGTH_WORKBOOK_NAME
    _write_workbook(
        structure_path,
        _distance_groups(review_rows, "结构编号_单字母"),
        "PyMOL结构编号（截断结构中的当前残基编号）",
    )
    _write_workbook(
        full_length_path,
        _distance_groups(review_rows, "原始全长编号_单字母"),
        "原始全长序列编号（从全长序列第1位开始）",
    )
    return {
        "structure_numbering": structure_path,
        "full_length_numbering": full_length_path,
    }


def xlsxwriter_version() -> str:
    return str(xlsxwriter.__version__)
