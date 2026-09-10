from __future__ import annotations

from pathlib import Path

from il18_screen.priority_packages import write_priority_review_packages


def test_priority_packages_only_include_useful_grades_and_link_candidate_files(
    tmp_path: Path,
) -> None:
    aligned = tmp_path / "aligned.cif"
    pymol = tmp_path / "review.pml"
    aligned.write_text("data_test", encoding="utf-8")
    pymol.write_text("load model", encoding="utf-8")
    summaries = [
        {
            "candidate_id": "VHH_0003",
            "classification": "F2_possible_fab_interface",
            "chinese_conclusion": "几何支持。",
            "aligned_structure_path": str(aligned),
            "pymol_script_path": str(pymol),
            "representative_seed": "1",
            "representative_sample": "0",
        },
        {"candidate_id": "VHH_0001", "classification": "F4_uncertain"},
    ]
    locations = write_priority_review_packages(
        tmp_path / "results",
        summaries,
        [{"candidate_id": "VHH_0003", "seed": "1", "sample": "0"}],
    )

    folder = Path(locations["VHH_0003"])
    assert (folder / "VHH_0003_对齐结构.cif").is_file()
    assert (folder / "VHH_0003_PyMOL复核.pml").is_file()
    assert (folder / "VHH_0003_说明.txt").is_file()
    assert not (tmp_path / "results" / "按等级查看" / "F4_uncertain").exists()


def test_priority_package_uses_original_candidate_name_without_short_hash(
    tmp_path: Path,
) -> None:
    aligned = tmp_path / "aligned.cif"
    aligned.write_text("data_test", encoding="utf-8")
    summaries = [
        {
            "candidate_id": "UNLISTED_07e999550a69",
            "candidate_name": "candidate_89",
            "classification": "F1_high_confidence_fab_interface",
            "aligned_structure_path": str(aligned),
        }
    ]

    locations = write_priority_review_packages(tmp_path / "results", summaries, [])

    folder = Path(locations["UNLISTED_07e999550a69"])
    assert folder.name == "candidate_89"
    assert (folder / "candidate_89_对齐结构.cif").is_file()
