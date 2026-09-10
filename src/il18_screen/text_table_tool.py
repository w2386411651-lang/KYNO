"""长文本到标准 CSV/XLSX 表格的独立文档转换工具。"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import xlsxwriter  # type: ignore[import-untyped]
import yaml

DelimiterName = Literal["auto", "tab", "comma", "space", "name_sequence_lines"]
Af3ServerEntityType = Literal["protein", "dna", "rna", "ligand", "ion"]
AF3_SERVER_BATCH_LIMIT = 30
AF3_YAML_BATCH_LIMIT = 1000
_STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")
_NAME_HEADERS = frozenset(
    {
        "名称",
        "名字",
        "编号",
        "name",
        "id",
        "candidate",
        "candidate_id",
        "vhh",
    }
)
_SEQUENCE_HEADERS = frozenset(
    {
        "序列",
        "氨基酸序列",
        "蛋白序列",
        "sequence",
        "amino acid sequence",
        "protein sequence",
    }
)


@dataclass(frozen=True)
class ParsedTextTable:
    headers: list[str]
    rows: list[list[str]]
    delimiter: str


@dataclass(frozen=True)
class Af3ServerEntity:
    """One editable AlphaFold Server entity used by direct submission."""

    entity_type: Af3ServerEntityType
    value: str
    count: int = 1
    use_template: bool = True


@dataclass(frozen=True)
class Af3PairedAntibodyBatchRow:
    """One AF3 target + paired VH/VL prediction described by a table row."""

    name: str
    target_sequence: str
    heavy_sequence: str
    light_sequence: str


def read_text_file(path: Path) -> str:
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError("无法识别文本编码（支持 UTF-8、UTF-8 BOM 和 GBK）") from last_error


def _looks_like_protein_sequence(value: str) -> bool:
    sequence = "".join(value.split()).upper()
    return len(sequence) >= 20 and set(sequence) <= _STANDARD_AMINO_ACIDS


def _has_name_sequence_line_pairs(lines: list[str]) -> bool:
    if len(lines) < 2:
        return False
    start = 0
    if len(lines) >= 4 and lines[1].strip().casefold() in _SEQUENCE_HEADERS:
        start = 2
    pairs = lines[start:]
    return bool(pairs) and len(pairs) % 2 == 0 and all(
        _looks_like_protein_sequence(pairs[index]) for index in range(1, len(pairs), 2)
    )


def _detect_delimiter(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    first = lines[0] if lines else ""
    if first.count("\t"):
        return "\t"
    if first.count(","):
        return ","
    if _has_name_sequence_line_pairs(lines):
        return "name_sequence_lines"
    return "whitespace"


def _default_headers(rows: list[list[str]]) -> list[str]:
    width = max((len(row) for row in rows), default=0)
    if width == 2 and any(
        len(row) >= 2 and _looks_like_protein_sequence(row[1]) for row in rows[:20]
    ):
        return ["名称", "氨基酸序列"]
    if width == 4 and any(
        len(row) >= 3 and re.fullmatch(r"[A-Za-z*.-]{40,}", row[2].strip()) for row in rows[:20]
    ):
        # merge2 一类文件；第二列含义不做未经确认的科学解释。
        return ["数值1", "数值2", "氨基酸序列", "来源"]
    return [f"列{index}" for index in range(1, width + 1)]


def detect_name_column(
    table: ParsedTextTable,
    *,
    sequence_column: int | None = None,
) -> int | None:
    """Find a candidate-name column without guessing from arbitrary numeric fields."""

    resolved_sequence_column = (
        detect_protein_sequence_column(table) if sequence_column is None else sequence_column
    )
    for index, header in enumerate(table.headers):
        if index != resolved_sequence_column and header.strip().casefold() in _NAME_HEADERS:
            return index
    if len(table.headers) == 2:
        other = 1 - resolved_sequence_column
        if all(
            not _looks_like_protein_sequence(row[other])
            for row in table.rows
            if len(row) > other
        ):
            return other
    return None


def parse_text_table(
    text: str,
    *,
    delimiter: DelimiterName = "auto",
    has_header: bool = False,
    custom_headers: list[str] | None = None,
) -> ParsedTextTable:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("文本中没有可转换的数据")

    resolved = (
        _detect_delimiter(text)
        if delimiter == "auto"
        else {
            "tab": "\t",
            "comma": ",",
            "space": "whitespace",
            "name_sequence_lines": "name_sequence_lines",
        }[delimiter]
    )

    paired_line_headers: list[str] | None = None
    if resolved == "name_sequence_lines":
        if not _has_name_sequence_line_pairs(lines):
            raise ValueError(
                "名称/序列交替换行格式要求每两行是一组，且每个偶数行必须是有效蛋白序列"
            )
        start = 0
        if len(lines) >= 4 and lines[1].strip().casefold() in _SEQUENCE_HEADERS:
            paired_line_headers = [lines[0].strip(), lines[1].strip()]
            start = 2
        raw_rows = [
            [lines[index].strip(), lines[index + 1].strip()]
            for index in range(start, len(lines), 2)
        ]
    elif resolved == "whitespace":
        raw_rows = [re.split(r"\s+", line.strip()) for line in lines]
    else:
        raw_rows = [[cell.strip() for cell in row] for row in csv.reader(lines, delimiter=resolved)]

    if not raw_rows:
        raise ValueError("文本中没有可转换的数据")
    width = max(len(row) for row in raw_rows)
    if width < 1:
        raise ValueError("没有识别出有效列")
    normalised = [row + [""] * (width - len(row)) for row in raw_rows]

    if paired_line_headers is not None:
        headers = paired_line_headers
        rows = normalised
    elif has_header:
        headers = normalised[0]
        rows = normalised[1:]
    else:
        rows = normalised
        headers = _default_headers(rows)

    if custom_headers:
        cleaned = [header.strip() for header in custom_headers]
        if len(cleaned) != width or any(not header for header in cleaned):
            raise ValueError(f"自定义列名必须正好填写 {width} 个，并用逗号分隔")
        headers = cleaned

    return ParsedTextTable(headers=headers, rows=rows, delimiter=resolved)


def write_table_csv(path: Path, table: ParsedTextTable) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(table.headers)
        writer.writerows(table.rows)
    return path


def _normalise_protein_sequence(value: str, *, label: str) -> str:
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    sequence_lines = [line for line in lines if not line.startswith(">")]
    sequence = "".join("".join(sequence_lines).split()).upper()
    invalid = sorted(set(sequence) - _STANDARD_AMINO_ACIDS)
    if len(sequence) < 20 or invalid:
        detail = f"，含无效字符：{''.join(invalid)}" if invalid else ""
        raise ValueError(f"{label}不是有效的蛋白质序列（至少20 aa{detail}）")
    return sequence


def detect_protein_sequence_column(table: ParsedTextTable) -> int:
    """Return the most likely protein-sequence column in a parsed text table."""
    if not table.rows:
        raise ValueError("表格中没有可导出的候选序列")
    scores: list[tuple[int, int]] = []
    for column in range(len(table.headers)):
        valid_count = 0
        total_length = 0
        for row in table.rows:
            value = "".join(row[column].split()).upper()
            if _looks_like_protein_sequence(value):
                valid_count += 1
                total_length += len(value)
        scores.append((valid_count, total_length))
    best_score = max(scores, default=(0, 0))
    if best_score[0] == 0:
        raise ValueError("没有识别到蛋白质序列列，请确认文本中包含单字母氨基酸序列")
    best_columns = [index for index, score in enumerate(scores) if score == best_score]
    if len(best_columns) != 1:
        raise ValueError("检测到多个可能的蛋白质序列列，暂时无法自动判断")
    return best_columns[0]


def build_af3_server_jobs(
    table: ParsedTextTable,
    target_sequence: str,
    *,
    sequence_column: int | None = None,
    name_column: int | None = None,
    name_prefix: str = "candidate",
    model_seeds: list[int] | None = None,
    use_structure_template: bool = True,
) -> list[dict[str, object]]:
    """Build AlphaFold Server v3 jobs while preserving the input row order."""
    target = _normalise_protein_sequence(target_sequence, label="靶蛋白序列")
    resolved_sequence_column = (
        detect_protein_sequence_column(table) if sequence_column is None else sequence_column
    )
    if not 0 <= resolved_sequence_column < len(table.headers):
        raise ValueError("候选序列列超出表格范围")
    resolved_name_column = (
        detect_name_column(table, sequence_column=resolved_sequence_column)
        if name_column is None
        else name_column
    )
    if resolved_name_column is not None and not 0 <= resolved_name_column < len(table.headers):
        raise ValueError("候选名称列超出表格范围")

    resolved_model_seeds = [] if model_seeds is None else list(model_seeds)
    if any(seed < 0 for seed in resolved_model_seeds):
        raise ValueError("AF3 modelSeeds 只能包含非负整数")
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", name_prefix).strip("_.-")
    safe_prefix = safe_prefix or "candidate"
    used_names: dict[str, int] = {}
    jobs: list[dict[str, object]] = []
    for row_number, row in enumerate(table.rows, start=1):
        candidate = _normalise_protein_sequence(
            row[resolved_sequence_column], label=f"第 {row_number} 行候选序列"
        )
        requested_name = (
            row[resolved_name_column].strip() if resolved_name_column is not None else ""
        )
        base_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", requested_name).strip("_.-")
        if not base_name:
            base_name = f"{safe_prefix}_{row_number:04d}"
        occurrence = used_names.get(base_name, 0) + 1
        used_names[base_name] = occurrence
        job_name = base_name if occurrence == 1 else f"{base_name}_{occurrence}"
        jobs.append(
            {
                "name": job_name,
                "modelSeeds": resolved_model_seeds,
                "sequences": [
                    {
                        "proteinChain": {
                            "sequence": target,
                            "count": 1,
                            "useStructureTemplate": use_structure_template,
                        }
                    },
                    {
                        "proteinChain": {
                            "sequence": candidate,
                            "count": 1,
                            "useStructureTemplate": use_structure_template,
                        }
                    },
                ],
                "dialect": "alphafoldserver",
                "version": 1,
            }
        )
    return jobs


def write_af3_server_json_batches(
    output_dir: Path,
    table: ParsedTextTable,
    target_sequence: str,
    *,
    target_name: str | None = None,
    sequence_column: int | None = None,
    name_column: int | None = None,
    name_prefix: str = "candidate",
    batch_size: int | None = AF3_SERVER_BATCH_LIMIT,
    model_seeds: list[int] | None = None,
    use_structure_template: bool = True,
) -> list[Path]:
    """Write AF3 job arrays, or one unrestricted JSON when ``batch_size`` is ``None``."""
    if batch_size is not None and not 1 <= batch_size <= AF3_SERVER_BATCH_LIMIT:
        raise ValueError("AF3 每个 JSON 文件必须包含 1–30 个任务")
    jobs = build_af3_server_jobs(
        table,
        target_sequence,
        sequence_column=sequence_column,
        name_column=name_column,
        name_prefix=name_prefix,
        model_seeds=model_seeds,
        use_structure_template=use_structure_template,
    )
    if not jobs:
        raise ValueError("表格中没有可导出的候选序列")
    effective_batch_size = batch_size if batch_size is not None else len(jobs)
    output_dir.mkdir(parents=True, exist_ok=True)
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", name_prefix).strip("_.-")
    safe_prefix = safe_prefix or "candidate"
    safe_target_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_name or "").strip("_.-")
    file_prefix = (
        f"{safe_prefix}_{safe_target_name}" if safe_target_name else safe_prefix
    )
    paths: list[Path] = []
    for offset in range(0, len(jobs), effective_batch_size):
        batch = jobs[offset : offset + effective_batch_size]
        start = offset + 1
        end = offset + len(batch)
        path = output_dir / f"{file_prefix}_AF3_{start}-{end}.json"
        path.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def write_af3_server_single_prediction_json(
    output_dir: Path,
    *,
    task_name: str,
    target_name: str,
    target_sequence: str,
    candidate_name: str,
    candidate_sequence: str,
    model_seeds: list[int] | None = None,
    use_structure_template: bool = True,
) -> Path:
    """Write one AlphaFold Server v3 input for a directly entered protein pair.

    The generated JSON remains a normal AF3 Server input file, so direct entry and
    batch export always use the same validated serialization path.
    """

    table = ParsedTextTable(
        headers=["name", "sequence"],
        rows=[[candidate_name, candidate_sequence]],
        delimiter="direct_entry",
    )
    paths = write_af3_server_json_batches(
        output_dir,
        table,
        target_sequence,
        target_name=target_name,
        sequence_column=1,
        name_column=0,
        name_prefix=task_name,
        batch_size=1,
        model_seeds=model_seeds,
        use_structure_template=use_structure_template,
    )
    return paths[0]


def write_af3_json_from_boltz_yaml_batch(
    yaml_source: Path,
    output_path: Path,
    *,
    max_jobs: int = AF3_YAML_BATCH_LIMIT,
    use_structure_template: bool = True,
) -> Path:
    """Combine standard protein-only Boltz YAML inputs into one AF3 Server JSON.

    Input filenames become AF3 job names.  Boltz constraints are deliberately
    rejected: AlphaFold Server JSON has no equivalent syntax, so discarding them
    would create a job with different scientific meaning.
    """

    if not 1 <= int(max_jobs) <= AF3_YAML_BATCH_LIMIT:
        raise ValueError(f"一次最多可合并 {AF3_YAML_BATCH_LIMIT} 个 YAML 任务")
    source = yaml_source.expanduser()
    if not source.exists():
        raise FileNotFoundError(f"未找到 YAML 来源：{source}")
    paths = _yaml_input_paths(source)
    if not paths:
        raise ValueError("所选位置没有找到 .yaml 或 .yml 文件")
    if len(paths) > max_jobs:
        raise ValueError(f"检测到 {len(paths)} 个 YAML，超过本次上限 {max_jobs}")

    payload: list[dict[str, object]] = []
    used_names: set[str] = set()
    for path in paths:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise ValueError(f"无法读取 YAML：{path.name}：{exc}") from exc
        job = _boltz_yaml_to_af3_server_job(
            raw,
            source_name=path.stem,
            use_structure_template=use_structure_template,
        )
        name = str(job["name"])
        if name in used_names:
            raise ValueError(
                f"存在同名 YAML 任务“{name}”；请先重命名后再合并，避免服务器结果混淆"
            )
        used_names.add(name)
        payload.append(job)

    destination = output_path.expanduser()
    if destination.suffix.casefold() != ".json":
        destination = destination.with_suffix(".json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.writing")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(destination)
    return destination


def _yaml_input_paths(source: Path) -> list[Path]:
    if source.is_file():
        return [source] if source.suffix.casefold() in {".yaml", ".yml"} else []
    return sorted(
        path
        for path in source.rglob("*")
        if path.is_file() and path.suffix.casefold() in {".yaml", ".yml"}
    )


def _boltz_yaml_to_af3_server_job(
    raw: object,
    *,
    source_name: str,
    use_structure_template: bool,
) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise ValueError(f"{source_name}.yaml 不是标准 Boltz YAML 对象")
    if raw.get("constraints"):
        raise ValueError(
            f"{source_name}.yaml 包含 constraints；AF3 JSON 无等价字段，不能安全转换"
        )
    sequences = raw.get("sequences")
    if not isinstance(sequences, list) or not sequences:
        raise ValueError(f"{source_name}.yaml 缺少 protein sequences")

    entities: list[dict[str, object]] = []
    for index, row in enumerate(sequences, start=1):
        if not isinstance(row, dict) or set(row) != {"protein"}:
            raise ValueError(
                f"{source_name}.yaml 的第 {index} 条实体不是纯 protein；请使用 AF3 直接提交功能"
            )
        protein = row.get("protein")
        if not isinstance(protein, dict):
            raise ValueError(f"{source_name}.yaml 的第 {index} 条 protein 无效")
        sequence = _normalise_protein_sequence(
            str(protein.get("sequence", "")), label=f"{source_name} 第 {index} 条蛋白"
        )
        identifiers = protein.get("id")
        count = len(identifiers) if isinstance(identifiers, list) else 1
        if count < 1:
            raise ValueError(f"{source_name}.yaml 的第 {index} 条 protein 没有有效链 ID")
        entities.append(
            {
                "proteinChain": {
                    "sequence": sequence,
                    "count": count,
                    "useStructureTemplate": bool(use_structure_template),
                }
            }
        )

    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_name).strip("_.-") or "boltz_job"
    return {
        "name": name,
        "modelSeeds": [],
        "sequences": entities,
        "dialect": "alphafoldserver",
        "version": 1,
    }


def _normalise_nucleic_acid_sequence(
    value: str,
    *,
    alphabet: frozenset[str],
    label: str,
) -> str:
    sequence = "".join(value.split()).upper()
    invalid = sorted(set(sequence) - alphabet)
    if not sequence or invalid:
        detail = f"，含无效字符：{''.join(invalid)}" if invalid else ""
        raise ValueError(f"{label}不是有效序列{detail}")
    return sequence


def _af3_server_entity_payload(entity: Af3ServerEntity, *, index: int) -> dict[str, object]:
    try:
        count = int(entity.count)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"第 {index} 个实体的拷贝数必须是正整数") from exc
    if count < 1:
        raise ValueError(f"第 {index} 个实体的拷贝数必须是正整数")

    entity_type = entity.entity_type
    if entity_type == "protein":
        return {
            "proteinChain": {
                "sequence": _normalise_protein_sequence(
                    entity.value, label=f"第 {index} 个蛋白质实体"
                ),
                "count": count,
                "useStructureTemplate": bool(entity.use_template),
            }
        }
    if entity_type == "dna":
        return {
            "dnaSequence": {
                "sequence": _normalise_nucleic_acid_sequence(
                    entity.value,
                    alphabet=frozenset("ACGT"),
                    label=f"第 {index} 个 DNA 实体",
                ),
                "count": count,
            }
        }
    if entity_type == "rna":
        return {
            "rnaSequence": {
                "sequence": _normalise_nucleic_acid_sequence(
                    entity.value,
                    alphabet=frozenset("ACGU"),
                    label=f"第 {index} 个 RNA 实体",
                ),
                "count": count,
            }
        }
    code = entity.value.strip().upper()
    if not code or not re.fullmatch(r"(?:CCD_)?[A-Z0-9]{1,10}", code):
        label = "配体 CCD 代码" if entity_type == "ligand" else "离子代码"
        raise ValueError(f"第 {index} 个实体的{label}无效")
    if entity_type == "ligand":
        return {
            "ligand": {
                "ligand": code if code.startswith("CCD_") else f"CCD_{code}",
                "count": count,
            }
        }
    if entity_type == "ion":
        return {"ion": {"ion": code.removeprefix("CCD_"), "count": count}}
    raise ValueError(f"第 {index} 个实体类型不受支持：{entity_type}")


def write_af3_server_direct_json(
    output_dir: Path,
    *,
    task_name: str,
    entities: list[Af3ServerEntity],
    model_seeds: list[int] | None = None,
) -> Path:
    """Write one standard AlphaFold Server v3 job from generic entities."""

    name = task_name.strip()
    if not name:
        raise ValueError("请填写任务名称")
    if not entities:
        raise ValueError("请至少添加一个实体")
    seeds = [] if model_seeds is None else [int(seed) for seed in model_seeds]
    if any(seed < 0 for seed in seeds):
        raise ValueError("AF3 modelSeeds 只能包含非负整数")
    payload = [
        {
            "name": name,
            "modelSeeds": seeds,
            "sequences": [
                _af3_server_entity_payload(entity, index=index)
                for index, entity in enumerate(entities, start=1)
            ],
            "dialect": "alphafoldserver",
            "version": 1,
        }
    ]
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_.-") or "af3"
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{safe_name}_AF3.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


_AF3_PAIRED_BATCH_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("name", "task_name", "candidate_name", "id", "名称", "任务名称"),
    "target_sequence": (
        "target_sequence",
        "antigen_sequence",
        "target",
        "靶链序列",
        "靶蛋白序列",
    ),
    "heavy_sequence": (
        "vh_sequence",
        "heavy_sequence",
        "heavy_chain_sequence",
        "heavy_or_vhh_sequence",
        "重链序列",
        "vh序列",
    ),
    "light_sequence": (
        "vl_sequence",
        "light_sequence",
        "light_chain_sequence",
        "轻链序列",
        "vl序列",
    ),
}


def _read_named_table_rows(path: Path) -> list[dict[str, str]]:
    source = path.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"未找到批量预测表：{source}")
    suffix = source.suffix.casefold()
    if suffix in {".csv", ".tsv"}:
        delimiter = "\t" if suffix == ".tsv" else ","
        with source.open(encoding="utf-8-sig", newline="") as handle:
            return [
                {str(key or "").strip(): str(value or "").strip() for key, value in row.items()}
                for row in csv.DictReader(handle, delimiter=delimiter)
            ]
    if suffix in {".xlsx", ".xlsm"}:
        try:
            import pandas as pd  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("读取Excel批量表需要安装pandas和openpyxl") from exc
        frame = pd.read_excel(source, dtype=str, keep_default_na=False)
        return [
            {str(key).strip(): str(value or "").strip() for key, value in row.items()}
            for row in frame.to_dict(orient="records")
        ]
    raise ValueError("批量预测表仅支持CSV、TSV、XLSX或XLSM")


def read_af3_paired_antibody_batch(path: Path) -> list[Af3PairedAntibodyBatchRow]:
    """Read target/VH/VL rows without concatenating the three protein chains."""

    raw_rows = _read_named_table_rows(path)
    if not raw_rows:
        raise ValueError("批量预测表没有数据行")
    normalized_headers = {
        str(header).strip().casefold()
        for header in raw_rows[0]
        if str(header).strip()
    }
    selected_headers: dict[str, str] = {}
    for field, aliases in _AF3_PAIRED_BATCH_ALIASES.items():
        matched = next((alias for alias in aliases if alias.casefold() in normalized_headers), None)
        if matched is None:
            raise ValueError(
                "批量预测表缺少列："
                + {
                    "name": "name",
                    "target_sequence": "target_sequence",
                    "heavy_sequence": "vh_sequence",
                    "light_sequence": "vl_sequence",
                }[field]
            )
        selected_headers[field] = matched.casefold()

    rows: list[Af3PairedAntibodyBatchRow] = []
    used_names: set[str] = set()
    for row_number, raw in enumerate(raw_rows, start=2):
        row = {key.casefold(): value for key, value in raw.items()}
        if not any(value.strip() for value in row.values()):
            continue
        name = row.get(selected_headers["name"], "").strip()
        if not name:
            raise ValueError(f"批量预测表第{row_number}行缺少name")
        if name in used_names:
            raise ValueError(f"批量预测表任务名称重复：{name}")
        used_names.add(name)
        rows.append(
            Af3PairedAntibodyBatchRow(
                name=name,
                target_sequence=_normalise_protein_sequence(
                    row.get(selected_headers["target_sequence"], ""),
                    label=f"第{row_number}行靶链",
                ),
                heavy_sequence=_normalise_protein_sequence(
                    row.get(selected_headers["heavy_sequence"], ""),
                    label=f"第{row_number}行VH",
                ),
                light_sequence=_normalise_protein_sequence(
                    row.get(selected_headers["light_sequence"], ""),
                    label=f"第{row_number}行VL",
                ),
            )
        )
    if not rows:
        raise ValueError("批量预测表没有可提交的数据行")
    return rows


def write_af3_paired_antibody_batch_template(path: Path) -> Path:
    """Write an Excel-friendly CSV template for target + VH + VL batches."""

    destination = path.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("name", "target_sequence", "vh_sequence", "vl_sequence"))
        writer.writerow(
            ("example_001", "PASTE_TARGET_SEQUENCE", "PASTE_VH_SEQUENCE", "PASTE_VL_SEQUENCE")
        )
    return destination


def write_af3_paired_antibody_batch_json(
    output_dir: Path,
    *,
    task_name: str,
    table_path: Path,
    model_seeds: list[int] | None = None,
    use_structure_template: bool = True,
) -> Path:
    """Build one AF3 job array; each row remains three independent protein chains."""

    batch_name = task_name.strip()
    if not batch_name:
        raise ValueError("请填写批量任务名称")
    seeds = [] if model_seeds is None else [int(seed) for seed in model_seeds]
    if any(seed < 0 for seed in seeds):
        raise ValueError("AF3 modelSeeds只能包含非负整数")
    rows = read_af3_paired_antibody_batch(table_path)
    jobs: list[dict[str, object]] = []
    for row in rows:
        jobs.append(
            {
                "name": row.name,
                "modelSeeds": seeds,
                "sequences": [
                    _af3_server_entity_payload(
                        Af3ServerEntity(
                            "protein",
                            row.target_sequence,
                            use_template=use_structure_template,
                        ),
                        index=1,
                    ),
                    _af3_server_entity_payload(
                        Af3ServerEntity(
                            "protein",
                            row.heavy_sequence,
                            use_template=use_structure_template,
                        ),
                        index=2,
                    ),
                    _af3_server_entity_payload(
                        Af3ServerEntity(
                            "protein",
                            row.light_sequence,
                            use_template=use_structure_template,
                        ),
                        index=3,
                    ),
                ],
                "dialect": "alphafoldserver",
                "version": 1,
            }
        )
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", batch_name).strip("_.-") or "af3_batch"
    destination = output_dir.expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / f"{safe_name}_AF3_batch.json"
    path.write_text(json.dumps(jobs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _native_protein_sequence_tuple(payload: object) -> tuple[str, ...] | None:
    if not isinstance(payload, dict) or payload.get("dialect") != "alphafold3":
        return None
    entities = payload.get("sequences")
    if not isinstance(entities, list):
        return None
    sequences: list[str] = []
    for entity in entities:
        if not isinstance(entity, dict):
            return None
        protein = entity.get("protein")
        if not isinstance(protein, dict):
            return None
        sequence = protein.get("sequence")
        if not isinstance(sequence, str):
            return None
        for field in ("unpairedMsa", "pairedMsa", "templates"):
            if field not in protein:
                return None
        sequences.append("".join(sequence.split()).upper())
    return tuple(sequences)


def _private_complex_digest(sequences: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for sequence in sequences:
        encoded = sequence.encode("ascii")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def _unique_deterministic_seeds(
    *, task_name: str, complex_digest: str, count: int, reserved: set[int]
) -> list[int]:
    seeds: list[int] = []
    attempt = 0
    while len(seeds) < count:
        material = f"{task_name}\0{complex_digest}\0{attempt}".encode()
        candidate = int.from_bytes(hashlib.sha256(material).digest()[:4], "big")
        candidate &= 0x7FFF_FFFF
        attempt += 1
        if candidate in reserved:
            continue
        reserved.add(candidate)
        seeds.append(candidate)
    return seeds


def write_af3_paired_multiseed_reuse_directory(
    output_dir: Path,
    *,
    task_name: str,
    table_path: Path,
    precomputed_paths: list[Path],
    seeds_per_complex: int,
    expected_repetitions: int | None = None,
) -> Path:
    """Collapse repeated target/VH/VL rows and reuse exact precomputed AF3 features.

    The generated audit manifest contains only counts, filenames and cryptographic
    fingerprints. Protein sequences remain exclusively inside AF3 input files.
    """

    batch_name = task_name.strip()
    if not batch_name:
        raise ValueError("task_name must not be empty")
    if seeds_per_complex < 1:
        raise ValueError("seeds_per_complex must be positive")
    if expected_repetitions is not None and expected_repetitions < 1:
        raise ValueError("expected_repetitions must be positive")

    rows = read_af3_paired_antibody_batch(table_path)
    grouped: dict[tuple[str, str, str], list[Af3PairedAntibodyBatchRow]] = {}
    for row in rows:
        key = (row.target_sequence, row.heavy_sequence, row.light_sequence)
        grouped.setdefault(key, []).append(row)
    repetitions = [len(items) for items in grouped.values()]
    if expected_repetitions is not None and any(
        count != expected_repetitions for count in repetitions
    ):
        raise ValueError(
            "not every unique complex has the expected number of repeated rows: "
            f"{repetitions}"
        )

    source_index: dict[tuple[str, ...], tuple[Path, dict[str, object]]] = {}
    reserved_seeds: set[int] = set()
    for path in sorted(item.expanduser().resolve() for item in precomputed_paths):
        payload = json.loads(path.read_text(encoding="utf-8"))
        sequence_tuple = _native_protein_sequence_tuple(payload)
        if sequence_tuple is None:
            continue
        if isinstance(payload, dict):
            for seed in payload.get("modelSeeds", []):
                if isinstance(seed, int) and seed >= 0:
                    reserved_seeds.add(seed)
            source_index.setdefault(sequence_tuple, (path, payload))

    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", batch_name).strip("_.-")
    safe_name = safe_name or "af3_paired_multiseed"
    destination = output_dir.expanduser().resolve()
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"output directory is not empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)

    manifest_jobs: list[dict[str, object]] = []
    for index, (sequence_tuple, repeated_rows) in enumerate(grouped.items(), start=1):
        source = source_index.get(sequence_tuple)
        if source is None:
            raise ValueError(f"no exact precomputed AF3 feature match for complex {index}")
        source_path, source_payload = source
        complex_digest = _private_complex_digest(sequence_tuple)
        seeds = _unique_deterministic_seeds(
            task_name=batch_name,
            complex_digest=complex_digest,
            count=seeds_per_complex,
            reserved=reserved_seeds,
        )
        job_name = f"{safe_name}_lead{index}_{seeds_per_complex}seeds"
        prepared = copy.deepcopy(source_payload)
        prepared["name"] = job_name
        prepared["modelSeeds"] = seeds
        output_name = f"{job_name}.json"
        (destination / output_name).write_text(
            json.dumps(prepared, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest_jobs.append(
            {
                "job_name": job_name,
                "input_file": output_name,
                "complex_sha256": complex_digest,
                "source_file": source_path.name,
                "repetitions_collapsed": len(repeated_rows),
                "model_seeds": seeds,
            }
        )

    source_table = table_path.expanduser().resolve()
    manifest = {
        "schema_version": 1,
        "task_name": batch_name,
        "source_table": source_table.name,
        "source_table_sha256": hashlib.sha256(source_table.read_bytes()).hexdigest(),
        "input_rows": len(rows),
        "unique_complexes": len(grouped),
        "repetitions_per_complex": repetitions,
        "seeds_per_complex": seeds_per_complex,
        "features_reused": True,
        "jobs": manifest_jobs,
    }
    (destination / "reuse_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return destination


def _number(value: str) -> int | float | None:
    stripped = value.strip()
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", stripped):
        return None
    number = float(stripped)
    return int(number) if number.is_integer() else number


def write_table_xlsx(path: Path, table: ParsedTextTable) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}.updating.xlsx")
    workbook = xlsxwriter.Workbook(temporary)
    sheet = workbook.add_worksheet("数据")
    sheet.hide_gridlines(2)
    sheet.freeze_panes(1, 0)

    header_format = workbook.add_format(
        {
            "bg_color": "#245B78",
            "font_color": "#FFFFFF",
            "bold": True,
            "align": "center",
            "valign": "vcenter",
            "border": 1,
            "border_color": "#194158",
        }
    )
    text_format = workbook.add_format(
        {"font_color": "#172033", "bottom": 1, "bottom_color": "#D8E1E8"}
    )
    sequence_format = workbook.add_format(
        {
            "font_name": "Consolas",
            "font_color": "#172033",
            "bottom": 1,
            "bottom_color": "#D8E1E8",
        }
    )
    number_format = workbook.add_format(
        {
            "num_format": "0.########",
            "align": "center",
            "font_color": "#172033",
            "bottom": 1,
            "bottom_color": "#D8E1E8",
        }
    )

    for column, header in enumerate(table.headers):
        sheet.write(0, column, header, header_format)
    for row_index, row in enumerate(table.rows, 1):
        for column, value in enumerate(row):
            number = _number(value)
            if number is not None:
                sheet.write_number(row_index, column, number, number_format)
            else:
                fmt = sequence_format if len(value) >= 40 else text_format
                sheet.write(row_index, column, value, fmt)

    for column, header in enumerate(table.headers):
        observed = [len(header), *(len(row[column]) for row in table.rows[:200])]
        width = min(max(observed, default=10) + 2, 72)
        if "序列" in header:
            width = max(width, 60)
        sheet.set_column(column, column, max(10, width))
    sheet.set_row(0, 24)
    if table.rows:
        sheet.autofilter(0, 0, len(table.rows), len(table.headers) - 1)
    workbook.close()
    temporary.replace(path)
    return path
