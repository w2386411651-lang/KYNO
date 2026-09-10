from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from il18_screen import __version__
from il18_screen.submission_gateway_client import (
    GATEWAY_COMMAND,
    stamp_existing_submission,
    validate_submission_plan,
)


@dataclass
class Result:
    exit_code: int
    stdout: str
    stderr: str = ""


class Session:
    def __init__(self, response: dict[str, object] | None = None, *, exit_code: int = 0) -> None:
        self.response = response or {}
        self.exit_code = exit_code
        self.commands: list[str] = []

    def run(self, command: str, *, timeout: float | None = None) -> Result:
        self.commands.append(command)
        return Result(
            self.exit_code,
            json.dumps(self.response),
            '{"status":"rejected","reason":"test"}' if self.exit_code else "",
        )


def _plan() -> dict[str, object]:
    workspace = "/srv/kyno/projects/vhh/il13/boltz2"
    return {
        "schema_version": 1,
        "directory_contract": "canonical_v1",
        "directory_contract_version": 1,
        "target_slug": "il13",
        "engine": "boltz2",
        "task_name": "demo_b2",
        "submission_client": "kyno_desktop",
        "source_version": __version__,
        "request_sha256": None,
        "project_workspace": workspace,
        "jobs_root": f"{workspace}/jobs",
        "job_dir": f"{workspace}/jobs/demo_b2",
    }


def test_plan_uses_fixed_gateway_and_matches_exact_server_path() -> None:
    session = Session(_plan())
    payload = validate_submission_plan(
        session,
        target_slug="il13",
        engine="boltz2",
        task_name="demo_b2",
        expected_job_dir="/srv/kyno/projects/vhh/il13/boltz2/jobs/demo_b2",
    )
    assert payload["job_dir"].endswith("/jobs/demo_b2")
    assert GATEWAY_COMMAND in session.commands[0]
    assert "kyno_desktop" in session.commands[0]
    assert __version__ in session.commands[0]


def test_plan_rejects_server_path_drift() -> None:
    response = _plan()
    response["job_dir"] = "/srv/kyno/projects/vhh/other/boltz2/jobs/demo_b2"
    with pytest.raises(RuntimeError, match="目录与本机合同不一致"):
        validate_submission_plan(
            Session(response),
            target_slug="il13",
            engine="boltz2",
            task_name="demo_b2",
            expected_job_dir="/srv/kyno/projects/vhh/il13/boltz2/jobs/demo_b2",
        )


def test_stamp_validates_source_receipt_identity() -> None:
    response = {
        **_plan(),
        "event": "submission_registered",
        "submitted_at": "2026-08-31T12:00:00Z",
        "server_actor": "ubuntu",
        "provenance_sha256": "a" * 64,
        "receipt_path": "/srv/kyno/projects/vhh/il13/boltz2/jobs/demo_b2/.kyno-submission.json",
        "audit_path": "/srv/kyno/runtime/submission-gateway/audit/a.json",
    }
    payload = stamp_existing_submission(
        Session(response),
        target_slug="il13",
        engine="boltz2",
        task_name="demo_b2",
        expected_job_dir="/srv/kyno/projects/vhh/il13/boltz2/jobs/demo_b2",
    )
    assert payload["provenance_sha256"] == "a" * 64


def test_gateway_failure_is_fail_closed() -> None:
    with pytest.raises(RuntimeError, match="统一提交入口路径校验失败"):
        validate_submission_plan(
            Session(exit_code=64),
            target_slug="il13",
            engine="boltz2",
            task_name="demo_b2",
            expected_job_dir="/srv/kyno/projects/vhh/il13/boltz2/jobs/demo_b2",
        )
