"""Private SSH client for the KYNO ESMFold2 file queue."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol

from .boltz_remote import RemoteCommandResult
from .server_path_contract import resolve_project_workspace
from .submission_gateway_client import (
    stamp_existing_submission,
    validate_submission_plan,
)

AuthenticationMethod = Literal["ssh_key", "password"]
ModelKind = Literal["fast", "full"]
VALID_SEQUENCE = re.compile(r"[ACDEFGHIKLMNPQRSTVWYX]+")
REMOTE_SEQUENCE_PATTERN = re.compile(
    r"(?<![A-Za-z])[ACDEFGHIKLMNPQRSTVWYX]{10,}(?![A-Za-z])", re.IGNORECASE
)
VALID_JOB_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,79}")
VALID_JOB_ID = re.compile(r"[a-z0-9][a-z0-9_-]{2,79}--\d{8}T\d{6}Z--[0-9a-f]{6}")
VALID_RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
RFC3339_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
MAX_RECORDS = 5000
MAX_TOTAL_RESIDUES = 2_500_000
ESMFOLD2_PARAMETER_KEYS = frozenset(
    {"num_loops", "num_sampling_steps", "num_diffusion_samples", "seed", "lm_dropout"}
)
WAIT_REASONS = frozenset(
    {
        "",
        "deployment_control_lock",
        "gpu_memory_gate",
        "gpu_probe_failed",
        "maintenance_hold",
        "root_free_space_gate",
        "shared_gpu_lock",
        "worker_restart_recovery",
    }
)
OUTPUT_MANIFEST_V2_KEYS = frozenset(
    {
        "schema_version",
        "engine",
        "job_id",
        "job_contract_sha256",
        "request_file_sha256",
        "model",
        "parameters",
        "generated_at",
        "files",
    }
)
OUTPUT_FILE_KEYS = frozenset({"path", "size", "sha256"})
SUBMIT_RESPONSE_KEYS = frozenset(
    {
        "job_id",
        "status",
        "remote_job_dir",
        "record_count",
        "submitted_at",
        "job_contract_sha256",
        "request_file_sha256",
        "model",
        "parameters",
    }
)
JOB_SUMMARY_KEYS = frozenset(
    {
        "job_id",
        "job_name",
        "model",
        "parameters",
        "job_contract_sha256",
        "request_file_sha256",
        "record_count",
        "total_residues",
        "status",
        "progress_percent",
        "submitted_at",
        "started_at",
        "finished_at",
        "updated_at",
        "wait_reason",
        "size_bytes",
        "remote_job_dir",
    }
)
JOB_RECORD_IMMUTABLE_KEYS = frozenset(
    {
        "job_id",
        "job_name",
        "model",
        "parameters",
        "job_contract_sha256",
        "request_file_sha256",
        "record_count",
        "total_residues",
        "submitted_at",
        "remote_job_dir",
    }
)


@dataclass(frozen=True)
class EsmFold2ServerProfile:
    host: str = ""
    port: int = 22
    username: str = ""
    authentication: AuthenticationMethod = "ssh_key"
    private_key_path: str = ""
    password: str = ""
    remote_workspace: str = "/srv/kyno/projects/vhh/esmfold2"
    directory_layout: str = "legacy"
    target_slug: str = ""
    runtime_dir: str = "/srv/kyno/runtime/esmfold2"
    service_dir: str = "/srv/kyno/services/esmfold2/current"

    def persisted_dict(self) -> dict[str, object]:
        return {
            "host": self.host.strip(),
            "port": int(self.port),
            "username": self.username.strip(),
            "authentication": self.authentication,
            "private_key_path": self.private_key_path.strip(),
            "remote_workspace": self.remote_workspace.strip(),
            "directory_layout": self.directory_layout.strip(),
            "target_slug": self.target_slug.strip(),
            "runtime_dir": self.runtime_dir.strip(),
            "service_dir": self.service_dir.strip(),
        }

    def resolved_workspace(self) -> str:
        return resolve_project_workspace(
            directory_layout=self.directory_layout,
            target_slug=self.target_slug,
            engine="esmfold2",
            saved_workspace=self.remote_workspace,
        )


@dataclass(frozen=True)
class EsmFold2Parameters:
    num_loops: int = 3
    num_sampling_steps: int = 50
    num_diffusion_samples: int = 1
    seed: int = 0
    lm_dropout: float = 0.3

    def validate(self) -> None:
        for label, value in (
            ("循环次数", self.num_loops),
            ("采样步数", self.num_sampling_steps),
            ("扩散样本数", self.num_diffusion_samples),
            ("随机种子", self.seed),
        ):
            if type(value) is not int:
                raise ValueError(f"{label}必须是整数")
        if isinstance(self.lm_dropout, bool) or not isinstance(
            self.lm_dropout, (int, float)
        ):
            raise ValueError("LM dropout 必须是数字")
        if not 1 <= self.num_loops <= 40:
            raise ValueError("循环次数必须在 1–40 之间")
        if not 10 <= self.num_sampling_steps <= 400:
            raise ValueError("采样步数必须在 10–400 之间")
        if not 1 <= self.num_diffusion_samples <= 5:
            raise ValueError("扩散样本数必须在 1–5 之间")
        if not 0 <= self.seed <= 2**31 - 1:
            raise ValueError("随机种子超出允许范围")
        if not 0.0 <= self.lm_dropout <= 1.0:
            raise ValueError("LM dropout 必须在 0–1 之间")


@dataclass(frozen=True)
class EsmFold2RemoteJob:
    job_id: str
    job_name: str
    model: str
    status: str
    progress_percent: int
    record_count: int
    total_residues: int
    submitted_at: str
    updated_at: str
    remote_job_dir: str
    size_bytes: int = 0
    wait_reason: str = ""
    started_at: str = ""
    finished_at: str = ""
    job_contract_sha256: str = ""
    request_file_sha256: str = ""
    parameters: EsmFold2Parameters | None = None


@dataclass(frozen=True)
class EsmFold2EnvironmentStatus:
    ready: bool
    image: str
    container_status: str
    worker_status: str
    models_verified: bool
    root_free_bytes: int
    gpu_free_mib: int
    message: str = ""


class EsmFold2RemoteSession(Protocol):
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


def save_esmfold2_server_profile(path: Path, profile: EsmFold2ServerProfile) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(profile.persisted_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def load_esmfold2_server_profile(path: Path) -> EsmFold2ServerProfile:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("ESMFold2 服务器设置必须是 JSON 对象")
    authentication = str(payload.get("authentication", "ssh_key"))
    return EsmFold2ServerProfile(
        host=str(payload.get("host", "")),
        port=int(payload.get("port", 22)),
        username=str(payload.get("username", "")),
        authentication="password" if authentication == "password" else "ssh_key",
        private_key_path=str(payload.get("private_key_path", "")),
        remote_workspace=str(payload.get("remote_workspace", "/srv/kyno/projects/vhh/esmfold2")),
        directory_layout=str(payload.get("directory_layout", "legacy")),
        target_slug=str(payload.get("target_slug", "")),
        runtime_dir=str(payload.get("runtime_dir", "/srv/kyno/runtime/esmfold2")),
        service_dir=str(payload.get("service_dir", "/srv/kyno/services/esmfold2/current")),
    )


def profile_readiness_message(profile: EsmFold2ServerProfile) -> str:
    if not profile.host.strip():
        return "请填写服务器地址。"
    if not 1 <= profile.port <= 65535:
        return "SSH 端口必须在 1–65535 之间。"
    if not profile.username.strip():
        return "请输入用户名。"
    if profile.authentication == "ssh_key" and not profile.private_key_path.strip():
        return "请选择 SSH 私钥。"
    if profile.authentication == "password" and not profile.password:
        return "请输入密码。"
    try:
        workspace = profile.resolved_workspace()
    except ValueError as exc:
        return str(exc)
    for label, value in (
        ("服务器工作目录", workspace),
        ("运行目录", profile.runtime_dir),
        ("服务目录", profile.service_dir),
    ):
        if not value.strip().startswith("/"):
            return f"{label}必须是 Ubuntu 绝对路径。"
    return ""


def _safe_record_id(header: str, index: int, used: set[str]) -> str:
    token = re.sub(r"[^A-Za-z0-9_.-]+", "_", header.strip()).strip("_.-")
    if not token or not token[0].isalnum():
        token = f"sequence_{index:04d}"
    token = token[:64]
    if not VALID_RECORD_ID.fullmatch(token):
        token = f"sequence_{index:04d}"
    base = token
    suffix = 2
    while token.casefold() in used:
        tail = f"_{suffix}"
        token = f"{base[: 64 - len(tail)]}{tail}"
        suffix += 1
    used.add(token.casefold())
    return token


def parse_fasta(path: Path) -> list[dict[str, str]]:
    source = path.expanduser().resolve(strict=True)
    if source.is_symlink() or not source.is_file():
        raise ValueError("请选择普通 FASTA 文件")
    text = source.read_text(encoding="utf-8-sig")
    records: list[tuple[str, str]] = []
    header = ""
    sequence_parts: list[str] = []
    saw_header = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            saw_header = True
            if sequence_parts:
                records.append((header, "".join(sequence_parts)))
            header = line[1:].split(maxsplit=1)[0] if line[1:].strip() else ""
            sequence_parts = []
        else:
            sequence_parts.append("".join(line.split()).upper())
    if sequence_parts:
        records.append((header, "".join(sequence_parts)))
    if not saw_header and not records and text.strip():
        records = [("sequence_0001", "".join(text.split()).upper())]
    if not 1 <= len(records) <= MAX_RECORDS:
        raise ValueError(f"FASTA 必须包含 1–{MAX_RECORDS} 条序列")
    used: set[str] = set()
    normalized: list[dict[str, str]] = []
    total_residues = 0
    for index, (raw_id, sequence) in enumerate(records, start=1):
        if not 10 <= len(sequence) <= 2048:
            raise ValueError(f"第 {index} 条序列长度必须在 10–2048 aa 之间")
        if not VALID_SEQUENCE.fullmatch(sequence):
            raise ValueError(f"第 {index} 条序列含有不支持的氨基酸字符")
        total_residues += len(sequence)
        normalized.append({"id": _safe_record_id(raw_id, index, used), "sequence": sequence})
    if total_residues > MAX_TOTAL_RESIDUES:
        raise ValueError(f"批次总残基数不能超过 {MAX_TOTAL_RESIDUES}")
    return normalized


def build_paired_complex_records(
    target_fasta_path: Path,
    vhh_fasta_path: Path,
) -> list[dict[str, str]]:
    """Pair one target protein with every VHH as native ESMFold2 entities A/B."""

    targets = parse_fasta(target_fasta_path)
    if len(targets) != 1:
        raise ValueError("复合物预测的靶蛋白 FASTA 必须且只能包含 1 条序列")
    binders = parse_fasta(vhh_fasta_path)
    target_sequence = targets[0]["sequence"]
    records = [
        {"id": binder["id"], "sequence": f"{target_sequence}:{binder['sequence']}"}
        for binder in binders
    ]
    total_residues = sum(
        len(target_sequence) + len(binder["sequence"]) for binder in binders
    )
    if total_residues > MAX_TOTAL_RESIDUES:
        raise ValueError(f"复合物批次总残基数不能超过 {MAX_TOTAL_RESIDUES}")
    return records


def _normalize_request_records(records: list[dict[str, str]]) -> list[dict[str, str]]:
    if not 1 <= len(records) <= MAX_RECORDS:
        raise ValueError(f"ESMFold2 请求必须包含 1–{MAX_RECORDS} 条记录")
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    total_residues = 0
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict) or set(record) != {"id", "sequence"}:
            raise ValueError(f"ESMFold2 第 {index} 条记录结构无效")
        record_id = str(record["id"]).strip()
        if not VALID_RECORD_ID.fullmatch(record_id):
            raise ValueError(f"ESMFold2 第 {index} 条记录 ID 无效")
        if record_id.casefold() in seen_ids:
            raise ValueError(f"ESMFold2 记录 ID 重复：{record_id}")
        seen_ids.add(record_id.casefold())
        raw_entities = str(record["sequence"]).split(":")
        if not 1 <= len(raw_entities) <= 16:
            raise ValueError("ESMFold2 每条记录必须包含 1–16 个蛋白实体")
        entities: list[str] = []
        for entity_index, raw_entity in enumerate(raw_entities, start=1):
            sequence = "".join(raw_entity.split()).upper().rstrip("*")
            if not 10 <= len(sequence) <= 2048:
                raise ValueError(
                    f"ESMFold2 第 {index} 条记录的实体 {entity_index} 长度必须在 10–2048 aa 之间"
                )
            if not VALID_SEQUENCE.fullmatch(sequence):
                raise ValueError(
                    f"ESMFold2 第 {index} 条记录的实体 {entity_index} 含不支持字符"
                )
            total_residues += len(sequence)
            entities.append(sequence)
        normalized.append({"id": record_id, "sequence": ":".join(entities)})
    if total_residues > MAX_TOTAL_RESIDUES:
        raise ValueError(f"ESMFold2 批次总残基数不能超过 {MAX_TOTAL_RESIDUES}")
    return normalized


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


@dataclass(frozen=True)
class _JobRecordSnapshot:
    stat_signature: tuple[int, int, int, int, int]
    content: bytes


def _stat_signature(metadata: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _typed_json_equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if not isinstance(right, dict) or set(left) != set(right):
            return False
        return all(_typed_json_equal(value, right[key]) for key, value in left.items())
    if isinstance(left, list):
        return (
            isinstance(right, list)
            and len(left) == len(right)
            and all(
                _typed_json_equal(left_item, right_item)
                for left_item, right_item in zip(left, right, strict=True)
            )
        )
    return left == right


def _read_job_record(path: Path) -> tuple[dict[str, Any], _JobRecordSnapshot] | None:
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeError("本地 ESMFold2 任务记录无法安全读取") from exc
    if _is_link_or_reparse(path) or not stat.S_ISREG(before.st_mode):
        raise RuntimeError("本地 ESMFold2 任务记录不是普通文件")
    try:
        content = path.read_bytes()
        after = path.lstat()
    except OSError as exc:
        raise RuntimeError("本地 ESMFold2 任务记录无法安全读取") from exc
    if (
        _is_link_or_reparse(path)
        or not stat.S_ISREG(after.st_mode)
        or _stat_signature(before) != _stat_signature(after)
        or len(content) != after.st_size
    ):
        raise RuntimeError("本地 ESMFold2 任务记录在读取期间发生变化")
    try:
        decoded = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("本地 ESMFold2 任务记录无效") from exc
    if not isinstance(decoded, dict):
        raise RuntimeError("本地 ESMFold2 任务记录无效")
    return decoded, _JobRecordSnapshot(_stat_signature(after), content)


def _job_record_snapshot_matches(path: Path, expected: _JobRecordSnapshot) -> bool:
    try:
        metadata = path.lstat()
        if (
            _is_link_or_reparse(path)
            or not stat.S_ISREG(metadata.st_mode)
            or _stat_signature(metadata) != expected.stat_signature
        ):
            return False
        return path.read_bytes() == expected.content
    except OSError:
        return False


def _write_job_record(
    path: Path,
    payload: dict[str, Any],
    *,
    expected: _JobRecordSnapshot | None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    try:
        if expected is None:
            try:
                os.link(temporary, path)
            except FileExistsError as exc:
                raise RuntimeError("本地 ESMFold2 任务记录被并发创建") from exc
        else:
            if not _job_record_snapshot_matches(path, expected):
                raise RuntimeError("本地 ESMFold2 任务记录在更新前发生变化")
            temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _file_sha256(path: Path) -> str:
    digest_builder = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest_builder.update(block)
    return digest_builder.hexdigest()


def _is_link_or_reparse(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except OSError:
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(metadata, "st_file_attributes", 0)
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & reparse_flag)


def _safe_download_file(root: Path, relative: PurePosixPath) -> Path | None:
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if _is_link_or_reparse(current):
            return None
        try:
            metadata = current.lstat()
        except OSError:
            return None
        is_last = index == len(relative.parts) - 1
        if (is_last and not stat.S_ISREG(metadata.st_mode)) or (
            not is_last and not stat.S_ISDIR(metadata.st_mode)
        ):
            return None
    return current


def _closed_download_tree(root: Path, *, manifest_path: Path) -> tuple[set[str], set[str]] | None:
    if _is_link_or_reparse(root):
        return None
    files: set[str] = set()
    directories: set[str] = set()
    pending = [root]
    try:
        while pending:
            directory = pending.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if _is_link_or_reparse(path):
                        return None
                    metadata = entry.stat(follow_symlinks=False)
                    relative = path.relative_to(root).as_posix()
                    if stat.S_ISREG(metadata.st_mode):
                        if path != manifest_path:
                            files.add(relative)
                    elif stat.S_ISDIR(metadata.st_mode):
                        directories.add(relative)
                        pending.append(path)
                    else:
                        return None
    except OSError:
        return None
    return files, directories


def _parse_command_json(result: RemoteCommandResult, action: str) -> Any:
    if result.exit_code != 0:
        message = result.stderr.strip() or result.stdout.strip() or "服务器没有返回详细原因"
        normalized = " ".join(message.split())
        redacted = REMOTE_SEQUENCE_PATTERN.sub("<redacted-sequence>", normalized)
        if len(redacted) > 500:
            redacted = redacted[:500] + "…"
        raise RuntimeError(f"ESMFold2 {action}失败：{redacted}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ESMFold2 {action}返回了无效响应") from exc


def _valid_rfc3339_utc(value: object, *, allow_empty: bool = False) -> bool:
    if allow_empty and value == "":
        return True
    if not isinstance(value, str) or not RFC3339_UTC.fullmatch(value):
        return False
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return parsed.tzinfo == UTC


def _parse_parameters(raw_parameters: object) -> EsmFold2Parameters:
    if not isinstance(raw_parameters, dict) or set(raw_parameters) != ESMFOLD2_PARAMETER_KEYS:
        raise RuntimeError("ESMFold2 服务器返回了无效任务参数")
    integer_names = (
        "num_loops",
        "num_sampling_steps",
        "num_diffusion_samples",
        "seed",
    )
    if any(type(raw_parameters.get(name)) is not int for name in integer_names):
        raise RuntimeError("ESMFold2 服务器返回了无效任务参数")
    dropout = raw_parameters.get("lm_dropout")
    if isinstance(dropout, bool) or not isinstance(dropout, (int, float)):
        raise RuntimeError("ESMFold2 服务器返回了无效任务参数")
    parameters = EsmFold2Parameters(
        num_loops=raw_parameters["num_loops"],
        num_sampling_steps=raw_parameters["num_sampling_steps"],
        num_diffusion_samples=raw_parameters["num_diffusion_samples"],
        seed=raw_parameters["seed"],
        lm_dropout=float(dropout),
    )
    try:
        parameters.validate()
    except ValueError as exc:
        raise RuntimeError("ESMFold2 服务器返回了无效任务参数") from exc
    return parameters


def _job_from_dict(
    payload: dict[str, Any], *, expected_jobs_root: str | None = None
) -> EsmFold2RemoteJob:
    job_id = str(payload.get("job_id", ""))
    remote_job_dir = str(payload.get("remote_job_dir", ""))
    if not VALID_JOB_ID.fullmatch(job_id):
        raise RuntimeError("ESMFold2 服务器返回了无效任务标识")
    expected_remote_job_dir = (
        posixpath.join(expected_jobs_root.rstrip("/"), job_id)
        if expected_jobs_root is not None
        else ""
    )
    if (
        not remote_job_dir.startswith("/")
        or posixpath.basename(remote_job_dir) != job_id
        or (expected_jobs_root is not None and remote_job_dir != expected_remote_job_dir)
    ):
        raise RuntimeError("ESMFold2 服务器返回了无效任务目录")
    job_name = payload.get("job_name", job_id)
    model = payload.get("model")
    status = payload.get("status")
    progress_percent = payload.get("progress_percent", 0)
    record_count = payload.get("record_count")
    total_residues = payload.get("total_residues", 0)
    size_bytes = payload.get("size_bytes", 0)
    submitted_at = payload.get("submitted_at")
    updated_at = payload.get("updated_at", submitted_at)
    started_at = payload.get("started_at", "")
    finished_at = payload.get("finished_at", "")
    wait_reason = payload.get("wait_reason", "")
    if not isinstance(job_name, str) or not VALID_JOB_NAME.fullmatch(job_name):
        raise RuntimeError("ESMFold2 服务器返回了无效任务名称")
    if not isinstance(model, str) or model not in {"fast", "full"}:
        raise RuntimeError("ESMFold2 服务器返回了无效任务模型")
    if not isinstance(status, str) or status not in {
        "queued",
        "running",
        "completed",
        "completed_with_errors",
        "failed",
    }:
        raise RuntimeError("ESMFold2 服务器返回了无效任务状态")
    if (
        type(progress_percent) is not int
        or not 0 <= progress_percent <= 100
        or type(record_count) is not int
        or not 1 <= record_count <= MAX_RECORDS
        or type(total_residues) is not int
        or not 0 <= total_residues <= MAX_TOTAL_RESIDUES
        or type(size_bytes) is not int
        or size_bytes < 0
    ):
        raise RuntimeError("ESMFold2 服务器返回了无效任务计数")
    if (
        not isinstance(submitted_at, str)
        or not _valid_rfc3339_utc(submitted_at)
        or not isinstance(updated_at, str)
        or not _valid_rfc3339_utc(updated_at)
        or not _valid_rfc3339_utc(started_at, allow_empty=True)
        or not _valid_rfc3339_utc(finished_at, allow_empty=True)
        or not isinstance(wait_reason, str)
        or wait_reason not in WAIT_REASONS
    ):
        raise RuntimeError("ESMFold2 服务器返回了无效任务时间或等待状态")
    parameters = _parse_parameters(payload.get("parameters"))
    job_contract_sha256 = payload.get("job_contract_sha256")
    request_file_sha256 = payload.get("request_file_sha256")
    if (
        not isinstance(job_contract_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", job_contract_sha256)
        or not isinstance(request_file_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", request_file_sha256)
    ):
        raise RuntimeError("ESMFold2 服务器返回了无效任务身份")
    return EsmFold2RemoteJob(
        job_id=job_id,
        job_name=job_name,
        model=model,
        status=status,
        progress_percent=progress_percent,
        record_count=record_count,
        total_residues=total_residues,
        submitted_at=submitted_at,
        updated_at=updated_at,
        remote_job_dir=remote_job_dir,
        size_bytes=size_bytes,
        wait_reason=wait_reason,
        started_at=started_at,
        finished_at=finished_at,
        job_contract_sha256=job_contract_sha256,
        request_file_sha256=request_file_sha256,
        parameters=parameters,
    )


class EsmFold2RemoteService:
    def __init__(
        self,
        session: EsmFold2RemoteSession,
        *,
        state_dir: Path,
        prepared_dir: Path,
        download_dir: Path,
    ) -> None:
        self.session = session
        self.state_dir = state_dir
        self.prepared_dir = prepared_dir
        self.download_dir = download_dir

    @staticmethod
    def _queuectl(profile: EsmFold2ServerProfile) -> str:
        return posixpath.join(profile.service_dir.rstrip("/"), "bin", "queuectl.py")

    def submit(
        self,
        profile: EsmFold2ServerProfile,
        fasta_path: Path,
        job_name: str,
        *,
        target_fasta_path: Path | None = None,
        model: ModelKind = "fast",
        parameters: EsmFold2Parameters | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> EsmFold2RemoteJob:
        records = (
            build_paired_complex_records(target_fasta_path, fasta_path)
            if target_fasta_path is not None
            else parse_fasta(fasta_path)
        )
        return self.submit_records(
            profile,
            records=records,
            job_name=job_name,
            model=model,
            parameters=parameters,
            progress=progress,
            local_input=fasta_path,
        )

    def submit_records(
        self,
        profile: EsmFold2ServerProfile,
        *,
        records: list[dict[str, str]],
        job_name: str,
        model: ModelKind = "fast",
        parameters: EsmFold2Parameters | None = None,
        progress: Callable[[int, int], None] | None = None,
        local_input: Path | None = None,
    ) -> EsmFold2RemoteJob:
        """Submit already grouped monomer/complex records through the same closed queue."""

        readiness = profile_readiness_message(profile)
        if readiness:
            raise ValueError(readiness)
        job_name = job_name.strip()
        if not VALID_JOB_NAME.fullmatch(job_name):
            raise ValueError("任务名需为 3–80 位小写字母、数字、下划线或连字符")
        if model not in {"fast", "full"}:
            raise ValueError("未知 ESMFold2 模型")
        selected_parameters = parameters or EsmFold2Parameters()
        selected_parameters.validate()
        normalized_records = _normalize_request_records(records)
        request = {
            "schema_version": 1,
            "job_name": job_name,
            "model": model,
            "parameters": asdict(selected_parameters),
            "records": normalized_records,
        }
        local_request = self.prepared_dir / job_name / "request.json"
        if local_request.exists():
            existing = json.loads(local_request.read_text(encoding="utf-8"))
            if existing != request:
                raise FileExistsError("同名本地提交包已存在且内容不同，请更换任务名")
        else:
            _atomic_json(local_request, request)
        token = uuid.uuid4().hex
        remote_input = posixpath.join(
            profile.runtime_dir.rstrip("/"), "staging", f"upload-{token}.json"
        )
        self.session.upload_file(local_request, remote_input, progress=progress)
        command = " ".join(
            (
                "set -eu;",
                f"trap {shlex.quote(f'rm -f -- {shlex.quote(remote_input)}')} EXIT;",
                "chmod 600 --",
                shlex.quote(remote_input) + ";",
                "python3",
                shlex.quote(self._queuectl(profile)),
                "--workspace",
                shlex.quote(profile.resolved_workspace().rstrip("/")),
                "--runtime",
                shlex.quote(profile.runtime_dir.rstrip("/")),
                "submit",
                "--input",
                shlex.quote(remote_input),
            )
        )
        payload = _parse_command_json(self.session.run(command, timeout=90), "提交")
        if not isinstance(payload, dict) or set(payload) != SUBMIT_RESPONSE_KEYS:
            raise RuntimeError("ESMFold2 提交响应不符合公开合同")
        if payload.get("model") != model or payload.get("parameters") != asdict(
            selected_parameters
        ):
            raise RuntimeError("ESMFold2 提交响应身份与上传请求不一致")
        if payload.get("request_file_sha256") != _file_sha256(local_request):
            raise RuntimeError("ESMFold2 提交响应未绑定已上传请求")
        if (
            payload.get("status") != "queued"
            or type(payload.get("record_count")) is not int
            or payload.get("record_count") != len(normalized_records)
        ):
            raise RuntimeError("ESMFold2 提交响应记录数或状态与请求不一致")
        payload.update(
            {
                "job_name": job_name,
                "model": model,
                "total_residues": sum(
                    sum(len(entity) for entity in item["sequence"].split(":"))
                    for item in normalized_records
                ),
                "updated_at": payload.get("submitted_at", ""),
            }
        )
        job = _job_from_dict(
            payload,
            expected_jobs_root=posixpath.join(profile.resolved_workspace().rstrip("/"), "jobs"),
        )
        self._save_job_record(job, local_input=local_input)
        if profile.directory_layout.strip() == "canonical_v1":
            try:
                validate_submission_plan(
                    self.session,
                    target_slug=profile.target_slug.strip(),
                    engine="esmfold2",
                    task_name=job.job_id,
                    expected_job_dir=job.remote_job_dir,
                    request_sha256=job.request_file_sha256,
                )
                stamp_existing_submission(
                    self.session,
                    target_slug=profile.target_slug.strip(),
                    engine="esmfold2",
                    task_name=job.job_id,
                    expected_job_dir=job.remote_job_dir,
                    request_sha256=job.request_file_sha256,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"ESMFold2 任务 {job.job_id} 已进入服务器队列，但来源回执登记失败；"
                    "请同步服务器任务，切勿重复提交。"
                ) from exc
        return job

    def submit_request_file(
        self,
        profile: EsmFold2ServerProfile,
        path: Path,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> EsmFold2RemoteJob:
        """Validate and submit one previously generated KYNO ESMFold2 request JSON."""

        source = path.expanduser().resolve()
        if not source.is_file() or source.suffix.casefold() != ".json":
            raise ValueError("请选择 ESMFold2 request JSON 文件")
        try:
            payload = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("无法读取 ESMFold2 request JSON") from exc
        if not isinstance(payload, dict) or set(payload) != {
            "schema_version",
            "job_name",
            "model",
            "parameters",
            "records",
        }:
            raise ValueError("ESMFold2 request JSON 结构不受支持")
        if payload.get("schema_version") != 1:
            raise ValueError("ESMFold2 request JSON 版本不受支持")
        model = payload.get("model")
        if model not in {"fast", "full"}:
            raise ValueError("ESMFold2 request JSON 模型无效")
        raw_parameters = payload.get("parameters")
        if not isinstance(raw_parameters, dict) or set(raw_parameters) != ESMFOLD2_PARAMETER_KEYS:
            raise ValueError("ESMFold2 request JSON 参数结构不受支持")
        try:
            parameters = EsmFold2Parameters(
                num_loops=raw_parameters["num_loops"],
                num_sampling_steps=raw_parameters["num_sampling_steps"],
                num_diffusion_samples=raw_parameters["num_diffusion_samples"],
                seed=raw_parameters["seed"],
                lm_dropout=raw_parameters["lm_dropout"],
            )
        except (KeyError, TypeError) as exc:
            raise ValueError("ESMFold2 request JSON 参数无效") from exc
        records = payload.get("records")
        if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
            raise ValueError("ESMFold2 request JSON records 无效")
        return self.submit_records(
            profile,
            records=records,  # type: ignore[arg-type]
            job_name=str(payload.get("job_name", "")),
            model=model,
            parameters=parameters,
            progress=progress,
            local_input=source,
        )

    def sync_jobs(self, profile: EsmFold2ServerProfile) -> list[EsmFold2RemoteJob]:
        command = " ".join(
            (
                "python3",
                shlex.quote(self._queuectl(profile)),
                "--workspace",
                shlex.quote(profile.resolved_workspace().rstrip("/")),
                "--runtime",
                shlex.quote(profile.runtime_dir.rstrip("/")),
                "list",
            )
        )
        payload = _parse_command_json(self.session.run(command, timeout=60), "同步")
        if not isinstance(payload, list):
            raise RuntimeError("ESMFold2 同步响应不是列表")
        if any(not isinstance(item, dict) or set(item) != JOB_SUMMARY_KEYS for item in payload):
            raise RuntimeError("ESMFold2 同步响应不符合公开合同")
        expected_jobs_root = posixpath.join(profile.resolved_workspace().rstrip("/"), "jobs")
        jobs = [_job_from_dict(item, expected_jobs_root=expected_jobs_root) for item in payload]
        job_ids = [job.job_id for job in jobs]
        if len(job_ids) != len(set(job_ids)):
            raise RuntimeError("ESMFold2 同步响应包含重复任务标识")
        for job in jobs:
            self._save_job_record(job)
        return jobs

    def get_status(self, profile: EsmFold2ServerProfile, job_id: str) -> EsmFold2RemoteJob:
        if not VALID_JOB_ID.fullmatch(job_id):
            raise ValueError("ESMFold2 任务标识无效")
        command = " ".join(
            (
                "python3",
                shlex.quote(self._queuectl(profile)),
                "--workspace",
                shlex.quote(profile.resolved_workspace().rstrip("/")),
                "--runtime",
                shlex.quote(profile.runtime_dir.rstrip("/")),
                "status",
                "--job-id",
                shlex.quote(job_id),
            )
        )
        payload = _parse_command_json(self.session.run(command, timeout=60), "读取状态")
        if not isinstance(payload, dict) or set(payload) != JOB_SUMMARY_KEYS:
            raise RuntimeError("ESMFold2 状态响应不符合公开合同")
        if payload.get("job_id") != job_id:
            raise RuntimeError("ESMFold2 状态响应返回了其他任务")
        job = _job_from_dict(
            payload,
            expected_jobs_root=posixpath.join(profile.resolved_workspace().rstrip("/"), "jobs"),
        )
        self._save_job_record(job)
        return job

    def check_environment(self, profile: EsmFold2ServerProfile) -> EsmFold2EnvironmentStatus:
        checker = posixpath.join(profile.service_dir.rstrip("/"), "bin", "healthcheck.py")
        payload = _parse_command_json(
            self.session.run(f"python3 {shlex.quote(checker)}", timeout=60), "环境检查"
        )
        if not isinstance(payload, dict):
            raise RuntimeError("ESMFold2 环境检查响应不是对象")
        return EsmFold2EnvironmentStatus(
            ready=bool(payload.get("ready", False)),
            image=str(payload.get("image", "")),
            container_status=str(payload.get("container_status", "")),
            worker_status=str(payload.get("worker_status", "")),
            models_verified=bool(payload.get("models_verified", False)),
            root_free_bytes=int(payload.get("root_free_bytes", 0)),
            gpu_free_mib=int(payload.get("gpu_free_mib", 0)),
            message=str(payload.get("message", "")),
        )

    def download_results(
        self,
        job: EsmFold2RemoteJob,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> Path:
        if job.status not in {"completed", "completed_with_errors"}:
            raise ValueError("只有已完成任务可以下载")
        expected_identity = self._load_download_identity(job)
        if expected_identity is None:
            raise RuntimeError("本地任务缺少结果身份，请先同步任务状态后重试")
        destination = self.download_dir / job.job_id
        if destination.exists():
            if self._verify_download(
                destination,
                expected_job_id=job.job_id,
                expected_identity=expected_identity,
            ):
                return destination
            raise FileExistsError("本地下载目录已存在但校验失败，未覆盖原文件")
        temporary = self.download_dir / f".{job.job_id}.{uuid.uuid4().hex}.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.mkdir()
        try:
            self.session.download_tree(
                posixpath.join(job.remote_job_dir.rstrip("/"), "output"),
                temporary,
                progress=progress,
            )
            if not self._verify_download(
                temporary,
                expected_job_id=job.job_id,
                expected_identity=expected_identity,
            ):
                raise RuntimeError("下载完成但 SHA-256 校验失败")
            temporary.replace(destination)
        except BaseException:
            if temporary.is_symlink():
                temporary.unlink()
            elif temporary.exists():
                shutil.rmtree(temporary)
            raise
        return destination

    def _load_download_identity(self, job: EsmFold2RemoteJob) -> dict[str, object] | None:
        record_path = self.state_dir / f"{job.job_id}.json"
        try:
            loaded = _read_job_record(record_path)
        except RuntimeError:
            return None
        if loaded is None:
            return None
        record, _snapshot = loaded
        try:
            parameters = _parse_parameters(record.get("parameters"))
        except RuntimeError:
            return None
        job_contract_sha256 = record.get("job_contract_sha256")
        request_file_sha256 = record.get("request_file_sha256")
        if (
            record.get("job_id") != job.job_id
            or record.get("model") != job.model
            or not isinstance(job_contract_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", job_contract_sha256)
            or not isinstance(request_file_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_file_sha256)
        ):
            return None
        job_has_identity = bool(
            job.job_contract_sha256 or job.request_file_sha256 or job.parameters is not None
        )
        if job_has_identity and (
            job.job_contract_sha256 != job_contract_sha256
            or job.request_file_sha256 != request_file_sha256
            or job.parameters is None
            or job.parameters != parameters
        ):
            return None
        return {
            "engine": "esmfold2",
            "job_id": job.job_id,
            "job_contract_sha256": job_contract_sha256,
            "request_file_sha256": request_file_sha256,
            "model": job.model,
            "parameters": asdict(parameters),
        }

    @staticmethod
    def _verify_download(
        destination: Path,
        *,
        expected_job_id: str,
        expected_identity: dict[str, object] | None = None,
    ) -> bool:
        if _is_link_or_reparse(destination) or not destination.is_dir():
            return False
        manifest_path = _safe_download_file(destination, PurePosixPath("output-manifest.json"))
        if manifest_path is None:
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                return False
            schema_version = manifest.get("schema_version")
            if type(schema_version) is int and schema_version == 2:
                if set(manifest) != OUTPUT_MANIFEST_V2_KEYS or expected_identity is None:
                    return False
                manifest_parameters = _parse_parameters(manifest.get("parameters"))
                expected_parameters = _parse_parameters(expected_identity.get("parameters"))
                if manifest_parameters != expected_parameters:
                    return False
                if any(
                    manifest.get(key) != value
                    for key, value in expected_identity.items()
                    if key != "parameters"
                ):
                    return False
                if not _valid_rfc3339_utc(manifest.get("generated_at")):
                    return False
            else:
                return False
            files = manifest["files"]
        except (OSError, KeyError, json.JSONDecodeError, RuntimeError, TypeError):
            return False
        if not isinstance(files, list):
            return False
        listed_paths: list[str] = []
        for item in files:
            if not isinstance(item, dict) or set(item) != OUTPUT_FILE_KEYS:
                return False
            try:
                raw_relative = item["path"]
                if not isinstance(raw_relative, str):
                    return False
                pure_relative = PurePosixPath(raw_relative)
                if (
                    "\\" in raw_relative
                    or pure_relative.is_absolute()
                    or not pure_relative.parts
                    or any(part in {"", ".", ".."} for part in raw_relative.split("/"))
                ):
                    return False
                relative = Path(*pure_relative.parts)
                expected_size = item["size"]
                expected_sha256 = item["sha256"]
            except (KeyError, TypeError):
                return False
            if relative.is_absolute() or ".." in relative.parts:
                return False
            if (
                type(expected_size) is not int
                or expected_size < 0
                or not isinstance(expected_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
            ):
                return False
            listed_paths.append(relative.as_posix())
            path = _safe_download_file(destination, pure_relative)
            if path is None or path.stat().st_size != expected_size:
                return False
            if _file_sha256(path) != expected_sha256:
                return False
        tree = _closed_download_tree(destination, manifest_path=manifest_path)
        if tree is None:
            return False
        actual_paths, actual_directories = tree
        expected_directories: set[str] = set()
        for listed in listed_paths:
            parent = PurePosixPath(listed).parent
            while parent != PurePosixPath("."):
                expected_directories.add(parent.as_posix())
                parent = parent.parent
        return (
            len(listed_paths) == len(set(listed_paths))
            and set(listed_paths) == actual_paths
            and expected_directories == actual_directories
        )

    def _save_job_record(self, job: EsmFold2RemoteJob, *, local_input: Path | None = None) -> None:
        path = self.state_dir / f"{job.job_id}.json"
        payload = asdict(job)
        payload["local_input"] = (
            str(local_input.expanduser().resolve()) if local_input is not None else ""
        )
        loaded = _read_job_record(path)
        expected: _JobRecordSnapshot | None = None
        if loaded is not None:
            existing, expected = loaded
            expected_keys = set(payload)
            if set(existing) not in (expected_keys, expected_keys - {"local_input"}):
                raise RuntimeError("本地 ESMFold2 任务记录字段无效")
            existing_local_input = existing.get("local_input", "")
            if not isinstance(existing_local_input, str):
                raise RuntimeError("本地 ESMFold2 任务记录字段无效")
            if any(
                not _typed_json_equal(existing.get(key), payload.get(key))
                for key in JOB_RECORD_IMMUTABLE_KEYS
            ):
                raise RuntimeError("本地 ESMFold2 任务身份与服务器状态冲突")
            payload["local_input"] = existing_local_input
        _write_job_record(path, payload, expected=expected)


def format_size(size_bytes: int) -> str:
    value = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


__all__ = [
    "EsmFold2EnvironmentStatus",
    "EsmFold2Parameters",
    "EsmFold2RemoteJob",
    "EsmFold2RemoteService",
    "EsmFold2ServerProfile",
    "ModelKind",
    "format_size",
    "load_esmfold2_server_profile",
    "parse_fasta",
    "profile_readiness_message",
    "save_esmfold2_server_profile",
]
