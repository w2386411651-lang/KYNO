from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from copy import deepcopy
from pathlib import Path

import gemmi
import openpyxl
import pytest

from il18_screen.af3_scoring_profiles import (
    Fixed75GeometryAssessment,
    assess_fixed75_scaffold_geometry,
    fixed75_reference_mmcif_from_input_payload,
    score_af3_confidence_payloads,
)
from il18_screen.af3_summary import (
    render_remote_af3_summary_python,
    summarize_af3_results,
)
from il18_screen.prediction_package import publish_prediction_package


def _passed_geometry() -> Fixed75GeometryAssessment:
    return Fixed75GeometryAssessment(
        status="passed",
        overall_ca_rmsd_angstrom=1.0,
        max_centroid_distance_error_angstrom=0.5,
        message="",
    )


def _payloads(
    *,
    target_contact: float = 0.8,
    linker_contact: float = 0.0,
    binder_chain: str = "D",
):
    # A complete 70-aa single VHH plus the exact 289-aa fixed pseudochain R.
    chains = [binder_chain] * 70 + ["R"] * 289
    residues = list(range(1, 71)) + list(range(1, 290))
    size = len(chains)
    pae = [[30.0 for _ in range(size)] for _ in range(size)]
    contacts = [[0.0 for _ in range(size)] for _ in range(size)]
    target_indices = [70 + residue - 1 for residue in range(1, 76)]
    for binder_index in range(70):
        for target_index in target_indices:
            pae[binder_index][target_index] = 5.0
            pae[target_index][binder_index] = 6.0
    for offset, target_index in enumerate(target_indices[33:43]):
        contacts[offset][target_index] = target_contact
    for offset, linker_residue in enumerate(range(76, 86)):
        linker_index = 70 + linker_residue - 1
        pae[offset][linker_index] = pae[linker_index][offset] = 8.0
        contacts[offset][linker_index] = linker_contact
    summary = {
        "ptm": 0.10,
        "iptm": 0.70,
        "chain_ptm": [0.82, 0.25],
        "chain_pair_iptm": [[1.0, 0.68], [0.69, 1.0]],
        "has_clash": False,
    }
    confidence = {
        "token_chain_ids": chains,
        "token_res_ids": residues,
        "pae": pae,
        "contact_probs": contacts,
        "atom_chain_ids": [binder_chain] * 70 + ["R"],
        "atom_plddts": [90.0] * 70 + [60.0],
    }
    return summary, confidence


def test_fixed75_profile_uses_vhh_and_local_target_confidence() -> None:
    summary, confidence = _payloads()

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "success"
    assert result["vhh_chain_id"] == "D"
    assert result["scaffold_chain_id"] == "R"
    assert result["vhh_chain_ptm"] == 0.82
    assert result["scaffold_chain_ptm"] == 0.25
    assert result["pair_iptm_local"] == 0.68
    assert result["vhh_mean_plddt"] == 90.0
    assert result["best_target_copy"] in {1, 2}
    assert result["local_interface_score"] > 0.60
    assert result["review_tier"] == "A_高置信目标界面"
    assert result["best_target_contact_target_residue_count"] == 10
    assert result["best_target_contact_vhh_residue_count"] == 10


def test_fixed75_profile_does_not_use_global_ptm_in_local_score() -> None:
    summary, confidence = _payloads()
    high_global = deepcopy(summary)
    high_global["ptm"] = 0.99

    low_result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )
    high_result = score_af3_confidence_payloads(
        high_global,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert low_result["local_interface_score"] == high_result["local_interface_score"]


def test_fixed75_profile_penalizes_linker_contact() -> None:
    summary, clean_confidence = _payloads(linker_contact=0.0)
    _, linker_confidence = _payloads(linker_contact=0.9)

    clean = score_af3_confidence_payloads(
        summary,
        clean_confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )
    linker = score_af3_confidence_payloads(
        summary,
        linker_confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert clean["local_interface_score"] > linker["local_interface_score"]
    assert clean["target_contact_specificity"] > linker["target_contact_specificity"]
    assert linker["scoring_status"] == "rejected"
    assert linker["review_tier"] == "E_质量门槛未通过"


def test_fixed75_profile_fails_closed_without_vhh_r_pair_metric() -> None:
    summary, confidence = _payloads()
    summary.pop("chain_pair_iptm")
    summary["iptm"] = 0.99

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "not_available"
    assert result["local_interface_score"] is None
    assert "VHH-R" in result["scoring_message"]


@pytest.mark.parametrize("binder_chain", ["V", "D", "X"])
def test_fixed75_profile_resolves_the_only_non_scaffold_chain(
    binder_chain: str,
) -> None:
    summary, confidence = _payloads(binder_chain=binder_chain)

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "success"
    assert result["vhh_chain_id"] == binder_chain
    assert result["scaffold_chain_id"] == "R"


def test_fixed75_profile_rejects_more_than_one_non_scaffold_chain() -> None:
    summary, confidence = _payloads(binder_chain="V")
    confidence["token_chain_ids"][0] = "H"

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "not_available"
    assert result["local_interface_score"] is None
    assert "一条单 VHH" in result["scoring_message"]


def test_fixed75_profile_rejects_clashing_model() -> None:
    summary, confidence = _payloads()
    summary["has_clash"] = True

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "rejected"
    assert result["review_tier"] == "E_质量门槛未通过"
    assert "碰撞" in result["scoring_message"]


@pytest.mark.parametrize("binder_ptm", [None, 0.20])
def test_fixed75_profile_does_not_promote_missing_or_low_vhh_fold(
    binder_ptm: float | None,
) -> None:
    summary, confidence = _payloads()
    summary["chain_ptm"][0] = binder_ptm

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["review_tier"] not in {
        "A_高置信目标界面",
        "B_局部目标支持",
    }
    if binder_ptm is None:
        assert result["scoring_status"] == "not_available"
    else:
        assert result["scoring_status"] == "rejected"


def test_fixed75_profile_rejects_incomplete_r_pseudochain() -> None:
    summary, confidence = _payloads()
    confidence["token_res_ids"][-1] = 288

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "not_available"
    assert "1-289" in result["scoring_message"]


def test_fixed75_profile_rejects_malformed_token_matrix() -> None:
    summary, confidence = _payloads()
    confidence["pae"][0].pop()

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "not_available"
    assert "PAE" in result["scoring_message"]


def test_fixed75_profile_requires_multiple_independent_contact_residues() -> None:
    summary, confidence = _payloads(target_contact=0.0)
    target_index = 70 + 34 - 1
    confidence["contact_probs"][0][target_index] = 0.9

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "rejected"
    assert result["best_target_contact_target_residue_count"] == 1
    assert result["best_target_contact_vhh_residue_count"] == 1


def test_fixed75_profile_rejects_low_vhh_plddt() -> None:
    summary, confidence = _payloads()
    confidence["atom_plddts"][:70] = [60.0] * 70

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
        scaffold_geometry=_passed_geometry(),
    )

    assert result["scoring_status"] == "rejected"
    assert "pLDDT" in result["scoring_message"]


def test_fixed75_profile_marks_missing_geometry_for_review() -> None:
    summary, confidence = _payloads()

    result = score_af3_confidence_payloads(
        summary,
        confidence,
        profile_id="fixed75_vhh",
    )

    assert result["scoring_status"] == "needs_review"
    assert result["review_tier"] == "P_待底座几何验证"
    assert result["local_interface_score"] is not None


def _write_fixed75_geometry_structure(path: Path, *, distort: bool = False) -> str:
    structure = gemmi.Structure()
    structure.cell = gemmi.UnitCell(1000, 1000, 1000, 90, 90, 90)
    structure.spacegroup_hm = "P 1"
    model = gemmi.Model(1)
    chain = gemmi.Chain("R")
    for start in (1, 108, 215):
        copy_index = (start - 1) // 107
        for offset in range(75):
            residue = gemmi.Residue()
            residue.name = "ALA"
            residue.seqid = gemmi.SeqId(start + offset, " ")
            residue.label_seq = start + offset
            residue.subchain = "R"
            atom = gemmi.Atom()
            atom.name = "CA"
            atom.element = gemmi.Element("C")
            x = float(offset)
            if distort and copy_index == 2:
                x *= 2.0
            atom.pos = gemmi.Position(x, copy_index * 20.0, 0.0)
            residue.add_atom(atom)
            chain.add_residue(residue)
    model.add_chain(chain)
    structure.add_model(model)
    document = structure.make_mmcif_document()
    mmcif = document.as_string()
    path.write_text(mmcif, encoding="utf-8")
    return mmcif


def test_fixed75_scaffold_geometry_gate_passes_reference_and_rejects_distortion(
    tmp_path: Path,
) -> None:
    reference = _write_fixed75_geometry_structure(tmp_path / "reference.cif")
    prediction = tmp_path / "prediction.cif"
    _write_fixed75_geometry_structure(prediction)
    distorted = tmp_path / "distorted.cif"
    _write_fixed75_geometry_structure(distorted, distort=True)

    passed = assess_fixed75_scaffold_geometry(prediction, reference)
    failed = assess_fixed75_scaffold_geometry(distorted, reference)

    assert passed.status == "passed"
    assert passed.overall_ca_rmsd_angstrom == pytest.approx(0.0, abs=1e-6)
    assert failed.status == "failed"
    assert failed.overall_ca_rmsd_angstrom is not None
    assert failed.overall_ca_rmsd_angstrom > 2.0


def test_fixed75_reference_requires_exact_r_template_mapping(tmp_path: Path) -> None:
    mmcif = _write_fixed75_geometry_structure(tmp_path / "reference.cif")
    expected = [
        index
        for start, end in ((1, 75), (108, 182), (215, 289))
        for index in range(start - 1, end)
    ]
    payload = {
        "sequences": [
            {
                "protein": {
                    "id": "R",
                    "sequence": "A" * 75 + "G" * 32 + "A" * 75 + "G" * 32 + "A" * 75,
                    "templates": [
                        {
                            "mmcif": mmcif,
                            "queryIndices": expected,
                            "templateIndices": expected,
                        }
                    ],
                }
            },
            {"protein": {"id": "V", "sequence": "A" * 121}},
        ]
    }

    reference, message = fixed75_reference_mmcif_from_input_payload(payload)
    assert reference == mmcif
    assert message == ""

    payload["sequences"].append(
        {"protein": {"id": "H", "sequence": "A" * 110}}
    )
    reference, message = fixed75_reference_mmcif_from_input_payload(payload)
    assert reference is None
    assert "R 底座与一条单 VHH" in message
    payload["sequences"].pop()

    payload["sequences"][0]["protein"]["templates"][0]["queryIndices"] = expected[:-1]
    reference, message = fixed75_reference_mmcif_from_input_payload(payload)
    assert reference is None
    assert "三个 75 aa" in message


def test_fixed75_profile_marks_missing_full_confidence_not_available() -> None:
    summary, _confidence = _payloads()

    result = score_af3_confidence_payloads(
        summary,
        {},
        profile_id="fixed75_vhh",
    )

    assert result["scoring_status"] == "not_available"
    assert result["local_interface_score"] is None


def _write_fixed75_candidate(
    candidate: Path,
    name: str,
    *,
    binder_chain: str = "D",
) -> None:
    summary, confidence = _payloads(binder_chain=binder_chain)
    candidate.mkdir(parents=True)
    (candidate / f"{name}_model.cif").write_text("data_model\n", encoding="utf-8")
    (candidate / f"{name}_summary_confidences.json").write_text(
        json.dumps(summary), encoding="utf-8"
    )
    (candidate / f"{name}_confidences.json").write_text(
        json.dumps(confidence), encoding="utf-8"
    )


def _write_summary_only_samples(candidate: Path, name: str) -> None:
    summary, _confidence = _payloads()
    for sample in range(2):
        prefix = f"{name}_seed-42_sample-{sample}"
        sample_dir = candidate / f"seed-42_sample-{sample}"
        sample_dir.mkdir(parents=True)
        (sample_dir / f"{prefix}_model.cif").write_text(
            "data_sample\n", encoding="utf-8"
        )
        (sample_dir / f"{prefix}_summary_confidences.json").write_text(
            json.dumps(summary), encoding="utf-8"
        )


def _write_fixed75_input(input_dir: Path, name: str, mmcif: str) -> None:
    expected = [
        index
        for start, end in ((1, 75), (108, 182), (215, 289))
        for index in range(start - 1, end)
    ]
    payload = {
        "name": name,
        "sequences": [
            {"protein": {"id": "D", "sequence": "A" * 70}},
            {
                "protein": {
                    "id": "R",
                    "sequence": "A" * 75 + "G" * 32 + "A" * 75 + "G" * 32 + "A" * 75,
                    "templates": [
                        {
                            "mmcif": mmcif,
                            "queryIndices": expected,
                            "templateIndices": expected,
                        }
                    ],
                }
            },
        ],
    }
    input_dir.mkdir(parents=True)
    (input_dir / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")


def _write_fixed75_seed(candidate: Path, name: str, seed: int, model_mmcif: str) -> None:
    summary, confidence = _payloads()
    prefix = f"{name}_seed-{seed}_sample-0"
    sample_dir = candidate / f"seed-{seed}_sample-0"
    sample_dir.mkdir(parents=True)
    (sample_dir / f"{prefix}_model.cif").write_text(model_mmcif, encoding="utf-8")
    (sample_dir / f"{prefix}_summary_confidences.json").write_text(
        json.dumps(summary), encoding="utf-8"
    )
    (sample_dir / f"{prefix}_confidences.json").write_text(
        json.dumps(confidence), encoding="utf-8"
    )


def test_fixed75_batch_uses_root_full_confidence_when_samples_only_have_summaries(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate_1"
    _write_fixed75_candidate(candidate, "candidate_1")
    _write_summary_only_samples(candidate, "candidate_1")

    rows = summarize_af3_results(tmp_path, scoring_profile="fixed75_vhh")

    assert len(rows) == 1
    assert rows[0].model_count == 2
    assert rows[0].scoring_status == "needs_review"
    assert rows[0].local_interface_score is not None
    assert rows[0].local_interface_score > 0.60
    assert rows[0].top_model_path == "candidate_1/candidate_1_model.cif"


def test_fixed75_batch_scores_real_world_r_v_chain_layout(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate_1"
    _write_fixed75_candidate(candidate, "candidate_1", binder_chain="V")
    _write_summary_only_samples(candidate, "candidate_1")

    rows = summarize_af3_results(tmp_path, scoring_profile="fixed75_vhh")

    assert len(rows) == 1
    assert rows[0].vhh_chain_id == "V"
    assert rows[0].scaffold_chain_id == "R"
    assert rows[0].local_interface_score is not None


def test_remote_fixed75_summary_ranks_by_local_score(tmp_path: Path) -> None:
    output = tmp_path / "output"
    candidate = output / "candidate_1"
    _write_fixed75_candidate(candidate, "candidate_1", binder_chain="V")
    _write_summary_only_samples(candidate, "candidate_1")

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            render_remote_af3_summary_python(),
            str(output),
            str(tmp_path / "summary"),
            "fixed75_vhh",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    payload = json.loads(completed.stdout)
    local = summarize_af3_results(output, scoring_profile="fixed75_vhh")[0]
    assert payload["ranking_metric"] == "local_interface_score"
    assert payload["scoring_profile"] == "fixed75_vhh"
    assert payload["schema_version"] == 3
    assert payload["scoring_contract_version"] == 3
    assert payload["candidates"][0]["model_count"] == 2
    assert payload["candidates"][0]["scoring_status"] == "needs_review"
    assert payload["candidates"][0]["local_interface_score"] > 0.60
    assert payload["candidates"][0]["vhh_chain_id"] == "V"
    for field in (
        "confidence_tier",
        "review_tier",
        "vhh_chain_id",
        "scaffold_chain_id",
        "best_target_contact_target_residue_count",
        "best_target_contact_vhh_residue_count",
        "independent_seed_count",
        "supporting_seed_count",
    ):
        assert payload["candidates"][0][field] == getattr(local, field)
    assert payload["candidates"][0]["local_interface_score"] == pytest.approx(
        local.local_interface_score
    )


def test_fixed75_prediction_package_adds_local_columns(tmp_path: Path) -> None:
    native = tmp_path / "native"
    candidate = native / "output" / "candidate_1"
    _write_fixed75_candidate(candidate, "candidate_1")
    _write_summary_only_samples(candidate, "candidate_1")

    result = publish_prediction_package(
        native,
        tmp_path / "published",
        source_tool="AlphaFold 3",
        af3_scoring_profile="fixed75_vhh",
    )

    with zipfile.ZipFile(result.scores_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    assert "局部界面分" in strings
    assert "75 aa固定底座＋VHH" in strings
    assert "VHH链pTM" in strings
    assert "实际VHH链" in strings
    assert "P_待底座几何验证" in strings


def test_fixed75_prediction_package_requires_two_geometry_valid_seeds(
    tmp_path: Path,
) -> None:
    native = tmp_path / "native"
    candidate = native / "output" / "candidate_1"
    candidate.mkdir(parents=True)
    reference_path = tmp_path / "reference.cif"
    reference = _write_fixed75_geometry_structure(reference_path)
    _write_fixed75_input(native / "input", "candidate_1", reference)
    _write_fixed75_seed(candidate, "candidate_1", 1, reference)

    first = publish_prediction_package(
        native,
        tmp_path / "one-seed",
        source_tool="AlphaFold 3",
        af3_scoring_profile="fixed75_vhh",
    )
    first_workbook = openpyxl.load_workbook(first.scores_path, read_only=True, data_only=True)
    first_sheet = first_workbook["候选汇总"]
    first_headers = [cell.value for cell in first_sheet[2]]
    first_row = next(first_sheet.iter_rows(min_row=3, values_only=True))
    first_values = dict(zip(first_headers, first_row, strict=True))
    assert first_values["固定底座几何状态"] == "passed"
    assert first_values["独立seed数"] == 1
    assert first_values["支持seed数"] == 1
    assert first_values["复核分级"] == "P_待多种子复核"

    _write_fixed75_seed(candidate, "candidate_1", 2, reference)
    second = publish_prediction_package(
        native,
        tmp_path / "two-seeds",
        source_tool="AlphaFold 3",
        af3_scoring_profile="fixed75_vhh",
    )
    workbook = openpyxl.load_workbook(second.scores_path, read_only=True, data_only=True)
    sheet = workbook["候选汇总"]
    headers = [cell.value for cell in sheet[2]]
    values = dict(zip(headers, next(sheet.iter_rows(min_row=3, values_only=True)), strict=True))
    assert values["固定底座几何状态"] == "passed"
    assert values["独立seed数"] == 2
    assert values["支持seed数"] == 2
    assert values["局部评分状态"] == "success"
    assert values["复核分级"] == "A_高置信目标界面"
