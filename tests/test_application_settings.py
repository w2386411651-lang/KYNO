from __future__ import annotations

import json
from pathlib import Path

import pytest

import il18_screen.application_settings as application_settings_module
from il18_screen.application_settings import (
    ApplicationSettings,
    bootstrap_application_settings,
    export_portable_settings,
    import_portable_settings,
    load_application_settings,
    save_application_settings,
)


def test_missing_settings_have_no_hidden_server_or_path_defaults(tmp_path: Path) -> None:
    settings = load_application_settings(tmp_path / "application_settings.json")

    assert settings.af3_host == ""
    assert settings.af3_ssh_port == ""
    assert settings.af3_json_input_path == ""
    assert settings.af3_download_dir == ""
    assert settings.boltz_local_executable == ""
    assert settings.boltz_server_host == ""
    assert settings.boltz_server_ssh_port == ""


def test_blank_values_round_trip_without_falling_back(tmp_path: Path) -> None:
    path = tmp_path / "application_settings.json"
    expected = ApplicationSettings(
        af3_host="",
        af3_ssh_port="",
        af3_json_input_path="",
        af3_download_dir="",
        boltz_server_host="",
        boltz_server_ssh_port="",
    )

    save_application_settings(path, expected)
    actual = load_application_settings(path)

    assert actual == expected
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["af3_host"] == ""
    assert payload["af3_ssh_port"] == ""


def test_schema3_upgrade_preserves_server_paths_and_enters_legacy_layout(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    settings_path = root / "workspace" / "settings" / "application_settings.json"
    settings_path.parent.mkdir(parents=True)
    original = (
        json.dumps(
            {
                "schema_version": 3,
                "af3_remote_workspace": "/srv/kyno-af3",
                "af3_launcher_command": "/srv/kyno-af3/bin/submit_af3.sh",
                "boltz_server_remote_workspace": "/srv/kyno/projects/vhh/il13/boltz2",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    settings_path.write_bytes(original)

    settings = bootstrap_application_settings(root, research_root=tmp_path / "research")

    assert settings.schema_version == 4
    assert settings.af3_remote_workspace == "/srv/kyno-af3"
    assert settings.boltz_server_remote_workspace == (
        "/srv/kyno/projects/vhh/il13/boltz2"
    )
    assert settings.af3_directory_layout == "legacy"
    assert settings.af3_target_slug == ""
    assert settings.boltz_server_directory_layout == "legacy"
    assert settings.boltz_server_target_slug == ""
    assert (
        settings_path.with_name("application_settings.schema3.backup.json").read_bytes()
        == original
    )


def test_canonical_server_paths_require_an_explicit_non_conflicting_target(
    tmp_path: Path,
) -> None:
    path = tmp_path / "application_settings.json"

    save_application_settings(
        path,
        ApplicationSettings(
            af3_directory_layout="canonical_v1",
            af3_target_slug="il13",
            af3_remote_workspace="/srv/kyno/projects/vhh/il13/alphafold3",
        ),
    )

    loaded = load_application_settings(path)
    assert loaded.af3_directory_layout == "canonical_v1"
    assert loaded.af3_target_slug == "il13"

    with pytest.raises(ValueError, match="冲突"):
        save_application_settings(
            path,
            ApplicationSettings(
                af3_directory_layout="canonical_v1",
                af3_target_slug="il13",
                af3_remote_workspace="/srv/kyno-af3",
            ),
        )


def test_prediction_defaults_are_explicit_and_use_five_independent_seeds() -> None:
    settings = ApplicationSettings()

    assert (
        settings.af3_first_seed,
        settings.af3_seed_count,
        settings.af3_num_diffusion_samples,
        settings.af3_num_recycles,
    ) == (0, 5, 1, 10)
    assert (
        settings.esmfold2_first_seed,
        settings.esmfold2_seed_count,
        settings.esmfold2_num_diffusion_samples,
        settings.esmfold2_num_loops,
        settings.esmfold2_num_sampling_steps,
    ) == (0, 5, 1, 3, 50)
    assert (
        settings.boltz_first_seed,
        settings.boltz_seed_count,
        settings.boltz_num_diffusion_samples,
        settings.boltz_num_recycles,
        settings.boltz_num_sampling_steps,
    ) == (0, 5, 1, 3, 200)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (ApplicationSettings(esmfold2_seed_count=21), "ESMFold2 种子数"),
        (ApplicationSettings(esmfold2_num_sampling_steps=9), "ESMFold2 采样步数"),
        (ApplicationSettings(boltz_max_parallel_samples=17), "Boltz-2 样本并行"),
    ],
)
def test_save_rejects_defaults_outside_runtime_contract(
    tmp_path: Path,
    settings: ApplicationSettings,
    message: str,
) -> None:
    destination = tmp_path / "application_settings.json"

    with pytest.raises(ValueError, match=message):
        save_application_settings(destination, settings)

    assert not destination.exists()


def test_portable_export_excludes_machine_paths_credentials_and_private_keys(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "my-kyno-preferences.json"
    settings = ApplicationSettings(
        research_workspace_root="C:/private/research",
        af3_host="192.0.2.10",
        af3_username="ubuntu",
        af3_private_key_path="C:/Users/private/.ssh/key",
        af3_remote_workspace="/srv/private",
        boltz_server_host="internal.example",
        boltz_local_executable="C:/tools/boltz.exe",
        af3_seed_count=7,
        boltz_num_diffusion_samples=3,
    )

    export_portable_settings(destination, settings)

    text = destination.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert payload["kind"] == "kyno-portable-preferences"
    assert set(payload["preferences"]) == {
        "af3_compact_after_download",
        "af3_first_seed",
        "af3_max_template_date",
        "af3_msa_reuse_mode",
        "af3_num_diffusion_samples",
        "af3_num_recycles",
        "af3_result_mode",
        "af3_scoring_profile",
        "af3_seed_count",
        "boltz_first_seed",
        "boltz_max_parallel_samples",
        "boltz_num_diffusion_samples",
        "boltz_num_recycles",
        "boltz_num_sampling_steps",
        "boltz_seed_count",
        "boltz_server_result_mode",
        "esmfold2_default_model",
        "esmfold2_first_seed",
        "esmfold2_lm_dropout",
        "esmfold2_num_diffusion_samples",
        "esmfold2_num_loops",
        "esmfold2_num_sampling_steps",
        "esmfold2_seed_count",
    }
    assert payload["preferences"]["af3_seed_count"] == 7
    assert payload["preferences"]["boltz_num_diffusion_samples"] == 3
    for private_value in (
        "C:/private/research",
        "192.0.2.10",
        "ubuntu",
        "C:/Users/private/.ssh/key",
        "/srv/private",
        "internal.example",
        "C:/tools/boltz.exe",
    ):
        assert private_value not in text


def test_portable_export_fails_closed_if_a_machine_path_field_is_ever_added(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "kyno_preferences.json"
    monkeypatch.setattr(
        application_settings_module,
        "_PORTABLE_FIELDS",
        application_settings_module._PORTABLE_FIELDS
        | frozenset({"research_workspace_root"}),
    )

    with pytest.raises(ValueError, match="本机路径"):
        export_portable_settings(
            destination,
            ApplicationSettings(
                research_workspace_root=r"C:\Users\private-user\Desktop\research"
            ),
        )

    assert not destination.exists()


def test_portable_export_rejects_invalid_runtime_field_types(tmp_path: Path) -> None:
    destination = tmp_path / "invalid-preferences.json"
    invalid = ApplicationSettings(af3_compact_after_download="false")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="类型"):
        export_portable_settings(destination, invalid)

    assert not destination.exists()


def test_portable_export_does_not_require_machine_server_settings_to_be_complete(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "preferences.json"
    settings = ApplicationSettings(
        af3_directory_layout="canonical_v1",
        af3_target_slug="",
        af3_remote_workspace="/srv/private-workspace",
        boltz_server_directory_layout="canonical_v1",
        boltz_server_target_slug="",
        af3_seed_count=8,
    )

    export_portable_settings(destination, settings)
    imported = import_portable_settings(destination, ApplicationSettings())

    assert imported.af3_seed_count == 8
    assert imported.af3_directory_layout == "legacy"
    assert imported.af3_remote_workspace == ""
    assert "private-workspace" not in destination.read_text(encoding="utf-8")


def test_portable_import_updates_preferences_but_preserves_this_computer(
    tmp_path: Path,
) -> None:
    portable = tmp_path / "preferences.json"
    export_portable_settings(
        portable,
        ApplicationSettings(
            af3_result_mode="complete",
            af3_msa_reuse_mode="vhh-family",
            af3_scoring_profile="fixed75_vhh",
            af3_seed_count=8,
            af3_max_template_date="2024-02-29",
            esmfold2_default_model="fast",
            esmfold2_num_loops=4,
            boltz_num_sampling_steps=240,
            boltz_server_result_mode="minimal",
        ),
    )
    current = ApplicationSettings(
        research_workspace_root="D:/current/research",
        af3_host="current-af3",
        af3_private_key_path="D:/keys/current",
        boltz_server_host="current-boltz",
    )

    imported = import_portable_settings(portable, current)

    assert imported.af3_seed_count == 8
    assert imported.af3_result_mode == "complete"
    assert imported.af3_msa_reuse_mode == "vhh-family"
    assert imported.af3_scoring_profile == "fixed75_vhh"
    assert imported.af3_max_template_date == "2024-02-29"
    assert imported.esmfold2_default_model == "fast"
    assert imported.esmfold2_num_loops == 4
    assert imported.boltz_num_sampling_steps == 240
    assert imported.boltz_server_result_mode == "minimal"
    assert imported.research_workspace_root == "D:/current/research"
    assert imported.af3_host == "current-af3"
    assert imported.af3_private_key_path == "D:/keys/current"
    assert imported.boltz_server_host == "current-boltz"


def test_portable_import_rejects_unknown_fields_instead_of_silently_guessing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"imaginary_hidden_option": True},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="不受支持"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_does_not_echo_private_content_from_unknown_field_names(
    tmp_path: Path,
) -> None:
    path = tmp_path / "private-field.json"
    private_name = r"C:\Users\private-researcher\.ssh\private-key"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {private_name: True},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="不受支持") as error:
        import_portable_settings(path, ApplicationSettings())

    assert "private-researcher" not in str(error.value)
    assert private_name not in str(error.value)


def test_portable_import_rejects_machine_paths_even_in_a_supported_field(
    tmp_path: Path,
) -> None:
    path = tmp_path / "machine-bound.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {
                    "af3_result_mode": r"C:\Users\someone-else\KYNO"
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="本机路径"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_rejects_files_larger_than_one_mebibyte(
    tmp_path: Path,
) -> None:
    path = tmp_path / "oversized-preferences.json"
    path.write_bytes(b" " * (1024 * 1024 + 1))

    with pytest.raises(ValueError, match="1 MiB"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_rejects_boolean_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "boolean-schema.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": True,
                "preferences": {"af3_seed_count": 5},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="版本"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_rejects_string_in_a_boolean_field(tmp_path: Path) -> None:
    path = tmp_path / "wrong-boolean-type.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"af3_compact_after_download": "false"},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="类型"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_rejects_boolean_in_a_float_field(tmp_path: Path) -> None:
    path = tmp_path / "wrong-float-type.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"esmfold2_lm_dropout": True},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="类型"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_reports_unrepresentable_dropout_as_a_validation_error(
    tmp_path: Path,
) -> None:
    path = tmp_path / "invalid-dropout.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"esmfold2_lm_dropout": 10**400},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="dropout"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_reports_excessive_json_nesting_as_a_validation_error(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nested-preferences.json"
    original = (
        '{"kind":"kyno-portable-preferences","schema_version":1,'
        '"preferences":{"af3_seed_count":'
        + "[" * 2000
        + "5"
        + "]" * 2000
        + "}}"
    ).encode("utf-8")
    path.write_bytes(original)

    with pytest.raises(ValueError, match="无法读取"):
        import_portable_settings(path, ApplicationSettings())

    assert path.read_bytes() == original


def test_portable_import_rejects_number_in_a_string_field(tmp_path: Path) -> None:
    path = tmp_path / "wrong-string-type.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"af3_result_mode": 1},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="类型"):
        import_portable_settings(path, ApplicationSettings())


def test_portable_import_rejects_boolean_in_an_integer_field(tmp_path: Path) -> None:
    path = tmp_path / "wrong-integer-type.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"af3_seed_count": True},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="类型"):
        import_portable_settings(path, ApplicationSettings())


@pytest.mark.parametrize(
    "field_name",
    (
        "af3_result_mode",
        "af3_msa_reuse_mode",
        "af3_scoring_profile",
        "esmfold2_default_model",
        "boltz_server_result_mode",
    ),
)
def test_portable_import_rejects_values_outside_closed_enums(
    tmp_path: Path,
    field_name: str,
) -> None:
    path = tmp_path / f"invalid-{field_name}.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {field_name: "unapproved-value"},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="取值"):
        import_portable_settings(path, ApplicationSettings())


@pytest.mark.parametrize("date_value", ("2026-02-30", "20260827"))
def test_portable_import_requires_a_canonical_iso_template_date(
    tmp_path: Path,
    date_value: str,
) -> None:
    path = tmp_path / "invalid-template-date.json"
    path.write_text(
        json.dumps(
            {
                "kind": "kyno-portable-preferences",
                "schema_version": 1,
                "preferences": {"af3_max_template_date": date_value},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="日期"):
        import_portable_settings(path, ApplicationSettings())


def test_af3_msa_reuse_mode_defaults_to_exact_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "application_settings.json"

    assert ApplicationSettings().af3_msa_reuse_mode == "exact"

    save_application_settings(
        path,
        ApplicationSettings(af3_msa_reuse_mode="vhh-family"),
    )

    assert load_application_settings(path).af3_msa_reuse_mode == "vhh-family"


def test_legacy_af3_msa_benchmark_setting_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "application_settings.json"
    path.write_text(
        json.dumps(
            {
                "af3_host": "af3.example",
                "af3_msa_benchmark_enabled": True,
            }
        ),
        encoding="utf-8",
    )

    settings = load_application_settings(path)

    assert settings.schema_version == 1
    assert settings.af3_host == "af3.example"
    assert not hasattr(settings, "af3_msa_benchmark_enabled")


def test_saved_settings_do_not_emit_legacy_af3_msa_benchmark_field(
    tmp_path: Path,
) -> None:
    path = tmp_path / "application_settings.json"

    save_application_settings(path, ApplicationSettings())

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "af3_msa_benchmark_enabled" not in payload


def test_application_settings_reject_a_future_schema_without_dropping_fields(
    tmp_path: Path,
) -> None:
    path = tmp_path / "application_settings.json"
    original = json.dumps(
        {
            "schema_version": ApplicationSettings().schema_version + 1,
            "af3_host": "future-host",
            "future_field": "must-not-be-dropped",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    path.write_bytes(original)

    with pytest.raises(ValueError, match="版本"):
        load_application_settings(path)

    assert path.read_bytes() == original


def test_application_settings_reject_a_boolean_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "application_settings.json"
    path.write_text(
        json.dumps({"schema_version": True, "af3_host": "must-not-load"}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="版本"):
        load_application_settings(path)


def test_boltz_result_mode_defaults_to_balanced_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "application_settings.json"

    assert ApplicationSettings().boltz_server_result_mode == "balanced"
    save_application_settings(
        path,
        ApplicationSettings(boltz_server_result_mode="minimal"),
    )

    assert load_application_settings(path).boltz_server_result_mode == "minimal"


def test_bootstrap_migrates_legacy_profiles_and_writes_one_authoritative_file(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    legacy = root / "workspace" / "settings"
    legacy.mkdir(parents=True)
    (legacy / "af3_server_profile.json").write_text(
        json.dumps(
            {
                "host": "af3-lan",
                "port": 2202,
                "username": "ubuntu",
                "private_key_path": "C:/keys/af3",
                "remote_workspace": "/srv/kyno-af3",
                "launcher_command": "/srv/kyno-af3/bin/submit_af3.sh",
            }
        ),
        encoding="utf-8",
    )
    (legacy / "boltz_server_profile.json").write_text(
        json.dumps(
            {
                "host": "boltz-lan",
                "port": 2203,
                "username": "ubuntu",
                "private_key_path": "C:/keys/boltz",
                "remote_workspace": "/srv/boltz",
                "boltz_executable": "/opt/boltz/bin/boltz",
                "cache_dir": "/opt/boltz/cache",
            }
        ),
        encoding="utf-8",
    )

    research_root = tmp_path / "AWork" / "workspace" / "nanobody"
    settings = bootstrap_application_settings(root, research_root=research_root)

    assert settings.af3_host == "af3-lan"
    assert settings.af3_ssh_port == "2202"
    assert settings.boltz_server_host == "boltz-lan"
    assert settings.boltz_server_ssh_port == "2203"
    assert settings.af3_json_input_path == str(
        research_root / "_kyno_workspace" / "inbox" / "af3"
    )
    assert settings.af3_download_dir == str(research_root)
    assert (legacy / "application_settings.json").is_file()


def test_existing_authoritative_settings_are_never_replaced_by_legacy_values(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    settings_path = root / "workspace" / "settings" / "application_settings.json"
    save_application_settings(
        settings_path,
        ApplicationSettings(af3_host="", af3_ssh_port=""),
    )
    (settings_path.parent / "af3_server_profile.json").write_text(
        '{"host":"legacy","port":22}', encoding="utf-8"
    )

    settings = bootstrap_application_settings(root)

    assert settings.af3_host == ""
    assert settings.af3_ssh_port == ""


def test_new_settings_put_research_inputs_and_outputs_under_one_nanobody_root(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "KYINNO"
    research_root = tmp_path / "AWork" / "workspace" / "nanobody"

    settings = bootstrap_application_settings(
        project_root,
        research_root=research_root,
    )

    navigator = research_root / "_kyno_workspace"
    assert settings.research_workspace_root == str(research_root)
    assert settings.af3_json_input_path == str(navigator / "inbox" / "af3")
    assert settings.af3_local_job_dir == str(navigator / "prepared" / "af3")
    assert settings.af3_download_dir == str(research_root)
    assert settings.boltz_local_input_path == str(navigator / "inbox" / "b2")
    assert settings.boltz_local_output_dir == str(
        navigator / "results" / "local-b2"
    )
    assert settings.boltz_server_download_dir == str(research_root)


def test_schema_two_settings_upgrade_to_four_without_changing_machine_fields(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "KYINNO"
    settings_path = project_root / "workspace" / "settings" / "application_settings.json"
    settings_path.parent.mkdir(parents=True)
    existing_research_root = tmp_path / "existing-research"
    payload = {
        "schema_version": 2,
        "research_workspace_root": str(existing_research_root),
        "af3_host": "af3-private-lan",
        "af3_private_key_path": "D:/keys/current-af3",
        "af3_result_mode": "minimal",
        "boltz_server_host": "boltz-private-lan",
    }
    original = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    settings_path.write_bytes(original)

    settings = bootstrap_application_settings(
        project_root,
        research_root=tmp_path / "different-default-root",
    )

    assert settings.schema_version == 4
    assert settings.research_workspace_root == str(existing_research_root)
    assert settings.af3_host == "af3-private-lan"
    assert settings.af3_private_key_path == "D:/keys/current-af3"
    assert settings.af3_result_mode == "minimal"
    assert settings.boltz_server_host == "boltz-private-lan"
    assert settings.af3_seed_count == 5
    assert settings.boltz_num_diffusion_samples == 1
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == 4
    backup = settings_path.with_name("application_settings.schema2.backup.json")
    assert backup.read_bytes() == original
    upgraded_bytes = settings_path.read_bytes()

    reloaded = bootstrap_application_settings(
        project_root,
        research_root=tmp_path / "yet-another-default-root",
    )

    assert reloaded == settings
    assert settings_path.read_bytes() == upgraded_bytes
    assert backup.read_bytes() == original


def test_schema_one_known_defaults_migrate_but_custom_paths_and_old_data_stay(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "KYINNO"
    settings_path = project_root / "workspace" / "settings" / "application_settings.json"
    old_downloads = project_root / "workspace" / "server_downloads" / "alphafold"
    old_downloads.mkdir(parents=True)
    sentinel = old_downloads / "do-not-move.cif"
    sentinel.write_bytes(b"old-result")
    custom_boltz = tmp_path / "my-custom-boltz-output"
    save_application_settings(
        settings_path,
        ApplicationSettings(
            schema_version=1,
            af3_json_input_path=str(project_root / "workspace" / "af3_jobs"),
            af3_local_job_dir=str(project_root / "workspace" / "af3_jobs" / "direct"),
            af3_download_dir=str(old_downloads),
            boltz_local_output_dir=str(custom_boltz),
            boltz_server_download_dir=str(
                project_root / "workspace" / "server_downloads" / "boltz2"
            ),
        ),
    )
    original_settings_bytes = settings_path.read_bytes()
    research_root = tmp_path / "AWork" / "workspace" / "nanobody"

    settings = bootstrap_application_settings(
        project_root,
        research_root=research_root,
    )

    navigator = research_root / "_kyno_workspace"
    assert settings.schema_version == 4
    assert settings.research_workspace_root == str(research_root)
    assert settings.af3_json_input_path == str(navigator / "inbox" / "af3")
    assert settings.af3_local_job_dir == str(navigator / "prepared" / "af3")
    assert settings.af3_download_dir == str(research_root)
    assert settings.boltz_server_download_dir == str(research_root)
    assert settings.boltz_local_output_dir == str(custom_boltz)
    assert sentinel.read_bytes() == b"old-result"
    backup = settings_path.with_name("application_settings.schema1.backup.json")
    assert backup.read_bytes() == original_settings_bytes
