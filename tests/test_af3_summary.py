from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from il18_screen.af3_summary import (
    render_remote_af3_summary_python,
    summarize_af3_results,
)


def _write_summary(path: Path, *, ptm: float, iptm: float, pair: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "ptm": ptm,
                "iptm": iptm,
                "chain_pair_iptm": [[1.0, pair], [pair + 0.01, 1.0]],
            }
        ),
        encoding="utf-8",
    )


def test_legacy_summary_counts_independent_samples_without_best_copy(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate_0001"
    _write_summary(
        candidate / "candidate_0001_summary_confidences.json",
        ptm=0.90,
        iptm=0.80,
        pair=0.70,
    )
    _write_summary(
        candidate
        / "seed-1_sample-0"
        / "candidate_0001_seed-1_sample-0_summary_confidences.json",
        ptm=0.89,
        iptm=0.79,
        pair=0.69,
    )
    _write_summary(
        candidate
        / "seed-1_sample-1"
        / "candidate_0001_seed-1_sample-1_summary_confidences.json",
        ptm=0.88,
        iptm=0.77,
        pair=0.67,
    )

    rows = summarize_af3_results(tmp_path)

    assert len(rows) == 1
    row = rows[0]
    assert row.candidate_name == "candidate_0001"
    assert row.model_count == 2
    assert row.ptm == 0.89
    assert row.iptm == 0.79
    assert row.pair_iptm_min == 0.69
    assert row.iptm_mean == 0.78
    assert row.iptm_std == 0.01
    assert row.status == "success"
    assert row.top_model_path.endswith(
        "candidate_0001/seed-1_sample-0/candidate_0001_seed-1_sample-0_model.cif"
    )


def test_atomic_summary_skips_bad_json_and_supports_one_model(tmp_path: Path) -> None:
    output = tmp_path / "output"
    candidate = output / "units" / "unit-0001" / "candidate_0002"
    _write_summary(
        candidate
        / "seed-8_sample-0"
        / "candidate_0002_seed-8_sample-0_summary_confidences.json",
        ptm=0.81,
        iptm=0.72,
        pair=0.66,
    )
    (candidate / "seed-9_sample-0").mkdir(parents=True)
    (candidate / "seed-9_sample-0" / "bad_summary_confidences.json").write_text(
        "not-json",
        encoding="utf-8",
    )
    (candidate / "seed-10_sample-0").mkdir(parents=True)
    (candidate / "seed-10_sample-0" / "bad_summary_confidences.json").write_text(
        "[]",
        encoding="utf-8",
    )
    (candidate / "seed-11_sample-0").mkdir(parents=True)
    (candidate / "seed-11_sample-0" / "bad_summary_confidences.json").write_text(
        "{}",
        encoding="utf-8",
    )

    rows = summarize_af3_results(output)

    assert [row.candidate_name for row in rows] == ["candidate_0002"]
    assert rows[0].model_count == 1
    assert rows[0].iptm_mean == 0.72
    assert rows[0].iptm_std == 0.0


def test_remote_summary_script_writes_only_the_compact_json_contract(tmp_path: Path) -> None:
    output = tmp_path / "output"
    candidate = output / "units" / "unit-0001" / "candidate_0003"
    _write_summary(
        candidate
        / "seed-4_sample-0"
        / "candidate_0003_seed-4_sample-0_summary_confidences.json",
        ptm=0.83,
        iptm=0.74,
        pair=0.68,
    )
    destination = tmp_path / "job"

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            render_remote_af3_summary_python(),
            str(output),
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    payload = json.loads(completed.stdout)
    assert payload["candidate_count"] == 1
    assert payload["candidates"][0]["candidate_name"] == "candidate_0003"
    assert payload["candidates"][0]["model_count"] == 1
    assert set(path.name for path in destination.iterdir()) == {"af3_batch_summary.json"}
