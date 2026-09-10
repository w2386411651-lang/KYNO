from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from il18_screen.boltz_summary import (
    render_remote_boltz_summary_python,
    summarize_boltz_results,
    write_boltz_batch_summary,
)


def _write_confidence(
    root: Path,
    candidate: str,
    model: int,
    *,
    confidence: float,
    ptm: float,
    iptm: float,
    pair_ab: float,
    pair_ba: float,
    iplddt: float,
    ipde: float,
) -> None:
    prediction = root / "predictions" / candidate
    prediction.mkdir(parents=True, exist_ok=True)
    stem = f"{candidate}_model_{model}"
    (prediction / f"{stem}.cif").write_text("data_model\n", encoding="utf-8")
    (prediction / f"confidence_{stem}.json").write_text(
        json.dumps(
            {
                "confidence_score": confidence,
                "ptm": ptm,
                "iptm": iptm,
                "protein_iptm": iptm,
                "complex_iplddt": iplddt,
                "complex_ipde": ipde,
                "pair_chains_iptm": {
                    "0": {"0": 0.9, "1": pair_ab},
                    "1": {"0": pair_ba, "1": 0.9},
                },
            }
        ),
        encoding="utf-8",
    )


def test_batch_summary_ranks_protein_pairs_by_conservative_interface_score(
    tmp_path: Path,
) -> None:
    _write_confidence(
        tmp_path,
        "candidate_low",
        0,
        confidence=0.82,
        ptm=0.79,
        iptm=0.42,
        pair_ab=0.40,
        pair_ba=0.35,
        iplddt=0.75,
        ipde=5.8,
    )
    _write_confidence(
        tmp_path,
        "candidate_high",
        0,
        confidence=0.80,
        ptm=0.76,
        iptm=0.72,
        pair_ab=0.74,
        pair_ba=0.68,
        iplddt=0.83,
        ipde=3.4,
    )
    _write_confidence(
        tmp_path,
        "candidate_high",
        1,
        confidence=0.75,
        ptm=0.72,
        iptm=0.62,
        pair_ab=0.64,
        pair_ba=0.58,
        iplddt=0.78,
        ipde=4.1,
    )

    rows = summarize_boltz_results(tmp_path)

    assert [row.candidate_name for row in rows] == ["candidate_high", "candidate_low"]
    assert rows[0].rank == 1
    assert rows[0].model_count == 2
    assert rows[0].pair_iptm_min == 0.68
    assert rows[0].iptm_mean == 0.67
    assert rows[0].top_model_path.endswith("candidate_high_model_0.cif")

    csv_path, json_path = write_boltz_batch_summary(tmp_path, tmp_path)
    assert csv_path.name == "boltz_batch_summary.csv"
    assert json_path.name == "boltz_batch_summary.json"
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["candidate_count"] == 2
    assert payload["ranking_metric"] == "pair_iptm_min"
    assert payload["candidates"][0]["candidate_name"] == "candidate_high"


def test_remote_summary_script_writes_the_same_ranked_artifacts(tmp_path: Path) -> None:
    _write_confidence(
        tmp_path,
        "candidate_A",
        0,
        confidence=0.78,
        ptm=0.74,
        iptm=0.63,
        pair_ab=0.66,
        pair_ba=0.59,
        iplddt=0.80,
        ipde=4.0,
    )
    destination = tmp_path / "job"
    destination.mkdir()
    (destination / "reference_epitope_summary.json").write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "candidate_name": "candidate_A",
                        "classification": "P1_reference_epitope",
                        "best_jaccard_overlap": 0.92,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            render_remote_boltz_summary_python(),
            str(tmp_path),
            str(destination),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads((destination / "boltz_batch_summary.json").read_text("utf-8"))
    assert payload["candidate_count"] == 1
    assert payload["candidates"][0]["pair_iptm_min"] == 0.59
    assert "classification" not in payload["candidates"][0]
    assert "reference_epitope_screen" not in payload
    assert (destination / "boltz_batch_summary.csv").is_file()


@pytest.mark.parametrize("remote", [False, True], ids=["local", "remote-script"])
def test_matrix_pair_scores_keep_off_diagonal_minimum_and_native_iptm(
    tmp_path: Path, remote: bool,
) -> None:
    prediction = tmp_path / "output" / "predictions" / "candidate_A"
    prediction.mkdir(parents=True)
    (prediction / "confidence_candidate_A_model_0.json").write_text(
        json.dumps({"iptm": 0.76, "pair_chains_iptm": [[0.01, 0.74], [0.68, 0.02]]}),
        encoding="utf-8",
    )
    if remote:
        completed = subprocess.run(
            [sys.executable, "-c", render_remote_boltz_summary_python(),
             str(tmp_path / "output"), str(tmp_path / "summary")],
            capture_output=True, text=True, check=False,
        )
        assert completed.returncode == 0, completed.stderr
        row = json.loads(completed.stdout)["candidates"][0]
    else:
        row = asdict(summarize_boltz_results(tmp_path / "output")[0])

    assert row["pair_iptm_min"] == 0.68
    assert row["iptm"] == 0.76


@pytest.mark.parametrize("remote", [False, True], ids=["local", "remote-script"])
def test_nonfinite_confidence_is_missing_without_aborting_other_models(
    tmp_path: Path, remote: bool,
) -> None:
    prediction = tmp_path / "output" / "predictions" / "candidate_A"
    prediction.mkdir(parents=True)
    for model, iptm in enumerate([float("nan"), 0.7, float("inf")]):
        (prediction / f"confidence_candidate_A_model_{model}.json").write_text(
            json.dumps({"iptm": iptm, "ptm": 0.8, "confidence_score": float("inf")}),
            encoding="utf-8",
        )
    if remote:
        completed = subprocess.run(
            [sys.executable, "-c", render_remote_boltz_summary_python(),
             str(tmp_path / "output"), str(tmp_path / "summary")],
            capture_output=True, text=True, check=False,
        )
        assert completed.returncode == 0, completed.stderr
        row = json.loads(completed.stdout)["candidates"][0]
    else:
        row = asdict(summarize_boltz_results(tmp_path / "output")[0])

    assert row["model_count"] == 3
    assert row["iptm"] is None
    assert row["confidence_score"] is None
    assert row["iptm_mean"] == 0.7
    assert row["iptm_std"] == 0.0
    json.dumps(row, allow_nan=False)


def test_unreadable_confidence_does_not_hide_valid_candidates(tmp_path: Path) -> None:
    prediction = tmp_path / "predictions" / "candidate_A"
    prediction.mkdir(parents=True)
    (prediction / "confidence_candidate_A_model_0.json").write_bytes(b"\xff\xfe")
    (prediction / "confidence_candidate_A_model_1.json").write_text(
        '{"iptm": 0.7, "ptm": 0.8}', encoding="utf-8",
    )

    rows = summarize_boltz_results(tmp_path)

    assert len(rows) == 1
    assert rows[0].model_count == 1
    assert rows[0].iptm == 0.7
