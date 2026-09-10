"""Desktop client for the server-side canonical submission gateway."""

from __future__ import annotations

import json
import shlex
from typing import Any, Protocol

from . import __version__

GATEWAY_COMMAND = "/srv/kyno/services/submission-gateway/current/bin/kyno-submit"
PLAN_KEYS = frozenset(
    {
        "schema_version",
        "directory_contract",
        "directory_contract_version",
        "target_slug",
        "engine",
        "task_name",
        "submission_client",
        "source_version",
        "request_sha256",
        "project_workspace",
        "jobs_root",
        "job_dir",
    }
)


class _CommandResult(Protocol):
    @property
    def exit_code(self) -> int: ...

    @property
    def stdout(self) -> str: ...

    @property
    def stderr(self) -> str: ...


class _RemoteSession(Protocol):
    def run(self, command: str, *, timeout: float | None = None) -> _CommandResult: ...


def _run_json(session: _RemoteSession, tokens: list[str], *, operation: str) -> dict[str, Any]:
    command = " ".join(
        [
            "set -eu;",
            "test -x",
            shlex.quote(GATEWAY_COMMAND) + ";",
            *(shlex.quote(token) for token in tokens),
        ]
    )
    result = session.run(command, timeout=30)
    if int(result.exit_code) != 0:
        detail = str(result.stderr).strip() or str(result.stdout).strip()
        raise RuntimeError(f"统一提交入口{operation}失败：{detail or '服务器未返回原因'}")
    try:
        payload = json.loads(str(result.stdout).strip())
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"统一提交入口{operation}返回了无效数据") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"统一提交入口{operation}返回了无效数据")
    return payload


def validate_submission_plan(
    session: _RemoteSession,
    *,
    target_slug: str,
    engine: str,
    task_name: str,
    expected_job_dir: str,
    request_sha256: str | None = None,
) -> dict[str, Any]:
    """Fail before upload if the server resolves a different canonical path."""

    tokens = [
        GATEWAY_COMMAND,
        "plan",
        "--target",
        target_slug,
        "--engine",
        engine,
        "--task",
        task_name,
        "--client",
        "kyno_desktop",
        "--source-version",
        __version__,
    ]
    if request_sha256:
        tokens.extend(("--request-sha256", request_sha256))
    payload = _run_json(session, tokens, operation="路径校验")
    if (
        set(payload) != PLAN_KEYS
        or payload.get("schema_version") != 1
        or payload.get("directory_contract") != "canonical_v1"
        or payload.get("directory_contract_version") != 1
        or payload.get("target_slug") != target_slug
        or payload.get("engine") != engine
        or payload.get("task_name") != task_name
        or payload.get("submission_client") != "kyno_desktop"
        or payload.get("source_version") != __version__
        or payload.get("request_sha256") != request_sha256
        or payload.get("job_dir") != expected_job_dir
    ):
        raise RuntimeError("统一提交入口返回的任务身份或目录与本机合同不一致")
    return payload


def stamp_existing_submission(
    session: _RemoteSession,
    *,
    target_slug: str,
    engine: str,
    task_name: str,
    expected_job_dir: str,
    request_sha256: str | None = None,
) -> dict[str, Any]:
    """Create and verify the source receipt before an engine is launched."""

    tokens = [
        GATEWAY_COMMAND,
        "stamp-existing",
        "--target",
        target_slug,
        "--engine",
        engine,
        "--task",
        task_name,
        "--client",
        "kyno_desktop",
        "--source-version",
        __version__,
    ]
    if request_sha256:
        tokens.extend(("--request-sha256", request_sha256))
    payload = _run_json(session, tokens, operation="来源登记")
    required = {
        "schema_version",
        "directory_contract",
        "target_slug",
        "engine",
        "task_name",
        "submission_client",
        "source_version",
        "request_sha256",
        "job_dir",
        "provenance_sha256",
        "receipt_path",
        "audit_path",
    }
    if (
        not required.issubset(payload)
        or payload.get("schema_version") != 1
        or payload.get("directory_contract") != "canonical_v1"
        or payload.get("target_slug") != target_slug
        or payload.get("engine") != engine
        or payload.get("task_name") != task_name
        or payload.get("submission_client") != "kyno_desktop"
        or payload.get("source_version") != __version__
        or payload.get("request_sha256") != request_sha256
        or payload.get("job_dir") != expected_job_dir
        or not isinstance(payload.get("provenance_sha256"), str)
        or len(payload["provenance_sha256"]) != 64
    ):
        raise RuntimeError("统一提交入口返回的来源回执与任务身份不一致")
    return payload
