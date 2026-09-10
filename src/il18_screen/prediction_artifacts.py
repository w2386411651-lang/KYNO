"""Verified single-structure downloads for managed prediction projects."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from .server_projects import parse_remote_json_document

PredictionEngine = Literal["alphafold3", "boltz2"]
APPROVED_COLD_ARCHIVE_ROOTS = ("/opt/ai-disk2/kyno-archive/v1/projects/vhh",)
_MAX_STRUCTURE_BYTES = 2 * 1024 * 1024 * 1024


class PredictionArtifactSession(Protocol):
    def run(self, command: str, *, timeout: float | None = None) -> object: ...

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class PredictionStructureArtifact:
    engine: PredictionEngine
    job_id: str
    relative_path: str
    remote_path: str
    size_bytes: int
    sha256: str
    companion_relative_path: str
    companion_sha256: str


@dataclass(frozen=True)
class PredictionStructureDownloadReceipt:
    path: Path
    size_bytes: int
    sha256: str
    companion_relative_path: str
    companion_sha256: str
    reused_existing: bool = False


def _validate_safe_relative_path(
    value: str,
    *,
    allowed_suffixes: frozenset[str],
) -> PurePosixPath:
    raw = value.strip()
    candidate = PurePosixPath(raw)
    if (
        not raw
        or len(raw) > 4096
        or any(ord(char) < 32 for char in raw)
        or "\\" in raw
        or candidate.is_absolute()
        or raw != candidate.as_posix()
        or any(part in {"", ".", ".."} for part in candidate.parts)
        or candidate.suffix.casefold() not in allowed_suffixes
    ):
        raise ValueError("预测结构必须使用受管 output 目录内的安全相对路径")
    return candidate


def validate_prediction_relative_path(value: str) -> PurePosixPath:
    """Accept only a non-escaping CIF/PDB path beneath a managed output root."""

    return _validate_safe_relative_path(
        value,
        allowed_suffixes=frozenset({".cif", ".pdb"}),
    )


def _remote_probe_script() -> str:
    return r"""
import hashlib
import json
import math
import os
import pathlib
import re
import stat
import sys

root_path = pathlib.Path(sys.argv[1])
job_id = sys.argv[4]
approved_archive_roots = tuple(pathlib.Path(value) for value in sys.argv[5:])
job_path = root_path.parent
if root_path.is_symlink():
    raise SystemExit("OUTPUT_ROOT_SYMLINK_REJECTED")
job_path_is_link = job_path.is_symlink()
job_root = job_path.resolve(strict=True)
if job_path_is_link:
    approved = False
    for allowed_path in approved_archive_roots:
        try:
            allowed = allowed_path.resolve(strict=True)
            job_root.relative_to(allowed)
        except (FileNotFoundError, ValueError):
            continue
        approved = True
        break
    if not approved or job_root.name != job_id:
        raise SystemExit("UNAPPROVED_COLD_ARCHIVE_LINK")
root = root_path.resolve(strict=True)
if root.parent != job_root:
    raise SystemExit("OUTPUT_ROOT_ESCAPE_REJECTED")
relative_text = sys.argv[2]
engine = sys.argv[3]
relative = pathlib.PurePosixPath(relative_text)
if (
    not relative_text
    or "\\" in relative_text
    or relative.is_absolute()
    or any(part in {"", ".", ".."} for part in relative.parts)
):
    raise SystemExit("INVALID_RELATIVE_PATH")

cursor = root
for part in relative.parts:
    cursor = cursor / part
    if cursor.is_symlink():
        raise SystemExit("SYMLINK_REJECTED")
target = cursor.resolve(strict=True)
try:
    target.relative_to(root)
except ValueError:
    raise SystemExit("PATH_ESCAPE_REJECTED")
if target.suffix.casefold() not in {".cif", ".pdb"}:
    raise SystemExit("UNSUPPORTED_STRUCTURE_FORMAT")

if engine == "boltz2":
    match = re.fullmatch(r"(?P<stem>.+)_model_(?P<model>\d+)\.(?:cif|pdb)", target.name, re.I)
    if match is None:
        raise SystemExit("NOT_A_BOLTZ_PREDICTION")
    companion = target.with_name(
        f"confidence_{match.group('stem')}_model_{match.group('model')}.json"
    )
elif engine == "alphafold3":
    stem = target.stem
    if stem == "model":
        companion = target.with_name("summary_confidences.json")
    elif stem.endswith("_model"):
        companion = target.with_name(stem[:-6] + "_summary_confidences.json")
    else:
        raise SystemExit("NOT_AN_AF3_PREDICTION")
else:
    raise SystemExit("UNSUPPORTED_ENGINE")

def open_regular(path, missing_message):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise SystemExit(missing_message)
    opened_stat = os.fstat(descriptor)
    if not stat.S_ISREG(opened_stat.st_mode) or opened_stat.st_nlink != 1:
        os.close(descriptor)
        raise SystemExit("NOT_A_UNIQUE_REGULAR_FILE")
    return descriptor, opened_stat

target_fd, target_stat = open_regular(target, "NOT_A_REGULAR_FILE")
if target_stat.st_size <= 0 or target_stat.st_size > 2 * 1024 * 1024 * 1024:
    os.close(target_fd)
    raise SystemExit("INVALID_STRUCTURE_SIZE")
companion_fd, _companion_stat = open_regular(
    companion,
    "MISSING_CONFIDENCE_COMPANION",
)
if _companion_stat.st_size <= 1 or _companion_stat.st_size > 16 * 1024 * 1024:
    os.close(companion_fd)
    os.close(target_fd)
    raise SystemExit("INVALID_CONFIDENCE_SIZE")
with os.fdopen(companion_fd, "rb") as handle:
    companion_bytes = handle.read()
try:
    confidence = json.loads(companion_bytes.decode("utf-8"))
except (UnicodeDecodeError, json.JSONDecodeError):
    os.close(target_fd)
    raise SystemExit("INVALID_CONFIDENCE_COMPANION")
metric_names = (
    ("ptm", "iptm", "ranking_score")
    if engine == "alphafold3"
    else ("confidence_score", "ptm", "iptm")
)
if not isinstance(confidence, dict) or not any(
    isinstance(confidence.get(name), (int, float))
    and not isinstance(confidence.get(name), bool)
    and math.isfinite(confidence[name])
    for name in metric_names
):
    os.close(target_fd)
    raise SystemExit("INVALID_CONFIDENCE_COMPANION")

digest = hashlib.sha256()
with os.fdopen(target_fd, "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
companion_digest = hashlib.sha256(companion_bytes).hexdigest()
print(json.dumps({
    "relative_path": relative.as_posix(),
    "size_bytes": target_stat.st_size,
    "sha256": digest.hexdigest(),
    "companion_relative_path": companion.relative_to(root).as_posix(),
    "companion_sha256": companion_digest,
}, sort_keys=True, separators=(",", ":")))
""".strip()


def inspect_remote_prediction_structure(
    session: PredictionArtifactSession,
    *,
    engine: PredictionEngine,
    job_id: str,
    output_root: str,
    relative_path: str,
    approved_archive_roots: tuple[str, ...] = APPROVED_COLD_ARCHIVE_ROOTS,
) -> PredictionStructureArtifact:
    """Re-validate one proposed result path and bind it to its remote bytes."""

    validated = validate_prediction_relative_path(relative_path)
    command = " ".join(
        (
            "python3 -c",
            shlex.quote(_remote_probe_script()),
            shlex.quote(output_root),
            shlex.quote(validated.as_posix()),
            shlex.quote(engine),
            shlex.quote(job_id),
            *(shlex.quote(root) for root in approved_archive_roots),
        )
    )
    result = session.run(command, timeout=30)
    exit_code = int(getattr(result, "exit_code", 1))
    stdout = str(getattr(result, "stdout", ""))
    stderr = str(getattr(result, "stderr", ""))
    if exit_code != 0:
        detail = stderr.strip() or stdout.strip() or "服务器未返回结构校验详情"
        raise RuntimeError(f"预测结构真实性校验失败：{detail}")
    try:
        payload = parse_remote_json_document(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("服务器返回的结构校验回执不是有效 JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "companion_relative_path",
        "companion_sha256",
        "relative_path",
        "size_bytes",
        "sha256",
    }:
        raise RuntimeError("服务器返回的结构校验回执字段不完整")
    returned_path = str(payload["relative_path"])
    if returned_path != validated.as_posix():
        raise RuntimeError("服务器结构校验回执路径与请求不一致")
    size_value = payload["size_bytes"]
    if isinstance(size_value, bool) or not isinstance(size_value, int):
        raise RuntimeError("服务器结构校验回执大小无效")
    size_bytes = size_value
    sha256 = str(payload["sha256"]).casefold()
    companion_relative_path = str(payload["companion_relative_path"])
    companion_sha256 = str(payload["companion_sha256"]).casefold()
    _validate_safe_relative_path(
        companion_relative_path,
        allowed_suffixes=frozenset({".json"}),
    )
    if (
        size_bytes <= 0
        or size_bytes > _MAX_STRUCTURE_BYTES
        or not all(char in "0123456789abcdef" for char in sha256)
        or len(sha256) != 64
        or not all(char in "0123456789abcdef" for char in companion_sha256)
        or len(companion_sha256) != 64
    ):
        raise RuntimeError("服务器结构校验回执文件身份无效")
    return PredictionStructureArtifact(
        engine=engine,
        job_id=job_id,
        relative_path=returned_path,
        remote_path=f"{output_root.rstrip('/')}/{returned_path}",
        size_bytes=size_bytes,
        sha256=sha256,
        companion_relative_path=companion_relative_path,
        companion_sha256=companion_sha256,
    )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matching_existing_target(
    target: Path,
    artifact: PredictionStructureArtifact,
) -> bool:
    if not os.path.lexists(target):
        return False
    target_stat = target.lstat()
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    is_reparse = bool(getattr(target_stat, "st_file_attributes", 0) & reparse_flag)
    if (
        target.is_symlink()
        or is_reparse
        or not stat.S_ISREG(target_stat.st_mode)
        or target_stat.st_nlink != 1
    ):
        raise FileExistsError(f"本地目标不是唯一普通文件，已拒绝复用：{target}")
    return target_stat.st_size == artifact.size_bytes and _file_sha256(target) == artifact.sha256


def _download_receipt(
    target: Path,
    artifact: PredictionStructureArtifact,
    *,
    reused_existing: bool = False,
) -> PredictionStructureDownloadReceipt:
    return PredictionStructureDownloadReceipt(
        path=target,
        size_bytes=artifact.size_bytes,
        sha256=artifact.sha256,
        companion_relative_path=artifact.companion_relative_path,
        companion_sha256=artifact.companion_sha256,
        reused_existing=reused_existing,
    )


def download_verified_prediction_structure(
    session: PredictionArtifactSession,
    artifact: PredictionStructureArtifact,
    destination: Path,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
) -> PredictionStructureDownloadReceipt:
    """Download, verify and publish one structure without overwriting local data."""

    target = destination.expanduser()
    if target.suffix.casefold() != PurePosixPath(artifact.relative_path).suffix.casefold():
        raise ValueError("下载文件扩展名必须与服务器预测结构一致")
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        if _matching_existing_target(target, artifact):
            return _download_receipt(target, artifact, reused_existing=True)
        raise FileExistsError(f"本地文件已存在且内容不同，已拒绝覆盖：{target}")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".part",
        dir=target.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        session.download_file(artifact.remote_path, temporary, progress_callback)
        if temporary.stat().st_size != artifact.size_bytes:
            raise RuntimeError("单文件下载大小与服务器校验回执不一致")
        if _file_sha256(temporary) != artifact.sha256:
            raise RuntimeError("单文件下载 SHA-256 与服务器校验回执不一致")
        try:
            os.link(temporary, target)
        except FileExistsError as exc:
            if _matching_existing_target(target, artifact):
                return _download_receipt(target, artifact, reused_existing=True)
            raise FileExistsError(f"本地文件在下载期间已被占用，已拒绝覆盖：{target}") from exc
        except OSError as link_error:
            if os.name != "nt":
                raise RuntimeError("本机文件系统不支持安全的单文件发布") from link_error
            try:
                os.rename(temporary, target)
            except FileExistsError as exc:
                if _matching_existing_target(target, artifact):
                    return _download_receipt(target, artifact, reused_existing=True)
                raise FileExistsError(f"本地文件在下载期间已被占用，已拒绝覆盖：{target}") from exc
            except OSError as exc:
                raise RuntimeError("本机文件系统无法安全发布已校验结构") from exc
        return _download_receipt(target, artifact)
    finally:
        temporary.unlink(missing_ok=True)
