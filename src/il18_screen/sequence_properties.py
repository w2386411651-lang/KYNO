from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from ._vendor.ipc2.ipc import (
    calculate_molecular_weight,
    predict_isoelectric_point,
    predict_isoelectric_point_ProMoST,
    scales,
)

CANONICAL_AMINO_ACIDS: Final[frozenset[str]] = frozenset("ACDEFGHIKLMNPQRSTVWY")
DEFAULT_PH_VALUES: Final[tuple[float, ...]] = (5.5, 7.4, 8.0)


@dataclass(frozen=True)
class SequenceRecord:
    name: str
    sequence: str


@dataclass(frozen=True)
class SequenceProperties:
    name: str
    sequence: str
    length: int
    molecular_weight_da: float
    simple_charge: float
    isoelectric_point_ipc2_svr19: float
    isoelectric_point_ipc2_protein: float
    charges: dict[float, float]
    isoelectric_point_ipc1_protein: float
    charges_ipc1: dict[float, float]


def _asset_path(relative: str) -> Path:
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(str(bundle_root)) / "assets" / relative
    return Path(__file__).resolve().parents[2] / "assets" / relative


def _normalize_sequence(raw: str, *, name: str) -> str:
    sequence = re.sub(r"\s+", "", raw).upper()
    if not sequence:
        raise ValueError(f"{name} 没有氨基酸序列。")
    invalid = sorted(set(sequence) - CANONICAL_AMINO_ACIDS)
    if invalid:
        raise ValueError(
            f"{name} 含有非标准氨基酸字符：{', '.join(invalid)}。"
            "请确认输入的是20种标准氨基酸单字母序列。"
        )
    return sequence


def _validate_unique_names(records: list[SequenceRecord]) -> list[SequenceRecord]:
    names = [record.name for record in records]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"序列名称重复：{', '.join(duplicates)}。请保证每条序列名称唯一。")
    return records


def _parse_fasta_input(cleaned: str) -> list[SequenceRecord]:
    if not cleaned.startswith(">"):
        raise ValueError("FASTA 输入必须以 >名称 开头。")
    records: list[SequenceRecord] = []
    current_name: str | None = None
    current_sequence: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            if current_name is not None:
                records.append(
                    SequenceRecord(
                        current_name,
                        _normalize_sequence("".join(current_sequence), name=current_name),
                    )
                )
            header = stripped[1:].strip()
            current_name = (
                header.split(maxsplit=1)[0]
                if header
                else f"sequence_{len(records) + 1:03d}"
            )
            current_sequence = []
        elif current_name is None:
            raise ValueError("FASTA 序列正文前缺少以 > 开头的名称行。")
        else:
            current_sequence.append(stripped)
    if current_name is not None:
        records.append(
            SequenceRecord(
                current_name,
                _normalize_sequence("".join(current_sequence), name=current_name),
            )
        )
    if not records:
        raise ValueError("没有识别到可分析的 FASTA 序列。")
    return _validate_unique_names(records)


def _split_named_sequence_row(line: str) -> tuple[str, str] | None:
    if "\t" in line:
        values = [value.strip() for value in line.split("\t")]
    elif "," in line:
        values = [value.strip() for value in line.split(",")]
    else:
        values = line.split(maxsplit=1)
    if len(values) != 2 or not values[0] or not values[1]:
        return None
    return values[0], values[1]


def _parse_named_sequence_table(cleaned: str, *, strict: bool) -> list[SequenceRecord] | None:
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if (
        not strict
        and len(lines) == 1
        and "\t" not in lines[0]
        and "," not in lines[0]
    ):
        return None
    pairs = [_split_named_sequence_row(line) for line in lines]
    if any(pair is None for pair in pairs):
        if strict:
            raise ValueError("两列表格的每一行都必须是“名称＋序列”，中间用Tab、逗号或空格分隔。")
        return None
    complete_pairs = [pair for pair in pairs if pair is not None]
    if complete_pairs and (
        complete_pairs[0][0].casefold() in {"name", "id", "名称", "名字", "candidate_id"}
        and complete_pairs[0][1].casefold() in {"sequence", "seq", "序列", "氨基酸序列"}
    ):
        complete_pairs = complete_pairs[1:]
    if not complete_pairs:
        if strict:
            raise ValueError("两列表格中没有可分析的序列。")
        return None
    records: list[SequenceRecord] = []
    try:
        for name, sequence in complete_pairs:
            records.append(
                SequenceRecord(name, _normalize_sequence(sequence, name=name))
            )
    except ValueError:
        if strict:
            raise
        return None
    return _validate_unique_names(records)


def _parse_one_sequence_per_line(cleaned: str) -> list[SequenceRecord]:
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        raise ValueError("没有识别到序列。")
    return [
        SequenceRecord(
            f"sequence_{index:03d}",
            _normalize_sequence(line, name=f"sequence_{index:03d}"),
        )
        for index, line in enumerate(lines, start=1)
    ]


def parse_sequence_input(text: str, *, input_mode: str = "auto") -> list[SequenceRecord]:
    """Parse one sequence, FASTA, a name/sequence table, or one sequence per line."""

    cleaned = text.strip()
    if not cleaned:
        raise ValueError("请粘贴一条序列，或粘贴多条 FASTA 序列。")
    if input_mode not in {"auto", "single", "fasta", "table", "lines"}:
        raise ValueError(f"不支持的序列输入方式：{input_mode}")
    if input_mode == "single":
        return [
            SequenceRecord(
                "sequence_001",
                _normalize_sequence(cleaned, name="sequence_001"),
            )
        ]
    if input_mode == "fasta" or cleaned.startswith(">"):
        return _parse_fasta_input(cleaned)
    if input_mode == "table":
        table_records = _parse_named_sequence_table(cleaned, strict=True)
        assert table_records is not None
        return table_records
    if input_mode == "lines":
        return _parse_one_sequence_per_line(cleaned)
    table_records = _parse_named_sequence_table(cleaned, strict=False)
    if table_records is not None:
        return table_records
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if len(lines) > 1:
        return _parse_one_sequence_per_line(cleaned)
    return [
        SequenceRecord(
            "sequence_001",
            _normalize_sequence(cleaned, name="sequence_001"),
        )
    ]


def _ipc2_features(sequence: str) -> np.ndarray:
    features = [
        round(predict_isoelectric_point(sequence, scale), 5)  # type: ignore[no-untyped-call]
        for scale in sorted(scales)
    ]
    features.append(
        round(
            predict_isoelectric_point_ProMoST(sequence),  # type: ignore[no-untyped-call]
            5,
        )
    )
    return np.asarray(features, dtype=np.float64)


def _ipc2_svr19_model_path() -> Path:
    return _asset_path("ipc2/ipc2_protein_svr19.npz")


def predict_ipc2_protein_svr19(sequence: str) -> float:
    model_path = _ipc2_svr19_model_path()
    if not model_path.is_file():
        raise FileNotFoundError(f"IPC 2.0 蛋白质模型缺失：{model_path}")
    with np.load(model_path) as model:
        features = _ipc2_features(sequence)
        transformed = (features - model["scaler_mean"]) / model["scaler_scale"]
        squared_distances = np.sum(
            (model["support_vectors"] - transformed) ** 2,
            axis=1,
        )
        kernel = np.exp(-float(model["gamma"][0]) * squared_distances)
        prediction = np.dot(model["dual_coef"], kernel) + float(model["intercept"][0])
    return float(prediction)


def calculate_net_charge(
    sequence: str,
    ph: float,
    *,
    scale: str = "IPC2_protein",
) -> float:
    if not 0.0 <= ph <= 14.0:
        raise ValueError(f"pH 必须在 0 到 14 之间，当前值为 {ph:g}。")
    pka = {key: float(value) for key, value in scales[scale].items()}
    positive = 1.0 / (1.0 + 10.0 ** (ph - pka["Nterm"]))
    positive += sequence.count("K") / (1.0 + 10.0 ** (ph - pka["pKLys"]))
    positive += sequence.count("R") / (1.0 + 10.0 ** (ph - pka["pKArg"]))
    positive += sequence.count("H") / (1.0 + 10.0 ** (ph - pka["pk_his"]))

    negative = 1.0 / (1.0 + 10.0 ** (pka["Cterm"] - ph))
    negative += sequence.count("D") / (1.0 + 10.0 ** (pka["pKAsp"] - ph))
    negative += sequence.count("E") / (1.0 + 10.0 ** (pka["pKGlu"] - ph))
    negative += sequence.count("C") / (1.0 + 10.0 ** (pka["pKCys"] - ph))
    negative += sequence.count("Y") / (1.0 + 10.0 ** (pka["pKTyr"] - ph))
    return float(positive - negative)


def calculate_simple_charge(sequence: str) -> float:
    """Match the common K + R + 0.5H - D - E screening convention."""

    return float(
        sequence.count("K")
        + sequence.count("R")
        + 0.5 * sequence.count("H")
        - sequence.count("D")
        - sequence.count("E")
    )


def analyze_sequences(
    text: str,
    *,
    ph_values: tuple[float, ...] = DEFAULT_PH_VALUES,
    input_mode: str = "auto",
) -> list[SequenceProperties]:
    if not ph_values:
        raise ValueError("至少需要填写一个待计算的 pH。")
    normalized_ph = tuple(float(value) for value in ph_values)
    if len(set(normalized_ph)) != len(normalized_ph):
        raise ValueError("pH 列表中存在重复值。")

    results: list[SequenceProperties] = []
    for record in parse_sequence_input(text, input_mode=input_mode):
        results.append(
            SequenceProperties(
                name=record.name,
                sequence=record.sequence,
                length=len(record.sequence),
                molecular_weight_da=float(
                    calculate_molecular_weight(record.sequence)  # type: ignore[no-untyped-call]
                ),
                simple_charge=calculate_simple_charge(record.sequence),
                isoelectric_point_ipc2_svr19=predict_ipc2_protein_svr19(record.sequence),
                isoelectric_point_ipc2_protein=float(
                    predict_isoelectric_point(  # type: ignore[no-untyped-call]
                        record.sequence,
                        "IPC2_protein",
                    )
                ),
                charges={
                    ph: calculate_net_charge(record.sequence, ph)
                    for ph in normalized_ph
                },
                isoelectric_point_ipc1_protein=float(
                    predict_isoelectric_point(  # type: ignore[no-untyped-call]
                        record.sequence,
                        "IPC_protein",
                    )
                ),
                charges_ipc1={
                    ph: calculate_net_charge(record.sequence, ph, scale="IPC_protein")
                    for ph in normalized_ph
                },
            )
        )
    return results


def results_to_rows(results: list[SequenceProperties]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for result in results:
        row: dict[str, object] = {
            "名称": result.name,
            "长度_aa": result.length,
            "分子量_kDa": round(result.molecular_weight_da / 1000.0, 5),
            "等电点_IPC2_SVR19": round(result.isoelectric_point_ipc2_svr19, 5),
        }
        for ph, charge in result.charges.items():
            row[f"净电荷_IPC2_pH{ph:g}"] = round(charge, 4)
        row.update(
            {
                "分子量_Da": round(result.molecular_weight_da, 5),
                "简化电荷": round(result.simple_charge, 2),
                "等电点_IPC2_protein": round(
                    result.isoelectric_point_ipc2_protein,
                    5,
                ),
                "等电点_IPC1_protein_网站对照": round(
                    result.isoelectric_point_ipc1_protein,
                    5,
                ),
            }
        )
        for ph, charge in result.charges_ipc1.items():
            row[f"净电荷_IPC1_网站对照_pH{ph:g}"] = round(charge, 4)
        row["序列"] = result.sequence
        rows.append(row)
    return rows


def _metric_definitions() -> list[dict[str, str]]:
    return [
        {
            "指标": "等电点_IPC2_SVR19",
            "含义": "推荐等电点（pI）",
            "说明": "采用本地 IPC 2.0 protein SVR19 模型预测。",
        },
        {
            "指标": "净电荷_IPC2_pH…",
            "含义": "指定 pH 下的预测净电荷",
            "说明": "电荷随 pH 改变；正值偏正电，负值偏负电。",
        },
        {
            "指标": "分子量_kDa / 分子量_Da",
            "含义": "理论分子量",
            "说明": "根据输入氨基酸序列计算，未包含糖基化等翻译后修饰。",
        },
        {
            "指标": "简化电荷",
            "含义": "快速电荷计数",
            "说明": "K + R + 0.5H - D - E，仅用于快速对照，不等同于指定 pH 净电荷。",
        },
        {
            "指标": "等电点_IPC2_protein",
            "含义": "IPC 2.0 pKa 尺度对照值",
            "说明": "用于技术核对；批量筛选优先查看 IPC2_SVR19。",
        },
        {
            "指标": "IPC1_网站对照",
            "含义": "旧版 IPC 网站算法对照",
            "说明": "用于复核历史网页结果，不作为当前首选指标。",
        },
        {
            "指标": "使用限制",
            "含义": "序列层面的计算预测",
            "说明": "这些数值不是实验测定值，也不代表三维表面电荷、结合亲和力或稳定性。",
        },
    ]


def _export_targets(output_dir: Path, stem: str) -> tuple[Path, Path]:
    csv_path = output_dir / f"{stem}.csv"
    xlsx_path = output_dir / f"{stem}.xlsx"
    locked = False
    for path in (csv_path, xlsx_path):
        if not path.exists():
            continue
        try:
            with path.open("a+b"):
                pass
        except PermissionError:
            locked = True
            break
    if not locked:
        return csv_path, xlsx_path

    suffix = 2
    while True:
        candidate_csv = output_dir / f"{stem}_{suffix}.csv"
        candidate_xlsx = output_dir / f"{stem}_{suffix}.xlsx"
        if not candidate_csv.exists() and not candidate_xlsx.exists():
            return candidate_csv, candidate_xlsx
        suffix += 1


def export_sequence_properties(
    output_dir: Path,
    results: list[SequenceProperties],
    *,
    stem: str = "序列理化性质",
) -> dict[str, Path]:
    if not results:
        raise ValueError("没有可导出的序列分析结果。")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = results_to_rows(results)
    csv_path, xlsx_path = _export_targets(output_dir, stem)
    fieldnames = list(rows[0])
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    table = pd.DataFrame(rows)
    result_table = table.drop(columns=["序列"])
    sequence_table = table[["名称", "序列", "长度_aa"]]
    definitions = pd.DataFrame(_metric_definitions())
    with pd.ExcelWriter(xlsx_path, engine="xlsxwriter") as writer:
        result_table.to_excel(writer, sheet_name="分析结果", index=False)
        sequence_table.to_excel(writer, sheet_name="输入序列", index=False)
        definitions.to_excel(writer, sheet_name="指标说明", index=False)

        workbook = writer.book
        header_format = workbook.add_format(
            {
                "bold": True,
                "font_color": "#FFFFFF",
                "bg_color": "#0B5CAD",
                "border": 0,
                "align": "center",
                "valign": "vcenter",
            }
        )
        for sheet_name, frame in (
            ("分析结果", result_table),
            ("输入序列", sequence_table),
            ("指标说明", definitions),
        ):
            worksheet = writer.sheets[sheet_name]
            worksheet.freeze_panes(1, 1)
            worksheet.set_row(0, 24)
            worksheet.autofilter(0, 0, len(frame), len(frame.columns) - 1)
            for column_index, header in enumerate(frame.columns):
                worksheet.write(0, column_index, header, header_format)

        result_sheet = writer.sheets["分析结果"]
        result_sheet.set_column(0, 0, 24)
        result_sheet.set_column(1, len(result_table.columns) - 1, 18)
        for column_index, header in enumerate(result_table.columns):
            if header == "等电点_IPC2_SVR19":
                result_sheet.conditional_format(
                    1,
                    column_index,
                    len(result_table),
                    column_index,
                    {
                        "type": "3_color_scale",
                        "min_color": "#D9EAF7",
                        "mid_color": "#FFFFFF",
                        "max_color": "#F4B183",
                    },
                )
            if header.startswith("净电荷_IPC2_"):
                result_sheet.conditional_format(
                    1,
                    column_index,
                    len(result_table),
                    column_index,
                    {
                        "type": "3_color_scale",
                        "min_color": "#5B9BD5",
                        "mid_type": "num",
                        "mid_value": 0,
                        "mid_color": "#FFFFFF",
                        "max_color": "#F8696B",
                    },
                )

        sequence_sheet = writer.sheets["输入序列"]
        sequence_sheet.set_column(0, 0, 24)
        sequence_sheet.set_column(1, 1, 80)
        sequence_sheet.set_column(2, 2, 12)
        sequence_sheet.set_default_row(20)

        definition_sheet = writer.sheets["指标说明"]
        definition_sheet.set_column(0, 0, 34)
        definition_sheet.set_column(1, 1, 26)
        definition_sheet.set_column(2, 2, 72)
        definition_sheet.set_default_row(34)
        definition_sheet.set_column(
            2,
            2,
            72,
            workbook.add_format({"text_wrap": True, "valign": "top"}),
        )
    return {"csv": csv_path, "xlsx": xlsx_path}
