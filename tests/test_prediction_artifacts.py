from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from il18_screen.prediction_artifacts import (
    PredictionStructureArtifact,
    _remote_probe_script,
    download_verified_prediction_structure,
    inspect_remote_prediction_structure,
    validate_prediction_relative_path,
)


@dataclass(frozen=True)
class _Result:
    exit_code: int
    stdout: str
    stderr: str


class _ReceiptSession:
    def __init__(self, payload: object, content: bytes = b"MODEL") -> None:
        self.payload = payload
        self.content = content

    def run(self, command: str, *, timeout: float | None = None) -> _Result:
        return _Result(0, json.dumps(self.payload), "")

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        progress: object | None = None,
    ) -> None:
        local_path.write_bytes(self.content)


def _artifact(content: bytes = b"MODEL") -> PredictionStructureArtifact:
    return PredictionStructureArtifact(
        engine="alphafold3",
        job_id="job_one",
        relative_path="candidate/model.cif",
        remote_path="/srv/kyno-af3/jobs/job_one/output/candidate/model.cif",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        companion_relative_path="candidate/summary_confidences.json",
        companion_sha256=hashlib.sha256(b'{"ptm":0.8}').hexdigest(),
    )


@pytest.mark.parametrize(
    "value",
    ("../model.cif", "/tmp/model.cif", "a//model.cif", "a\\model.cif", "a/model.txt"),
)
def test_prediction_structure_path_requires_canonical_managed_relative_path(value: str) -> None:
    with pytest.raises(ValueError, match="安全相对路径"):
        validate_prediction_relative_path(value)


def test_prediction_receipt_rejects_boolean_size() -> None:
    payload = {
        "relative_path": "candidate/model.cif",
        "size_bytes": True,
        "sha256": "a" * 64,
        "companion_relative_path": "candidate/summary_confidences.json",
        "companion_sha256": "b" * 64,
    }

    with pytest.raises(RuntimeError, match="大小无效"):
        inspect_remote_prediction_structure(
            _ReceiptSession(payload),
            engine="alphafold3",
            job_id="job_one",
            output_root="/srv/kyno-af3/jobs/job_one/output",
            relative_path="candidate/model.cif",
        )


def test_remote_probe_requires_real_confidence_metrics(tmp_path: Path) -> None:
    output = tmp_path / "jobs" / "job_one" / "output"
    candidate = output / "candidate"
    candidate.mkdir(parents=True)
    (candidate / "model.cif").write_bytes(b"MODEL")
    (candidate / "summary_confidences.json").write_text("{}", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _remote_probe_script(),
            str(output),
            "candidate/model.cif",
            "alphafold3",
            "job_one",
            str(tmp_path / "archive"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "INVALID_CONFIDENCE_COMPANION" in result.stderr


def test_download_size_mismatch_leaves_no_target_or_part(tmp_path: Path) -> None:
    artifact = _artifact(b"EXPECTED")
    session = _ReceiptSession({}, content=b"WRONG")
    target = tmp_path / "model.cif"

    with pytest.raises(RuntimeError, match="大小"):
        download_verified_prediction_structure(session, artifact, target)

    assert not target.exists()
    assert list(tmp_path.glob("*.part")) == []


def test_existing_hardlink_is_not_treated_as_a_reusable_download(tmp_path: Path) -> None:
    artifact = _artifact()
    source = tmp_path / "source.cif"
    target = tmp_path / "model.cif"
    source.write_bytes(b"MODEL")
    os.link(source, target)

    with pytest.raises(FileExistsError, match="唯一普通文件"):
        download_verified_prediction_structure(_ReceiptSession({}), artifact, target)


def test_windows_publish_falls_back_without_overwriting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if os.name != "nt":
        pytest.skip("Windows no-overwrite rename fallback")
    artifact = _artifact()
    target = tmp_path / "model.cif"

    def unavailable_link(source: Path, destination: Path) -> None:
        raise OSError("hard links unavailable")

    monkeypatch.setattr(os, "link", unavailable_link)
    receipt = download_verified_prediction_structure(
        _ReceiptSession({}, content=b"MODEL"),
        artifact,
        target,
    )

    assert target.read_bytes() == b"MODEL"
    assert receipt.sha256 == artifact.sha256
    assert not receipt.reused_existing
