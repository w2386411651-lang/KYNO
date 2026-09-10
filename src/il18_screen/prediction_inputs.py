"""Shared, model-aware task input contract for the three prediction workspaces."""

from __future__ import annotations

import csv
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .boltz_runner import MsaMode, write_boltz_protein_complex_yaml
from .text_table_tool import Af3ServerEntity, write_af3_server_direct_json

PredictionEngine = Literal["alphafold3", "esmfold2", "boltz2"]
PredictionEntityType = Literal["protein", "dna", "rna", "ligand", "ion"]

PREDICTION_BATCH_ENTITY_FIELDS = (
    "order",
    "type",
    "copies",
    "value",
    "use_template",
)
PREDICTION_BATCH_TEMPLATE_ENTITY_COUNT = 3
PREDICTION_BATCH_COLUMNS = (
    "rank",
    "task_name",
    *(
        f"entity_{entity_index}_{field}"
        for entity_index in range(1, PREDICTION_BATCH_TEMPLATE_ENTITY_COUNT + 1)
        for field in PREDICTION_BATCH_ENTITY_FIELDS
    ),
)
_HORIZONTAL_ENTITY_COLUMN = re.compile(
    r"^entity_([1-9][0-9]*)_(order|type|copies|value|use_template)$"
)
_ENTITY_TYPE_LABELS: dict[str, PredictionEntityType] = {
    "protein": "protein",
    "蛋白": "protein",
    "蛋白质": "protein",
    "dna": "dna",
    "rna": "rna",
    "ligand": "ligand",
    "配体": "ligand",
    "ion": "ion",
    "离子": "ion",
}
_TRUE_VALUES = frozenset({"1", "true", "yes", "y", "是"})
_FALSE_VALUES = frozenset({"0", "false", "no", "n", "否"})


@dataclass(frozen=True)
class PredictionEntity:
    """One entity in a single prediction task."""

    entity_type: PredictionEntityType
    value: str
    copies: int = 1
    use_template: bool = True


@dataclass(frozen=True)
class PredictionTask:
    """One monomer or complex submitted as one model task."""

    name: str
    entities: tuple[PredictionEntity, ...]


def expand_seed_values(first_seed: int, seed_count: int) -> tuple[int, ...]:
    """Return deterministic independent seeds used consistently by all engines."""

    if isinstance(first_seed, bool) or not isinstance(first_seed, int) or first_seed < 0:
        raise ValueError("随机种子必须是非负整数")
    if (
        isinstance(seed_count, bool)
        or not isinstance(seed_count, int)
        or not 1 <= seed_count <= 100
    ):
        raise ValueError("种子数必须在 1–100 之间")
    final_seed = first_seed + seed_count - 1
    if final_seed > 2**31 - 1:
        raise ValueError("随机种子范围超出模型允许值")
    return tuple(range(first_seed, final_seed + 1))


def _read_named_rows(path: Path) -> list[dict[str, str]]:
    source = path.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"找不到批量预测表：{source}")
    suffix = source.suffix.casefold()
    if suffix in {".csv", ".tsv"}:
        delimiter = "\t" if suffix == ".tsv" else ","
        with source.open(encoding="utf-8-sig", newline="") as handle:
            return [
                {
                    str(key or "").strip(): str(value or "").strip()
                    for key, value in row.items()
                }
                for row in csv.DictReader(handle, delimiter=delimiter)
            ]
    if suffix in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("读取 Excel 批量表需要 openpyxl") from exc
        workbook = load_workbook(source, read_only=True, data_only=True)
        sheet = workbook.active
        values = list(sheet.iter_rows(values_only=True))
        if not values:
            return []
        headers = [str(value or "").strip() for value in values[0]]
        return [
            {
                header: str(value or "").strip()
                for header, value in zip(headers, row, strict=False)
                if header
            }
            for row in values[1:]
        ]
    raise ValueError("批量预测表仅支持 CSV、TSV、XLSX 或 XLSM")


def _boolean(value: str, *, row_number: int) -> bool:
    cleaned = value.strip().casefold()
    if not cleaned:
        return True
    if cleaned in _TRUE_VALUES:
        return True
    if cleaned in _FALSE_VALUES:
        return False
    raise ValueError(f"批量预测表第{row_number}行 use_template 必须是 true 或 false")


def _engine_entity_check(entity_type: PredictionEntityType, engine: PredictionEngine) -> None:
    if engine in {"esmfold2", "boltz2"} and entity_type != "protein":
        display = "ESMFold2" if engine == "esmfold2" else "Boltz-2"
        raise ValueError(f"{display} 当前输入合同只支持 Protein 实体")


def _horizontal_entity_indices(headers: set[str]) -> tuple[int, ...]:
    legacy_columns = {"entity_order", "entity_type", "copies", "value", "use_template"}
    if legacy_columns.issubset(headers):
        raise ValueError(
            "旧竖向批量表已停用；请下载新的横向模板，每个任务只占一行"
        )

    missing_task_columns = [name for name in ("rank", "task_name") if name not in headers]
    if missing_task_columns:
        raise ValueError("横向批量预测表缺少列：" + "、".join(missing_task_columns))

    malformed = sorted(
        name
        for name in headers
        if name.startswith("entity_") and _HORIZONTAL_ENTITY_COLUMN.fullmatch(name) is None
    )
    if malformed:
        raise ValueError("横向批量预测表实体列名称无效：" + "、".join(malformed))

    entity_indices = sorted(
        {
            int(match.group(1))
            for name in headers
            if (match := _HORIZONTAL_ENTITY_COLUMN.fullmatch(name)) is not None
        }
    )
    if not entity_indices:
        raise ValueError("横向批量预测表至少需要一组 entity_1_* 实体列")
    expected_indices = list(range(1, entity_indices[-1] + 1))
    if entity_indices != expected_indices:
        raise ValueError("横向批量预测表的实体编号必须从 1 开始连续排列")

    for entity_index in entity_indices:
        missing = [
            f"entity_{entity_index}_{field}"
            for field in PREDICTION_BATCH_ENTITY_FIELDS
            if f"entity_{entity_index}_{field}" not in headers
        ]
        if missing:
            raise ValueError(
                f"横向批量预测表的实体{entity_index}缺少列：" + "、".join(missing)
            )
    return tuple(entity_indices)


def read_prediction_batch(
    path: Path,
    *,
    engine: PredictionEngine,
) -> tuple[PredictionTask, ...]:
    """Read one complete prediction task per row and validate it locally."""

    raw_rows = _read_named_rows(path)
    if not raw_rows:
        raise ValueError("批量预测表没有数据行")
    headers = {str(name).strip().casefold() for name in raw_rows[0]}
    entity_indices = _horizontal_entity_indices(headers)

    ranked_tasks: list[tuple[int, PredictionTask]] = []
    seen_ranks: set[int] = set()
    seen_task_names: set[str] = set()
    for row_number, raw in enumerate(raw_rows, start=2):
        row = {str(key).strip().casefold(): str(value).strip() for key, value in raw.items()}
        if not any(row.values()):
            continue

        rank_text = row.get("rank", "").strip()
        try:
            rank = int(rank_text)
        except ValueError as exc:
            raise ValueError(f"横向批量预测表第{row_number}行 rank 必须是正整数") from exc
        if rank < 1:
            raise ValueError(f"横向批量预测表第{row_number}行 rank 必须是正整数")
        if rank in seen_ranks:
            raise ValueError(f"横向批量预测表 rank {rank} 重复")
        seen_ranks.add(rank)

        task_name = row.get("task_name", "").strip()
        if not task_name:
            raise ValueError(f"横向批量预测表第{row_number}行缺少 task_name")
        if task_name in seen_task_names:
            raise ValueError(f"横向批量预测表 task_name {task_name} 重复")
        seen_task_names.add(task_name)

        entities: dict[int, PredictionEntity] = {}
        for entity_index in entity_indices:
            prefix = f"entity_{entity_index}_"
            entity_values = {
                field: row.get(prefix + field, "").strip()
                for field in PREDICTION_BATCH_ENTITY_FIELDS
            }
            if not any(entity_values.values()):
                continue
            missing_values = [
                field
                for field in ("order", "type", "copies", "value")
                if not entity_values[field]
            ]
            if missing_values:
                raise ValueError(
                    f"横向批量预测表第{row_number}行实体{entity_index}字段不完整："
                    + "、".join(missing_values)
                )

            type_text = entity_values["type"].casefold()
            entity_type = _ENTITY_TYPE_LABELS.get(type_text)
            if entity_type is None:
                raise ValueError(
                    f"横向批量预测表第{row_number}行实体{entity_index}类型不受支持"
                )
            _engine_entity_check(entity_type, engine)
            try:
                order = int(entity_values["order"])
                copies = int(entity_values["copies"])
            except ValueError as exc:
                raise ValueError(
                    f"横向批量预测表第{row_number}行实体{entity_index}的 order 和 copies 必须是整数"
                ) from exc
            if not 1 <= order <= 999:
                raise ValueError(
                    f"横向批量预测表第{row_number}行实体{entity_index}的 order 必须在 1–999 之间"
                )
            if not 1 <= copies <= 999:
                raise ValueError(
                    f"横向批量预测表第{row_number}行实体{entity_index}的 copies 必须在 1–999 之间"
                )
            if order in entities:
                raise ValueError(f"任务 {task_name} 的 entity_order {order} 重复")
            entities[order] = PredictionEntity(
                entity_type=entity_type,
                value=entity_values["value"],
                copies=copies,
                use_template=_boolean(
                    entity_values["use_template"],
                    row_number=row_number,
                ),
            )

        if not entities:
            raise ValueError(f"横向批量预测表第{row_number}行没有实体")
        ranked_tasks.append(
            (
                rank,
                PredictionTask(
                    name=task_name,
                    entities=tuple(entity for _order, entity in sorted(entities.items())),
                ),
            )
        )

    if not ranked_tasks:
        raise ValueError("批量预测表没有可提交任务")
    return tuple(task for _rank, task in sorted(ranked_tasks, key=lambda item: item[0]))


def write_prediction_batch_template(path: Path) -> Path:
    """Write one-task-per-row template shared by all three prediction engines."""

    destination = path.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    rows = (
        PREDICTION_BATCH_COLUMNS,
        (
            1,
            "example_complex",
            1,
            "Protein",
            1,
            "PASTE_SEQUENCE_1",
            "true",
            2,
            "Protein",
            1,
            "PASTE_SEQUENCE_2",
            "true",
            3,
            "Protein",
            1,
            "PASTE_SEQUENCE_3",
            "true",
        ),
        (
            2,
            "example_monomer",
            1,
            "Protein",
            1,
            "PASTE_SEQUENCE",
            "true",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ),
    )
    if destination.suffix.casefold() in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("生成 Excel 批量模板需要 openpyxl") from exc
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "横向预测任务"
        for row in rows:
            sheet.append(row)
        sheet.freeze_panes = "A2"
        final_column = get_column_letter(len(PREDICTION_BATCH_COLUMNS))
        sheet.auto_filter.ref = f"A1:{final_column}{len(rows)}"
        widths = (10, 24, *((14, 16, 10, 72, 16) * PREDICTION_BATCH_TEMPLATE_ENTITY_COUNT))
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        workbook.save(destination)
        return destination
    if destination.suffix.casefold() not in {".csv", ".tsv"}:
        destination = destination.with_suffix(".csv")
    delimiter = "\t" if destination.suffix.casefold() == ".tsv" else ","
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle, delimiter=delimiter).writerows(rows)
    return destination


def _safe_filename(value: str, fallback: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip()).strip("_.-")
    return safe[:96].rstrip("_.-") or fallback


def _empty_create_only_directory(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise FileExistsError(f"输出目录已包含文件：{path}")
    path.mkdir(parents=True, exist_ok=True)


def write_af3_prediction_batch(
    output_dir: Path,
    *,
    tasks: tuple[PredictionTask, ...],
    model_seeds: tuple[int, ...] = (),
) -> Path:
    """Serialize shared tasks to independent standard AlphaFold Server JSON files."""

    destination = output_dir.expanduser().resolve()
    _empty_create_only_directory(destination)
    used_names: set[str] = set()
    for task in tasks:
        safe = _safe_filename(task.name, "af3_task").casefold()
        if safe in used_names:
            raise ValueError("任务名称安全化后重复，请修改 task_name")
        used_names.add(safe)
        entities = [
            Af3ServerEntity(
                entity_type=entity.entity_type,  # type: ignore[arg-type]
                value=entity.value,
                count=entity.copies,
                use_template=entity.use_template,
            )
            for entity in task.entities
        ]
        write_af3_server_direct_json(
            destination,
            task_name=task.name,
            entities=entities,
            model_seeds=list(model_seeds),
        )
    return destination


def task_to_esmfold2_sequence(task: PredictionTask) -> str:
    """Expand protein copy counts to the ESMFold2 colon-separated complex contract."""

    parts: list[str] = []
    for entity in task.entities:
        _engine_entity_check(entity.entity_type, "esmfold2")
        sequence = "".join(entity.value.split()).upper().rstrip("*")
        if not sequence:
            raise ValueError(f"任务 {task.name} 含空 Protein 实体")
        parts.extend(sequence for _copy in range(entity.copies))
    if not parts:
        raise ValueError(f"任务 {task.name} 没有 Protein 实体")
    return ":".join(parts)


def _chain_id(index: int) -> str:
    return chr(ord("A") + index) if index < 26 else f"A{index - 25}"


def write_boltz_prediction_batch(
    output_dir: Path,
    *,
    tasks: tuple[PredictionTask, ...],
    msa_mode: MsaMode = "empty",
) -> Path:
    """Serialize shared protein tasks to a create-only Boltz YAML directory."""

    destination = output_dir.expanduser().resolve()
    _empty_create_only_directory(destination)
    used_names: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="kyno-boltz-prediction-") as temporary:
        temporary_dir = Path(temporary)
        generated: list[Path] = []
        for task in tasks:
            safe = _safe_filename(task.name, "boltz_task").casefold()
            if safe in used_names:
                raise ValueError("任务名称安全化后重复，请修改 task_name")
            used_names.add(safe)
            chains: list[tuple[str, str]] = []
            for entity in task.entities:
                _engine_entity_check(entity.entity_type, "boltz2")
                for _copy in range(entity.copies):
                    chains.append((_chain_id(len(chains)), entity.value))
            generated.append(
                write_boltz_protein_complex_yaml(
                    temporary_dir,
                    job_name=task.name,
                    protein_chains=chains,
                    msa_mode=msa_mode,
                )
            )
        for source in generated:
            shutil.copy2(source, destination / source.name)
    return destination


__all__ = [
    "PREDICTION_BATCH_COLUMNS",
    "PredictionEngine",
    "PredictionEntity",
    "PredictionEntityType",
    "PredictionTask",
    "expand_seed_values",
    "read_prediction_batch",
    "task_to_esmfold2_sequence",
    "write_af3_prediction_batch",
    "write_boltz_prediction_batch",
    "write_prediction_batch_template",
]
