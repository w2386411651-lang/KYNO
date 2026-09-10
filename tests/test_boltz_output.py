import json
from pathlib import Path

from il18_screen.boltz_output import compact_boltz_output


def test_completed_five_sample_output_can_keep_only_ranked_model_zero(
    tmp_path: Path,
) -> None:
    prediction = tmp_path / "predictions" / "candidate"
    prediction.mkdir(parents=True)
    for model_index in range(5):
        (prediction / f"candidate_model_{model_index}.cif").write_text(
            f"data_model_{model_index}\n",
            encoding="utf-8",
        )
        (prediction / f"confidence_candidate_model_{model_index}.json").write_text(
            "{}\n",
            encoding="utf-8",
        )
    (prediction / "affinity_candidate.json").write_text("{}\n", encoding="utf-8")
    processed = tmp_path / "processed"
    processed.mkdir()
    (processed / "features.pt").write_bytes(b"features")

    result = compact_boltz_output(
        tmp_path,
        retain_top_model_only=True,
        remove_processed=True,
    )

    assert (prediction / "candidate_model_0.cif").exists()
    assert (prediction / "confidence_candidate_model_0.json").exists()
    assert (prediction / "affinity_candidate.json").exists()
    assert not (prediction / "candidate_model_1.cif").exists()
    assert not processed.exists()
    assert result.removed_file_count == 8
    manifest = json.loads((tmp_path / "kyno_output_cleanup.json").read_text(encoding="utf-8"))
    assert manifest["retain_top_model_only"] is True
    assert manifest["remove_processed"] is True
