"""SSH client for the on-premise ESMFold2 VHH sequence-design runner."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from .boltz_remote import RemoteCommandResult
from .esmfold2_remote import EsmFold2ServerProfile

DESIGN_SERVICE = "/srv/kyno/services/esmfold2/design-current"
DESIGN_WORKSPACE = "/srv/kyno/projects/vhh/esmfold2/design"
DESIGN_RUNTIME = "/srv/kyno/runtime/esmfold2/design"
_JOB_ID = re.compile(r"[a-z0-9][a-z0-9_-]{2,79}--[0-9]{8}T[0-9]{6}Z--[0-9a-f]{8}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SUMMARY_KEYS = {
    "job_id",
    "job_name",
    "status",
    "progress_percent",
    "submitted_at",
    "started_at",
    "finished_at",
    "target_name",
    "scaffold_name",
    "design_scope",
    "seed_count",
    "batch_size",
    "top_k",
    "candidate_count",
    "request_sha256",
    "remote_job_dir",
}


class DesignRemoteSession(Protocol):
    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult: ...

    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class EsmVhhDesignRemoteJob:
    job_id: str
    job_name: str
    status: str
    progress_percent: int
    submitted_at: str
    started_at: str
    finished_at: str
    target_name: str
    scaffold_name: str
    design_scope: str
    seed_count: int
    batch_size: int
    top_k: int
    candidate_count: int
    request_sha256: str
    remote_job_dir: str


def _request_sha256(request: dict[str, object]) -> str:
    canonical = json.dumps(request, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_result(result: RemoteCommandResult, action: str) -> object:
    if result.exit_code != 0:
        raise RuntimeError(f"VHH 序列设计{action}失败")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"VHH 序列设计{action}响应无效") from exc


def _job(payload: object, *, submit: bool = False) -> EsmVhhDesignRemoteJob:
    if not isinstance(payload, dict):
        raise RuntimeError("VHH 序列设计任务响应无效")
    expected = _SUMMARY_KEYS | ({"container_id"} if submit else set())
    if set(payload) != expected:
        raise RuntimeError("VHH 序列设计任务响应字段无效")
    if (
        not isinstance(payload["job_id"], str)
        or _JOB_ID.fullmatch(payload["job_id"]) is None
        or payload["status"] not in {"queued", "running", "completed", "failed"}
        or payload["design_scope"] not in {"cdr3", "all_cdrs"}
        or not isinstance(payload["request_sha256"], str)
        or _HEX64.fullmatch(payload["request_sha256"]) is None
    ):
        raise RuntimeError("VHH 序列设计任务身份无效")
    integer_fields = (
        "progress_percent",
        "seed_count",
        "batch_size",
        "top_k",
        "candidate_count",
    )
    if any(type(payload[key]) is not int or payload[key] < 0 for key in integer_fields):
        raise RuntimeError("VHH 序列设计任务计数无效")
    string_fields = (
        "job_name",
        "submitted_at",
        "started_at",
        "finished_at",
        "target_name",
        "scaffold_name",
        "remote_job_dir",
    )
    if any(not isinstance(payload[key], str) for key in string_fields):
        raise RuntimeError("VHH 序列设计任务文本字段无效")
    return EsmVhhDesignRemoteJob(**{key: payload[key] for key in _SUMMARY_KEYS})


class EsmVhhDesignRemoteService:
    def __init__(
        self,
        session: DesignRemoteSession,
        *,
        prepared_dir: Path,
        download_dir: Path,
    ) -> None:
        self.session = session
        self.prepared_dir = prepared_dir
        self.download_dir = download_dir

    @staticmethod
    def _controller() -> str:
        return posixpath.join(DESIGN_SERVICE, "bin", "designctl.py")

    def submit(
        self,
        profile: EsmFold2ServerProfile,
        request: dict[str, object],
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> EsmVhhDesignRemoteJob:
        del profile  # The already-authenticated SSH session is reused.
        job_name = request.get("job_name")
        if not isinstance(job_name, str) or not job_name:
            raise ValueError("VHH 序列设计任务名无效")
        local_request = self.prepared_dir / job_name / "request.json"
        local_request.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if local_request.exists():
            if local_request.read_text(encoding="utf-8") != encoded:
                raise FileExistsError("同名设计请求已存在且内容不同，请更换任务名")
        else:
            local_request.write_text(encoded, encoding="utf-8", newline="")
        remote_input = posixpath.join(
            DESIGN_RUNTIME, "staging", f"upload-{uuid.uuid4().hex}.json"
        )
        self.session.upload_file(local_request, remote_input, progress=progress)
        command = " ".join(
            (
                "set -eu;",
                f"trap {shlex.quote(f'rm -f -- {remote_input}')} EXIT;",
                "chmod 600 --",
                shlex.quote(remote_input) + ";",
                "python3 -B -I -s",
                shlex.quote(self._controller()),
                "--workspace",
                shlex.quote(DESIGN_WORKSPACE),
                "--runtime",
                shlex.quote(DESIGN_RUNTIME),
                "submit --input",
                shlex.quote(remote_input),
            )
        )
        parsed = _parse_result(self.session.run(command, timeout=90), "提交")
        job = _job(parsed, submit=True)
        if job.request_sha256 != _request_sha256(request):
            raise RuntimeError("服务器任务未绑定本次设计请求")
        return job

    def sync_jobs(self, profile: EsmFold2ServerProfile) -> list[EsmVhhDesignRemoteJob]:
        del profile
        command = " ".join(
            (
                "python3 -B -I -s",
                shlex.quote(self._controller()),
                "--workspace",
                shlex.quote(DESIGN_WORKSPACE),
                "--runtime",
                shlex.quote(DESIGN_RUNTIME),
                "list",
            )
        )
        payload = _parse_result(self.session.run(command, timeout=60), "同步")
        if not isinstance(payload, list):
            raise RuntimeError("VHH 序列设计任务列表无效")
        return [_job(item) for item in payload]

    def download_results(
        self,
        job: EsmVhhDesignRemoteJob,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> Path:
        if job.status != "completed":
            raise ValueError("只有已完成的设计任务可以下载")
        destination = self.download_dir / job.job_id
        if destination.exists():
            if self._verify_download(destination, job):
                return destination
            raise FileExistsError("本地结果目录已存在但校验失败")
        temporary = self.download_dir / f".{job.job_id}.{uuid.uuid4().hex}.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.mkdir()
        try:
            self.session.download_tree(
                posixpath.join(job.remote_job_dir, "output"), temporary, progress=progress
            )
            if not self._verify_download(temporary, job):
                raise RuntimeError("设计结果下载完成但 SHA-256 校验失败")
            temporary.replace(destination)
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise
        return destination

    @staticmethod
    def _verify_download(root: Path, job: EsmVhhDesignRemoteJob) -> bool:
        manifest_path = root / "output-manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (
                not isinstance(manifest, dict)
                or set(manifest)
                != {"schema_version", "engine", "request_sha256", "generated_at", "files"}
                or manifest["schema_version"] != 1
                or manifest["engine"] != "esmfold2-vhh-design"
                or manifest["request_sha256"] != job.request_sha256
                or not isinstance(manifest["files"], list)
            ):
                return False
            listed: set[str] = set()
            for item in manifest["files"]:
                if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
                    return False
                relative = PurePosixPath(item["path"])
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or relative.as_posix() in listed
                ):
                    return False
                path = root.joinpath(*relative.parts)
                if (
                    not path.is_file()
                    or path.is_symlink()
                    or type(item["size"]) is not int
                    or path.stat().st_size != item["size"]
                    or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]
                ):
                    return False
                listed.add(relative.as_posix())
        except (OSError, TypeError, KeyError, json.JSONDecodeError):
            return False
        actual = {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and path != manifest_path
        }
        return actual == listed


__all__ = ["EsmVhhDesignRemoteJob", "EsmVhhDesignRemoteService"]
