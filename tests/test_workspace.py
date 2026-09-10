from pathlib import Path

import pytest
import yaml

from il18_screen.workspace import description_filename, initialize_run, run_paths


def test_initialize_run_creates_self_contained_layout(tmp_path: Path) -> None:
    result = initialize_run(tmp_path / "workspace", "2026-07-20_af3_batch", "af3", "测试批次")

    root = Path(result["run_dir"])
    assert (root / "input" / "raw").is_dir()
    assert (root / "input" / "extracted").is_dir()
    assert (root / "results").is_dir()
    assert (root / "review").is_dir()
    metadata = yaml.safe_load((root / "run.yaml").read_text(encoding="utf-8"))
    assert metadata["backend"] == "af3"
    assert metadata["shared"]["reference"] == "not_configured"
    assert (
        metadata["shared"]["candidate_manifest"]
        == "input/extracted/af3_candidates_manifest.csv"
    )
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "analyse-af3" in readme
    assert "--reference <reference.cif>" in readme
    assert "--af3-results input/extracted" in readme
    assert "--output-dir results" in readme
    assert "workspace/" not in readme
    note = root / "results" / "测试批次.txt"
    assert note.is_file()
    assert "批次说明：\n测试批次" in note.read_text(encoding="utf-8-sig")
    assert metadata["description_file"] == "results/测试批次.txt"


def test_description_filename_is_safe_and_compacts_long_text() -> None:
    assert description_filename("这是一个IL-18实验") == "这是一个IL-18实验.txt"
    safe_name = description_filename("实验:A/B? " + "很长的说明" * 30)

    assert safe_name is not None
    assert len(Path(safe_name).stem) <= 64
    assert not any(character in safe_name for character in '<>:"/\\|?*')
    assert safe_name.endswith(".txt")


def test_initialize_run_dry_run_does_not_write(tmp_path: Path) -> None:
    result = initialize_run(tmp_path / "workspace", "dry-run", "boltz", dry_run=True)

    assert result["dry_run"] is True
    assert not Path(result["run_dir"]).exists()


def test_run_id_cannot_escape_workspace(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run_paths(tmp_path / "workspace", "../outside")


def test_initialize_run_does_not_overwrite_existing_run(tmp_path: Path) -> None:
    initialize_run(tmp_path / "workspace", "batch-1", "other")

    with pytest.raises(FileExistsError):
        initialize_run(tmp_path / "workspace", "batch-1", "other")


def test_long_run_name_uses_short_storage_folder_and_preserves_original(
    tmp_path: Path,
) -> None:
    original_name = "2026-07-20_" + "af3_wujiayu_recheck_" * 8

    result = initialize_run(tmp_path / "workspace", original_name, "af3")

    root = Path(result["run_dir"])
    metadata = yaml.safe_load((root / "run.yaml").read_text(encoding="utf-8"))
    assert len(root.name) <= 48
    assert root.name != original_name
    assert metadata["run_id"] == root.name
    assert metadata["display_name"] == original_name
    assert metadata["name_compacted"] is True
    assert result["requested_run_id"] == original_name
    index = (tmp_path / "workspace" / "run_name_index.csv").read_text(encoding="utf-8-sig")
    assert original_name in index
    assert root.name in index
