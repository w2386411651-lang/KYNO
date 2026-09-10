from __future__ import annotations

import json
from pathlib import Path

from il18_screen.af3_importer import discover_af3_poses


def _manifest(path: Path) -> Path:
    path.write_text("candidate_id,source_label\nVHH_0001,job_one\n", encoding="utf-8")
    return path


def _pose(root: Path, seed: int, sample: int) -> None:
    prefix = root / f"job_one_seed-{seed}_sample-{sample}"
    prefix.with_name(prefix.name + "_model.cif").write_text("data_test\n", encoding="utf-8")
    prefix.with_name(prefix.name + "_summary_confidences.json").write_text(
        json.dumps(
            {
                "chain_ids": ["A", "B"],
                "iptm": 0.7,
                "chain_pair_iptm": [[0.0, 0.8], [0.8, 0.0]],
                "chain_pair_pae_min": [[0.0, 4.0], [4.0, 0.0]],
            }
        ),
        encoding="utf-8",
    )


def test_importer_keeps_five_samples_as_one_seed(tmp_path: Path) -> None:
    for sample in range(5):
        _pose(tmp_path, 7, sample)
    records = discover_af3_poses(tmp_path, _manifest(tmp_path / "manifest.csv"))
    assert {record.seed for record in records} == {"7"}
    assert {record.sample for record in records} == {"0", "1", "2", "3", "4"}
    assert all(record.chain_pair_iptm == 0.8 for record in records)


def test_importer_preserves_multiple_seeds(tmp_path: Path) -> None:
    _pose(tmp_path, 1, 0)
    _pose(tmp_path, 2, 0)
    records = discover_af3_poses(tmp_path, _manifest(tmp_path / "manifest.csv"))
    assert {(record.seed, record.sample) for record in records} == {("1", "0"), ("2", "0")}


def test_importer_reads_ranking_scores_without_confusing_seed_sample(tmp_path: Path) -> None:
    _pose(tmp_path, 3, 4)
    (tmp_path / "ranking_scores.csv").write_text(
        "seed,sample,ranking_score\n3,4,0.77\n", encoding="utf-8"
    )
    records = discover_af3_poses(tmp_path, _manifest(tmp_path / "manifest.csv"))
    assert records[0].ranking_score == 0.77
    assert (records[0].seed, records[0].sample) == ("3", "4")


def test_unknown_seed_and_overlapping_copy_job_aliases_map_exactly(tmp_path: Path) -> None:
    base = "folder__fold_job"
    for job in (base, f"{base}_copy-2"):
        prefix = tmp_path / f"{job}_seed-unknown_sample-0"
        prefix.with_name(prefix.name + "_model.cif").write_text("data_test\n")
        prefix.with_name(prefix.name + "_summary_confidences.json").write_text("{}")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "candidate_id,af3_job_name\nVHH_0001,folder__fold_job\nVHH_0002,folder__fold_job_copy-2\n"
    )

    records = discover_af3_poses(tmp_path, manifest)

    assert {record.job_name: record.candidate_id for record in records} == {
        "folder__fold_job": "VHH_0001",
        "folder__fold_job_copy-2": "VHH_0002",
    }


def test_server_job_request_order_enables_two_chain_matrix_metrics(tmp_path: Path) -> None:
    prefix = tmp_path / "fold_job_seed-unknown_sample-0"
    prefix.with_name(prefix.name + "_model.cif").write_text("data_test\n")
    prefix.with_name(prefix.name + "_summary_confidences.json").write_text(
        json.dumps(
            {
                "chain_pair_iptm": [[0.1, 0.81], [0.81, 0.2]],
                "chain_pair_pae_min": [[0.0, 3.5], [3.5, 0.0]],
            }
        )
    )
    prefix.with_name(prefix.name + "_data.json").write_text(
        json.dumps(
            [
                {
                    "modelSeeds": ["434802225"],
                    "sequences": [
                        {"proteinChain": {"sequence": "AAA"}},
                        {"proteinChain": {"sequence": "BBB"}},
                    ],
                }
            ]
        )
    )
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("candidate_id,af3_job_name\nVHH_0001,fold_job\n")

    record = discover_af3_poses(tmp_path, manifest)[0]

    assert record.chain_ids == ()
    assert record.seed == "434802225"
    assert record.chain_pair_iptm == 0.81
    assert record.chain_pair_pae_min == 3.5


def test_importer_maps_extractor_renamed_model_from_source_metadata_parent(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "il18_afnew_17"
    model_dir.mkdir()
    prefix = model_dir / "af3_fold_il18_afnew_17_model_0__f7a68c91"
    prefix.with_name(prefix.name + "_model.cif").write_text("data_test\n")
    prefix.with_name(prefix.name + "_summary_confidences.json").write_text("{}")
    manifest = tmp_path / "af3_candidates_manifest.csv"
    manifest.write_text(
        "candidate_id,af3_job_name,source_label,source_job_metadata,mapping_status\n"
        "UNLISTED_8f8dfa61bece,"
        "il18_afnew_17__fold_il18_afnew_17,"
        "il18_afnew_17__fold_il18_afnew_17,"
        "il18_afnew_17\\fold_il18_afnew_17_job_request.json,"
        "mapped_unlisted_single_partner_sequence\n"
        "UNLISTED_other,other__fold_other,other__fold_other,"
        "other\\fold_other_job_request.json,"
        "mapped_unlisted_single_partner_sequence\n",
        encoding="utf-8",
    )

    record = discover_af3_poses(tmp_path, manifest)[0]

    assert record.candidate_id == "UNLISTED_8f8dfa61bece"
    assert record.candidate_name == "il18_afnew_17"
    assert record.job_name == "il18_afnew_17"
    assert record.sample == "0"
    assert record.import_status == "imported"
