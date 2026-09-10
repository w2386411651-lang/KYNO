from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import gemmi

from il18_screen import fab_workflow
from il18_screen.backends.gemmi_backend import GemmiBackend
from il18_screen.fab_workflow import analyse_fab_contacts_only, analyse_fab_results


def _add_chain(model: gemmi.Model, name: str, residue_names: list[str], y: float) -> None:
    chain = gemmi.Chain(name)
    for index, residue_name in enumerate(residue_names, 1):
        residue = gemmi.Residue()
        residue.name = residue_name
        residue.seqid = gemmi.SeqId(index, " ")
        residue.subchain = name
        atom = gemmi.Atom()
        atom.name = "CA"
        atom.element = gemmi.Element("C")
        atom.pos = gemmi.Position(float(index * 3), y, 0.0)
        residue.add_atom(atom)
        chain.add_residue(residue)
    model.add_chain(chain)


def _write_three_chain_pose(path: Path) -> None:
    structure = gemmi.Structure()
    structure.cell = gemmi.UnitCell(100, 100, 100, 90, 90, 90)
    structure.spacegroup_hm = "P 1"
    model = gemmi.Model(1)
    _add_chain(model, "A", ["ALA", "CYS", "ASP", "GLU"], 0.0)
    _add_chain(model, "B", ["ALA", "ALA", "ALA", "ALA"], 3.5)
    _add_chain(model, "C", ["GLY", "GLY", "GLY", "GLY"], -3.5)
    structure.add_model(model)
    GemmiBackend.write(structure, path)


def test_contact_only_mode_writes_incrementally_and_skips_optional_analysis(
    tmp_path: Path, monkeypatch: Any
) -> None:
    inputs = tmp_path / "inputs"
    outputs = tmp_path / "outputs"
    inputs.mkdir()
    model = inputs / "job_seed-1_sample-0_model.cif"
    _write_three_chain_pose(model)
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("candidate_id,af3_job_name\nFAB_FAST,job\n", encoding="utf-8")

    def unexpected_optional_work(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("contact-only mode must not run optional analysis")

    monkeypatch.setattr(fab_workflow, "_cdr_metrics", unexpected_optional_work)
    monkeypatch.setattr(
        fab_workflow.FreeSASABackend,
        "calculate_interface_groups",
        unexpected_optional_work,
    )
    progress: list[tuple[int, int, str, float]] = []

    result = analyse_fab_contacts_only(
        inputs,
        manifest,
        "ACDE",
        outputs,
        settings={
            "target": {"minimum_mapping_matched_residues": 4},
            "structure": {
                "contact_distance_angstrom": 4.5,
                "contact_distance_tiers_angstrom": [4.0, 4.5, 5.0],
            },
        },
        progress_callback=lambda *values: progress.append(values),
    )

    assert result["analysis_mode"] == "fab_contacts_only"
    assert result["successful_pose_count"] == 1
    assert progress and progress[-1][:3] == (1, 1, "FAB_FAST")
    assert (outputs / "接触氨基酸_人工核对.csv").is_file()
    assert (outputs / "target_contact_residue_mapping.csv").is_file()
    assert (outputs / "距离测试状态.csv").is_file()
    assert (outputs / "candidate_summary.csv").is_file()
    assert (outputs / "report.html").is_file()
    assert (outputs / "pymol" / "FAB_FAST.pml").is_file()
    assert (outputs / "接触氨基酸横向表_PyMOL结构编号.xlsx").is_file()
    assert (outputs / "接触氨基酸横向表_原始全长编号.xlsx").is_file()
    assert not (outputs / "评分细则.csv").exists()


def test_fab_workflow_identifies_target_heavy_light_and_reports_contacts(
    tmp_path: Path,
) -> None:
    inputs = tmp_path / "inputs"
    outputs = tmp_path / "outputs"
    inputs.mkdir()
    model = inputs / "job_seed-1_sample-0_model.cif"
    _write_three_chain_pose(model)
    (inputs / "job_seed-1_sample-0_summary_confidences.json").write_text(
        json.dumps(
            {
                "chain_ids": ["A", "B", "C"],
                "iptm": 0.81,
                "ptm": 0.77,
                "chain_pair_iptm": [
                    [0.0, 0.82, 0.71],
                    [0.82, 0.0, 0.86],
                    [0.71, 0.86, 0.0],
                ],
                "chain_pair_pae_min": [
                    [0.0, 2.2, 3.1],
                    [2.2, 0.0, 1.8],
                    [3.1, 1.8, 0.0],
                ],
                "has_clash": False,
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("candidate_id,af3_job_name\nFAB_0001,job\n", encoding="utf-8")

    result = analyse_fab_results(
        inputs,
        manifest,
        "ACDE",
        outputs,
        run_freesasa=False,
    )

    assert result["successful_pose_count"] == 1
    with (outputs / "pose_results.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["target_chain"] == "A"
    assert row["heavy_chain"] == "B"
    assert row["light_chain"] == "C"
    assert int(row["target_contact_residue_count"]) == 4
    assert int(row["heavy_contact_residue_count"]) == 4
    assert int(row["light_contact_residue_count"]) == 4
    assert float(row["target_heavy_iptm"]) == 0.82
    assert float(row["target_light_iptm"]) == 0.71
    assert row["cdr_status"] == "not_available"
    assert row["delta_sasa_total"] == "not_available"
    assert (outputs / "candidate_summary.csv").is_file()
    assert (outputs / "report.html").is_file()
    assert (outputs / "pymol" / "FAB_0001.pml").is_file()
    assert (outputs / "接触氨基酸横向表_PyMOL结构编号.xlsx").is_file()
    assert (outputs / "接触氨基酸横向表_原始全长编号.xlsx").is_file()


def test_many_geometric_contacts_do_not_override_low_af3_interface_confidence(
    tmp_path: Path,
) -> None:
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    model = inputs / "job_seed-1_sample-0_model.cif"
    _write_three_chain_pose(model)
    (inputs / "job_seed-1_sample-0_summary_confidences.json").write_text(
        json.dumps(
            {
                "chain_ids": ["A", "B", "C"],
                "chain_pair_iptm": [
                    [0.0, 0.10, 0.12],
                    [0.10, 0.0, 0.80],
                    [0.12, 0.80, 0.0],
                ],
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("candidate_id,af3_job_name\nFAB_LOW,job\n", encoding="utf-8")

    outputs = tmp_path / "outputs"
    analyse_fab_results(inputs, manifest, "ACDE", outputs)

    with (outputs / "candidate_summary.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["classification"] == "F3_weak_or_one_sided_interface"


def test_truncated_target_reports_structure_and_full_length_residue_numbers(
    tmp_path: Path,
) -> None:
    inputs = tmp_path / "inputs"
    outputs = tmp_path / "outputs"
    inputs.mkdir()
    model = inputs / "job_seed-1_sample-0_model.cif"
    _write_three_chain_pose(model)
    (inputs / "job_seed-1_sample-0_summary_confidences.json").write_text(
        json.dumps({"chain_ids": ["A", "B", "C"]}), encoding="utf-8"
    )
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("candidate_id,af3_job_name\nFAB_OFFSET,job\n", encoding="utf-8")

    analyse_fab_results(
        inputs,
        manifest,
        "XXACDEYY",
        outputs,
        settings={
            "target": {"minimum_mapping_matched_residues": 4},
            "structure": {
                "contact_distance_angstrom": 4.5,
                "contact_distance_tiers_angstrom": [4.0, 4.5, 5.0],
            },
        },
    )

    with (outputs / "pose_results.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["target_contact_full_length_positions"] == "3;4;5;6"
    assert row["target_contact_structure_residue_ids"] == "A:1;A:2;A:3;A:4"
    assert row["target_full_length_mapping_status"] == "unique_sequence_alignment"
    assert int(row["target_contact_residue_count_within_4_0A"]) == 4
    assert int(row["target_contact_residue_count_within_4_5A"]) == 4
    assert int(row["target_contact_residue_count_within_5_0A"]) == 4
    with (outputs / "target_contact_residue_mapping.csv").open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        mappings = list(csv.DictReader(handle))
    assert {row["target_full_length_position"] for row in mappings} == {"3", "4", "5", "6"}
    assert {row["contact_threshold_angstrom"] for row in mappings} == {"4.0", "4.5", "5.0"}
    with (outputs / "接触氨基酸_人工核对.csv").open(encoding="utf-8-sig", newline="") as handle:
        review_rows = list(csv.DictReader(handle))
    default_review = next(row for row in review_rows if row["距离阈值_A"] == "4.5")
    assert default_review["结构编号_单字母"] == "1:A; 2:C; 3:D; 4:E"
    assert default_review["原始全长编号_单字母"] == "3:A; 4:C; 5:D; 6:E"
    assert "1:A→3:A" in default_review["结构到全长编号对应"]
    report = (outputs / "report.html").read_text(encoding="utf-8")
    assert "1:A; 2:C; 3:D; 4:E" in report
    assert "3:A; 4:C; 5:D; 6:E" in report
    pml = (outputs / "pymol" / "FAB_OFFSET.pml").read_text(encoding="utf-8")
    assert "resi 1+2+3+4" in pml
    assert 'label target_interface and name CA, "%s%s" % (resn, resi)' in pml
