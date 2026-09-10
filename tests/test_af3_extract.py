from __future__ import annotations

import hashlib
import json
from pathlib import Path

from il18_screen.af3_extract import extract_af3_files


def test_extracts_models_and_summaries_but_ignores_templates(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    job = source / "job_one"
    templates = job / "templates"
    templates.mkdir(parents=True)
    model = job / "job_one_seed-1_sample-0_model.cif"
    model.write_text("data_model\n")
    (job / "job_one_seed-1_sample-0_summary_confidences.json").write_text("{}")
    (templates / "template_model.cif").write_text("data_template\n")

    result = extract_af3_files(source, destination)

    assert result["model_count"] == 1
    stem = "af3_job_one_seed-1_sample-0_model"
    assert (destination / f"job_one/{stem}.cif").exists()
    assert (destination / f"job_one/{stem}_summary_confidences.json").exists()
    assert not (destination / "job_one/templates/template_model.cif").exists()


def test_normalizes_five_indexed_server_models(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    model_paths: dict[int, Path] = {}
    for sample in range(5):
        model = source / f"fold_job_model_{sample}.cif"
        model.write_text(f"data_{sample}\n")
        model_paths[sample] = model
        (source / f"fold_job_summary_confidences_{sample}.json").write_text(
            json.dumps({"ranking_score": sample / 10})
        )
        (source / f"fold_job_full_data_{sample}.json").write_text('{"large": true}')

    result = extract_af3_files(source, destination)

    assert result["model_count"] == 5
    for sample in range(5):
        stem = f"af3_fold_job_model_{sample}"
        assert (destination / f"{stem}.cif").exists()
        assert (destination / f"{stem}_summary_confidences.json").exists()
        assert not (destination / f"{stem}_confidences.json").exists()


def test_normalizes_model_cif_in_seed_sample_folder(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    pose = source / "job_two" / "seed-7_sample-3"
    pose.mkdir(parents=True)
    model = pose / "model.cif"
    model.write_text("data_model\n")
    (pose / "summary_confidences.json").write_text("{}")

    result = extract_af3_files(source, destination)

    assert result["model_count"] == 1
    assert (destination / "job_two/seed-7_sample-3/af3_model.cif").exists()


def test_dry_run_does_not_create_destination(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    (source / "job_model.cif").write_text("data_model\n")

    result = extract_af3_files(source, destination, dry_run=True)

    assert result["model_count"] == 1
    assert not destination.exists()
    assert result["files"][0]["status"] == "would_copy"  # type: ignore[index]


def test_dry_run_reports_mapping_without_writing_destination(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    target = "YFGKLESKLSVIRNLNDQVLFIDQGNRP"
    observed_target = "MGS" + target[:10] + "A" + target[11:] + "HHHHHH"
    candidate = "EVQLVESGGGLVQPGGSLRLSCAAS"
    candidate_hash = hashlib.sha256(candidate.encode()).hexdigest()
    manifest = tmp_path / "candidates.csv"
    manifest.write_text(
        f"candidate_id,sequence_sha256\nVHH_0042,{candidate_hash}\n",
        encoding="utf-8",
    )
    (source / "fold_job_model_0.cif").write_text("data_model\n")
    (source / "fold_job_job_request.json").write_text(
        json.dumps(
            {
                "sequences": [
                    {"proteinChain": {"sequence": observed_target}},
                    {"proteinChain": {"sequence": candidate}},
                ]
            }
        )
    )

    result = extract_af3_files(
        source,
        destination,
        candidate_manifest=manifest,
        target_sequence=target,
        dry_run=True,
    )

    assert result["candidate_mapping"]["mapped_job_count"] == 1  # type: ignore[index]
    assert result["candidate_mapping"]["target_sequence_job_count"] == 1  # type: ignore[index]
    assert not destination.exists()


def test_windows_copy_suffix_is_kept_as_a_distinct_job_and_mapped(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    candidate_sequence = "EVQLVESGGGLVQPGGSLRLSCAAS"
    target_sequence = "YFGKLESKLSVIRNLNDQVLFIDQGNRP"
    sequence_hash = hashlib.sha256(candidate_sequence.encode()).hexdigest()
    manifest = tmp_path / "candidates.csv"
    manifest.write_text(
        f"candidate_id,sequence_sha256\nVHH_0042,{sequence_hash}\n", encoding="utf-8"
    )
    for copy_suffix in ("", " (2)"):
        (source / f"fold_job_model_0{copy_suffix}.cif").write_text("data_model\n")
        (source / f"fold_job_summary_confidences_0{copy_suffix}.json").write_text("{}")
        (source / f"fold_job_job_request{copy_suffix}.json").write_text(
            json.dumps(
                {
                    "sequences": [
                        {"proteinChain": {"sequence": target_sequence}},
                        {"proteinChain": {"sequence": candidate_sequence}},
                    ]
                }
            )
        )

    result = extract_af3_files(
        source,
        destination,
        candidate_manifest=manifest,
        target_sequence=target_sequence,
    )

    assert result["model_count"] == 2
    assert result["candidate_mapping"]["target_sequence_job_count"] == 2  # type: ignore[index]
    mapping = (destination / "af3_candidates_manifest.csv").read_text(encoding="utf-8-sig")
    assert "VHH_0042,fold_job," in mapping
    assert "VHH_0042,fold_job_copy-2," in mapping


def test_unknown_single_chain_candidate_gets_stable_unlisted_id(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    target = "YFGKLESKLSVIRNLNDQVLFIDQGNRP"
    candidate = "EVQLVESGGGLVQPGGSLRLSCAAS"
    manifest = tmp_path / "candidates.csv"
    manifest.write_text(
        "candidate_id,sequence_sha256\nVHH_OTHER,"
        + hashlib.sha256(b"DIFFERENT").hexdigest()
        + "\n",
        encoding="utf-8",
    )
    (source / "fold_new_candidate_model_0.cif").write_text("data_model\n")
    (source / "fold_new_candidate_job_request.json").write_text(
        json.dumps(
            {
                "sequences": [
                    {"proteinChain": {"sequence": target}},
                    {"proteinChain": {"sequence": candidate}},
                ]
            }
        )
    )

    result = extract_af3_files(
        source,
        destination,
        candidate_manifest=manifest,
        target_sequence=target,
    )

    assert result["candidate_mapping"]["mapped_job_count"] == 1  # type: ignore[index]
    assert result["candidate_mapping"]["unlisted_candidate_count"] == 1  # type: ignore[index]
    mapping = (destination / "af3_candidates_manifest.csv").read_text(encoding="utf-8-sig")
    expected_id = "UNLISTED_" + hashlib.sha256(candidate.encode()).hexdigest()[:12]
    assert expected_id in mapping
    assert "mapped_unlisted_single_partner_sequence" in mapping
    assert "extracted_model_parent" in mapping


def test_unknown_heavy_light_pair_gets_one_stable_fab_id(tmp_path: Path) -> None:
    source = tmp_path / "raw"
    destination = tmp_path / "selected"
    source.mkdir()
    target = "RLFTLWRGPVVVAISLATFFFLYSFVRDVIHPYARNQQSDFY"
    heavy = "EIQLQQTGPELVRPGASVKISCKASGYSFTDYIILWVKQSHGKS"
    light = "QIVLTQSPTIMSASPGEKVTMTCSASSSVTYMHWYQQKSGTSPK"
    manifest = tmp_path / "candidates.csv"
    manifest.write_text(
        "candidate_id,sequence_sha256\nVHH_OTHER,"
        + hashlib.sha256(b"DIFFERENT").hexdigest()
        + "\n",
        encoding="utf-8",
    )
    (source / "fold_fab_model_0.cif").write_text("data_model\n")
    (source / "fold_fab_job_request.json").write_text(
        json.dumps(
            {
                "sequences": [
                    {"proteinChain": {"sequence": target}},
                    {"proteinChain": {"sequence": heavy}},
                    {"proteinChain": {"sequence": light}},
                ]
            }
        )
    )

    result = extract_af3_files(
        source,
        destination,
        candidate_manifest=manifest,
        target_sequence=target,
        unlisted_partner_chain_count=2,
    )

    expected_hash = hashlib.sha256("|".join(sorted((heavy, light))).encode()).hexdigest()
    mapping = (destination / "af3_candidates_manifest.csv").read_text(encoding="utf-8-sig")
    assert result["candidate_mapping"]["mapped_job_count"] == 1  # type: ignore[index]
    assert f"UNLISTED_FAB_{expected_hash[:12]}" in mapping
    assert "mapped_unlisted_two_partner_sequences" in mapping
