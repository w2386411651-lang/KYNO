import inspect
from pathlib import Path

import gemmi
import pytest
import yaml

from il18_screen.boltz_runner import (
    BoltzEnvironmentStatus,
    BoltzProviderConfig,
    BoltzRunOptions,
    boltz_task_name_from_input,
    build_boltz_command,
    inspect_boltz_environment,
    parse_boltz_progress_percent,
    resolve_boltz_run_options,
    run_boltz_prediction,
    validate_boltz_yaml_input,
    windows_to_wsl_path,
    write_boltz_multichain_template_yaml,
    write_boltz_protein_pair_yaml,
    write_boltz_protein_yaml_batch,
)
from il18_screen.text_table_tool import ParsedTextTable


def test_boltz_batch_writer_exposes_only_unrestricted_prediction() -> None:
    parameters = inspect.signature(write_boltz_protein_yaml_batch).parameters
    assert "epitope_mode" not in parameters
    assert "epitope_residues" not in parameters
    assert "epitope_max_distance" not in parameters


def test_boltz_task_name_is_derived_without_changing_the_selected_input() -> None:
    source = Path("selected") / "8ucd_20260811_mda_b2.yaml"

    assert boltz_task_name_from_input(source) == "8ucd_20260811_mda_b2"


def _write_three_chain_template(path: Path) -> None:
    structure = gemmi.Structure()
    structure.cell = gemmi.UnitCell(50, 50, 50, 90, 90, 90)
    structure.spacegroup_hm = "P 1"
    model = gemmi.Model(1)
    for index, chain_id in enumerate(("A", "B", "C")):
        chain = gemmi.Chain(chain_id)
        residue = gemmi.Residue()
        residue.name = "ALA"
        residue.seqid = gemmi.SeqId(1, " ")
        atom = gemmi.Atom()
        atom.name = "CA"
        atom.element = gemmi.Element("C")
        atom.pos = gemmi.Position(float(index), 0.0, 0.0)
        residue.add_atom(atom)
        chain.add_residue(residue)
        model.add_chain(chain)
    structure.add_model(model)
    structure.make_mmcif_document().write_file(str(path))


def test_manual_protein_pair_yaml_writes_a_portable_two_chain_boltz_input(
    tmp_path: Path,
) -> None:
    path = write_boltz_protein_pair_yaml(
        tmp_path,
        job_name="il13_vhh_001",
        target_name="IL-13",
        target_sequence="ACDEFGHIKLMNPQRSTVWY",
        binder_name="VHH-001",
        binder_sequence="MNPQRSTVWYACDEFGHIKL",
    )

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert path.name == "il13_vhh_001.yaml"
    assert payload == {
        "version": 1,
        "sequences": [
            {"protein": {"id": "A", "sequence": "ACDEFGHIKLMNPQRSTVWY", "msa": "empty"}},
            {"protein": {"id": "B", "sequence": "MNPQRSTVWYACDEFGHIKL", "msa": "empty"}},
        ],
    }


def test_multichain_template_input_keeps_abc_pose_and_leaves_binder_untemplated(
    tmp_path: Path,
) -> None:
    template = tmp_path / "STEAP1_ABC.cif"
    _write_three_chain_template(template)

    files = write_boltz_multichain_template_yaml(
        tmp_path / "inputs",
        job_name="STEAP1_VHH_template_test",
        protein_chains=[
            ("A", "ACDEFGHIK" * 3),
            ("B", "ACDEFGHIK" * 3),
            ("C", "ACDEFGHIK" * 3),
            ("D", "MNPQRSTVWY" * 2),
        ],
        template_path=template,
        template_mapping=[("A", "A"), ("B", "B"), ("C", "C")],
        force_template=True,
        template_threshold=2.0,
    )

    payload = yaml.safe_load(files.input_yaml.read_text(encoding="utf-8"))
    assert files.input_dir.is_dir()
    assert files.template_file.is_file()
    assert payload["templates"] == [
        {
            "cif": f"templates/{files.template_file.name}",
            "chain_id": ["A", "B", "C"],
            "template_id": ["A", "B", "C"],
            "force": True,
            "threshold": 2.0,
        }
    ]
    proteins = [entry["protein"] for entry in payload["sequences"]]
    assert [protein["id"] for protein in proteins] == ["A", "B", "C", "D"]
    assert all(protein["msa"] == "empty" for protein in proteins)
    assert "D" not in payload["templates"][0]["chain_id"]


def test_multichain_pdb_template_uses_boltz_subchain_ids(tmp_path: Path) -> None:
    cif_template = tmp_path / "ABC.cif"
    _write_three_chain_template(cif_template)
    structure = gemmi.read_structure(str(cif_template))
    pdb_template = tmp_path / "ABC.pdb"
    structure.write_pdb(str(pdb_template))

    files = write_boltz_multichain_template_yaml(
        tmp_path / "inputs",
        job_name="pdb_template",
        protein_chains=[
            ("A", "ACDEFGHIK" * 3),
            ("B", "ACDEFGHIK" * 3),
            ("C", "ACDEFGHIK" * 3),
            ("D", "MNPQRSTVWY" * 2),
        ],
        template_path=pdb_template,
        template_mapping=[("A", "A"), ("B", "B"), ("C", "C")],
        force_template=False,
    )

    payload = yaml.safe_load(files.input_yaml.read_text(encoding="utf-8"))
    assert payload["templates"][0]["pdb"].endswith("ABC.pdb")
    assert payload["templates"][0]["template_id"] == ["A1", "B1", "C1"]


def test_local_boltz_run_publishes_one_clean_task_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_path = tmp_path / "batch_001.yaml"
    input_path.write_text("version: 1\nsequences: []\n", encoding="utf-8")
    output_root = tmp_path / "results"

    class EmptyOutput:
        def readline(self) -> str:
            return ""

    class CompletedProcess:
        pid = 1234
        stdout = EmptyOutput()

        def __init__(self, command: list[str], **_kwargs: object) -> None:
            native_output = Path(command[command.index("--out_dir") + 1])
            prediction = (
                native_output
                / "boltz_results_batch_001"
                / "predictions"
                / "VHH_0001__deadbeef"
            )
            prediction.mkdir(parents=True)
            (prediction / "VHH_0001__deadbeef_model_0.cif").write_text(
                "data_model\n", encoding="utf-8"
            )
            (prediction / "confidence_VHH_0001__deadbeef_model_0.json").write_text(
                '{"ptm": 0.8, "iptm": 0.7, '
                '"pair_chains_iptm": {"0": {"1": 0.69}, "1": {"0": 0.68}}}',
                encoding="utf-8",
            )

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

        def terminate(self) -> None:
            return None

    monkeypatch.setattr(
        "il18_screen.boltz_runner.inspect_boltz_environment",
        lambda _provider: BoltzEnvironmentStatus(
            provider="native",
            available=True,
            executable="boltz",
            gpu_available=True,
            model_ready=True,
        ),
    )
    monkeypatch.setattr("il18_screen.boltz_runner.subprocess.Popen", CompletedProcess)

    result = run_boltz_prediction(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(input_path=input_path, output_dir=output_root),
    )

    task_dir = output_root / "batch_001"
    assert result.output_dir == str(task_dir)
    assert (task_dir / "scores.xlsx").is_file()
    assert (
        task_dir / "predictions" / "VHH_0001" / "VHH_0001_model_0.cif"
    ).is_file()
    assert not any("deadbeef" in path.name for path in task_dir.rglob("*"))
    assert not any(path.name.startswith(".kyno-native") for path in output_root.iterdir())


def test_local_template_package_stages_only_yaml_and_uses_package_as_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir = tmp_path / "template_package"
    (input_dir / "templates").mkdir(parents=True)
    (input_dir / "candidate.yaml").write_text(
        "version: 1\nsequences: []\n", encoding="utf-8"
    )
    (input_dir / "templates" / "receptor.cif").write_text(
        "data_template\n", encoding="utf-8"
    )
    output_root = tmp_path / "results"

    class EmptyOutput:
        def readline(self) -> str:
            return ""

    class CompletedProcess:
        pid = 1234
        stdout = EmptyOutput()

        def __init__(self, command: list[str], **kwargs: object) -> None:
            staged_input = Path(command[2])
            assert kwargs["cwd"] == input_dir.resolve()
            assert staged_input.is_dir()
            assert [path.name for path in staged_input.iterdir()] == ["candidate.yaml"]
            native_output = Path(command[command.index("--out_dir") + 1])
            prediction = native_output / "predictions" / "candidate"
            prediction.mkdir(parents=True)
            (prediction / "candidate_model_0.cif").write_text(
                "data_model\n", encoding="utf-8"
            )
            (prediction / "confidence_candidate_model_0.json").write_text(
                '{"ptm": 0.8, "iptm": 0.7}', encoding="utf-8"
            )

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

        def terminate(self) -> None:
            return None

    monkeypatch.setattr(
        "il18_screen.boltz_runner.inspect_boltz_environment",
        lambda _provider: BoltzEnvironmentStatus(
            provider="native",
            available=True,
            executable="boltz",
            gpu_available=True,
            model_ready=True,
        ),
    )
    monkeypatch.setattr("il18_screen.boltz_runner.subprocess.Popen", CompletedProcess)

    run_boltz_prediction(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(input_path=input_dir, output_dir=output_root),
    )


def test_local_boltz_log_is_optional_and_published_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_path = tmp_path / "batch_with_log.yaml"
    input_path.write_text("version: 1\nsequences: []\n", encoding="utf-8")
    output_root = tmp_path / "results"

    class Output:
        def __init__(self) -> None:
            self.lines = iter(("Boltz started\n", "Boltz completed\n", ""))

        def readline(self) -> str:
            return next(self.lines)

    class CompletedProcess:
        pid = 1234

        def __init__(self, command: list[str], **_kwargs: object) -> None:
            self.stdout = Output()
            native_output = Path(command[command.index("--out_dir") + 1])
            prediction = native_output / "predictions" / "VHH_0001"
            prediction.mkdir(parents=True)
            (prediction / "VHH_0001_model_0.cif").write_text(
                "data_model\n", encoding="utf-8"
            )
            (prediction / "confidence_VHH_0001_model_0.json").write_text(
                '{"ptm": 0.8, "iptm": 0.7}', encoding="utf-8"
            )

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

        def terminate(self) -> None:
            return None

    monkeypatch.setattr(
        "il18_screen.boltz_runner.inspect_boltz_environment",
        lambda _provider: BoltzEnvironmentStatus(
            provider="native",
            available=True,
            executable="boltz",
            gpu_available=True,
            model_ready=True,
        ),
    )
    monkeypatch.setattr("il18_screen.boltz_runner.subprocess.Popen", CompletedProcess)

    run_boltz_prediction(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(
            input_path=input_path,
            output_dir=output_root,
            include_logs=True,
        ),
    )

    log_path = output_root / "batch_with_log" / "logs" / "boltz.log"
    assert log_path.is_file()
    assert "Boltz completed" in log_path.read_text(encoding="utf-8")


def test_user_can_export_a_target_candidate_table_as_boltz_yaml(tmp_path: Path) -> None:
    table = ParsedTextTable(
        headers=["名称", "氨基酸序列"],
        rows=[
            ["VHH-A", "ACDEFGHIKLMNPQRSTVWY" * 5],
            ["VHH-B", "YWVTSRQPNMLKIHGFEDCA" * 5],
        ],
        delimiter=",",
    )

    paths = write_boltz_protein_yaml_batch(
        tmp_path,
        table,
        "MNPQRSTVWYACDEFGHIKL" * 4,
        target_name="IL13",
        name_column=0,
        msa_mode="empty",
    )

    assert [path.name for path in paths] == ["VHH-A.yaml", "VHH-B.yaml"]
    payload = yaml.safe_load(paths[0].read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["sequences"][0]["protein"]["id"] == "A"
    assert payload["sequences"][0]["protein"]["sequence"].startswith("MNPQ")
    assert payload["sequences"][0]["protein"]["msa"] == "empty"
    assert payload["sequences"][1]["protein"]["id"] == "B"
    assert payload["sequences"][1]["protein"]["sequence"].startswith("ACDE")

    auto_paths = write_boltz_protein_yaml_batch(
        tmp_path / "auto",
        table,
        "MNPQRSTVWYACDEFGHIKL" * 4,
        target_name="IL13",
        name_column=0,
        msa_mode="auto",
    )
    auto_payload = yaml.safe_load(auto_paths[0].read_text(encoding="utf-8"))
    assert all("msa" not in item["protein"] for item in auto_payload["sequences"])




def test_wsl_command_converts_windows_paths_and_uses_portable_options() -> None:
    assert (
        windows_to_wsl_path(
            r"C:\Users\researcher\Boltz inputs",
            distribution="Ubuntu-24.04",
        )
        == "/mnt/c/Users/researcher/Boltz inputs"
    )
    assert (
        windows_to_wsl_path(
            r"\\wsl.localhost\Ubuntu-24.04\home\researcher\boltz2\inputs",
            distribution="Ubuntu-24.04",
        )
        == "/home/researcher/boltz2/inputs"
    )

    command = build_boltz_command(
        BoltzProviderConfig(
            provider="wsl",
            wsl_distribution="Ubuntu-24.04",
            executable="/home/researcher/boltz2/environment/venv/bin/boltz",
            cache_dir="/home/researcher/boltz2/cache",
        ),
        BoltzRunOptions(
            input_path=r"C:\Users\researcher\Boltz inputs",
            output_dir=r"C:\Users\researcher\Boltz outputs",
            preset="standard",
        ),
    )

    assert command[:5] == ["wsl.exe", "-d", "Ubuntu-24.04", "--", "env"]
    assert "BOLTZ_CACHE=/home/researcher/boltz2/cache" in command
    assert "/mnt/c/Users/researcher/Boltz inputs" in command
    assert "--recycling_steps" in command
    assert "--no_kernels" in command


def test_boltz_command_honours_explicit_runtime_settings() -> None:
    command = build_boltz_command(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(
            input_path="jobs",
            output_dir="outputs",
            preset="quick",
            accelerator="cpu",
            devices=2,
            max_parallel_samples=3,
            preprocessing_threads=6,
            output_format="pdb",
            seed=None,
            no_kernels=False,
            override=True,
        ),
    )

    def option_values(flag: str) -> list[str]:
        index = command.index(flag)
        return command[index : index + 2]

    assert option_values("--accelerator") == ["--accelerator", "cpu"]
    assert option_values("--devices") == ["--devices", "2"]
    assert option_values("--max_parallel_samples") == ["--max_parallel_samples", "3"]
    assert "--no_kernels" not in command
    assert "--seed" not in command
    assert "--override" in command


def test_explicit_model_parameters_override_the_legacy_preset() -> None:
    command = build_boltz_command(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(
            input_path="jobs",
            output_dir="outputs",
            preset="thorough",
            recycling_steps=3,
            sampling_steps=200,
            diffusion_samples=1,
        ),
    )

    def option(flag: str) -> list[str]:
        index = command.index(flag)
        return command[index : index + 2]

    assert option("--recycling_steps") == ["--recycling_steps", "3"]
    assert option("--sampling_steps") == ["--sampling_steps", "200"]
    assert option("--diffusion_samples") == ["--diffusion_samples", "1"]


def test_keep_best_option_still_computes_five_ranked_samples() -> None:
    command = build_boltz_command(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(
            input_path="jobs",
            output_dir="outputs",
            preset="quick",
            retain_top_model_only=True,
        ),
    )

    index = command.index("--diffusion_samples")
    assert command[index : index + 2] == ["--diffusion_samples", "5"]


def test_boltz_command_exposes_official_msa_potential_and_matrix_options() -> None:
    command = build_boltz_command(
        BoltzProviderConfig(provider="native", executable="boltz"),
        BoltzRunOptions(
            input_path="jobs",
            output_dir="outputs",
            use_msa_server=True,
            use_potentials=True,
            write_full_pae=True,
            write_full_pde=True,
        ),
    )

    assert "--use_msa_server" in command
    assert "--use_potentials" in command
    assert "--write_full_pae" in command
    assert "--write_full_pde" in command


def test_environment_check_reports_an_unavailable_runtime_without_crashing() -> None:
    status = inspect_boltz_environment(
        BoltzProviderConfig(
            provider="native",
            executable="definitely-not-a-real-boltz-executable",
        )
    )

    assert status.provider == "native"
    assert status.available is False
    assert status.executable == ""
    assert "Boltz" in status.message


def test_missing_local_cuda_kernels_automatically_uses_compatibility_mode() -> None:
    status = BoltzEnvironmentStatus(
        provider="wsl",
        available=True,
        executable="/opt/boltz/bin/boltz",
        gpu_available=True,
        cuda_kernels_available=False,
    )
    requested = BoltzRunOptions(
        input_path="jobs",
        output_dir="outputs",
        accelerator="gpu",
        no_kernels=False,
    )

    effective, warning = resolve_boltz_run_options(status, requested)

    assert effective.no_kernels is True
    assert "兼容模式" in warning
    assert requested.no_kernels is False


def test_boltz_prediction_input_requires_yaml_files(tmp_path: Path) -> None:
    yaml_path = tmp_path / "job.yaml"
    yaml_path.write_text("version: 1\nsequences: []\n", encoding="utf-8")
    text_path = tmp_path / "job.txt"
    text_path.write_text("not a Boltz input", encoding="utf-8")

    assert validate_boltz_yaml_input(yaml_path) == 1
    try:
        validate_boltz_yaml_input(text_path)
    except ValueError as exc:
        assert "YAML" in str(exc)
    else:
        raise AssertionError("Expected a non-YAML Boltz input to be rejected")


def test_boltz_console_progress_is_converted_to_a_safe_percentage() -> None:
    assert parse_boltz_progress_percent("Predicting DataLoader 0:  37%|███") == 37
    assert parse_boltz_progress_percent("100%|██████████| 1/1") == 100
    assert parse_boltz_progress_percent("Checking input data.") is None
    assert parse_boltz_progress_percent("internal value 250%") is None
