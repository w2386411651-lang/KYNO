from __future__ import annotations

import hashlib
import json
from pathlib import Path

from il18_screen.boltz_remote import RemoteCommandResult
from il18_screen.esm_vhh_design import EsmVhhDesignCampaign, create_vhh_design_request
from il18_screen.esm_vhh_design_remote import EsmVhhDesignRemoteService
from il18_screen.esmfold2_remote import EsmFold2ServerProfile
from il18_screen.numbering import NumberingResult


class FakeSession:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.uploaded: bytes = b""
        self.remote_path = ""
        self.command = ""

    def upload_file(self, local_path: Path, remote_path: str, progress=None) -> None:
        self.uploaded = local_path.read_bytes()
        self.remote_path = remote_path

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        self.command = command
        return RemoteCommandResult(0, json.dumps(self.response), "")

    def download_tree(self, remote_path: str, local_path: Path, progress=None) -> None:
        raise AssertionError("not used")


def _request() -> dict[str, object]:
    scaffold = "A" * 22 + "C" + "A" * 80 + "C" + "A" * 21
    return create_vhh_design_request(
        job_name="steap1_vhh_design",
        target_name="STEAP1",
        target_sequence="ACDEFGHIKLMNPQRSTVWY" * 5,
        scaffold_name="VHH scaffold",
        scaffold_sequence=scaffold,
        numbering=NumberingResult(
            "vhh",
            "numbered",
            "imgt",
            {"CDR1": (27, 38), "CDR2": (56, 65), "CDR3": (105, 115)},
            backend="ANARCII",
            chain_type="H",
        ),
        design_scope="cdr3",
        campaign=EsmVhhDesignCampaign(0, 1, 1, 1, False),
    )


def test_submit_uses_release_controller_and_returns_design_job(tmp_path: Path) -> None:
    request = _request()
    request_sha256 = hashlib.sha256(
        json.dumps(request, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
    ).hexdigest()
    response: dict[str, object] = {
        "job_id": "steap1_vhh_design--20260816T080000Z--12345678",
        "job_name": "steap1_vhh_design",
        "status": "queued",
        "progress_percent": 0,
        "submitted_at": "2026-08-16T08:00:00Z",
        "started_at": "",
        "finished_at": "",
        "target_name": "STEAP1",
        "scaffold_name": "VHH scaffold",
        "design_scope": "cdr3",
        "seed_count": 1,
        "batch_size": 1,
        "top_k": 1,
        "candidate_count": 0,
        "request_sha256": request_sha256,
        "remote_job_dir": "/srv/kyno/projects/vhh/esmfold2/design/jobs/job",
        "container_id": "b" * 64,
    }
    session = FakeSession(response)
    service = EsmVhhDesignRemoteService(
        session,
        prepared_dir=tmp_path / "prepared",
        download_dir=tmp_path / "downloads",
    )

    job = service.submit(EsmFold2ServerProfile(host="server", username="ubuntu"), request)

    assert job.status == "queued"
    assert json.loads(session.uploaded) == request
    assert session.remote_path.startswith("/srv/kyno/runtime/esmfold2/design/staging/upload-")
    assert "/srv/kyno/services/esmfold2/design-current/bin/designctl.py" in session.command
    assert "--image" not in session.command
