from __future__ import annotations

from pathlib import Path

from il18_screen.cli import build_parser
from il18_screen.workspace_paths import (
    KynoWorkspacePaths,
    default_nanobody_root,
    ensure_workspace,
)


def test_cli_scientific_output_defaults_use_the_canonical_research_root(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path / "home"))  # type: ignore[attr-defined]
    navigator = (
        tmp_path
        / "home"
        / "Desktop"
        / "AWork"
        / "workspace"
        / "nanobody"
        / "_kyno_workspace"
    )

    init = build_parser().parse_args(
        ["init-run", "--run-id", "run-1", "--backend", "af3"]
    )
    candidates = build_parser().parse_args(
        ["prepare-candidates", "--input", "input.csv"]
    )
    numbering = build_parser().parse_args(
        ["number-candidates", "--private-manifest", "private.csv"]
    )

    assert Path(init.workspace_root) == navigator / "reports"
    assert Path(candidates.output_dir) == navigator / "prepared" / "candidates"
    assert Path(numbering.output_dir) == navigator / "prepared" / "numbering"


def test_default_workspace_is_the_users_awork_nanobody_root(tmp_path: Path) -> None:
    home = tmp_path / "home"

    root = default_nanobody_root(home)
    paths = KynoWorkspacePaths.from_root(root)

    assert root == home / "Desktop" / "AWork" / "workspace" / "nanobody"
    assert paths.root == root
    assert paths.navigator == root / "_kyno_workspace"
    assert paths.inbox_af3 == paths.navigator / "inbox" / "af3"
    assert paths.inbox_b2 == paths.navigator / "inbox" / "b2"
    assert paths.inbox_structures == paths.navigator / "inbox" / "structures"
    assert paths.prepared_af3 == paths.navigator / "prepared" / "af3"
    assert paths.prepared_b2 == paths.navigator / "prepared" / "b2"
    assert paths.local_results_b2 == paths.navigator / "results" / "local-b2"
    assert paths.server_records_af3 == paths.navigator / "server_records" / "af3"
    assert paths.server_records_b2 == paths.navigator / "server_records" / "b2"
    assert paths.fallback_download_af3 == paths.navigator / "downloads" / "af3"
    assert paths.fallback_download_b2 == paths.navigator / "downloads" / "b2"
    assert paths.analysis_workspace == paths.navigator / "reports"


def test_standard_job_paths_reuse_the_existing_rcsb_folder_case(tmp_path: Path) -> None:
    root = tmp_path / "nanobody"
    existing_target = root / "8UCD"
    existing_target.mkdir(parents=True)
    paths = KynoWorkspacePaths.from_root(root)

    job = paths.job("8ucd_20260811_md500-1000_af3_epitope-recheck")

    assert job.root == existing_target / "8ucd_20260811_md500-1000_af3_epitope-recheck"
    assert job.input == job.root / "input"
    assert job.server == job.root / "server"
    assert job.results == job.root / "results"
    assert job.reports == job.root / "reports"


def test_new_af3_task_inputs_are_grouped_with_the_canonical_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "nanobody"
    existing_target = root / "8UCD"
    existing_target.mkdir(parents=True)
    paths = KynoWorkspacePaths.from_root(root)
    task_name = "8ucd_20260811_mda_af3"

    destination = paths.new_task_input_parent(task_name, engine="af3")

    assert destination == existing_target / task_name / "input"


def test_nonstandard_preparation_names_still_stay_in_the_canonical_workspace(
    tmp_path: Path,
) -> None:
    paths = KynoWorkspacePaths.from_root(tmp_path / "nanobody")

    assert paths.new_task_input_parent("legacy_name", engine="af3") == paths.prepared_af3
    assert paths.new_task_input_parent("legacy_name", engine="b2") == paths.prepared_b2


def test_new_boltz_results_are_grouped_with_the_canonical_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "nanobody"
    existing_target = root / "8UCD"
    existing_target.mkdir(parents=True)
    paths = KynoWorkspacePaths.from_root(root)
    task_name = "8ucd_20260811_mda_b2"

    destination = paths.new_task_results_parent(task_name, engine="b2")

    assert destination == existing_target / task_name / "results"


def test_nonstandard_boltz_result_names_stay_in_the_canonical_workspace(
    tmp_path: Path,
) -> None:
    paths = KynoWorkspacePaths.from_root(tmp_path / "nanobody")

    assert (
        paths.new_task_results_parent("legacy_name", engine="b2")
        == paths.local_results_b2
    )


def test_workspace_navigator_links_to_legacy_data_without_copying_it(tmp_path: Path) -> None:
    root = tmp_path / "nanobody"
    (root / "8UCD").mkdir(parents=True)
    legacy = tmp_path / "legacy outputs"
    legacy.mkdir()
    (legacy / "large-result.cif").write_bytes(b"model-data")
    paths = KynoWorkspacePaths.from_root(root)

    navigator = ensure_workspace(paths, legacy_locations={"old_kyno_outputs": legacy})

    assert navigator == root / "_kyno_workspace"
    assert paths.inbox_af3.is_dir()
    assert paths.prepared_b2.is_dir()
    assert paths.server_records_af3.is_dir()
    assert not (root / "large-result.cif").exists()
    shortcut = navigator / "99_legacy_old-kyno-outputs.url"
    assert shortcut.is_file() and not shortcut.is_symlink()
    assert legacy.resolve().as_uri() in shortcut.read_text(encoding="utf-8")


def test_download_parent_groups_standard_jobs_by_rcsb_and_legacy_jobs_by_engine(
    tmp_path: Path,
) -> None:
    root = tmp_path / "nanobody"
    (root / "8UCD").mkdir(parents=True)
    paths = KynoWorkspacePaths.from_root(root)

    assert paths.download_parent(
        "8ucd_20260811_mda_af3",
        engine="af3",
    ) == root / "8UCD"
    assert paths.download_parent("legacy_JOB", engine="af3") == paths.fallback_download_af3
    assert paths.download_parent("legacy_JOB", engine="b2") == paths.fallback_download_b2
