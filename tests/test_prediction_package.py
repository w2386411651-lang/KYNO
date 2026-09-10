from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

from il18_screen.prediction_package import (
    PredictionScore,
    publish_prediction_package,
    write_scores_workbook,
)


def test_prediction_workbook_uses_numeric_five_decimal_scores_without_epitope_columns(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "scores.xlsx"

    write_scores_workbook(
        destination,
        summary_rows=[
            PredictionScore(
                rank=1,
                candidate_name="VHH_0001",
                source_tool="Boltz-2",
                best_model="model_0",
                model_count=5,
                ptm=0.81234567,
                iptm=0.73456789,
                pair_iptm=0.70123456,
                iptm_mean=0.71234567,
                iptm_std=0.01234567,
                status="success",
            )
        ],
        model_rows=[],
        task_name="batch_001",
        source_tool="Boltz-2",
    )

    assert destination.is_file()
    with zipfile.ZipFile(destination) as workbook:
        shared_strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
        styles = workbook.read("xl/styles.xml").decode("utf-8")
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")

    assert "候选汇总" in shared_strings
    assert "表位覆盖率" not in shared_strings
    assert "表位F1" not in shared_strings
    assert 'formatCode="0.00000"' in styles
    assert "0.81234567" in sheet


def test_prediction_workbook_appends_original_input_chain_sequences(tmp_path: Path) -> None:
    destination = tmp_path / "scores.xlsx"

    write_scores_workbook(
        destination,
        summary_rows=[
            PredictionScore(
                rank=1,
                candidate_name="VHH_0001",
                source_tool="Boltz-2",
                best_model="model_0",
                model_count=5,
                input_sequences=(("A", "TARGETSEQ"), ("B", "VHHSEQ")),
            )
        ],
        model_rows=[],
        task_name="batch_001",
        source_tool="Boltz-2",
    )

    with zipfile.ZipFile(destination) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")

    assert "链A原始输入序列" in strings
    assert "链B原始输入序列" in strings
    assert "TARGETSEQ" in strings
    assert "VHHSEQ" in strings


def test_boltz_package_contains_only_clean_predictions_and_scores(tmp_path: Path) -> None:
    task = tmp_path / "native_task"
    candidate = (
        task
        / "output"
        / "boltz_results_input"
        / "predictions"
        / "VHH_0001__deadbeef"
    )
    candidate.mkdir(parents=True)
    stem = "VHH_0001__deadbeef_model_0"
    (candidate / f"{stem}.cif").write_text("data_model\n", encoding="utf-8")
    (candidate / f"confidence_{stem}.json").write_text(
        """{
          "ptm": 0.81234567,
          "iptm": 0.73456789,
          "pair_chains_iptm": {
            "0": {"0": 1.0, "1": 0.71111111},
            "1": {"0": 0.70000001, "1": 1.0}
          }
        }""",
        encoding="utf-8",
    )
    (task / "input").mkdir()
    (task / "input" / "VHH_0001.yaml").write_text(
        """version: 1
sequences:
- protein:
    id: A
    sequence: TARGETSEQ
- protein:
    id: B
    sequence: VHHSEQ
""",
        encoding="utf-8",
    )
    (task / "logs").mkdir()
    (task / "logs" / "boltz.log").write_text("completed\n", encoding="utf-8")
    processed = task / "output" / "boltz_results_input" / "processed"
    processed.mkdir()
    (processed / "manifest.json").write_text("{}", encoding="utf-8")

    result = publish_prediction_package(
        task,
        tmp_path / "published" / "batch_001",
        source_tool="Boltz-2",
        include_logs=False,
    )

    assert result.scores_path == tmp_path / "published" / "batch_001" / "scores.xlsx"
    assert (
        result.predictions_dir / "VHH_0001" / "VHH_0001_model_0.cif"
    ).is_file()
    assert not (result.destination / "input").exists()
    assert not (result.destination / "output").exists()
    assert not (result.destination / "logs").exists()
    assert not any("deadbeef" in path.name for path in result.destination.rglob("*"))

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    assert "VHH_0001" in strings
    assert "TARGETSEQ" in strings
    assert "VHHSEQ" in strings
    assert "deadbeef" not in strings


def test_boltz_package_preserves_four_seed_roots_and_score_paths(tmp_path: Path) -> None:
    task = tmp_path / "native_task"
    expected_model_paths: set[str] = set()
    for seed_index in range(4):
        seed_name = f"seed-{20260808 + seed_index}"
        candidate = task / seed_name / "predictions" / "complex"
        candidate.mkdir(parents=True)
        for model_index in range(25):
            stem = f"complex_model_{model_index}"
            (candidate / f"{stem}.cif").write_text(
                f"data_{seed_name}_{model_index}\n",
                encoding="utf-8",
            )
            (candidate / f"confidence_{stem}.json").write_text(
                f'{{"ptm": 0.8, "iptm": {0.5 + model_index / 1000}}}',
                encoding="utf-8",
            )
            expected_model_paths.add(
                f"predictions/{seed_name}/complex/{stem}.cif"
            )

    destination = tmp_path / "published"
    destination.mkdir()
    result = publish_prediction_package(
        task,
        destination,
        source_tool="Boltz-2",
    )

    published_models = {
        path.relative_to(result.destination).as_posix()
        for path in result.predictions_dir.rglob("*.cif")
    }
    assert result.model_count == 100
    assert published_models == expected_model_paths
    published_contents = {
        path.read_text(encoding="utf-8")
        for path in result.predictions_dir.rglob("*.cif")
    }
    assert len(published_contents) == 100

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    for model_path in expected_model_paths:
        assert model_path in strings


def test_prediction_package_includes_logs_only_when_requested(tmp_path: Path) -> None:
    task = tmp_path / "native_task"
    candidate = task / "predictions" / "VHH_0001"
    candidate.mkdir(parents=True)
    (candidate / "VHH_0001_model_0.cif").write_text("data_model\n", encoding="utf-8")
    (candidate / "confidence_VHH_0001_model_0.json").write_text(
        '{"ptm": 0.8, "iptm": 0.7}', encoding="utf-8"
    )
    logs = task / "logs"
    logs.mkdir()
    (logs / "boltz.log").write_text("completed\n", encoding="utf-8")

    result = publish_prediction_package(
        task,
        tmp_path / "published",
        source_tool="Boltz-2",
        include_logs=True,
    )

    assert (result.destination / "logs" / "boltz.log").read_text(encoding="utf-8") == (
        "completed\n"
    )


def test_compacted_server_boltz_package_keeps_pre_cleanup_five_model_statistics(
    tmp_path: Path,
) -> None:
    task = tmp_path / "downloaded_output"
    candidate = task / "predictions" / "VHH_0001"
    candidate.mkdir(parents=True)
    (candidate / "VHH_0001_model_0.cif").write_text("data_model\n", encoding="utf-8")
    (candidate / "confidence_VHH_0001_model_0.json").write_text(
        '{"ptm": 0.8, "iptm": 0.7, "pair_chains_iptm": {"0": {"1": 0.69}}}',
        encoding="utf-8",
    )
    (task / ".kyno_boltz_batch_summary.json").write_text(
        """{
          "candidates": [{
            "rank": 1,
            "candidate_name": "VHH_0001",
            "model_count": 5,
            "ptm": 0.81234567,
            "iptm": 0.73456789,
            "pair_iptm_min": 0.71111111,
            "iptm_mean": 0.72,
            "iptm_std": 0.01,
            "top_model_path": "VHH_0001/VHH_0001_model_0.cif"
          }]
        }""",
        encoding="utf-8",
    )

    result = publish_prediction_package(
        task,
        tmp_path / "published",
        source_tool="Boltz-2",
    )

    assert result.model_count == 1
    with zipfile.ZipFile(result.scores_path) as workbook:
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "0.73456789" in sheet
    assert ">5<" in sheet


def test_af3_package_uses_the_same_final_layout_and_excludes_data_pipeline_json(
    tmp_path: Path,
) -> None:
    task = tmp_path / "af3_native_task"
    candidate = task / "output" / "AF3_VHH_0002"
    candidate.mkdir(parents=True)
    (candidate / "AF3_VHH_0002_model.cif").write_text("data_best\n", encoding="utf-8")
    (candidate / "AF3_VHH_0002_summary_confidences.json").write_text(
        """{
          "ptm": 0.82345678,
          "iptm": 0.76543219,
          "chain_pair_iptm": [[1.0, 0.74444444], [0.73333333, 1.0]]
        }""",
        encoding="utf-8",
    )
    (candidate / "AF3_VHH_0002_confidences.json").write_text("{}", encoding="utf-8")
    (candidate / "AF3_VHH_0002_data.json").write_text("{}", encoding="utf-8")
    for sample, iptm in enumerate((0.76, 0.75, 0.74, 0.73, 0.72)):
        sample_dir = candidate / f"seed-42_sample-{sample}"
        sample_dir.mkdir()
        prefix = f"AF3_VHH_0002_seed-42_sample-{sample}"
        (sample_dir / f"{prefix}_model.cif").write_text(
            f"data_sample_{sample}\n", encoding="utf-8"
        )
        (sample_dir / f"{prefix}_summary_confidences.json").write_text(
            f'{{"ptm": 0.8, "iptm": {iptm}, "chain_pair_iptm": [[1, 0.7], [0.69, 1]]}}',
            encoding="utf-8",
        )
        (sample_dir / f"{prefix}_confidences.json").write_text("{}", encoding="utf-8")

    result = publish_prediction_package(
        task,
        tmp_path / "published" / "af3_batch_001",
        source_tool="AlphaFold 3",
    )

    assert result.candidate_count == 1
    assert result.model_count == 5
    assert (result.predictions_dir / "AF3_VHH_0002" / "AF3_VHH_0002_model.cif").is_file()
    assert not any(path.name.endswith("_data.json") for path in result.predictions_dir.rglob("*"))
    assert not (result.destination / "input").exists()
    assert not (result.destination / "output").exists()

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
        summary_sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "AlphaFold 3" in strings
    assert "AF3_VHH_0002" in strings
    assert "0.82345678" in summary_sheet


def test_atomic_af3_tar_package_preserves_two_units_and_commit_manifests(
    tmp_path: Path,
) -> None:
    native = tmp_path / "native"
    for index, iptm in ((1, 0.71), (2, 0.82)):
        unit = native / "output" / "units" / f"unit-{index}"
        candidate = unit / "same_job"
        candidate.mkdir(parents=True)
        (unit / "COMMIT.json").write_text(
            f'{{"unit_id":"{index}"}}', encoding="utf-8"
        )
        (candidate / "same_job_model.cif").write_text(
            f"MODEL-{index}", encoding="utf-8"
        )
        (candidate / "same_job_summary_confidences.json").write_text(
            f'{{"ptm":0.8,"iptm":{iptm}}}', encoding="utf-8"
        )
        (candidate / "same_job_confidences.json").write_text(
            f'{{"unit":{index}}}', encoding="utf-8"
        )
    archive = tmp_path / "atomic.tar"
    with tarfile.open(archive, "w") as handle:
        handle.add(native / "output", arcname="output")
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with tarfile.open(archive, "r") as handle:
        handle.extractall(extracted)

    minimal = publish_prediction_package(
        extracted,
        tmp_path / "minimal",
        source_tool="AlphaFold 3",
        af3_result_mode="minimal",
    )
    balanced = publish_prediction_package(
        extracted,
        tmp_path / "balanced",
        source_tool="AlphaFold 3",
        af3_result_mode="balanced",
    )
    complete = publish_prediction_package(
        extracted,
        tmp_path / "complete",
        source_tool="AlphaFold 3",
        af3_result_mode="complete",
    )

    assert minimal.candidate_count == 2
    assert minimal.model_count == 2
    for index in (1, 2):
        relative = Path("units") / f"unit-{index}"
        assert not (minimal.predictions_dir / relative / "COMMIT.json").exists()
        assert (
            minimal.predictions_dir / relative / "SOURCE_COMMIT.json"
        ).is_file()
        assert not (balanced.predictions_dir / relative / "COMMIT.json").exists()
        assert (
            balanced.predictions_dir / relative / "SOURCE_COMMIT.json"
        ).is_file()
        assert (complete.predictions_dir / relative / "COMMIT.json").is_file()
        assert not (
            complete.predictions_dir / relative / "SOURCE_COMMIT.json"
        ).exists()
        assert (
            minimal.predictions_dir
            / relative
            / "same_job"
            / "same_job_model.cif"
        ).read_text(encoding="utf-8") == f"MODEL-{index}"
        assert not (
            minimal.predictions_dir
            / relative
            / "same_job"
            / "same_job_confidences.json"
        ).exists()
        assert (
            balanced.predictions_dir
            / relative
            / "same_job"
            / "same_job_confidences.json"
        ).is_file()


def test_atomic_af3_candidate_uses_unique_input_basename_for_sequences(
    tmp_path: Path,
) -> None:
    task = tmp_path / "native"
    candidate = task / "output" / "units" / "unit-1" / "pair_001"
    candidate.mkdir(parents=True)
    (candidate / "pair_001_model.cif").write_text("MODEL", encoding="utf-8")
    (candidate / "pair_001_summary_confidences.json").write_text(
        '{"ptm":0.8,"iptm":0.7}', encoding="utf-8"
    )
    input_dir = task / "input"
    input_dir.mkdir()
    (input_dir / "submitted.json").write_text(
        """{
  "name": "pair_001",
  "sequences": [
    {"protein": {"id": "A", "sequence": "TARGETSEQ"}},
    {"protein": {"id": "B", "sequence": "VHHSEQ"}}
  ]
}
""",
        encoding="utf-8",
    )

    result = publish_prediction_package(
        task,
        tmp_path / "published",
        source_tool="AlphaFold 3",
    )

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    assert "TARGETSEQ" in strings
    assert "VHHSEQ" in strings


def test_atomic_af3_ambiguous_input_basename_does_not_attach_sequences(
    tmp_path: Path,
) -> None:
    task = tmp_path / "native"
    candidate = task / "output" / "units" / "unit-3" / "same_job"
    candidate.mkdir(parents=True)
    (candidate / "same_job_model.cif").write_text("MODEL", encoding="utf-8")
    (candidate / "same_job_summary_confidences.json").write_text(
        '{"ptm":0.8,"iptm":0.7}', encoding="utf-8"
    )
    input_dir = task / "input"
    input_dir.mkdir()
    (input_dir / "submitted.json").write_text(
        """[
  {
    "name": "unit-1/same_job",
    "sequences": [{"protein": {"id": "A", "sequence": "FIRSTSEQ"}}]
  },
  {
    "name": "unit-2/same_job",
    "sequences": [{"protein": {"id": "A", "sequence": "SECONDSEQ"}}]
  }
]
""",
        encoding="utf-8",
    )

    result = publish_prediction_package(
        task,
        tmp_path / "published",
        source_tool="AlphaFold 3",
    )

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    assert "FIRSTSEQ" not in strings
    assert "SECONDSEQ" not in strings
