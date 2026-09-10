"""Remote Ubuntu execution support for Boltz-2.

The module stores reusable connection and scheduler settings, but never writes a
password or private-key passphrase to disk.  Network access is lazy so the rest
of KYNO continues to work when Paramiko is not installed or no server is present.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
import shutil
import tarfile
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from .boltz_output import render_remote_cleanup_python
from .boltz_runner import (
    BoltzRunOptions,
    boltz_runtime_parameters,
    validate_boltz_yaml_input,
)
from .boltz_summary import render_remote_boltz_summary_python
from .job_naming import normalize_job_name
from .prediction_artifacts import (
    PredictionStructureDownloadReceipt,
    download_verified_prediction_structure,
    inspect_remote_prediction_structure,
    validate_prediction_relative_path,
)
from .prediction_package import publish_prediction_package
from .server_path_contract import resolve_project_workspace
from .server_projects import (
    DownloadSizeRule,
    ServerCommandResult,
    filter_server_projects,
    load_persisted_submitted_times,
    parse_remote_json_document,
    scan_server_projects,
)
from .submission_gateway_client import (
    stamp_existing_submission,
    validate_submission_plan,
)

AuthenticationMethod = Literal["ssh_key", "password"]
SchedulerKind = Literal["direct", "slurm"]
BoltzResultMode = Literal["complete", "balanced", "minimal"]
BOLTZ_RESULT_MODE_ORDER: tuple[BoltzResultMode, ...] = (
    "balanced",
    "minimal",
    "complete",
)
BOLTZ_DOWNLOAD_SIZE_RULES: dict[str, DownloadSizeRule] = {
    "balanced": {
        "all_roots": ("input",),
        "output_groups": (
            {
                "path_include": ("output/**/predictions/**",),
                "path_exclude": (),
                "include": ("*",),
                "exclude": (),
            },
        ),
    },
    "minimal": {
        "all_roots": ("input",),
        "output_groups": (
            {
                "path_include": ("output/**/predictions/**",),
                "path_exclude": (),
                "include": (
                    "*_model_0.cif",
                    "*_model_0.pdb",
                    "confidence_*_model_0.json",
                ),
                "exclude": (),
            },
        ),
    },
    "complete": {
        "all_roots": ("input", "output"),
        "output_groups": (),
    },
}
_BOLTZ_RESULT_MODE_BASE_LABELS: dict[BoltzResultMode, str] = {
    "balanced": "标准结果",
    "minimal": "最佳模型",
    "complete": "完整研究归档",
}
_REMOTE_ARCHIVE_NAME = "input_bundle.tar.gz"
_KYNO_HUMAN_NOTE_NAMES = frozenset({"kyno_boltz任务说明.txt"})
_CUEQUIVARIANCE_VERSION = "0.10.0"
_SSH_CONNECTION_FAILURE_MARKERS = (
    "incorrect header check",
    "ssh session not active",
    "socket is closed",
    "no existing session",
    "connection reset",
    "connection aborted",
    "eof in transport thread",
    "error reading ssh protocol banner",
)


def is_ssh_connection_failure(error: BaseException | str) -> bool:
    """Return whether an error means that a persistent SSH transport is unusable."""

    message = str(error).casefold()
    return any(marker in message for marker in _SSH_CONNECTION_FAILURE_MARKERS)


def _write_upload_archive(
    archive_path: Path,
    upload_paths: list[tuple[Path, Path]],
) -> None:
    """Create a deterministic regular-file-only archive for one remote batch."""

    with tarfile.open(archive_path, "w:gz", compresslevel=6) as archive:
        for local_path, relative_path in upload_paths:
            member_name = relative_path.as_posix()
            info = archive.gettarinfo(str(local_path), arcname=member_name)
            if not info.isfile():
                raise ValueError(f"远程批量上传只接受普通文件：{local_path}")
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            with local_path.open("rb") as handle:
                archive.addfile(info, handle)


def _render_remote_archive_extractor() -> str:
    """Return a traversal-safe extractor with file-count validation."""

    return """
import pathlib
import shutil
import sys
import tarfile

archive_path = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
expected_files = int(sys.argv[3])
expected_yamls = int(sys.argv[4])
destination.mkdir(parents=True, exist_ok=True)
destination_resolved = destination.resolve()
seen = set()

with tarfile.open(archive_path, "r:gz") as archive:
    members = archive.getmembers()
    for member in members:
        member_path = pathlib.PurePosixPath(member.name)
        if (
            not member.name
            or member_path.is_absolute()
            or ".." in member_path.parts
            or member.name in seen
            or not member.isfile()
        ):
            raise RuntimeError(f"unsafe archive member: {member.name!r}")
        seen.add(member.name)
        target = destination.joinpath(*member_path.parts)
        target_resolved = target.resolve()
        if destination_resolved not in target_resolved.parents:
            raise RuntimeError(f"archive member escapes input directory: {member.name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        source = archive.extractfile(member)
        if source is None:
            raise RuntimeError(f"archive member has no data: {member.name!r}")
        with source, target.open("wb") as output:
            shutil.copyfileobj(source, output)

files = [path for path in destination.rglob("*") if path.is_file()]
yaml_files = [
    path for path in files if path.suffix.casefold() in {".yaml", ".yml"}
]
if len(files) != expected_files:
    raise RuntimeError(
        f"uploaded file count mismatch: expected {expected_files}, found {len(files)}"
    )
if len(yaml_files) != expected_yamls:
    raise RuntimeError(
        f"uploaded YAML count mismatch: expected {expected_yamls}, found {len(yaml_files)}"
    )
archive_path.unlink()
print(f"KYNO_ARCHIVE_OK files={len(files)} yamls={len(yaml_files)}")
""".strip()


@dataclass(frozen=True)
class BoltzServerProfile:
    """Reusable settings for one Ubuntu Boltz-2 server."""

    host: str = ""
    port: int = 22
    username: str = ""
    authentication: AuthenticationMethod = "ssh_key"
    private_key_path: str = ""
    password: str = ""
    remote_workspace: str = "/srv/kyno/projects/vhh/il13/boltz2"
    directory_layout: str = "legacy"
    target_slug: str = ""
    boltz_executable: str = "/opt/ai/envs/boltz2/bin/boltz"
    cache_dir: str = "/opt/ai/models/boltz2/cache"
    scheduler: SchedulerKind = "direct"
    slurm_partition: str = ""
    slurm_account: str = ""
    slurm_qos: str = ""

    def persisted_dict(self) -> dict[str, object]:
        """Return only settings that are safe to persist."""

        return {
            "host": self.host.strip(),
            "port": int(self.port),
            "username": self.username.strip(),
            "authentication": self.authentication,
            "private_key_path": self.private_key_path.strip(),
            "remote_workspace": self.remote_workspace.strip(),
            "directory_layout": self.directory_layout.strip(),
            "target_slug": self.target_slug.strip(),
            "boltz_executable": self.boltz_executable.strip(),
            "cache_dir": self.cache_dir.strip(),
            "scheduler": self.scheduler,
            "slurm_partition": self.slurm_partition.strip(),
            "slurm_account": self.slurm_account.strip(),
            "slurm_qos": self.slurm_qos.strip(),
        }

    def resolved_workspace(self) -> str:
        return resolve_project_workspace(
            directory_layout=self.directory_layout,
            target_slug=self.target_slug,
            engine="boltz2",
            saved_workspace=self.remote_workspace,
        )


@dataclass(frozen=True)
class BoltzRemoteResources:
    """Compute resources requested for a remote Boltz-2 job."""

    cpus: int = 8
    memory_gb: int = 48
    time_limit: str = "12:00:00"
    gpus: int = 1


@dataclass(frozen=True)
class RemoteCommandResult:
    exit_code: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class BoltzCudaKernelStatus:
    """Compatibility report for Boltz cuEquivariance acceleration."""

    available: bool
    torch_version: str = ""
    torch_cuda: str = ""
    gpu_name: str = ""
    compute_capability: str = ""
    versions: dict[str, str] | None = None
    error: str = ""

    def summary(self) -> str:
        state = "可用" if self.available else "不可用"
        versions = self.versions or {}
        cueq_version = versions.get("cuequivariance-torch", "未安装")
        return (
            f"CUDA 加速内核：{state}\n"
            f"PyTorch：{self.torch_version or '未知'}\n"
            f"PyTorch CUDA：{self.torch_cuda or '未知'}\n"
            f"GPU：{self.gpu_name or '未检测到'}\n"
            f"计算能力：{self.compute_capability or '未知'}\n"
            f"cuEquivariance Torch：{cueq_version}"
            + (f"\n错误：{self.error}" if self.error else "")
        )


@dataclass(frozen=True)
class BoltzRemoteEnvironmentStatus:
    """Structured remote environment check result for the GUI and logs."""

    environment_output: str
    cuda: BoltzCudaKernelStatus

    def summary(self) -> str:
        sections = (self.environment_output.strip(), self.cuda.summary().strip())
        return "\n\n".join(section for section in sections if section)


class BoltzRemoteSession(Protocol):
    """Minimal remote filesystem and command interface used by the service."""

    def make_directories(self, path: str) -> None: ...

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...

    def write_text(self, remote_path: str, content: str) -> None: ...

    def run(self, command: str, *, timeout: float | None = None) -> ServerCommandResult: ...

    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class BoltzRemoteJob:
    job_id: str
    scheduler: SchedulerKind
    scheduler_id: str
    remote_job_dir: str
    local_input: str
    status: str
    submitted_at: str
    modified_at: str = ""
    model_count: int = 0
    input_name: str = ""
    size_bytes: int = 0
    progress_percent: int | None = None
    finished_at: str = ""
    download_balanced_bytes: int | None = None
    download_minimal_bytes: int | None = None
    download_complete_bytes: int | None = None
    download_logs_bytes: int | None = None


def _format_estimated_download_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "大小待同步"
    size = max(0, int(size_bytes))
    if size >= 1024**3:
        return f"约 {size / 1024**3:.1f} GB"
    return f"约 {size / 1024**2:.1f} MB"


def boltz_result_mode_labels(
    job: BoltzRemoteJob | Iterable[BoltzRemoteJob] | None,
    *,
    include_logs: bool = False,
) -> dict[BoltzResultMode, str]:
    """Return stable Boltz download modes with synchronized transfer sizes."""

    jobs = () if job is None else (job,) if isinstance(job, BoltzRemoteJob) else tuple(job)
    byte_fields: dict[BoltzResultMode, str] = {
        "balanced": "download_balanced_bytes",
        "minimal": "download_minimal_bytes",
        "complete": "download_complete_bytes",
    }
    labels: dict[BoltzResultMode, str] = {}
    for mode, base_label in _BOLTZ_RESULT_MODE_BASE_LABELS.items():
        size: int | None = 0 if jobs else None
        for selected_job in jobs:
            mode_size = getattr(selected_job, byte_fields[mode], None)
            log_size = selected_job.download_logs_bytes if include_logs else 0
            if mode_size is None or log_size is None:
                size = None
                break
            if size is None:
                break
            size += max(0, int(mode_size)) + max(0, int(log_size))
        labels[mode] = f"{base_label}（{_format_estimated_download_size(size)}）"
    return labels


def _boltz_result_mode_find_selector(
    result_mode: BoltzResultMode,
    *,
    include_logs: bool,
) -> str:
    """Build a remote selector from the rules also used for byte accounting."""

    rules = BOLTZ_DOWNLOAD_SIZE_RULES[result_mode]
    selectors: list[str] = []
    all_roots = tuple(rules["all_roots"])
    if all_roots:
        selectors.append(f"find {' '.join(all_roots)} -type f -print0")
    for group in rules["output_groups"]:
        includes = tuple(group.get("include", ()))
        excludes = tuple(group.get("exclude", ()))
        path_includes = tuple(group.get("path_include", ()))
        path_excludes = tuple(group.get("path_exclude", ()))
        names = " -o ".join(f"-name {shlex.quote(pattern)}" for pattern in includes)
        excluded_names = "".join(f" ! -name {shlex.quote(pattern)}" for pattern in excludes)
        paths = " -o ".join(f"-path {shlex.quote(pattern)}" for pattern in path_includes)
        excluded_paths = "".join(f" ! -path {shlex.quote(pattern)}" for pattern in path_excludes)
        path_clause = f" \\( {paths} \\)" if paths else ""
        selectors.append(
            f"find output -type f \\( {names} \\){excluded_names}"
            f"{path_clause}{excluded_paths} -print0"
        )
    if include_logs:
        selectors.append("if test -d logs; then find logs -type f -print0; fi")
    return "; ".join(selectors)


def filter_boltz_remote_jobs(
    jobs: list[BoltzRemoteJob],
    *,
    query: str = "",
    statuses: set[str] | None = None,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[BoltzRemoteJob], int, int]:
    """Filter and paginate the server project list for the desktop task center."""

    return filter_server_projects(
        jobs,
        query=query,
        statuses=statuses,
        page=page,
        page_size=page_size,
    )


def load_boltz_remote_job(path: Path) -> BoltzRemoteJob:
    """Load one locally persisted remote job so it can be resumed after restart."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 Boltz-2 任务记录：{path}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Boltz-2 任务记录格式无效")
    scheduler = payload.get("scheduler")
    if scheduler not in {"direct", "slurm"}:
        raise ValueError("Boltz-2 任务记录中的调度方式无效")
    try:
        return BoltzRemoteJob(
            job_id=str(payload["job_id"]),
            scheduler=scheduler,
            scheduler_id=str(payload["scheduler_id"]),
            remote_job_dir=str(payload["remote_job_dir"]),
            local_input=str(payload["local_input"]),
            status=str(payload["status"]),
            submitted_at=str(payload["submitted_at"]),
            modified_at=str(payload.get("modified_at", "")),
            model_count=int(payload.get("model_count", 0)),
            input_name=str(payload.get("input_name", "")),
            size_bytes=max(0, int(payload.get("size_bytes", 0))),
            progress_percent=(
                max(0, min(100, int(payload["progress_percent"])))
                if payload.get("progress_percent") is not None
                else None
            ),
            finished_at=str(payload.get("finished_at", "")),
            download_balanced_bytes=(
                max(0, int(payload["download_balanced_bytes"]))
                if payload.get("download_balanced_bytes") is not None
                else None
            ),
            download_minimal_bytes=(
                max(0, int(payload["download_minimal_bytes"]))
                if payload.get("download_minimal_bytes") is not None
                else None
            ),
            download_complete_bytes=(
                max(0, int(payload["download_complete_bytes"]))
                if payload.get("download_complete_bytes") is not None
                else None
            ),
            download_logs_bytes=(
                max(0, int(payload["download_logs_bytes"]))
                if payload.get("download_logs_bytes") is not None
                else None
            ),
        )
    except KeyError as exc:
        raise ValueError("Boltz-2 任务记录缺少必要字段") from exc


def save_boltz_server_profile(path: Path, profile: BoltzServerProfile) -> Path:
    """Save a UTF-8 server profile without credentials."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(profile.persisted_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def load_boltz_server_profile(path: Path) -> BoltzServerProfile:
    """Load a profile while discarding any legacy credential fields."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 Boltz-2 服务器配置：{path}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Boltz-2 服务器配置必须是一个 JSON 对象")
    authentication = payload.get("authentication", "ssh_key")
    if authentication not in {"ssh_key", "password"}:
        authentication = "ssh_key"
    scheduler = payload.get("scheduler", "direct")
    if scheduler not in {"direct", "slurm"}:
        scheduler = "direct"
    try:
        port = int(payload.get("port", 22))
    except (TypeError, ValueError):
        port = 22
    return BoltzServerProfile(
        host=str(payload.get("host", "")),
        port=port,
        username=str(payload.get("username", "")),
        authentication=authentication,
        private_key_path=str(payload.get("private_key_path", "")),
        remote_workspace=str(
            payload.get(
                "remote_workspace",
                "/srv/kyno/projects/vhh/il13/boltz2",
            )
        ),
        directory_layout=str(payload.get("directory_layout", "legacy")),
        target_slug=str(payload.get("target_slug", "")),
        boltz_executable=str(payload.get("boltz_executable", "/opt/ai/envs/boltz2/bin/boltz")),
        cache_dir=str(payload.get("cache_dir", "/opt/ai/models/boltz2/cache")),
        scheduler=scheduler,
        slurm_partition=str(payload.get("slurm_partition", "")),
        slurm_account=str(payload.get("slurm_account", "")),
        slurm_qos=str(payload.get("slurm_qos", "")),
    )


def build_boltz_server_script(
    profile: BoltzServerProfile,
    *,
    job_id: str,
    remote_input: str,
    remote_output: str,
    options: BoltzRunOptions,
    resources: BoltzRemoteResources,
) -> str:
    """Build one self-reporting Bash or Slurm script for a remote job."""

    recycling_steps, sampling_steps, diffusion_samples = boltz_runtime_parameters(options)
    job_root = remote_output.rsplit("/", 1)[0]
    yaml_input_dir = f"{job_root}/.yaml_inputs"
    command = [
        profile.boltz_executable.strip() or "boltz",
        "predict",
        yaml_input_dir,
        "--out_dir",
        remote_output,
        "--accelerator",
        options.accelerator,
        "--devices",
        str(options.devices),
        "--recycling_steps",
        str(recycling_steps),
        "--sampling_steps",
        str(sampling_steps),
        "--diffusion_samples",
        str(diffusion_samples),
        "--max_parallel_samples",
        str(options.max_parallel_samples),
        "--num_workers",
        str(options.num_workers),
        "--preprocessing-threads",
        str(options.preprocessing_threads),
        "--output_format",
        options.output_format,
    ]
    if profile.cache_dir.strip():
        command.extend(["--cache", profile.cache_dir.strip()])
    if options.no_kernels:
        command.append("--no_kernels")
    if options.override:
        command.append("--override")
    if options.seed is not None:
        command.extend(["--seed", str(options.seed)])
    if options.use_msa_server:
        command.append("--use_msa_server")
    if options.use_potentials:
        command.append("--use_potentials")
    if options.write_full_pae:
        command.append("--write_full_pae")
    if options.write_full_pde:
        command.append("--write_full_pde")

    lines = ["#!/usr/bin/env bash"]
    if profile.scheduler == "slurm":
        lines.extend(
            [
                f"#SBATCH --job-name={_safe_job_id(job_id)}",
                f"#SBATCH --cpus-per-task={max(1, resources.cpus)}",
                f"#SBATCH --mem={max(1, resources.memory_gb)}G",
                f"#SBATCH --time={resources.time_limit}",
                f"#SBATCH --gres=gpu:{max(0, resources.gpus)}",
                f"#SBATCH --output={job_root}/logs/boltz.log",
                f"#SBATCH --error={job_root}/logs/boltz.log",
            ]
        )
        if profile.slurm_partition.strip():
            lines.append(f"#SBATCH --partition={profile.slurm_partition.strip()}")
        if profile.slurm_account.strip():
            lines.append(f"#SBATCH --account={profile.slurm_account.strip()}")
        if profile.slurm_qos.strip():
            lines.append(f"#SBATCH --qos={profile.slurm_qos.strip()}")
    lines.extend(
        [
            "set -euo pipefail",
            f"JOB_ROOT={shlex.quote(job_root)}",
            'YAML_INPUT_DIR="$JOB_ROOT/.yaml_inputs"',
            'rm -f "$JOB_ROOT/COMPLETED" "$JOB_ROOT/FAILED" "$JOB_ROOT/CANCELLED"',
            'trap \'code=$?; printf "%s\\n" "$code" > "$JOB_ROOT/exit_code"; '
            'touch "$JOB_ROOT/FAILED"; exit "$code"\' ERR',
            'mkdir -p "$YAML_INPUT_DIR"',
            'find "$YAML_INPUT_DIR" -mindepth 1 -maxdepth 1 -type l -delete',
            (
                f"find {shlex.quote(remote_input)} -maxdepth 1 -type f "
                "\\( -iname '*.yaml' -o -iname '*.yml' \\) -print0 | "
                "while IFS= read -r -d '' yaml_file; do "
                'ln -s "$yaml_file" "$YAML_INPUT_DIR/$(basename "$yaml_file")"; done'
            ),
            'compgen -G "$YAML_INPUT_DIR/*.yaml" >/dev/null || '
            'compgen -G "$YAML_INPUT_DIR/*.yml" >/dev/null',
            f"cd {shlex.quote(remote_input)}",
            " ".join(shlex.quote(value) for value in command),
            (
                "KYNO_BOLTZ_MODEL_COUNT=$(find "
                f"{shlex.quote(remote_output)} -type f "
                "\\( -iname '*.cif' -o -iname '*.pdb' \\) -print | wc -l)"
            ),
            'if [ "$KYNO_BOLTZ_MODEL_COUNT" -lt 1 ]; then '
            "printf '%s\\n' 'Boltz returned success but produced no prediction models' >&2; "
            "exit 65; fi",
        ]
    )
    python_executable = _boltz_python_executable(profile)
    summary_script = render_remote_boltz_summary_python()
    lines.extend(
        [
            (
                f"{shlex.quote(python_executable)} - "
                f"{shlex.quote(remote_output)} {shlex.quote(job_root)} "
                "<<'KYNO_BOLTZ_SUMMARY_PY' "
                "|| printf '%s\\n' '警告：KYNO批次评分汇总失败，预测结构仍被保留。' >&2"
            ),
            summary_script.rstrip(),
            "KYNO_BOLTZ_SUMMARY_PY",
            (
                f"cp -f {shlex.quote(job_root + '/boltz_batch_summary.json')} "
                f"{shlex.quote(remote_output + '/.kyno_boltz_batch_summary.json')} "
                "2>/dev/null || true"
            ),
        ]
    )
    if options.retain_top_model_only or options.remove_processed:
        cleanup_script = render_remote_cleanup_python(
            retain_top_model_only=options.retain_top_model_only,
            remove_processed=options.remove_processed,
        )
        lines.extend(
            [
                (
                    f"{shlex.quote(python_executable)} - "
                    f"{shlex.quote(remote_output)} <<'KYNO_CLEANUP_PY' "
                    "|| printf '%s\\n' '警告：KYNO结果精简失败，完整预测结果仍被保留。' >&2"
                ),
                cleanup_script.rstrip(),
                "KYNO_CLEANUP_PY",
            ]
        )
    lines.append('touch "$JOB_ROOT/COMPLETED"')
    return "\n".join(lines) + "\n"


def _safe_job_id(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in "._-" else "_" for char in value)
    return safe.strip("._-") or "boltz_job"


def _reserve_remote_job_directory(
    session: BoltzRemoteSession,
    *,
    jobs_root: str,
    remote_job_dir: str,
    job_id: str,
) -> None:
    """Atomically reserve one remote name before any input is uploaded."""

    command = (
        f"jobs_root={shlex.quote(jobs_root)}; target={shlex.quote(remote_job_dir)}; "
        'mkdir -p -- "$jobs_root" || exit 74; '
        'if mkdir -- "$target" 2>/dev/null; then exit 0; fi; '
        'if test -e "$target"; then exit 73; fi; exit 74'
    )
    result = session.run(command, timeout=30)
    if result.exit_code == 73:
        raise ValueError(f"任务名称已存在，请更换任务名称：{job_id}")
    if result.exit_code != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "服务器无法预留任务目录"
        raise RuntimeError(f"Boltz-2 任务目录创建失败：{detail}")


def _boltz_python_executable(profile: BoltzServerProfile) -> str:
    executable = profile.boltz_executable.strip() or "boltz"
    if "/" not in executable:
        return "python3"
    return posixpath.join(posixpath.dirname(executable), "python")


def _render_cuda_kernel_probe() -> str:
    """Return a dependency and import probe that never starts a prediction."""

    return """
import importlib.metadata
import json
import torch

cuda_major = (torch.version.cuda or "").split(".", 1)[0]
packages = (
    "cuequivariance",
    "cuequivariance-torch",
    f"cuequivariance-ops-cu{cuda_major}",
    f"cuequivariance-ops-torch-cu{cuda_major}",
)
versions = {}
for package in packages:
    try:
        versions[package] = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        pass

payload = {
    "available": False,
    "torch_version": torch.__version__,
    "torch_cuda": torch.version.cuda or "",
    "gpu_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "",
    "compute_capability": (
        ".".join(map(str, torch.cuda.get_device_capability(0)))
        if torch.cuda.is_available()
        else ""
    ),
    "versions": versions,
    "error": "",
}
try:
    import cuequivariance_ops
    import cuequivariance_ops_torch
    import cuequivariance_torch
    from cuequivariance_torch.primitives.triangle import triangle_multiplicative_update

    assert callable(triangle_multiplicative_update)
    payload["available"] = bool(torch.cuda.is_available())
    if not payload["available"]:
        payload["error"] = "PyTorch cannot access a CUDA GPU"
except Exception as exc:
    payload["error"] = f"{type(exc).__name__}: {exc}"

print(json.dumps(payload, ensure_ascii=False))
""".strip()


class BoltzRemoteService:
    """Upload, submit and persist Boltz-2 jobs through one connected session."""

    def __init__(self, session: BoltzRemoteSession, *, state_dir: Path) -> None:
        self.session = session
        self.state_dir = state_dir

    @staticmethod
    def _validated_remote_job_dir(job: BoltzRemoteJob) -> str:
        if job.job_id != _safe_job_id(job.job_id):
            raise ValueError("Boltz-2 任务名称包含不安全字符")
        root = posixpath.normpath(job.remote_job_dir.strip())
        if (
            not root.startswith("/")
            or root == "/"
            or posixpath.basename(root) != job.job_id
            or posixpath.basename(posixpath.dirname(root)) != "jobs"
        ):
            raise ValueError("Boltz-2 任务目录不符合受管 jobs/<任务名> 结构")
        return root

    def build_download_archive_command(
        self,
        job: BoltzRemoteJob,
        *,
        result_mode: BoltzResultMode = "balanced",
        include_logs: bool = False,
        remote_archive: str | None = None,
    ) -> str:
        """Build one compressed transfer from the synchronized download policy."""

        if result_mode not in BOLTZ_RESULT_MODE_ORDER:
            raise ValueError("Boltz-2 下载内容必须是 complete、balanced 或 minimal")
        job_root = self._validated_remote_job_dir(job)
        archive = remote_archive or posixpath.join(
            job_root,
            "tmp",
            f".kyno-download-{uuid4().hex}.tar.gz",
        )
        if posixpath.dirname(posixpath.normpath(archive)) != posixpath.join(job_root, "tmp"):
            raise ValueError("Boltz-2 临时下载包必须位于任务 tmp 目录")
        selector = _boltz_result_mode_find_selector(
            result_mode,
            include_logs=include_logs,
        )
        return (
            "set -eu; "
            f"job_root={shlex.quote(job_root)}; archive={shlex.quote(archive)}; "
            'test -d "$job_root/input" && test -d "$job_root/output"; '
            'test ! -L "$job_root"; mkdir -p "$job_root/tmp"; rm -f -- "$archive"; '
            f'cd "$job_root"; ( {selector} ) | '
            'tar --null --files-from=- -czf "$archive"; '
            'test -s "$archive"; stat -c %s "$archive"'
        )

    @staticmethod
    def _extract_download_archive(archive: Path, destination: Path) -> None:
        destination = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "r:gz") as handle:
            members = handle.getmembers()
            for member in members:
                target = (destination / member.name).resolve()
                try:
                    target.relative_to(destination)
                except ValueError as exc:
                    raise ValueError("Boltz-2 下载包包含越界路径，已拒绝解包") from exc
                if member.issym() or member.islnk():
                    raise ValueError("Boltz-2 下载包包含链接，已拒绝解包")
            handle.extractall(destination, members=members)

    def submit(
        self,
        profile: BoltzServerProfile,
        *,
        options: BoltzRunOptions,
        resources: BoltzRemoteResources,
        job_id: str | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
    ) -> BoltzRemoteJob:
        validate_boltz_yaml_input(options.input_path)
        if not options.no_kernels:
            kernel_status = self.check_cuda_kernels(profile)
            if not kernel_status.available:
                raise RuntimeError(
                    "服务器的 cuEquivariance CUDA 加速组件不可用，任务尚未上传。"
                    "请先在 KYNO 的 Boltz-2 服务器页面点击“修复 CUDA 加速”，"
                    "或重新勾选兼容模式。\n" + kernel_status.summary()
                )
        if job_id is None:
            safe_id = _new_job_id()
        else:
            safe_id = normalize_job_name(job_id)
        workspace = profile.resolved_workspace().rstrip("/")
        if not workspace.startswith("/"):
            raise ValueError("远程工作目录必须是 Ubuntu 绝对路径")
        jobs_root = f"{workspace}/jobs"
        remote_job_dir = f"{jobs_root}/{safe_id}"
        local_state_path = self.state_dir / f"{safe_id}.json"
        if local_state_path.exists():
            raise ValueError(f"任务名称已存在，请更换任务名称：{safe_id}")
        canonical_submission = profile.directory_layout.strip() == "canonical_v1"
        if canonical_submission:
            validate_submission_plan(
                self.session,
                target_slug=profile.target_slug.strip(),
                engine="boltz2",
                task_name=safe_id,
                expected_job_dir=remote_job_dir,
            )
        _reserve_remote_job_directory(
            self.session,
            jobs_root=jobs_root,
            remote_job_dir=remote_job_dir,
            job_id=safe_id,
        )
        remote_input_dir = f"{remote_job_dir}/input"
        remote_output_dir = f"{remote_job_dir}/output"
        remote_logs_dir = f"{remote_job_dir}/logs"
        for path in (remote_input_dir, remote_output_dir, remote_logs_dir):
            self.session.make_directories(path)

        source = Path(options.input_path)
        upload_paths = (
            [(source, Path(source.name))]
            if source.is_file()
            else [
                (path, path.relative_to(source))
                for path in sorted(source.rglob("*"))
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and path.name.casefold() not in _KYNO_HUMAN_NOTE_NAMES
                )
            ]
        )
        total_upload_bytes = sum(path.stat().st_size for path, _relative in upload_paths)
        if progress_callback is not None:
            progress_callback("upload", 0, total_upload_bytes)
        if source.is_file():
            local_path, relative_path = upload_paths[0]

            def report_file_progress(transferred: int, _file_total: int) -> None:
                if progress_callback is not None:
                    progress_callback(
                        "upload",
                        min(total_upload_bytes, max(0, transferred)),
                        total_upload_bytes,
                    )

            self.session.upload_file(
                local_path,
                f"{remote_input_dir}/{relative_path.as_posix()}",
                report_file_progress if progress_callback is not None else None,
            )
        else:
            expected_files = len(upload_paths)
            expected_yamls = sum(
                1 for path, _relative in upload_paths if path.suffix.casefold() in {".yaml", ".yml"}
            )
            with tempfile.TemporaryDirectory(prefix="kyno-boltz-upload-") as temporary:
                archive_path = Path(temporary) / _REMOTE_ARCHIVE_NAME
                _write_upload_archive(archive_path, upload_paths)
                archive_size = archive_path.stat().st_size

                def report_archive_progress(transferred: int, _file_total: int) -> None:
                    if progress_callback is None:
                        return
                    if total_upload_bytes <= 0 or archive_size <= 0:
                        completed = total_upload_bytes
                    else:
                        completed = round(
                            total_upload_bytes
                            * min(archive_size, max(0, transferred))
                            / archive_size
                        )
                    progress_callback(
                        "upload",
                        min(total_upload_bytes, completed),
                        total_upload_bytes,
                    )

                remote_archive = f"{remote_job_dir}/{_REMOTE_ARCHIVE_NAME}"
                self.session.upload_file(
                    archive_path,
                    remote_archive,
                    report_archive_progress if progress_callback is not None else None,
                )
                extractor = _render_remote_archive_extractor()
                extraction_command = (
                    f"python3 -c {shlex.quote(extractor)} "
                    f"{shlex.quote(remote_archive)} {shlex.quote(remote_input_dir)} "
                    f"{expected_files} {expected_yamls}"
                )
                extraction_result = self.session.run(extraction_command, timeout=180)
                if extraction_result.exit_code != 0:
                    detail = (
                        extraction_result.stderr.strip()
                        or extraction_result.stdout.strip()
                        or "服务器没有返回解包错误详情"
                    )
                    raise RuntimeError(f"Boltz-2 输入归档在服务器解包或校验失败：{detail}")
                if "KYNO_ARCHIVE_OK" not in extraction_result.stdout:
                    raise RuntimeError("Boltz-2 输入归档解包后没有返回完整性确认")

        if progress_callback is not None:
            progress_callback("upload", total_upload_bytes, total_upload_bytes)

        script = build_boltz_server_script(
            profile,
            job_id=safe_id,
            remote_input=remote_input_dir,
            remote_output=remote_output_dir,
            options=options,
            resources=resources,
        )
        remote_script = f"{remote_job_dir}/run_boltz.sh"
        self.session.write_text(remote_script, script)
        if canonical_submission:
            stamp_existing_submission(
                self.session,
                target_slug=profile.target_slug.strip(),
                engine="boltz2",
                task_name=safe_id,
                expected_job_dir=remote_job_dir,
            )
        quoted_dir = shlex.quote(remote_job_dir)
        if profile.scheduler == "slurm":
            command = f"cd {quoted_dir} && sbatch --parsable run_boltz.sh"
        else:
            command = (
                f"cd {quoted_dir} && chmod 700 run_boltz.sh && "
                "nohup setsid bash run_boltz.sh > logs/boltz.log 2>&1 < /dev/null & echo $!"
            )
        result = self.session.run(command, timeout=30)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"Boltz-2 远程任务提交失败：{detail}")
        scheduler_id = result.stdout.strip().split(";", 1)[0].splitlines()[-1].strip()
        if not re.fullmatch(r"\d+", scheduler_id):
            raise RuntimeError("服务器没有返回任务编号")
        job = BoltzRemoteJob(
            job_id=safe_id,
            scheduler=profile.scheduler,
            scheduler_id=scheduler_id,
            remote_job_dir=remote_job_dir,
            local_input=str(source),
            status="submitted",
            submitted_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        self.session.write_text(
            f"{remote_job_dir}/job.json",
            json.dumps(asdict(job), ensure_ascii=False, indent=2) + "\n",
        )
        self._save_job(job)
        return job

    def sync_jobs(self, profile: BoltzServerProfile) -> list[BoltzRemoteJob]:
        """Read the complete server-side project index and refresh the local cache."""

        workspace = profile.resolved_workspace().rstrip("/")
        if not workspace.startswith("/"):
            raise ValueError("远程工作目录必须是 Ubuntu 绝对路径")
        jobs_root = f"{workspace}/jobs"
        try:
            projects = scan_server_projects(
                self.session,
                jobs_root=jobs_root,
                model_globs=(
                    "output/**/*_model_*.cif",
                    "output/**/*_model_*.pdb",
                ),
                input_globs=("input/**/*.yaml", "input/**/*.yml"),
                log_paths=("logs/boltz.log",),
                known_submitted_at=load_persisted_submitted_times(self.state_dir),
                download_size_rules=BOLTZ_DOWNLOAD_SIZE_RULES,
            )
        except RuntimeError as exc:
            raise RuntimeError(f"无法同步 Boltz-2 服务器任务：{exc}") from exc

        jobs: list[BoltzRemoteJob] = []
        for project in projects:
            job_id = _safe_job_id(project.job_id)
            if not job_id or job_id != project.job_id:
                continue
            cached = self._load_cached_job(job_id)
            scheduler_value = project.scheduler
            scheduler: SchedulerKind = "slurm" if scheduler_value == "slurm" else "direct"
            job = BoltzRemoteJob(
                job_id=job_id,
                scheduler=scheduler,
                scheduler_id=project.scheduler_id
                or (cached.scheduler_id if cached is not None else ""),
                remote_job_dir=project.remote_job_dir,
                local_input=project.local_input
                or (cached.local_input if cached is not None else ""),
                status=project.status,
                submitted_at=project.submitted_at,
                modified_at=project.modified_at,
                model_count=project.model_count,
                input_name=project.input_name,
                size_bytes=project.size_bytes,
                progress_percent=project.progress_percent,
                finished_at=project.finished_at,
                download_balanced_bytes=project.download_balanced_bytes,
                download_minimal_bytes=project.download_minimal_bytes,
                download_complete_bytes=project.download_complete_bytes,
                download_logs_bytes=project.download_logs_bytes,
            )
            self._save_job(job)
            jobs.append(job)
        return jobs

    def refresh(self, job: BoltzRemoteJob) -> BoltzRemoteJob:
        """Refresh one job using sentinel files and its scheduler process."""

        root = shlex.quote(job.remote_job_dir)
        if job.scheduler == "slurm":
            active_check = (
                f"state=$(squeue -h -j {job.scheduler_id} -o %T 2>/dev/null | head -n 1); "
                'if [ -n "$state" ]; then printf "%s\\n" "$state"; else echo unknown; fi'
            )
        else:
            active_check = (
                f"if kill -0 {job.scheduler_id} 2>/dev/null; then echo running; "
                "else echo unknown; fi"
            )
        command = (
            f"if [ -f {root}/COMPLETED ]; then echo completed; "
            f"elif [ -f {root}/CANCELLED ]; then echo cancelled; "
            f"elif [ -f {root}/FAILED ]; then echo failed; "
            f"else {active_check} fi"
        )
        result = self.session.run(command, timeout=20)
        if result.exit_code != 0:
            detail = result.stderr.strip() or "服务器没有返回状态"
            raise RuntimeError(f"无法刷新 Boltz-2 任务：{detail}")
        raw = result.stdout.strip().splitlines()[-1].casefold()
        status = {
            "completed": "completed",
            "failed": "failed",
            "cancelled": "cancelled",
            "running": "running",
            "pending": "queued",
            "configuring": "queued",
            "completing": "running",
        }.get(raw, "unknown")
        refreshed = replace(job, status=status)
        self._save_job(refreshed)
        return refreshed

    def check_environment(self, profile: BoltzServerProfile) -> BoltzRemoteEnvironmentStatus:
        """Verify the remote executable, workspace, GPU and optional Slurm."""

        executable = shlex.quote(profile.boltz_executable.strip() or "boltz")
        workspace = shlex.quote(profile.resolved_workspace().rstrip("/"))
        checks = [
            f"test -x {executable} || command -v {executable} >/dev/null 2>&1",
            f"mkdir -p {workspace}/jobs && test -w {workspace}/jobs",
            f"{executable} predict --help >/dev/null 2>&1",
        ]
        if profile.scheduler == "slurm":
            checks.append("command -v sbatch >/dev/null 2>&1")
        command = " && ".join(checks)
        command += (
            " && printf 'Boltz CLI 可用\\n' && "
            "(nvidia-smi --query-gpu=name,memory.total "
            "--format=csv,noheader 2>/dev/null || printf '未检测到 NVIDIA GPU\\n')"
        )
        result = self.session.run(command, timeout=45)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "环境检查失败"
            raise RuntimeError(detail)
        kernel_status = self.check_cuda_kernels(profile)
        return BoltzRemoteEnvironmentStatus(
            environment_output=result.stdout.strip(),
            cuda=kernel_status,
        )

    def check_cuda_kernels(self, profile: BoltzServerProfile) -> BoltzCudaKernelStatus:
        """Check the exact optional CUDA imports used by Boltz without changing the server."""

        python_executable = shlex.quote(_boltz_python_executable(profile))
        probe = shlex.quote(_render_cuda_kernel_probe())
        result = self.session.run(f"{python_executable} -c {probe}", timeout=60)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "CUDA 加速检查失败"
            raise RuntimeError(detail)
        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise RuntimeError("服务器没有返回有效的 CUDA 加速检查结果") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("服务器返回的 CUDA 加速检查结果格式无效")
        versions = payload.get("versions")
        return BoltzCudaKernelStatus(
            available=bool(payload.get("available")),
            torch_version=str(payload.get("torch_version", "")),
            torch_cuda=str(payload.get("torch_cuda", "")),
            gpu_name=str(payload.get("gpu_name", "")),
            compute_capability=str(payload.get("compute_capability", "")),
            versions=(
                {str(key): str(value) for key, value in versions.items()}
                if isinstance(versions, dict)
                else {}
            ),
            error=str(payload.get("error", "")),
        )

    def repair_cuda_kernels(self, profile: BoltzServerProfile) -> BoltzCudaKernelStatus:
        """Install the matching NVIDIA cuEquivariance wheel set and verify its imports."""

        before = self.check_cuda_kernels(profile)
        if before.available:
            return before
        cuda_major = before.torch_cuda.partition(".")[0]
        if cuda_major not in {"12", "13"}:
            raise RuntimeError(
                "无法自动选择 cuEquivariance 安装包："
                f"当前 PyTorch CUDA 为 {before.torch_cuda or '未知'}。"
            )
        python_executable = shlex.quote(_boltz_python_executable(profile))
        packages = (
            f"cuequivariance=={_CUEQUIVARIANCE_VERSION}",
            f"cuequivariance-torch=={_CUEQUIVARIANCE_VERSION}",
            f"cuequivariance-ops-cu{cuda_major}=={_CUEQUIVARIANCE_VERSION}",
            f"cuequivariance-ops-torch-cu{cuda_major}=={_CUEQUIVARIANCE_VERSION}",
        )
        command = (
            f"{python_executable} -m pip install --upgrade "
            "--upgrade-strategy only-if-needed --only-binary=:all: "
            + " ".join(shlex.quote(package) for package in packages)
        )
        result = self.session.run(command, timeout=900)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "pip 安装失败"
            raise RuntimeError(
                "cuEquivariance CUDA 加速组件安装失败。"
                "请确认服务器可以访问 PyPI，并确认当前用户对 Boltz 环境有写权限。\n" + detail
            )
        after = self.check_cuda_kernels(profile)
        if not after.available:
            raise RuntimeError(
                "cuEquivariance 已执行安装，但导入验证仍未通过。\n" + after.summary()
            )
        return after

    def tail_log(self, job: BoltzRemoteJob, *, lines: int = 80) -> str:
        """Return the newest remote log lines without downloading the result."""

        log_path = shlex.quote(f"{job.remote_job_dir}/logs/boltz.log")
        result = self.session.run(
            f"test -f {log_path} && tail -n {max(1, min(lines, 500))} {log_path} || true",
            timeout=20,
        )
        return result.stdout.rstrip()

    def summarize_job(
        self,
        job: BoltzRemoteJob,
    ) -> dict[str, Any]:
        """Create or refresh a compact ranked summary for one completed server job."""

        if job.status != "completed":
            raise ValueError("只有已完成的 Boltz-2 任务可以生成结果排名。")
        script = render_remote_boltz_summary_python()
        summary_path = shlex.quote(job.remote_job_dir + "/boltz_batch_summary.json")
        command = (
            f"if test -s {summary_path}; then cat {summary_path}; else "
            f"python3 -c {shlex.quote(script)} "
            f"{shlex.quote(job.remote_job_dir + '/output')} "
            f"{shlex.quote(job.remote_job_dir)}; fi"
        )
        result = self.session.run(command, timeout=120)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "服务器没有返回汇总错误详情"
            raise RuntimeError(f"Boltz-2 结果排名生成失败：{detail}")
        try:
            payload = parse_remote_json_document(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("服务器没有返回有效的 Boltz-2 排名数据") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("服务器返回的 Boltz-2 排名数据格式无效")
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise RuntimeError(
                "这个任务中没有找到可排名的 Boltz-2 confidence JSON；"
                "请确认预测结果完整，或先下载后检查日志。"
            )
        return payload

    def download_prediction_structure(
        self,
        job: BoltzRemoteJob,
        *,
        relative_path: str,
        destination: Path,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> PredictionStructureDownloadReceipt:
        """Download one verified Boltz final model without overwriting local files."""

        if job.status != "completed":
            raise ValueError("只有已完成的 Boltz-2 任务可以下载单个预测结构")
        validated_path = validate_prediction_relative_path(relative_path).as_posix()
        summary = self.summarize_job(job)
        candidates = summary.get("candidates")
        published_paths = (
            {
                str(row.get("top_model_path", "")).strip()
                for row in candidates
                if isinstance(row, dict)
            }
            if isinstance(candidates, list)
            else set()
        )
        if validated_path not in published_paths:
            raise ValueError("所选结构不属于该任务当前发布的候选汇总")
        job_root = self._validated_remote_job_dir(job)
        artifact = inspect_remote_prediction_structure(
            self.session,
            engine="boltz2",
            job_id=job.job_id,
            output_root=posixpath.join(job_root, "output"),
            relative_path=validated_path,
        )
        return download_verified_prediction_structure(
            self.session,
            artifact,
            destination,
            progress_callback=progress_callback,
        )

    def cancel(self, job: BoltzRemoteJob) -> BoltzRemoteJob:
        """Cancel a queued/running job while preserving all files."""

        if job.scheduler == "slurm":
            if not re.fullmatch(r"\d+", job.scheduler_id):
                raise ValueError("Boltz-2 Slurm 任务编号无效，已拒绝停止")
            stop_command = f"scancel {shlex.quote(job.scheduler_id)}"
        else:
            if not re.fullmatch(r"\d+", job.scheduler_id):
                raise ValueError("Boltz-2 直接任务进程编号无效，已拒绝停止")
            expected_root = shlex.quote(job.remote_job_dir)
            process_cwd = shlex.quote(f"/proc/{job.scheduler_id}/cwd")
            stop_command = (
                f"expected=$(readlink -f -- {expected_root} 2>/dev/null || true); "
                f"actual=$(readlink -f -- {process_cwd} 2>/dev/null || true); "
                'if [ -z "$expected" ] || [ "$actual" != "$expected" ]; then '
                "echo BOLTZ_PROCESS_IDENTITY_MISMATCH >&2; exit 69; fi; "
                f"kill -- -{job.scheduler_id}"
            )
        marker = shlex.quote(f"{job.remote_job_dir}/CANCELLED")
        result = self.session.run(f"{stop_command}; touch {marker}", timeout=20)
        if result.exit_code != 0:
            detail = result.stderr.strip() or "服务器拒绝停止任务"
            if "BOLTZ_PROCESS_IDENTITY_MISMATCH" in detail:
                raise RuntimeError("任务进程身份已变化；为避免误停其他进程，KYNO 已拒绝发送信号")
            raise RuntimeError(detail)
        cancelled = replace(job, status="cancelled")
        self._save_job(cancelled)
        return cancelled

    def delete_job(
        self,
        profile: BoltzServerProfile,
        job: BoltzRemoteJob,
    ) -> None:
        """Permanently delete exactly one job from the configured server project."""

        workspace = posixpath.normpath(profile.resolved_workspace())
        if not workspace.startswith("/") or workspace == "/":
            raise ValueError("远程工作目录必须是安全的 Ubuntu 绝对路径")
        if job.job_id != _safe_job_id(job.job_id):
            raise ValueError("任务名称包含不安全字符，已拒绝删除")
        jobs_root = posixpath.join(workspace, "jobs")
        expected = posixpath.join(jobs_root, job.job_id)
        if posixpath.normpath(job.remote_job_dir) != expected:
            raise ValueError("所选任务不属于当前服务器任务列表，已拒绝删除")
        command = (
            f"jobs_root={shlex.quote(jobs_root)}; "
            f"target={shlex.quote(expected)}; "
            'case "$target" in "$jobs_root"/*) '
            'test -d "$target" && rm -rf -- "$target" ;; '
            "*) exit 64 ;; esac"
        )
        result = self.session.run(command, timeout=60)
        if result.exit_code != 0:
            detail = result.stderr.strip() or "服务器拒绝删除所选任务"
            raise RuntimeError(detail)
        cache_path = self.state_dir / f"{job.job_id}.json"
        if cache_path.is_file():
            cache_path.unlink()

    def download(
        self,
        job: BoltzRemoteJob,
        destination: Path,
        *,
        progress_callback: Callable[[str, int, int], None] | None = None,
        include_logs: bool = False,
        result_mode: BoltzResultMode = "balanced",
    ) -> Path:
        """Download and publish one selected Boltz-2 result package."""

        local_job_dir = destination / job.job_id
        destination.mkdir(parents=True, exist_ok=True)
        callback = (
            (lambda done, total: progress_callback("download", done, total))
            if progress_callback is not None
            else None
        )
        with tempfile.TemporaryDirectory(
            prefix=".kyno-boltz-download-", dir=destination
        ) as temporary:
            native_task = Path(temporary) / "native"
            download_file = getattr(self.session, "download_file", None)
            if callable(download_file):
                job_root = self._validated_remote_job_dir(job)
                remote_archive = posixpath.join(
                    job_root,
                    "tmp",
                    f".kyno-download-{uuid4().hex}.tar.gz",
                )
                local_archive = Path(temporary) / "boltz-results.tar.gz"
                command = self.build_download_archive_command(
                    job,
                    result_mode=result_mode,
                    include_logs=include_logs,
                    remote_archive=remote_archive,
                )
                try:
                    result = self.session.run(command, timeout=180)
                    if getattr(result, "exit_code", 1) != 0:
                        detail = (
                            str(getattr(result, "stderr", "")).strip()
                            or str(getattr(result, "stdout", "")).strip()
                            or "服务器无法创建 Boltz-2 压缩下载包"
                        )
                        raise RuntimeError(detail)
                    download_file(remote_archive, local_archive, callback)
                    self._extract_download_archive(local_archive, native_task)
                finally:
                    self.session.run(
                        f"rm -f -- {shlex.quote(remote_archive)}",
                        timeout=30,
                    )
            else:
                # Compatibility for older session adapters. New KYNO sessions
                # use the compressed selector above and therefore transfer only
                # the chosen files.
                self.session.download_tree(
                    f"{job.remote_job_dir}/input",
                    native_task / "input",
                )
                self.session.download_tree(
                    f"{job.remote_job_dir}/output",
                    native_task / "output",
                    callback,
                )
                if include_logs:
                    self.session.download_tree(
                        f"{job.remote_job_dir}/logs",
                        native_task / "logs",
                        callback,
                    )
            publish_prediction_package(
                native_task,
                local_job_dir,
                source_tool="Boltz-2",
                include_logs=include_logs,
                retain_top_model_only=result_mode == "minimal",
            )
            if result_mode == "complete":
                complete_archive = local_job_dir / "complete_archive"
                complete_archive.mkdir()
                for root_name in ("input", "output", "logs"):
                    source = native_task / root_name
                    if source.is_dir():
                        shutil.copytree(source, complete_archive / root_name)
        return local_job_dir

    def _save_job(self, job: BoltzRemoteJob) -> Path:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / f"{job.job_id}.json"
        path.write_text(
            json.dumps(asdict(job), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    def _load_cached_job(self, job_id: str) -> BoltzRemoteJob | None:
        path = self.state_dir / f"{job_id}.json"
        if not path.is_file():
            return None
        try:
            return load_boltz_remote_job(path)
        except ValueError:
            return None


def _new_job_id(prefix: str = "boltz") -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{timestamp}_{uuid4().hex[:6]}"


class ParamikoBoltzSession:
    """A persistent SSH/SFTP connection with trust-on-first-use host keys."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._operation_lock = threading.RLock()

    @classmethod
    def connect(
        cls,
        profile: BoltzServerProfile,
        *,
        known_hosts_path: Path,
        timeout: float = 15,
    ) -> ParamikoBoltzSession:
        """Connect once and keep the authenticated session until explicit logout."""

        try:
            import paramiko  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("当前 KYNO 缺少 SSH 组件 Paramiko，请重新安装完整版。") from exc

        known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        if known_hosts_path.is_file():
            client.load_host_keys(str(known_hosts_path))
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs: dict[str, object] = {
            "hostname": profile.host.strip(),
            "port": profile.port,
            "username": profile.username.strip(),
            "timeout": timeout,
            "banner_timeout": timeout,
            "auth_timeout": timeout,
        }
        if profile.authentication == "password":
            connect_kwargs.update(
                password=profile.password,
                look_for_keys=False,
                allow_agent=False,
            )
        else:
            connect_kwargs.update(
                key_filename=profile.private_key_path.strip(),
                passphrase=profile.password or None,
                look_for_keys=False,
                allow_agent=False,
            )
        client.connect(**connect_kwargs)
        client.save_host_keys(str(known_hosts_path))
        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
        return cls(client)

    def close(self) -> None:
        with self._operation_lock:
            close = self._client.close
            close()

    def server_key_fingerprint_sha256(self) -> str:
        """Return the authenticated transport key without changing host trust."""

        import base64
        import hashlib

        with self._operation_lock:
            transport = self._client.get_transport()
            if transport is None or not transport.is_active():
                raise RuntimeError("SSH transport is not active")
            key = transport.get_remote_server_key()
            digest = hashlib.sha256(key.asbytes()).digest()
            return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")

    def run(self, command: str, *, timeout: float | None = None) -> RemoteCommandResult:
        with self._operation_lock:
            exec_command = self._client.exec_command
            try:
                _stdin, stdout, stderr = exec_command(command, timeout=timeout)
                stdout_bytes = stdout.read()
                stderr_bytes = stderr.read()
                exit_code = int(stdout.channel.recv_exit_status())
            except TimeoutError as exc:
                duration = f"{timeout:g} 秒" if timeout is not None else "限定时间"
                raise TimeoutError(
                    f"SSH 命令在 {duration}内没有返回；服务器任务可能仍在运行，请同步任务列表确认。"
                ) from exc
            return RemoteCommandResult(
                exit_code=exit_code,
                stdout=stdout_bytes.decode("utf-8", errors="replace"),
                stderr=stderr_bytes.decode("utf-8", errors="replace"),
            )

    def make_directories(self, path: str) -> None:
        with self._operation_lock:
            sftp = self._client.open_sftp()
            try:
                current = "/"
                for part in path.strip("/").split("/"):
                    if not part:
                        continue
                    current = posixpath.join(current, part)
                    try:
                        sftp.stat(current)
                    except OSError:
                        sftp.mkdir(current)
            finally:
                sftp.close()

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        with self._operation_lock:
            self.make_directories(posixpath.dirname(remote_path))
            sftp = self._client.open_sftp()
            try:
                sftp.put(str(local_path), remote_path, callback=progress)
            finally:
                sftp.close()

    def write_text(self, remote_path: str, content: str) -> None:
        with self._operation_lock:
            self.make_directories(posixpath.dirname(remote_path))
            sftp = self._client.open_sftp()
            try:
                with sftp.open(remote_path, "w") as handle:
                    handle.write(content)
            finally:
                sftp.close()

    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        import stat

        with self._operation_lock:
            sftp = self._client.open_sftp()
            try:
                files: list[tuple[str, Path, int]] = []
                self._collect_remote_files(
                    sftp,
                    remote_path,
                    local_path,
                    stat.S_ISDIR,
                    files,
                )
                total_bytes = sum(size for _remote, _local, size in files)
                downloaded_bytes = 0
                if progress is not None:
                    progress(0, total_bytes)
                for remote_file, local_file, file_size in files:
                    local_file.parent.mkdir(parents=True, exist_ok=True)
                    completed_before = downloaded_bytes

                    def report_file(
                        transferred: int,
                        _file_total: int,
                        *,
                        base: int = completed_before,
                    ) -> None:
                        if progress is not None:
                            progress(
                                min(total_bytes, base + max(0, transferred)),
                                total_bytes,
                            )

                    sftp.get(
                        remote_file,
                        str(local_file),
                        callback=report_file if progress is not None else None,
                    )
                    downloaded_bytes += file_size
                    if progress is not None:
                        progress(downloaded_bytes, total_bytes)
            finally:
                sftp.close()

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        """Download one remote file through the persistent SFTP channel."""

        with self._operation_lock:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            sftp = self._client.open_sftp()
            try:
                sftp.get(remote_path, str(local_path), callback=progress)
            finally:
                sftp.close()

    def _collect_remote_files(
        self,
        sftp: Any,
        remote_path: str,
        local_path: Path,
        is_directory: Callable[[int], bool],
        files: list[tuple[str, Path, int]],
    ) -> None:
        for entry in sftp.listdir_attr(remote_path):
            remote_child = posixpath.join(remote_path, entry.filename)
            local_child = local_path / entry.filename
            if is_directory(entry.st_mode):
                self._collect_remote_files(
                    sftp,
                    remote_child,
                    local_child,
                    is_directory,
                    files,
                )
            else:
                files.append((remote_child, local_child, max(0, int(entry.st_size))))


def profile_readiness_message(profile: BoltzServerProfile) -> str:
    """Return the next missing server setting, or an empty string when ready."""

    if not profile.host.strip():
        return "请填写服务器 IP 地址或主机名。"
    if not 1 <= profile.port <= 65535:
        return "SSH 端口必须在 1–65535 之间。"
    if not profile.username.strip():
        return "请输入用户名。"
    if profile.authentication == "ssh_key" and not profile.private_key_path.strip():
        return "请选择 SSH 私钥文件。"
    if profile.authentication == "password" and not profile.password:
        return "请输入密码。"
    try:
        workspace = profile.resolved_workspace()
    except ValueError as exc:
        return str(exc)
    if not workspace.startswith("/"):
        return "远程工作目录必须是 Ubuntu 绝对路径。"
    if not profile.boltz_executable.strip():
        return "请填写服务器上的 Boltz 可执行程序路径。"
    return ""
