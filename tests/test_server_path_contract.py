from __future__ import annotations

import json
from pathlib import Path

import pytest

from il18_screen.af3_remote import Af3ServerProfile, load_af3_server_profile
from il18_screen.boltz_remote import BoltzServerProfile, load_boltz_server_profile
from il18_screen.esmfold2_remote import (
    EsmFold2ServerProfile,
    load_esmfold2_server_profile,
)
from il18_screen.server_path_contract import (
    ENGINE_REGISTRY,
    canonical_project_workspace,
    resolve_project_workspace,
)


@pytest.mark.parametrize(
    ("engine", "expected"),
    [
        ("alphafold3", "/srv/kyno/projects/vhh/il13/alphafold3"),
        ("boltz2", "/srv/kyno/projects/vhh/il13/boltz2"),
        ("esmfold2", "/srv/kyno/projects/vhh/il13/esmfold2"),
    ],
)
def test_canonical_project_workspace_uses_one_target_first_contract(
    engine: str,
    expected: str,
) -> None:
    assert canonical_project_workspace("il13", engine) == expected


def test_engine_registry_keeps_display_task_and_directory_names_explicit() -> None:
    assert ENGINE_REGISTRY["alphafold3"].display_name == "AlphaFold 3"
    assert ENGINE_REGISTRY["alphafold3"].task_suffix == "af3"
    assert ENGINE_REGISTRY["alphafold3"].project_dir == "alphafold3"
    assert ENGINE_REGISTRY["boltz2"].task_suffix == "b2"
    assert ENGINE_REGISTRY["esmfold2"].task_suffix == "esm"


@pytest.mark.parametrize(
    "target",
    ("", "IL13", "../il13", "il13/other", r"il13\other", ".", "..", "-il13"),
)
def test_canonical_project_workspace_rejects_unsafe_or_ambiguous_targets(
    target: str,
) -> None:
    with pytest.raises(ValueError, match="靶点代号"):
        canonical_project_workspace(target, "boltz2")


def test_canonical_project_workspace_rejects_unknown_engines() -> None:
    with pytest.raises(ValueError, match="模型目录"):
        canonical_project_workspace("il13", "af3")


def test_legacy_resolution_keeps_the_saved_root_with_safe_path_normalization() -> None:
    assert (
        resolve_project_workspace(
            directory_layout="legacy",
            target_slug="",
            engine="boltz2",
            saved_workspace="  /srv/kyno/projects/vhh/il13/boltz2/  ",
        )
        == "/srv/kyno/projects/vhh/il13/boltz2"
    )


def test_canonical_resolution_requires_an_explicit_target_and_rejects_conflicts() -> None:
    with pytest.raises(ValueError, match="靶点代号"):
        resolve_project_workspace(
            directory_layout="canonical_v1",
            target_slug="",
            engine="alphafold3",
            saved_workspace="",
        )
    with pytest.raises(ValueError, match="冲突"):
        resolve_project_workspace(
            directory_layout="canonical_v1",
            target_slug="il13",
            engine="alphafold3",
            saved_workspace="/srv/kyno-af3",
        )


def test_canonical_resolution_accepts_a_blank_or_matching_saved_workspace() -> None:
    expected = "/srv/kyno/projects/vhh/cdcp1/alphafold3"
    assert (
        resolve_project_workspace(
            directory_layout="canonical_v1",
            target_slug="cdcp1",
            engine="alphafold3",
            saved_workspace="",
        )
        == expected
    )
    assert (
        resolve_project_workspace(
            directory_layout="canonical_v1",
            target_slug="cdcp1",
            engine="alphafold3",
            saved_workspace=expected + "/",
        )
        == expected
    )


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        (
            Af3ServerProfile(
                remote_workspace="",
                directory_layout="canonical_v1",
                target_slug="il13",
            ),
            "/srv/kyno/projects/vhh/il13/alphafold3",
        ),
        (
            BoltzServerProfile(
                remote_workspace="",
                directory_layout="canonical_v1",
                target_slug="il13",
            ),
            "/srv/kyno/projects/vhh/il13/boltz2",
        ),
        (
            EsmFold2ServerProfile(
                remote_workspace="",
                directory_layout="canonical_v1",
                target_slug="il13",
            ),
            "/srv/kyno/projects/vhh/il13/esmfold2",
        ),
    ],
)
def test_prediction_profiles_share_the_same_target_first_resolution(
    profile: Af3ServerProfile | BoltzServerProfile | EsmFold2ServerProfile,
    expected: str,
) -> None:
    assert profile.resolved_workspace() == expected


@pytest.mark.parametrize(
    ("loader", "filename", "workspace"),
    [
        (load_af3_server_profile, "af3.json", "/srv/kyno-af3"),
        (
            load_boltz_server_profile,
            "boltz.json",
            "/srv/kyno/projects/vhh/il13/boltz2",
        ),
        (
            load_esmfold2_server_profile,
            "esm.json",
            "/srv/kyno/projects/vhh/esmfold2",
        ),
    ],
)
def test_profiles_without_path_contract_fields_remain_legacy(
    tmp_path: Path,
    loader: object,
    filename: str,
    workspace: str,
) -> None:
    path = tmp_path / filename
    path.write_text(json.dumps({"remote_workspace": workspace}), encoding="utf-8")

    profile = loader(path)  # type: ignore[operator]

    assert profile.directory_layout == "legacy"
    assert profile.target_slug == ""
    assert profile.resolved_workspace() == workspace
