from __future__ import annotations

from pathlib import Path

from il18_screen.af3_file_tool import (
    export_candidate_model_zero_matches,
    export_selected_structure_files,
    extract_af3_model_cifs,
    match_candidate_files,
    match_candidate_model_zero_files,
    parse_candidate_identifiers,
    preview_af3_models,
    scan_structure_files,
    structure_seed_index,
)


def test_parse_candidate_identifiers_accepts_excel_column_paste_and_deduplicates() -> None:
    assert parse_candidate_identifiers(
        "b2_il13_0730_mdbf_0022\textra\n\n b2_il13_0730_mdbf_0586 \n"
        "b2_il13_0730_mdbf_0022\n"
    ) == ("b2_il13_0730_mdbf_0022", "b2_il13_0730_mdbf_0586")


def test_candidate_match_uses_only_exact_candidate_model_zero(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    candidate = "b2_il13_0730_mdbf_0022"
    expected = source / f"{candidate}_model_0.cif"
    expected.write_text("model zero", encoding="utf-8")
    (source / f"{candidate}_model_1.cif").write_text("model one", encoding="utf-8")
    (source / "b2_il13_0730_mdbf_002_model_0.cif").write_text(
        "wrong candidate", encoding="utf-8"
    )

    matches = match_candidate_model_zero_files(source, [candidate])

    assert len(matches) == 1
    assert matches[0].status == "matched"
    assert matches[0].source_path == expected.resolve()
    assert matches[0].model_index == 0


def test_candidate_match_accepts_exact_field_in_short_hashed_model_name(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    expected = source / "b2_il13_0730_mdaf_0758__6fc45edf_model_0.cif"
    expected.write_text("model zero", encoding="utf-8")
    (source / "b2_il13_0730_mdaf_0758__6fc45edf_model_1.cif").write_text(
        "model one", encoding="utf-8"
    )
    (source / "b2_il13_0730_mdaf_07580__9badcafe_model_0.cif").write_text(
        "different candidate", encoding="utf-8"
    )

    matches = match_candidate_model_zero_files(source, ["mdaf_0758"])

    assert matches[0].status == "matched"
    assert matches[0].source_path == expected.resolve()
    assert matches[0].match_method == "field_exact"


def test_generic_candidate_match_can_extract_yaml_without_model_zero_rule(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    expected = source / "b2_il13_0730_mdaf_0758__6fc45edf.yaml"
    expected.write_text("entities: []", encoding="utf-8")
    (source / "b2_il13_0730_mdaf_0758_model_0.cif").write_text(
        "structure", encoding="utf-8"
    )

    matches = match_candidate_files(
        source,
        ["6fc45edf"],
        allowed_extensions={".yaml"},
    )

    assert matches[0].status == "matched"
    assert matches[0].source_path == expected.resolve()
    assert matches[0].model_index is None


def test_candidate_match_supports_candidate_folder_and_exports_manifest(tmp_path: Path) -> None:
    source = tmp_path / "source"
    candidate = "b2_il13_0730_mdaf_0758"
    expected = source / candidate / "prediction" / "model_0.pdb"
    expected.parent.mkdir(parents=True)
    expected.write_text("model zero", encoding="utf-8")
    (source / "b2_il13_0730_mdaf_075" / "model_0.pdb").parent.mkdir()
    (source / "b2_il13_0730_mdaf_075" / "model_0.pdb").write_text(
        "wrong candidate", encoding="utf-8"
    )

    matches = match_candidate_model_zero_files(source, [candidate])
    result = export_candidate_model_zero_matches(matches, tmp_path / "output")

    assert matches[0].status == "matched"
    assert matches[0].source_path == expected.resolve()
    assert (tmp_path / "output" / "model_0.pdb").read_text(
        encoding="utf-8"
    ) == "model zero"
    assert not (tmp_path / "output" / candidate).exists()
    assert result["matched_count"] == 1
    assert result["manifest"] == tmp_path / "output" / "候选_model_0_匹配清单.csv"


def test_af3_file_tool_extracts_primary_and_all_models_but_not_templates(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    output = tmp_path / "output"
    job = source / "job_a"
    template = source / "job_a" / "templates"
    job.mkdir(parents=True)
    template.mkdir()
    (job / "job_a_model_0.cif").write_text("model 0", encoding="utf-8")
    (job / "job_a_model_1.cif").write_text("model 1", encoding="utf-8")
    (template / "template_model_0.cif").write_text("template", encoding="utf-8")

    preview = preview_af3_models(source, output)
    result = extract_af3_model_cifs(source, output)

    assert preview.model_count == 2
    assert preview.job_count == 1
    assert preview.primary_model_count == 1
    assert len(list((output / "all_models").glob("*.cif"))) == 2
    assert len(list((output / "best_models").glob("*.cif"))) == 1
    assert result["manifest"] == output / "正式CIF快速整理清单.csv"


def test_generic_preview_lists_cif_pdb_templates_and_seed_indices(tmp_path: Path) -> None:
    source = tmp_path / "mixed"
    (source / "job_a").mkdir(parents=True)
    (source / "job_a" / "sample_model_0.cif").write_text("cif0", encoding="utf-8")
    (source / "job_a" / "sample_model_4.pdb").write_text("pdb4", encoding="utf-8")
    (source / "job_a" / "unranked_structure.pdb").write_text(
        "pdb unknown", encoding="utf-8"
    )
    (source / "job_a" / "templates").mkdir()
    (source / "job_a" / "templates" / "reference.cif").write_text(
        "template", encoding="utf-8"
    )

    preview = scan_structure_files(source)

    assert len(preview.files) == 4
    assert (preview.cif_count, preview.pdb_count, preview.template_count) == (2, 2, 1)
    assert structure_seed_index(source / "x_seed-3_model.cif") == 3
    assert structure_seed_index(source / "x_sample_2.pdb") == 2
    assert structure_seed_index(source / "plain.pdb") is None
    seeds = {record.path.name: record.seed_index for record in preview.files}
    assert seeds["sample_model_0.cif"] == 0
    assert seeds["sample_model_4.pdb"] == 4


def test_selected_export_copies_only_requested_rows_and_manifest_is_optional(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    first = source / "candidate_model_0.cif"
    second = source / "candidate_model_1.pdb"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    preview = scan_structure_files(source)
    selected = [record for record in preview.files if record.seed_index == 1]

    with_manifest = export_selected_structure_files(
        selected,
        tmp_path / "with_manifest",
    )
    without_manifest = export_selected_structure_files(
        selected,
        tmp_path / "without_manifest",
        create_manifest=False,
    )

    copied = list((tmp_path / "with_manifest" / "selected_structures").iterdir())
    assert len(copied) == 1
    assert copied[0].name == "candidate_model_1.pdb"
    assert with_manifest["manifest"] == tmp_path / "with_manifest" / "结构文件导出清单.csv"
    assert without_manifest["manifest"] is None
    assert not (tmp_path / "without_manifest" / "结构文件导出清单.csv").exists()


def test_generic_preview_excludes_the_output_directory_on_repeated_runs(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    output = source / "exported"
    source.mkdir()
    (source / "model_0.cif").write_text("source", encoding="utf-8")
    output.mkdir()
    (output / "duplicate_model_0.cif").write_text("duplicate", encoding="utf-8")

    preview = scan_structure_files(source, excluded_directory=output)

    assert [record.path.name for record in preview.files] == ["model_0.cif"]
