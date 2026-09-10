from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from il18_screen.prediction_inputs import (
    PREDICTION_BATCH_COLUMNS,
    PredictionEntity,
    PredictionTask,
    expand_seed_values,
    read_prediction_batch,
    task_to_esmfold2_sequence,
    write_af3_prediction_batch,
    write_boltz_prediction_batch,
    write_prediction_batch_template,
)

PROTEIN_A = "ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY"
PROTEIN_B = "YWVTSRQPNMLKIHGFEDCAYWVTSRQPNMLKIHGFEDCA"


def test_shared_batch_template_round_trips_multiple_entities_and_copies(
    tmp_path: Path,
) -> None:
    source = tmp_path / "prediction_tasks.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(PREDICTION_BATCH_COLUMNS)
        writer.writerow(
            (
                2,
                "monomer_b",
                1,
                "Protein",
                1,
                PROTEIN_B,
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
            )
        )
        writer.writerow(
            (
                1,
                "complex_a",
                2,
                "Protein",
                2,
                PROTEIN_B,
                "false",
                1,
                "Protein",
                1,
                PROTEIN_A,
                "true",
                "",
                "",
                "",
                "",
                "",
            )
        )

    tasks = read_prediction_batch(source, engine="alphafold3")

    assert tasks == (
        PredictionTask(
            name="complex_a",
            entities=(
                PredictionEntity("protein", PROTEIN_A, copies=1, use_template=True),
                PredictionEntity("protein", PROTEIN_B, copies=2, use_template=False),
            ),
        ),
        PredictionTask(
            name="monomer_b",
            entities=(
                PredictionEntity("protein", PROTEIN_B, copies=1, use_template=True),
            ),
        ),
    )


def test_shared_template_is_excel_friendly_and_engine_neutral(tmp_path: Path) -> None:
    path = write_prediction_batch_template(
        tmp_path / "three_models_prediction_template.csv"
    )

    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    header = path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == ",".join(PREDICTION_BATCH_COLUMNS)
    assert header.startswith("rank,task_name,entity_1_order,entity_1_type")
    assert "entity_3_value" in header
    assert "target" not in header.casefold()
    assert "vhh" not in header.casefold()


def test_shared_xlsx_template_uses_one_task_per_row(tmp_path: Path) -> None:
    path = write_prediction_batch_template(
        tmp_path / "three_models_prediction_template.xlsx"
    )

    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook.active
    header = tuple(cell.value for cell in next(sheet.iter_rows()))

    assert sheet.title == "横向预测任务"
    assert header == PREDICTION_BATCH_COLUMNS
    tasks = read_prediction_batch(path, engine="alphafold3")
    assert [task.name for task in tasks] == ["example_complex", "example_monomer"]
    assert [len(task.entities) for task in tasks] == [3, 1]


def test_legacy_vertical_batch_table_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "legacy.csv"
    source.write_text(
        "task_name,entity_order,entity_type,copies,value,use_template\n"
        f"complex_a,1,Protein,1,{PROTEIN_A},true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="旧竖向批量表已停用"):
        read_prediction_batch(source, engine="alphafold3")


def test_horizontal_batch_requires_complete_entity_groups(tmp_path: Path) -> None:
    source = tmp_path / "partial.csv"
    source.write_text(
        "rank,task_name,entity_1_order,entity_1_type,entity_1_copies,"
        "entity_1_value,entity_1_use_template\n"
        "1,broken,1,Protein,1,,true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="实体1字段不完整"):
        read_prediction_batch(source, engine="alphafold3")


def test_non_protein_entities_are_rejected_before_esm_or_boltz_submission(
    tmp_path: Path,
) -> None:
    source = tmp_path / "bad.csv"
    source.write_text(
        "rank,task_name,entity_1_order,entity_1_type,entity_1_copies,"
        "entity_1_value,entity_1_use_template\n"
        "1,mixed,1,DNA,1,ACGTACGT,true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="只支持 Protein"):
        read_prediction_batch(source, engine="esmfold2")
    with pytest.raises(ValueError, match="只支持 Protein"):
        read_prediction_batch(source, engine="boltz2")


def test_one_shared_task_serializes_to_each_models_real_input_contract(
    tmp_path: Path,
) -> None:
    task = PredictionTask(
        name="protein_complex",
        entities=(
            PredictionEntity("protein", PROTEIN_A, copies=1),
            PredictionEntity("protein", PROTEIN_B, copies=2),
        ),
    )

    af3_dir = write_af3_prediction_batch(
        tmp_path / "af3",
        tasks=(task,),
        model_seeds=(7, 8),
    )
    af3_payload = json.loads(next(af3_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert af3_payload[0]["modelSeeds"] == [7, 8]
    assert [item["proteinChain"]["count"] for item in af3_payload[0]["sequences"]] == [1, 2]

    assert task_to_esmfold2_sequence(task) == ":".join(
        (PROTEIN_A, PROTEIN_B, PROTEIN_B)
    )

    boltz_dir = write_boltz_prediction_batch(tmp_path / "boltz", tasks=(task,))
    boltz_payload = yaml.safe_load(next(boltz_dir.glob("*.yaml")).read_text(encoding="utf-8"))
    assert [entry["protein"]["id"] for entry in boltz_payload["sequences"]] == [
        "A",
        "B",
        "C",
    ]
    assert all(
        entry["protein"]["msa"] == "empty"
        for entry in boltz_payload["sequences"]
    )

    boltz_auto_dir = write_boltz_prediction_batch(
        tmp_path / "boltz-auto",
        tasks=(task,),
        msa_mode="auto",
    )
    boltz_auto = yaml.safe_load(
        next(boltz_auto_dir.glob("*.yaml")).read_text(encoding="utf-8")
    )
    assert all("msa" not in entry["protein"] for entry in boltz_auto["sequences"])


def test_seed_count_expands_to_independent_consecutive_seeds() -> None:
    assert expand_seed_values(42, 5) == (42, 43, 44, 45, 46)
    with pytest.raises(ValueError, match="种子数"):
        expand_seed_values(0, 0)
