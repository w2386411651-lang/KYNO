from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

import il18_screen.esmfold2_remote as esmfold2_remote
from il18_screen.boltz_remote import RemoteCommandResult
from il18_screen.esmfold2_remote import (
    EsmFold2Parameters,
    EsmFold2RemoteJob,
    EsmFold2RemoteService,
    EsmFold2ServerProfile,
    build_paired_complex_records,
    load_esmfold2_server_profile,
    parse_fasta,
    save_esmfold2_server_profile,
)

JOB_ID = "vhh_test--20260814T010203Z--abcdef"
JOB_CONTRACT_SHA256 = "1" * 64
REQUEST_FILE_SHA256 = "2" * 64
PARAMETERS = {
    "num_loops": 3,
    "num_sampling_steps": 50,
    "num_diffusion_samples": 1,
    "seed": 0,
    "lm_dropout": 0.3,
}


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    [
        ("num_loops", True),
        ("num_sampling_steps", 50.0),
        ("num_diffusion_samples", False),
        ("seed", 0.0),
        ("lm_dropout", True),
    ],
)
def test_parameters_reject_boolean_and_non_integer_identity_values(
    field_name: str,
    invalid_value: object,
) -> None:
    parameters = replace(EsmFold2Parameters(), **{field_name: invalid_value})

    with pytest.raises(ValueError):
        parameters.validate()


class FakeSession:
    def __init__(self) -> None:
        self.uploaded: bytes = b""
        self.upload_target = ""
        self.commands: list[str] = []
        self.download_source: Path | None = None
        self.download_calls = 0

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress: object | None = None,
    ) -> None:
        self.uploaded = local_path.read_bytes()
        self.upload_target = remote_path

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        self.commands.append(command)
        if command.endswith(" list"):
            return RemoteCommandResult(0, "[]", "")
        if " status --job-id " in command:
            return RemoteCommandResult(
                0,
                json.dumps(
                    {
                        "job_id": JOB_ID,
                        "job_name": "vhh_test",
                        "model": "fast",
                        "parameters": PARAMETERS,
                        "job_contract_sha256": JOB_CONTRACT_SHA256,
                        "request_file_sha256": REQUEST_FILE_SHA256,
                        "record_count": 1,
                        "total_residues": 20,
                        "status": "queued",
                        "progress_percent": 0,
                        "submitted_at": "2026-08-14T01:02:03Z",
                        "started_at": "",
                        "finished_at": "",
                        "updated_at": "2026-08-14T01:02:03Z",
                        "wait_reason": "",
                        "size_bytes": 1024,
                        "remote_job_dir": (f"/srv/kyno/projects/vhh/esmfold2/jobs/{JOB_ID}"),
                    }
                ),
                "",
            )
        uploaded_request = json.loads(self.uploaded)
        return RemoteCommandResult(
            0,
            json.dumps(
                {
                    "job_id": JOB_ID,
                    "status": "queued",
                    "remote_job_dir": (f"/srv/kyno/projects/vhh/esmfold2/jobs/{JOB_ID}"),
                    "record_count": len(uploaded_request["records"]),
                    "submitted_at": "2026-08-14T01:02:03Z",
                    "job_contract_sha256": JOB_CONTRACT_SHA256,
                    "request_file_sha256": hashlib.sha256(
                        (
                            json.dumps(
                                json.loads(self.uploaded),
                                ensure_ascii=False,
                                indent=2,
                                sort_keys=True,
                            )
                            + "\n"
                        ).encode("utf-8")
                    ).hexdigest(),
                    "model": uploaded_request.get("model", "fast"),
                    "parameters": PARAMETERS,
                }
            ),
            "",
        )

    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: object | None = None,
    ) -> None:
        assert self.download_source is not None
        self.download_calls += 1
        shutil.copytree(self.download_source, local_path, dirs_exist_ok=True)


class FailingSession(FakeSession):
    def __init__(self, stderr: str) -> None:
        super().__init__()
        self.stderr = stderr

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        self.commands.append(command)
        return RemoteCommandResult(1, "", self.stderr)


class ConflictingIdentitySession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["job_contract_sha256"] = "4" * 64
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class ExtraSubmitKeySession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["unexpected"] = "must-not-be-accepted"
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class MismatchedSubmitModelSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["model"] = "full"
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class MismatchedSubmitRequestHashSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["request_file_sha256"] = "5" * 64
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class MismatchedSubmitCountSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["record_count"] = 2
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class ExtraStatusKeySession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["unexpected"] = "must-not-be-accepted"
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class ExtraListItemKeySession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        assert command.endswith(" list")
        status_result = super().run(command.replace(" list", f" status --job-id {JOB_ID}"))
        payload = json.loads(status_result.stdout)
        payload["unexpected"] = "must-not-be-accepted"
        return RemoteCommandResult(0, json.dumps([payload]), "")


class WrongRootStatusSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload["remote_job_dir"] = f"/tmp/attacker/jobs/{JOB_ID}"
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class MismatchedStatusJobIdSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        other_job_id = "other_job--20260814T010204Z--123456"
        payload["job_id"] = other_job_id
        payload["remote_job_dir"] = f"/srv/kyno/projects/vhh/esmfold2/jobs/{other_job_id}"
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class DuplicateListJobSession(FakeSession):
    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        assert command.endswith(" list")
        status_command = command.replace(" list", f" status --job-id {JOB_ID}")
        result = super().run(status_command, timeout=timeout)
        payload = json.loads(result.stdout)
        return RemoteCommandResult(0, json.dumps([payload, payload]), "")


class MutatedStatusSession(FakeSession):
    def __init__(self, field: str, value: object) -> None:
        super().__init__()
        self.field = field
        self.value = value

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload[self.field] = self.value
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class UpdatedStatusSession(FakeSession):
    def __init__(self, updates: dict[str, object]) -> None:
        super().__init__()
        self.updates = updates

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        result = super().run(command, timeout=timeout)
        payload = json.loads(result.stdout)
        payload.update(self.updates)
        return RemoteCommandResult(result.exit_code, json.dumps(payload), result.stderr)


class SymlinkPreservingSession(FakeSession):
    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: object | None = None,
    ) -> None:
        assert self.download_source is not None
        self.download_calls += 1
        shutil.copytree(
            self.download_source,
            local_path,
            dirs_exist_ok=True,
            symlinks=True,
        )


def _profile() -> EsmFold2ServerProfile:
    return EsmFold2ServerProfile(
        host="192.0.2.10",
        username="ubuntu",
        private_key_path="C:/Users/test/.ssh/key",
    )


def _completed_job() -> EsmFold2RemoteJob:
    return EsmFold2RemoteJob(
        job_id=JOB_ID,
        job_name="vhh_test",
        model="fast",
        status="completed",
        progress_percent=100,
        record_count=1,
        total_residues=20,
        submitted_at="2026-08-14T01:02:03Z",
        updated_at="2026-08-14T01:03:03Z",
        remote_job_dir=f"/srv/kyno/projects/vhh/esmfold2/jobs/{JOB_ID}",
    )


def _download_identity() -> dict[str, object]:
    return {
        "engine": "esmfold2",
        "job_id": JOB_ID,
        "job_contract_sha256": JOB_CONTRACT_SHA256,
        "request_file_sha256": REQUEST_FILE_SHA256,
        "model": "fast",
        "parameters": PARAMETERS,
    }


def _write_local_download_identity(state_dir: Path) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / f"{JOB_ID}.json").write_text(
        json.dumps(
            {
                "job_id": JOB_ID,
                "model": "fast",
                "parameters": PARAMETERS,
                "job_contract_sha256": JOB_CONTRACT_SHA256,
                "request_file_sha256": REQUEST_FILE_SHA256,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def _write_schema2_output(root: Path) -> None:
    root.mkdir()
    record_dir = root / "vhh_001"
    record_dir.mkdir()
    structure = record_dir / "sample_000.cif"
    confidence = record_dir / "confidence_000.npz"
    structure.write_bytes(b"data_test\n#\n")
    confidence.write_bytes(b"NPZ-test")
    result = {
        "schema_version": 2,
        "job_id": JOB_ID,
        "job_contract_sha256": JOB_CONTRACT_SHA256,
        "request_file_sha256": REQUEST_FILE_SHA256,
        "record_id": "vhh_001",
        "sequence_length": 20,
        "sequence_sha256": "3" * 64,
        "model": "fast",
        "parameters": PARAMETERS,
        "sample_count": 1,
        "samples": [
            {
                "sample_index": 0,
                "plddt_mean": 0.8,
                "plddt_mean_percent": 80.0,
                "ptm": 0.7,
                "iptm": None,
                "structure_file": structure.name,
                "structure_size": structure.stat().st_size,
                "structure_sha256": hashlib.sha256(structure.read_bytes()).hexdigest(),
                "confidence_file": confidence.name,
                "confidence_size": confidence.stat().st_size,
                "confidence_sha256": hashlib.sha256(confidence.read_bytes()).hexdigest(),
            }
        ],
        "completed_at": "2026-08-14T10:00:00Z",
    }
    (record_dir / "result.json").write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    (root / "summary.csv").write_text(
        "record_id,sequence_length,sample_index,plddt_mean,"
        "plddt_mean_percent,ptm,iptm,structure_file,confidence_file\n"
        "vhh_001,20,0,0.8,80.0,0.7,not_applicable,"
        "vhh_001/sample_000.cif,vhh_001/confidence_000.npz\n",
        encoding="utf-8-sig",
    )
    summary = {
        "schema_version": 2,
        "engine": "esmfold2",
        "job_id": JOB_ID,
        "job_contract_sha256": JOB_CONTRACT_SHA256,
        "request_file_sha256": REQUEST_FILE_SHA256,
        "model": "fast",
        "parameters": PARAMETERS,
        "total_records": 1,
        "completed_records": 1,
        "failed_records": 0,
        "failures": [],
        "completed_at": "2026-08-14T10:00:00Z",
        "evidence_notice": (
            "pLDDT, pTM, ipTM and PAE are computational confidence evidence, "
            "not experimental binding or affinity conclusions."
        ),
    }
    (root / "run-summary.json").write_text(json.dumps(summary, sort_keys=True), encoding="utf-8")
    files = [
        {
            "path": path.relative_to(root).as_posix(),
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    (root / "output-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "engine": "esmfold2",
                "job_id": JOB_ID,
                "job_contract_sha256": JOB_CONTRACT_SHA256,
                "request_file_sha256": REQUEST_FILE_SHA256,
                "model": "fast",
                "parameters": PARAMETERS,
                "generated_at": "2026-08-14T10:00:00Z",
                "files": files,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def test_profile_persistence_never_writes_password(tmp_path: Path) -> None:
    path = tmp_path / "profile.json"
    profile = EsmFold2ServerProfile(
        host="server",
        username="ubuntu",
        authentication="password",
        password="private-password",
    )

    save_esmfold2_server_profile(path, profile)

    assert "private-password" not in path.read_text(encoding="utf-8")
    assert load_esmfold2_server_profile(path).password == ""


def test_parse_fasta_normalizes_ids_without_exposing_invalid_sequence(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">candidate one\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    assert parse_fasta(source) == [{"id": "candidate", "sequence": "ACDEFGHIKLMNPQRSTVWY"}]

    private_value = "ACDEFGHIKLMN!PRIVATE!"
    source.write_text(private_value, encoding="utf-8")
    with pytest.raises(ValueError) as captured:
        parse_fasta(source)
    assert private_value not in str(captured.value)


def test_pair_complex_input_combines_one_target_with_every_vhh(tmp_path: Path) -> None:
    target = tmp_path / "target.fasta"
    binders = tmp_path / "vhh.fasta"
    target_sequence = "ACDEFGHIKLMNPQRSTVWY"
    first_vhh = "PQRSTVWYACDEFGHIKLMN"
    second_vhh = "WYACDEFGHIKLMNPQRSTV"
    target.write_text(f">IL13\n{target_sequence}\n", encoding="utf-8")
    binders.write_text(
        f">vhh_001\n{first_vhh}\n>vhh_002\n{second_vhh}\n",
        encoding="utf-8",
    )

    records = build_paired_complex_records(target, binders)

    assert records == [
        {"id": "vhh_001", "sequence": f"{target_sequence}:{first_vhh}"},
        {"id": "vhh_002", "sequence": f"{target_sequence}:{second_vhh}"},
    ]


def test_pair_complex_input_accepts_one_full_4480_candidate_screen(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target.fasta"
    binders = tmp_path / "vhh.fasta"
    alphabet = "ACDEFGHIKLMNPQRSTVWY"
    target_sequence = (alphabet * 6)[:112]
    binder_sequence = (alphabet[::-1] * 7)[:122]
    target.write_text(f">IL13\n{target_sequence}\n", encoding="utf-8")
    binders.write_text(
        "".join(
            f">vhh_{index:04d}\n{binder_sequence}\n"
            for index in range(1, 4481)
        ),
        encoding="utf-8",
    )

    records = build_paired_complex_records(target, binders)

    assert len(records) == 4480
    assert records[0]["sequence"] == f"{target_sequence}:{binder_sequence}"
    assert records[-1]["id"] == "vhh_4480"


def test_submit_transfers_private_request_without_putting_sequence_in_command(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    sequence = "ACDEFGHIKLMNPQRSTVWY"
    source.write_text(f">vhh_001\n{sequence}\n", encoding="utf-8")
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit(
        _profile(),
        source,
        "vhh_test",
        parameters=EsmFold2Parameters(),
    )

    assert job.status == "queued"
    assert sequence in session.uploaded.decode("utf-8")
    assert sequence not in session.commands[0]
    assert "chmod 600" in session.commands[0]
    assert "trap " in session.commands[0]
    assert "rm -f --" in session.commands[0]
    record = json.loads((tmp_path / "state" / f"{job.job_id}.json").read_text())
    assert record["local_input"] == str(source.resolve())


def test_submit_pair_complex_uses_the_same_private_queue_without_flattening_chains(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target.fasta"
    binders = tmp_path / "vhh.fasta"
    target_sequence = "ACDEFGHIKLMNPQRSTVWY"
    first_vhh = "PQRSTVWYACDEFGHIKLMN"
    second_vhh = "WYACDEFGHIKLMNPQRSTV"
    target.write_text(f">IL13\n{target_sequence}\n", encoding="utf-8")
    binders.write_text(
        f">vhh_001\n{first_vhh}\n>vhh_002\n{second_vhh}\n",
        encoding="utf-8",
    )
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit(
        _profile(),
        binders,
        "vhh_test",
        target_fasta_path=target,
    )

    request = json.loads(session.uploaded)
    assert job.record_count == 2
    assert request["records"] == [
        {"id": "vhh_001", "sequence": f"{target_sequence}:{first_vhh}"},
        {"id": "vhh_002", "sequence": f"{target_sequence}:{second_vhh}"},
    ]
    assert target_sequence not in session.commands[0]
    assert first_vhh not in session.commands[0]
    assert second_vhh not in session.commands[0]


def test_submit_records_accepts_one_generic_three_protein_complex(
    tmp_path: Path,
) -> None:
    first = "ACDEFGHIKLMNPQRSTVWY"
    second = "PQRSTVWYACDEFGHIKLMN"
    third = "WYACDEFGHIKLMNPQRSTV"
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit_records(
        _profile(),
        records=[{"id": "complex", "sequence": f"{first}:{second}:{third}"}],
        job_name="vhh_test",
        model="fast",
        parameters=EsmFold2Parameters(),
    )

    request = json.loads(session.uploaded)
    assert job.record_count == 1
    assert request["records"] == [
        {"id": "complex", "sequence": f"{first}:{second}:{third}"}
    ]
    assert first not in session.commands[0]


def test_submit_records_rejects_more_than_sixteen_entities_before_upload(
    tmp_path: Path,
) -> None:
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(ValueError, match="1–16"):
        service.submit_records(
            _profile(),
            records=[
                {
                    "id": "too_many",
                    "sequence": ":".join(["ACDEFGHIKLMNPQRSTVWY"] * 17),
                }
            ],
            job_name="vhh_test",
        )

    assert session.uploaded == b""


def test_submit_request_file_reuses_the_strict_public_request_contract(
    tmp_path: Path,
) -> None:
    source = tmp_path / "request.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "job_name": "vhh_test",
                "model": "fast",
                "parameters": PARAMETERS,
                "records": [
                    {"id": "complex", "sequence": "ACDEFGHIKLMNPQRSTVWY:PQRSTVWYACDEFGHIKLMN"}
                ],
            }
        ),
        encoding="utf-8",
    )
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit_request_file(_profile(), source)

    assert job.job_name == "vhh_test"
    assert json.loads(session.uploaded)["records"][0]["id"] == "complex"


def test_submit_request_file_rejects_unknown_keys_before_upload(tmp_path: Path) -> None:
    source = tmp_path / "request.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "job_name": "vhh_test",
                "model": "fast",
                "parameters": PARAMETERS,
                "records": [{"id": "one", "sequence": "ACDEFGHIKLMNPQRSTVWY"}],
                "unexpected": True,
            }
        ),
        encoding="utf-8",
    )
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(ValueError, match="结构不受支持"):
        service.submit_request_file(_profile(), source)

    assert session.uploaded == b""


def test_submit_persists_the_non_sensitive_schema2_download_identity(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    private_sequence = "ACDEFGHIKLMNPQRSTVWY"
    source.write_text(f">vhh_001\n{private_sequence}\n", encoding="utf-8")
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit(_profile(), source, "vhh_test")
    expected_request_sha256 = hashlib.sha256(session.uploaded).hexdigest()

    assert b"\r\n" not in session.uploaded
    assert job.job_contract_sha256 == JOB_CONTRACT_SHA256
    assert job.request_file_sha256 == expected_request_sha256
    assert job.parameters == EsmFold2Parameters()
    record_text = (tmp_path / "state" / f"{JOB_ID}.json").read_text(encoding="utf-8")
    record = json.loads(record_text)
    assert record["job_contract_sha256"] == JOB_CONTRACT_SHA256
    assert record["request_file_sha256"] == expected_request_sha256
    assert record["parameters"] == PARAMETERS
    assert private_sequence not in record_text


def test_repeated_submit_cannot_rebind_an_existing_job_identity(tmp_path: Path) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    prepared_dir = tmp_path / "prepared"
    download_dir = tmp_path / "downloads"
    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), source, "vhh_test")
    record_path = state_dir / f"{JOB_ID}.json"
    original = record_path.read_bytes()

    with pytest.raises(RuntimeError):
        EsmFold2RemoteService(
            ConflictingIdentitySession(),
            state_dir=state_dir,
            prepared_dir=prepared_dir,
            download_dir=download_dir,
        ).submit(_profile(), source, "vhh_test")

    assert record_path.read_bytes() == original


def test_repeated_submit_with_the_same_pin_preserves_the_original_local_input(
    tmp_path: Path,
) -> None:
    first_source = tmp_path / "first" / "batch.fasta"
    second_source = tmp_path / "second" / "batch.fasta"
    first_source.parent.mkdir()
    second_source.parent.mkdir()
    fasta = ">vhh_001\nACDEFGHIKLMNPQRSTVWY\n"
    first_source.write_text(fasta, encoding="utf-8")
    second_source.write_text(fasta, encoding="utf-8")
    state_dir = tmp_path / "state"
    prepared_dir = tmp_path / "prepared"
    download_dir = tmp_path / "downloads"
    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), first_source, "vhh_test")
    record_path = state_dir / f"{JOB_ID}.json"
    original = record_path.read_bytes()

    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), second_source, "vhh_test")

    assert record_path.read_bytes() == original
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["local_input"] == str(first_source.resolve())


def test_submit_rejects_a_damaged_existing_record_without_overwriting_it(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    record_path = state_dir / f"{JOB_ID}.json"
    record_path.write_bytes(b"{not-json")
    original = record_path.read_bytes()
    service = EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError):
        service.submit(_profile(), source, "vhh_test")

    assert record_path.read_bytes() == original


def test_submit_rejects_a_nonregular_existing_record_path(tmp_path: Path) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    record_path = state_dir / f"{JOB_ID}.json"
    record_path.mkdir()
    service = EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="普通文件"):
        service.submit(_profile(), source, "vhh_test")

    assert record_path.is_dir()


def test_submit_rejects_a_symlinked_record_without_changing_its_target(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    external = tmp_path / "external-record.json"
    external.write_bytes(b"external-record-sentinel")
    original = external.read_bytes()
    record_path = state_dir / f"{JOB_ID}.json"
    try:
        record_path.symlink_to(external)
    except OSError:
        pytest.skip("this Windows host does not permit test symlink creation")
    service = EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="普通文件"):
        service.submit(_profile(), source, "vhh_test")

    assert record_path.is_symlink()
    assert external.read_bytes() == original


def test_submit_does_not_replace_a_concurrently_created_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    record_path = state_dir / f"{JOB_ID}.json"
    external_bytes = b"external-create-winner"
    original_link = os.link

    def create_external_winner(source_path: Path, destination_path: Path) -> None:
        Path(destination_path).write_bytes(external_bytes)
        original_link(source_path, destination_path)

    monkeypatch.setattr(os, "link", create_external_winner)
    service = EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="并发创建"):
        service.submit(_profile(), source, "vhh_test")

    assert record_path.read_bytes() == external_bytes
    assert list(state_dir.glob(f".{JOB_ID}.json.*.tmp")) == []


def test_submit_rejects_a_server_response_outside_the_exact_public_schema(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    service = EsmFold2RemoteService(
        ExtraSubmitKeySession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="响应"):
        service.submit(_profile(), source, "vhh_test")

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_submit_rejects_server_identity_that_disagrees_with_the_uploaded_request(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    service = EsmFold2RemoteService(
        MismatchedSubmitModelSession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="身份"):
        service.submit(_profile(), source, "vhh_test", model="fast")

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_submit_rejects_a_request_hash_that_does_not_bind_the_uploaded_bytes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    service = EsmFold2RemoteService(
        MismatchedSubmitRequestHashSession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="请求"):
        service.submit(_profile(), source, "vhh_test")

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_submit_rejects_a_server_record_count_that_disagrees_with_the_request(
    tmp_path: Path,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    service = EsmFold2RemoteService(
        MismatchedSubmitCountSession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="记录数"):
        service.submit(_profile(), source, "vhh_test")

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_status_reads_one_job_through_the_public_queue_contract(tmp_path: Path) -> None:
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )
    job_id = "vhh_test--20260814T010203Z--abcdef"

    job = service.get_status(_profile(), job_id)

    assert job.job_id == job_id
    assert session.commands[-1].endswith(f" status --job-id {job_id}")
    saved = json.loads((tmp_path / "state" / f"{job_id}.json").read_text())
    assert saved["status"] == "queued"


def test_status_rejects_a_different_response_job_id_before_writing_state(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    service = EsmFold2RemoteService(
        MismatchedStatusJobIdSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError):
        service.get_status(_profile(), JOB_ID)

    assert not state_dir.exists() or list(state_dir.iterdir()) == []


def test_status_identity_conflict_fails_closed_without_changing_the_local_pin(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    record_path = state_dir / f"{JOB_ID}.json"
    original = record_path.read_bytes()
    service = EsmFold2RemoteService(
        ConflictingIdentitySession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="记录|身份"):
        service.get_status(_profile(), JOB_ID)

    assert record_path.read_bytes() == original


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("job_name", "changed_job"),
        ("record_count", 2),
        ("total_residues", 21),
        ("submitted_at", "2026-08-14T01:02:04Z"),
    ],
)
def test_status_cannot_rebind_immutable_job_provenance(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    prepared_dir = tmp_path / "prepared"
    download_dir = tmp_path / "downloads"
    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), source, "vhh_test")
    record_path = state_dir / f"{JOB_ID}.json"
    original = record_path.read_bytes()
    record = json.loads(original)
    service = EsmFold2RemoteService(
        UpdatedStatusSession({field: value, "request_file_sha256": record["request_file_sha256"]}),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    )

    with pytest.raises(RuntimeError, match="身份"):
        service.get_status(_profile(), JOB_ID)

    assert record_path.read_bytes() == original


@pytest.mark.parametrize("mutation", ["boolean_seed", "boolean_record_count"])
def test_status_rejects_type_confused_local_immutable_identity(
    tmp_path: Path,
    mutation: str,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    prepared_dir = tmp_path / "prepared"
    download_dir = tmp_path / "downloads"
    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), source, "vhh_test")
    record_path = state_dir / f"{JOB_ID}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if mutation == "boolean_seed":
        record["parameters"]["seed"] = False
    else:
        record["record_count"] = True
    record_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    tampered = record_path.read_bytes()
    service = EsmFold2RemoteService(
        UpdatedStatusSession({"request_file_sha256": record["request_file_sha256"]}),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    )

    with pytest.raises(RuntimeError, match="身份"):
        service.get_status(_profile(), JOB_ID)

    assert record_path.read_bytes() == tampered


def test_status_update_detects_a_concurrent_record_change_before_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(">vhh_001\nACDEFGHIKLMNPQRSTVWY\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    prepared_dir = tmp_path / "prepared"
    download_dir = tmp_path / "downloads"
    EsmFold2RemoteService(
        FakeSession(),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    ).submit(_profile(), source, "vhh_test")
    record_path = state_dir / f"{JOB_ID}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    external_bytes = b"external-concurrent-writer"
    original_match = esmfold2_remote._job_record_snapshot_matches

    def mutate_before_compare(path: Path, expected: esmfold2_remote._JobRecordSnapshot) -> bool:
        path.write_bytes(external_bytes)
        return original_match(path, expected)

    monkeypatch.setattr(esmfold2_remote, "_job_record_snapshot_matches", mutate_before_compare)
    service = EsmFold2RemoteService(
        MutatedStatusSession("request_file_sha256", record["request_file_sha256"]),
        state_dir=state_dir,
        prepared_dir=prepared_dir,
        download_dir=download_dir,
    )

    with pytest.raises(RuntimeError, match="更新前发生变化"):
        service.get_status(_profile(), JOB_ID)

    assert record_path.read_bytes() == external_bytes


def test_status_rejects_a_summary_outside_the_exact_public_schema(
    tmp_path: Path,
) -> None:
    service = EsmFold2RemoteService(
        ExtraStatusKeySession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="状态响应"):
        service.get_status(_profile(), JOB_ID)

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_sync_rejects_any_list_item_outside_the_exact_public_schema(
    tmp_path: Path,
) -> None:
    service = EsmFold2RemoteService(
        ExtraListItemKeySession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="同步响应"):
        service.sync_jobs(_profile())

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


def test_sync_rejects_duplicate_job_ids_before_writing_any_state(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    service = EsmFold2RemoteService(
        DuplicateListJobSession(),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError):
        service.sync_jobs(_profile())

    assert not state_dir.exists() or list(state_dir.iterdir()) == []


def test_status_rejects_a_job_directory_outside_the_configured_workspace(
    tmp_path: Path,
) -> None:
    service = EsmFold2RemoteService(
        WrongRootStatusSession(),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError, match="任务目录"):
        service.get_status(_profile(), JOB_ID)

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("job_contract_sha256", ""),
        ("job_contract_sha256", int("1" * 64)),
        ("model", ""),
        ("model", ["fast"]),
        ("record_count", True),
        ("progress_percent", False),
        ("size_bytes", -1),
        ("submitted_at", "20260814T010203Z"),
        ("parameters", None),
        ("wait_reason", "ACDEFGHIKLMNPQRSTVWY"),
    ],
)
def test_status_rejects_missing_or_mistyped_public_identity_and_state(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    service = EsmFold2RemoteService(
        MutatedStatusSession(field, value),
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError):
        service.get_status(_profile(), JOB_ID)

    assert not (tmp_path / "state" / f"{JOB_ID}.json").exists()


@pytest.mark.parametrize(
    "wait_reason",
    [
        "",
        "deployment_control_lock",
        "gpu_memory_gate",
        "gpu_probe_failed",
        "maintenance_hold",
        "root_free_space_gate",
        "shared_gpu_lock",
        "worker_restart_recovery",
    ],
)
def test_status_accepts_only_the_versioned_public_wait_reasons(
    tmp_path: Path,
    wait_reason: str,
) -> None:
    state_dir = tmp_path / "state"
    service = EsmFold2RemoteService(
        MutatedStatusSession("wait_reason", wait_reason),
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.get_status(_profile(), JOB_ID)

    assert job.wait_reason == wait_reason
    record = json.loads((state_dir / f"{JOB_ID}.json").read_text(encoding="utf-8"))
    assert record["wait_reason"] == wait_reason


def test_full_model_accepts_a_multi_record_batch_with_one_remote_job(tmp_path: Path) -> None:
    source = tmp_path / "batch.fasta"
    source.write_text(
        ">vhh_001\nACDEFGHIKLMNPQRSTVWY\n>vhh_002\nYWVTSRQPNMLKIHGFEDCA\n",
        encoding="utf-8",
    )
    session = FakeSession()
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit(_profile(), source, "vhh_full", model="full")

    uploaded = json.loads(session.uploaded)
    assert uploaded["model"] == "full"
    assert [record["id"] for record in uploaded["records"]] == [
        "vhh_001",
        "vhh_002",
    ]
    assert job.model == "full"
    assert job.record_count == 2
    assert len(session.commands) == 1


def test_remote_errors_redact_complete_protein_sequences(tmp_path: Path) -> None:
    private_sequence = "QVQLVESGGGLVQPGGSLRLSCAASGFTFSSYAMSWVRQAPGKGLEWVSA"
    session = FailingSession(f"server rejected request sequence={private_sequence}")
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    with pytest.raises(RuntimeError) as captured:
        service.sync_jobs(_profile())

    message = str(captured.value)
    assert private_sequence not in message
    assert "<redacted-sequence>" in message


def test_download_rejects_legacy_schema1_even_when_its_file_hashes_are_valid(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    source.mkdir()
    result = source / "summary.csv"
    result.write_text("record_id,plddt_mean\nvhh_001,0.8\n", encoding="utf-8")
    digest = hashlib.sha256(result.read_bytes()).hexdigest()
    (source / "output-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "job_id": "vhh_test--20260814T010203Z--abcdef",
                "files": [
                    {
                        "path": "summary.csv",
                        "size": result.stat().st_size,
                        "sha256": digest,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )
    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list((tmp_path / "downloads").iterdir()) == []


def test_download_rejects_files_not_covered_by_the_sha256_manifest(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    (source / "unlisted.txt").write_text("not covered by manifest", encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )
    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert not (tmp_path / "downloads" / JOB_ID).exists()
    assert list((tmp_path / "downloads").iterdir()) == []


def test_download_rejects_manifest_for_a_different_job(tmp_path: Path) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["job_id"] = "other_job--20260814T010203Z--123456"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )
    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())


def test_download_turns_malformed_manifest_into_a_safe_integrity_error(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] = "not-a-file-list"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )
    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())


def test_download_accepts_p2_schema2_output_bound_to_the_local_job_record(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    downloaded = service.download_results(_completed_job())

    assert (downloaded / "output-manifest.json").is_file()
    assert (downloaded / "vhh_001" / "sample_000.cif").read_bytes() == b"data_test\n#\n"


def test_schema2_download_without_a_complete_local_identity_requires_sync_and_cleans_up(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=tmp_path / "state",
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="同步"):
        service.download_results(_completed_job())

    assert session.download_calls == 0
    assert not downloads.exists()


def test_schema2_download_rejects_a_local_record_that_disagrees_with_latest_status(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )
    latest_job = replace(
        _completed_job(),
        job_contract_sha256="4" * 64,
        request_file_sha256=REQUEST_FILE_SHA256,
        parameters=EsmFold2Parameters(),
    )

    with pytest.raises(RuntimeError, match="同步"):
        service.download_results(latest_job)

    assert session.download_calls == 0
    assert not downloads.exists()


def test_schema2_pinned_job_rejects_a_resigned_schema1_downgrade(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    source.mkdir()
    result = source / "summary.csv"
    result.write_text("record_id,plddt_mean\nvhh_001,0.8\n", encoding="utf-8")
    (source / "output-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "job_id": JOB_ID,
                "files": [
                    {
                        "path": result.name,
                        "size": result.stat().st_size,
                        "sha256": hashlib.sha256(result.read_bytes()).hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


def test_schema2_download_rejects_boolean_file_size_even_when_it_equals_one(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    one_byte_file = source / "vhh_001" / "sample_000.cif"
    one_byte_file.write_bytes(b"x")
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = next(item for item in manifest["files"] if item["path"].endswith("sample_000.cif"))
    entry["size"] = True
    entry["sha256"] = hashlib.sha256(one_byte_file.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


@pytest.mark.parametrize(
    ("parameter_name", "value"),
    [
        ("seed", False),
        ("num_diffusion_samples", True),
        ("num_loops", True),
        ("lm_dropout", False),
    ],
)
def test_schema2_download_rejects_boolean_parameter_identity_values(
    tmp_path: Path,
    parameter_name: str,
    value: bool,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["parameters"][parameter_name] = value
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


@pytest.mark.parametrize("schema_version", [2.0, True])
def test_schema2_download_requires_an_exact_integer_schema_version(
    tmp_path: Path,
    schema_version: object,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = schema_version
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


def test_schema2_download_rejects_noncanonical_basic_iso_timestamp(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["generated_at"] = "20260814T100000Z"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


def test_schema2_download_rejects_an_unlisted_empty_directory(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    (source / "unlisted-empty").mkdir()
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []


@pytest.mark.parametrize(
    "attack",
    [
        "wrong_identity",
        "extra_top_key",
        "extra_item_key",
        "absolute_path",
        "parent_traversal",
        "backslash_path",
        "dot_path",
        "duplicate_path",
        "wrong_hash",
    ],
)
def test_schema2_download_rejects_resigned_identity_schema_path_and_hash_attacks(
    tmp_path: Path,
    attack: str,
) -> None:
    private_sequence = "QVQLVESGGGLVQPGGSLRLSCAASGFTFSSYAMSWVRQAPGKGLEWVSA"
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    manifest_path = source / "output-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    first = manifest["files"][0]
    if attack == "wrong_identity":
        manifest["job_contract_sha256"] = "4" * 64
    elif attack == "extra_top_key":
        manifest["private_sequence"] = private_sequence
    elif attack == "extra_item_key":
        first["private_sequence"] = private_sequence
    elif attack == "absolute_path":
        first["path"] = "/tmp/escaped-result"
    elif attack == "parent_traversal":
        first["path"] = "../escaped-result"
    elif attack == "backslash_path":
        nested = next(item for item in manifest["files"] if "/" in item["path"])
        nested["path"] = str(nested["path"]).replace("/", "\\")
    elif attack == "dot_path":
        first["path"] = f"./{first['path']}"
    elif attack == "duplicate_path":
        manifest["files"].append(dict(first))
    elif attack == "wrong_hash":
        first["sha256"] = "f" * 64
    else:  # pragma: no cover - parametrization is closed above
        raise AssertionError(attack)
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = FakeSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败") as captured:
        service.download_results(_completed_job())

    assert private_sequence not in str(captured.value)
    assert list(downloads.iterdir()) == []


def test_schema2_download_rejects_a_symlinked_directory_without_following_it(
    tmp_path: Path,
) -> None:
    source = tmp_path / "server-output"
    _write_schema2_output(source)
    try:
        (source / "linked-record").symlink_to(source / "vhh_001", target_is_directory=True)
    except OSError:
        pytest.skip("this Windows host does not permit test symlink creation")
    state_dir = tmp_path / "state"
    _write_local_download_identity(state_dir)
    session = SymlinkPreservingSession()
    session.download_source = source
    downloads = tmp_path / "downloads"
    service = EsmFold2RemoteService(
        session,
        state_dir=state_dir,
        prepared_dir=tmp_path / "prepared",
        download_dir=downloads,
    )

    with pytest.raises(RuntimeError, match="校验失败"):
        service.download_results(_completed_job())

    assert list(downloads.iterdir()) == []
