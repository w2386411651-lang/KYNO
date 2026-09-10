"""Shared server-project model and presentation helpers.

AlphaFold and Boltz-2 deliberately use the same project record, filtering,
elapsed-time and storage formatting rules.  Tool-specific modules only decide
where jobs live and which output/log patterns identify progress.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, TypedDict, TypeVar


@dataclass(frozen=True)
class ServerProject:
    job_id: str
    status: str
    remote_job_dir: str
    submitted_at: str = ""
    modified_at: str = ""
    finished_at: str = ""
    model_count: int = 0
    input_name: str = ""
    size_bytes: int = 0
    progress_percent: int | None = None
    scheduler: str = "direct"
    scheduler_id: str = ""
    local_input: str = ""
    download_balanced_bytes: int | None = None
    download_minimal_bytes: int | None = None
    download_complete_bytes: int | None = None
    download_logs_bytes: int | None = None
    scoring_profile: str = "standard"


class ServerCommandResult(Protocol):
    exit_code: int
    stdout: str
    stderr: str


class ServerProjectSession(Protocol):
    def run(self, command: str, *, timeout: float | None = None) -> ServerCommandResult: ...


class DownloadOutputGroup(TypedDict, total=False):
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    path_include: tuple[str, ...]
    path_exclude: tuple[str, ...]


class DownloadSizeRule(TypedDict):
    all_roots: tuple[str, ...]
    output_groups: tuple[DownloadOutputGroup, ...]


DownloadSizeRules = Mapping[str, DownloadSizeRule]


class ProjectRecord(Protocol):
    @property
    def job_id(self) -> str: ...

    @property
    def input_name(self) -> str: ...

    @property
    def status(self) -> str: ...


ProjectT = TypeVar("ProjectT", bound=ProjectRecord)


def format_storage_size(size_bytes: int) -> str:
    """Format server-side storage while retaining small non-zero values."""

    size = max(0, int(size_bytes))
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TB"


def server_project_elapsed_seconds(
    project: ServerProject | object,
    *,
    now: datetime | None = None,
) -> float | None:
    """Return live or final wall time for any AF3/Boltz server project."""

    submitted_at = str(getattr(project, "submitted_at", ""))
    if not submitted_at:
        return None
    status = str(getattr(project, "status", ""))
    finished_at = str(getattr(project, "finished_at", ""))
    modified_at = str(getattr(project, "modified_at", ""))
    try:
        started = datetime.fromisoformat(submitted_at)
        terminal = status in {"completed", "failed", "cancelled", "orphaned"}
        finished_text = finished_at or (modified_at if terminal else "")
        finished = datetime.fromisoformat(finished_text) if finished_text else None
    except ValueError:
        return None
    current = finished or now or datetime.now().astimezone()
    if started.tzinfo is None and current.tzinfo is not None:
        current = current.replace(tzinfo=None)
    elif started.tzinfo is not None and current.tzinfo is None:
        current = current.replace(tzinfo=started.tzinfo)
    return max(0.0, (current - started).total_seconds())


def load_persisted_submitted_times(state_dir: Path) -> dict[str, str]:
    """Load stable task start times saved by an earlier KYNO session."""

    submitted_times: dict[str, str] = {}
    if not state_dir.is_dir():
        return submitted_times
    for path in state_dir.glob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        job_id = str(payload.get("job_id", ""))
        submitted_at = str(payload.get("submitted_at", ""))
        if job_id == path.stem and _is_iso_datetime(submitted_at):
            submitted_times[job_id] = submitted_at
    return submitted_times


def _is_iso_datetime(value: str) -> bool:
    if not value:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _stable_submitted_at(
    item: Mapping[str, object],
    known_submitted_at: Mapping[str, str],
) -> str:
    remote_value = str(item.get("submitted_at", ""))
    if _is_iso_datetime(remote_value):
        return remote_value
    cached_value = known_submitted_at.get(str(item.get("job_id", "")), "")
    if _is_iso_datetime(cached_value):
        return cached_value
    created_value = str(item.get("created_at", ""))
    return created_value if _is_iso_datetime(created_value) else ""


def _submission_order_value(value: str) -> float:
    """Convert an ISO submission time into a stable sortable value."""

    try:
        return datetime.fromisoformat(value).timestamp()
    except (OSError, OverflowError, ValueError):
        return float("-inf")


def parse_remote_json_document(value: str) -> object:
    """Parse exactly one JSON document while allowing normal surrounding whitespace."""

    return json.loads(value.strip())


def filter_server_projects(
    projects: list[ProjectT],
    *,
    query: str = "",
    statuses: set[str] | None = None,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[ProjectT], int, int]:
    """Apply the common search/status/pagination behavior used by both tools."""

    needle = query.strip().casefold()
    allowed = statuses or set()
    filtered = [
        project
        for project in projects
        if (
            not needle
            or needle in project.job_id.casefold()
            or needle in project.input_name.casefold()
        )
        and (not allowed or project.status in allowed)
    ]
    filtered.sort(
        key=lambda project: _submission_order_value(
            str(getattr(project, "submitted_at", ""))
        ),
        reverse=True,
    )
    safe_size = max(1, page_size)
    page_count = max(1, (len(filtered) + safe_size - 1) // safe_size)
    safe_page = min(max(1, page), page_count)
    start = (safe_page - 1) * safe_size
    return filtered[start : start + safe_size], len(filtered), page_count


def scan_server_projects(
    session: ServerProjectSession,
    *,
    jobs_root: str,
    model_globs: tuple[str, ...],
    input_globs: tuple[str, ...],
    log_paths: tuple[str, ...],
    known_submitted_at: Mapping[str, str] | None = None,
    active_stats_ttl_seconds: int = 60,
    download_size_rules: DownloadSizeRules | None = None,
) -> list[ServerProject]:
    """Scan one Ubuntu project using a cached, tool-parameterized index."""

    script = r"""
import datetime
import fnmatch
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time

root = pathlib.Path(sys.argv[1])
model_globs = json.loads(sys.argv[2])
input_globs = json.loads(sys.argv[3])
log_paths = json.loads(sys.argv[4])
active_stats_ttl_seconds = max(10, int(sys.argv[5]))
download_size_rules = json.loads(sys.argv[6])
model_patterns = [tuple(pattern.split("/")) for pattern in model_globs]
input_patterns = [tuple(pattern.split("/")) for pattern in input_globs]
cache_version = 4
cache_name = ".kyno_project_index.json"
scan_signature = json.dumps(
    {
        "model_globs": model_globs,
        "input_globs": input_globs,
        "download_size_rules": download_size_rules,
    },
    ensure_ascii=True,
    sort_keys=True,
)


def iso_timestamp(value):
    return datetime.datetime.fromtimestamp(
        value, datetime.timezone.utc
    ).astimezone().isoformat(timespec="seconds")


def path_matches(parts, pattern):
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(path_matches(parts[index:], pattern[1:]) for index in range(len(parts) + 1))
    return bool(parts) and fnmatch.fnmatchcase(parts[0], pattern[0]) and path_matches(
        parts[1:], pattern[1:]
    )


def walk_entries(job_path):
    for current, directories, filenames in os.walk(job_path, followlinks=False):
        for name in directories + filenames:
            yield pathlib.Path(current) / name


def read_mapping(file_path):
    if not file_path.is_file():
        return {}
    try:
        value = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def cached_statistics_valid(cache):
    for field in ("size_bytes", "model_count"):
        value = cache.get(field)
        if type(value) is not int or value < 0:
            return False
    for field in (
        "download_balanced_bytes", "download_minimal_bytes",
        "download_complete_bytes", "download_logs_bytes",
    ):
        value = cache.get(field)
        if value is not None and (type(value) is not int or value < 0):
            return False
    return True


def write_cache(file_path, payload):
    temporary = file_path.with_name(file_path.name + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        temporary.replace(file_path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def direct_process_matches(job_path, scheduler_id):
    value = str(scheduler_id or "")
    if not value.isdigit():
        return False
    try:
        process_cwd = (pathlib.Path("/proc") / value / "cwd").resolve(strict=True)
        expected_cwd = job_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return process_cwd == expected_cwd


def slurm_process_status(scheduler_id):
    value = str(scheduler_id or "")
    if not value.isdigit():
        return "orphaned"
    try:
        result = subprocess.run(
            ["squeue", "-h", "-j", value, "-o", "%T"],
            capture_output=True,
            check=False,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if result.returncode != 0:
        return "unknown"
    state = (result.stdout.strip().splitlines() or [""])[0].casefold()
    if state in {"pending", "configuring"}:
        return "pending"
    if state in {"running", "completing"}:
        return "running"
    return "orphaned" if not state else "unknown"


def metadata_process_status(job_path, metadata):
    scheduler = str(metadata.get("scheduler") or "direct").casefold()
    scheduler_id = metadata.get("scheduler_id")
    if scheduler == "slurm":
        return slurm_process_status(scheduler_id)
    if scheduler == "direct":
        return "running" if direct_process_matches(job_path, scheduler_id) else "orphaned"
    return "unknown"


queue_projects = {}
queue_database = root.parent / "state" / "queue.sqlite3"
if queue_database.is_file():
    try:
        connection = sqlite3.connect(
            f"file:{queue_database}?mode=ro",
            uri=True,
            timeout=2,
        )
        try:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if {"af3_projects", "af3_work_units"}.issubset(tables):
                for row in connection.execute(
                    "SELECT p.job_id, p.status, p.created_at, "
                    "COALESCE(SUM(u.item_count), 0), "
                    "COALESCE(SUM(CASE WHEN u.status = 'completed' "
                    "THEN u.item_count ELSE 0 END), 0) "
                    "FROM af3_projects AS p "
                    "LEFT JOIN af3_work_units AS u ON u.project_id = p.id "
                    "GROUP BY p.id, p.job_id, p.status, p.created_at"
                ):
                    job_id, status, created_at, total_items, completed_items = row
                    total_items = max(0, int(total_items or 0))
                    completed_items = max(0, int(completed_items or 0))
                    queue_projects[str(job_id)] = {
                        "status": str(status or "unknown"),
                        "created_at": str(created_at or ""),
                        "progress_percent": (
                            min(100, round(100 * completed_items / total_items))
                            if total_items
                            else None
                        ),
                    }
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        pass


rows = []
if root.is_dir():
    for path in root.iterdir():
        if not path.is_dir():
            continue
        metadata_path = path / "job.json"
        metadata = read_mapping(metadata_path)
        queue_status_path = path / "queue_status.json"
        queue_status = read_mapping(queue_status_path)
        queue_project = queue_projects.get(path.name, {})
        if (path / "COMPLETED").is_file():
            status, finished_marker = "completed", path / "COMPLETED"
        elif (path / "FAILED").is_file():
            status, finished_marker = "failed", path / "FAILED"
        elif (path / "CANCELLED").is_file():
            status, finished_marker = "cancelled", path / "CANCELLED"
        elif queue_project:
            finished_marker = None
            status = str(queue_project.get("status") or "unknown")
            if status in {"submitted", "queued"}:
                status = "pending"
            elif status == "unknown":
                status = "running"
        elif (path / "PENDING").is_file():
            status, finished_marker = "pending", None
        else:
            finished_marker = None
            queue_status_value = str(queue_status.get("status") or "").casefold()
            metadata_status_value = str(metadata.get("status") or "").casefold()
            status = queue_status_value or metadata_status_value or "unknown"
            if status in {"submitted", "queued"}:
                status = "pending"
            if not queue_status_value and metadata_status_value in {
                "submitted", "queued", "pending", "running", "unknown"
            }:
                status = metadata_process_status(path, metadata)

        cache_path = path / cache_name
        cache = read_mapping(cache_path)
        now_epoch = time.time()
        terminal_marker_mtime = (
            finished_marker.stat().st_mtime if finished_marker is not None else None
        )
        retention_marker = path / ".kyno_retention.json"
        retention_marker_mtime = (
            retention_marker.stat().st_mtime if retention_marker.is_file() else None
        )
        cache_matches = (
            cache.get("cache_version") == cache_version
            and cache.get("scan_signature") == scan_signature
            and cached_statistics_valid(cache)
        )
        if finished_marker is not None or status == "orphaned":
            cache_valid = (
                cache_matches
                and cache.get("status") == status
                and cache.get("terminal_marker_mtime") == terminal_marker_mtime
                and cache.get("retention_marker_mtime") == retention_marker_mtime
            )
        else:
            try:
                cache_age = now_epoch - float(cache.get("stats_scanned_at_epoch", 0))
            except (TypeError, ValueError):
                cache_age = active_stats_ttl_seconds + 1
            cache_valid = cache_matches and 0 <= cache_age < active_stats_ttl_seconds

        if cache_valid:
            size_bytes = max(0, int(cache.get("size_bytes", 0)))
            model_count = max(0, int(cache.get("model_count", 0)))
            input_name = str(cache.get("input_name", ""))
            modified = str(cache.get("modified_at", ""))
            created = str(cache.get("created_at", ""))
            download_balanced_bytes = cache.get("download_balanced_bytes")
            download_minimal_bytes = cache.get("download_minimal_bytes")
            download_complete_bytes = cache.get("download_complete_bytes")
            download_logs_bytes = cache.get("download_logs_bytes")
        else:
            size_bytes = 0
            download_sizes = {mode: 0 for mode in download_size_rules}
            download_logs_bytes = 0 if download_size_rules else None
            path_stat = path.stat()
            newest_mtime = path_stat.st_mtime
            oldest_mtime = path_stat.st_mtime
            model_count = 0
            inputs = []
            for item in walk_entries(path):
                if item == cache_path or item.name == cache_name + ".tmp":
                    continue
                try:
                    item_stat = item.stat()
                except OSError:
                    continue
                newest_mtime = max(newest_mtime, item_stat.st_mtime)
                oldest_mtime = min(oldest_mtime, item_stat.st_mtime)
                if item.is_file():
                    size_bytes += item_stat.st_size
                    relative = item.relative_to(path)
                    if any(path_matches(relative.parts, pattern) for pattern in model_patterns):
                        model_count += 1
                    if any(path_matches(relative.parts, pattern) for pattern in input_patterns):
                        inputs.append(item)
                    if download_size_rules and not item.is_symlink():
                        root_name = relative.parts[0] if relative.parts else ""
                        if root_name == "logs":
                            download_logs_bytes += item_stat.st_size
                        for mode, rules in download_size_rules.items():
                            all_roots = rules.get("all_roots", [])
                            output_groups = rules.get("output_groups", [])
                            relative_text = relative.as_posix()
                            if root_name in all_roots or (
                                root_name == "output"
                                and any(
                                    any(
                                        fnmatch.fnmatchcase(item.name, pattern)
                                        for pattern in group.get("include", [])
                                    )
                                    and not any(
                                        fnmatch.fnmatchcase(item.name, pattern)
                                        for pattern in group.get("exclude", [])
                                    )
                                    and (
                                        not group.get("path_include", [])
                                        or any(
                                            fnmatch.fnmatchcase(relative_text, pattern)
                                            for pattern in group.get("path_include", [])
                                        )
                                    )
                                    and not any(
                                        fnmatch.fnmatchcase(relative_text, pattern)
                                        for pattern in group.get("path_exclude", [])
                                    )
                                    for group in output_groups
                                )
                            ):
                                download_sizes[mode] += item_stat.st_size
            inputs.sort()
            input_name = inputs[0].name if inputs else ""
            modified = iso_timestamp(newest_mtime)
            created = iso_timestamp(oldest_mtime)
            download_balanced_bytes = download_sizes.get("balanced")
            download_minimal_bytes = download_sizes.get("minimal")
            download_complete_bytes = download_sizes.get("complete")
            write_cache(
                cache_path,
                {
                    "cache_version": cache_version,
                    "scan_signature": scan_signature,
                    "stats_scanned_at_epoch": now_epoch,
                    "status": status,
                    "terminal_marker_mtime": terminal_marker_mtime,
                    "retention_marker_mtime": retention_marker_mtime,
                    "size_bytes": size_bytes,
                    "model_count": model_count,
                    "input_name": input_name,
                    "modified_at": modified,
                    "created_at": created,
                    "download_balanced_bytes": download_balanced_bytes,
                    "download_minimal_bytes": download_minimal_bytes,
                    "download_complete_bytes": download_complete_bytes,
                    "download_logs_bytes": download_logs_bytes,
                },
            )

        finished_at = ""
        if finished_marker is not None:
            finished_at = iso_timestamp(terminal_marker_mtime)
        elif status == "orphaned":
            finished_at = modified
        progress_percent = (
            100
            if status == "completed"
            else queue_project.get("progress_percent", queue_status.get("progress_percent"))
        )
        if progress_percent is None and finished_marker is None and status != "orphaned":
            for relative_log in log_paths:
                log_path = path / relative_log
                if not log_path.is_file():
                    continue
                try:
                    with log_path.open("rb") as handle:
                        handle.seek(0, 2)
                        size = handle.tell()
                        handle.seek(max(0, size - 131072))
                        tail = handle.read().decode("utf-8", errors="replace")
                    values = [
                        int(value)
                        for value in re.findall(r"(?<!\d)(\d{1,3})%(?!\d)", tail)
                        if 0 <= int(value) <= 100
                    ]
                    if values:
                        progress_percent = values[-1]
                        break
                except OSError:
                    pass
        rows.append({
            "job_id": path.name,
            "status": status,
            "modified_at": modified,
            "created_at": created,
            "model_count": model_count,
            "scheduler": metadata.get("scheduler", "direct"),
            "scheduler_id": str(metadata.get("scheduler_id", "")),
            "local_input": str(metadata.get("local_input", "")),
            "submitted_at": str(
                metadata.get("submitted_at") or queue_project.get("created_at") or ""
            ),
            "input_name": input_name,
            "size_bytes": size_bytes,
            "progress_percent": progress_percent,
            "finished_at": finished_at,
            "download_balanced_bytes": download_balanced_bytes,
            "download_minimal_bytes": download_minimal_bytes,
            "download_complete_bytes": download_complete_bytes,
            "download_logs_bytes": download_logs_bytes,
            "scoring_profile": str(metadata.get("scoring_profile", "standard")),
        })
def project_order_key(row):
    value = str(row.get("submitted_at") or row.get("created_at") or "")
    try:
        timestamp = datetime.datetime.fromisoformat(value).timestamp()
    except (OSError, OverflowError, ValueError):
        timestamp = float("-inf")
    return timestamp, str(row.get("job_id", "")).casefold()


rows.sort(key=project_order_key, reverse=True)
print(json.dumps(rows, ensure_ascii=False))
""".strip()
    command = " ".join(
        (
            "python3 -c",
            shlex.quote(script),
            shlex.quote(jobs_root),
            shlex.quote(json.dumps(model_globs)),
            shlex.quote(json.dumps(input_globs)),
            shlex.quote(json.dumps(log_paths)),
            shlex.quote(str(max(10, active_stats_ttl_seconds))),
            shlex.quote(json.dumps(download_size_rules or {}, sort_keys=True)),
        )
    )
    result = session.run(command, timeout=60)
    if result.exit_code != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "服务器没有返回任务列表"
        raise RuntimeError(detail)
    try:
        payload = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise RuntimeError("服务器返回的任务列表格式无效") from exc
    if not isinstance(payload, list):
        raise RuntimeError("服务器返回的任务列表不是数组")

    def optional_size(item: Mapping[str, object], field: str) -> int | None:
        value = item.get(field)
        if value is None:
            return None
        try:
            return max(0, int(str(value)))
        except (TypeError, ValueError):
            return None

    projects: list[ServerProject] = []
    persisted_times = known_submitted_at or {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("job_id", ""))
        if not raw_id or raw_id in {".", ".."} or "/" in raw_id or "\\" in raw_id:
            continue
        try:
            raw_progress = item.get("progress_percent")
            progress_value = int(raw_progress) if raw_progress is not None else None
        except (OverflowError, TypeError, ValueError):
            progress_value = None
        projects.append(
            ServerProject(
                job_id=raw_id,
                status=str(item.get("status", "unknown")),
                remote_job_dir=f"{jobs_root.rstrip('/')}/{raw_id}",
                submitted_at=_stable_submitted_at(item, persisted_times),
                modified_at=str(item.get("modified_at", "")),
                finished_at=str(item.get("finished_at", "")),
                model_count=max(0, int(item.get("model_count", 0))),
                input_name=str(item.get("input_name", "")),
                size_bytes=max(0, int(item.get("size_bytes", 0))),
                progress_percent=(
                    max(0, min(100, progress_value)) if progress_value is not None else None
                ),
                scheduler=str(item.get("scheduler", "direct")),
                scheduler_id=str(item.get("scheduler_id", "")),
                local_input=str(item.get("local_input", "")),
                download_balanced_bytes=optional_size(item, "download_balanced_bytes"),
                download_minimal_bytes=optional_size(item, "download_minimal_bytes"),
                download_complete_bytes=optional_size(item, "download_complete_bytes"),
                download_logs_bytes=optional_size(item, "download_logs_bytes"),
                scoring_profile=str(item.get("scoring_profile", "standard")),
            )
        )
    projects.sort(
        key=lambda project: (
            _submission_order_value(project.submitted_at),
            project.job_id.casefold(),
        ),
        reverse=True,
    )
    return projects
