"""Independent Windows bridge for completing one verified KYNO update."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_APP_ID = "{F5DF6A23-2608-4797-B2C2-5EE390B37445}"
_UNINSTALL_REGISTRY_PATH = (
    rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{_APP_ID}_is1"
)
_SEMANTIC_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ACCEPTED_INSTALLER_EXIT_CODES = frozenset({0, 3010})


class UpdateBridgeError(RuntimeError):
    """Raised when an update cannot satisfy the bridge contract."""


WaitForParent = Callable[[int, float], None]
RunInstaller = Callable[[list[str]], int]
ReadUninstallVersion = Callable[[], str]
LaunchExecutable = Callable[[Path], None]
ShowError = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class UpdateBridgeRequest:
    """Immutable facts required to finish one already-approved update."""

    parent_pid: int
    installer_path: Path
    installer_size: int
    installer_sha256: str
    installed_executable_path: Path
    installed_executable_sha256: str
    target_version: str
    old_executable_path: Path
    install_log_path: Path
    result_json_path: Path
    parent_wait_timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        if (
            not isinstance(self.parent_pid, int)
            or isinstance(self.parent_pid, bool)
            or self.parent_pid <= 0
        ):
            raise UpdateBridgeError("parent PID must be a positive integer")
        if (
            not isinstance(self.installer_size, int)
            or isinstance(self.installer_size, bool)
            or self.installer_size <= 0
        ):
            raise UpdateBridgeError("installer size must be a positive integer")
        if _SHA256.fullmatch(self.installer_sha256) is None:
            raise UpdateBridgeError("installer SHA-256 must be lowercase hexadecimal")
        if _SHA256.fullmatch(self.installed_executable_sha256) is None:
            raise UpdateBridgeError(
                "installed executable SHA-256 must be lowercase hexadecimal"
            )
        if _SEMANTIC_VERSION.fullmatch(self.target_version) is None:
            raise UpdateBridgeError("target version must use MAJOR.MINOR.PATCH")
        if not 0 < self.parent_wait_timeout_seconds <= 3600:
            raise UpdateBridgeError("parent wait timeout must be between 0 and 3600 seconds")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256_file(path: Path, *, expected_size: int | None = None) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                size += len(chunk)
                if expected_size is not None and size > expected_size:
                    raise UpdateBridgeError(f"{path.name} size changed during verification")
                digest.update(chunk)
    except UpdateBridgeError:
        raise
    except OSError as exc:
        raise UpdateBridgeError(f"{path.name} could not be read") from exc
    return size, digest.hexdigest()


def _resolve_regular_file(path: Path, *, label: str) -> Path:
    requested = Path(path)
    if requested.is_symlink():
        raise UpdateBridgeError(f"{label} must not be a symbolic link")
    try:
        resolved = requested.resolve(strict=True)
    except OSError as exc:
        raise UpdateBridgeError(f"{label} is unavailable") from exc
    if not resolved.is_file() or resolved.is_symlink():
        raise UpdateBridgeError(f"{label} must be a regular file")
    return resolved


def _verify_installer(request: UpdateBridgeRequest) -> Path:
    path = _resolve_regular_file(request.installer_path, label="installer")
    size, digest = _sha256_file(path, expected_size=request.installer_size)
    if size != request.installer_size or digest != request.installer_sha256:
        raise UpdateBridgeError("installer size or SHA-256 changed before installation")
    return path


def _json_object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise UpdateBridgeError(f"installation marker contains duplicate field: {key}")
        result[key] = value
    return result


def _verify_installation_marker(executable: Path, *, target_version: str) -> str:
    marker = executable.parent / "kyno_installation.json"
    marker = _resolve_regular_file(marker, label="installation marker")
    try:
        encoded = marker.read_bytes()
        if len(encoded) > 1024:
            raise UpdateBridgeError("installation marker is too large")
        payload: object = json.loads(
            encoded.decode("utf-8-sig"),
            object_pairs_hook=_json_object_without_duplicates,
        )
    except UpdateBridgeError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateBridgeError("installation marker is invalid") from exc
    expected: Mapping[str, object] = {
        "distribution_mode": "per-user-installer",
        "schema_version": 2,
        "version": target_version,
    }
    if payload != expected:
        raise UpdateBridgeError("installation marker does not match the target version")
    return target_version


def _verify_installed_executable(request: UpdateBridgeRequest) -> tuple[Path, str]:
    path = _resolve_regular_file(
        request.installed_executable_path,
        label="installed executable",
    )
    _size, digest = _sha256_file(path)
    if digest != request.installed_executable_sha256:
        raise UpdateBridgeError("installed executable SHA-256 does not match the release")
    return path, digest


def _installer_arguments(
    installer: Path,
    *,
    install_log: Path,
) -> list[str]:
    return [
        str(installer),
        "/SILENT",
        "/SP-",
        "/NORESTART",
        "/RESTARTEXITCODE=3010",
        "/CLOSEAPPLICATIONS",
        "/FORCECLOSEAPPLICATIONS",
        "/LOGCLOSEAPPLICATIONS",
        f"/LOG={install_log}",
        "/NORESTARTAPPLICATIONS",
    ]


def _default_run_installer(arguments: list[str]) -> int:
    environment = os.environ.copy()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        completed = subprocess.run(
            arguments,
            check=False,
            close_fds=True,
            env=environment,
        )
    except OSError as exc:
        raise UpdateBridgeError("installer process could not be started") from exc
    return int(completed.returncode)


def _default_launch_executable(path: Path) -> None:
    environment = os.environ.copy()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        subprocess.Popen([str(path)], close_fds=True, env=environment)
    except OSError as exc:
        raise UpdateBridgeError(f"{path.name} could not be started") from exc


def _default_read_uninstall_version() -> str:
    if os.name != "nt":
        raise UpdateBridgeError("the uninstall registry can only be checked on Windows")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_REGISTRY_PATH) as key:
            value, _value_type = winreg.QueryValueEx(key, "DisplayVersion")
    except OSError as exc:
        raise UpdateBridgeError("the KYNO uninstall registration is unavailable") from exc
    if not isinstance(value, str):
        raise UpdateBridgeError("the KYNO uninstall version is invalid")
    return value


def _default_show_error(message: str) -> None:
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
            None,
            message,
            "KYNO update failed",
            0x10,
        )
        return
    print(f"KYNO update failed: {message}", file=sys.stderr)


def _default_wait_for_parent(pid: int, timeout_seconds: float) -> None:
    if os.name == "nt":
        from ctypes import wintypes

        synchronize = 0x00100000
        wait_object_0 = 0
        wait_timeout = 258
        invalid_parameter = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        wait_for_single_object = kernel32.WaitForSingleObject
        wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait_for_single_object.restype = wintypes.DWORD
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL

        handle = open_process(synchronize, False, pid)
        if not handle:
            error_code = ctypes.get_last_error()
            if error_code == invalid_parameter:
                return
            raise UpdateBridgeError(
                f"parent process could not be inspected (Windows error {error_code})"
            )
        try:
            milliseconds = min(int(timeout_seconds * 1000), 0xFFFFFFFE)
            result = int(wait_for_single_object(handle, milliseconds))
        finally:
            close_handle(handle)
        if result == wait_object_0:
            return
        if result == wait_timeout:
            raise UpdateBridgeError("the running KYNO process did not exit in time")
        raise UpdateBridgeError("waiting for the running KYNO process failed")

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError as exc:
            raise UpdateBridgeError("parent process could not be inspected") from exc
        time.sleep(0.1)
    raise UpdateBridgeError("the running KYNO process did not exit in time")


def _write_result_create_only(path: Path, payload: Mapping[str, object]) -> None:
    target = Path(path).expanduser()
    if target.is_symlink() or target.exists():
        raise UpdateBridgeError("update result path already exists")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        parent = target.parent.resolve(strict=True)
    except OSError as exc:
        raise UpdateBridgeError("update result directory is unavailable") from exc
    target = parent / target.name
    body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError as exc:
            raise UpdateBridgeError("update result path already exists") from exc
        except OSError as exc:
            raise UpdateBridgeError("update result could not be committed atomically") from exc
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _safe_existing_executable(path: Path) -> Path | None:
    try:
        return _resolve_regular_file(path, label="previous executable")
    except UpdateBridgeError:
        return None


def _capture_previous_executable(path: Path) -> tuple[Path, str] | None:
    executable = _safe_existing_executable(path)
    if executable is None:
        return None
    _size, digest = _sha256_file(executable)
    return executable, digest


def _unchanged_previous_executable(
    identity: tuple[Path, str] | None,
) -> Path | None:
    if identity is None:
        return None
    expected_path, expected_digest = identity
    executable = _safe_existing_executable(expected_path)
    if executable is None:
        return None
    _size, digest = _sha256_file(executable)
    if digest != expected_digest:
        return None
    return executable


def run_update_bridge(
    request: UpdateBridgeRequest,
    *,
    wait_for_parent: WaitForParent = _default_wait_for_parent,
    run_installer: RunInstaller = _default_run_installer,
    read_uninstall_version: ReadUninstallVersion = _default_read_uninstall_version,
    launch_executable: LaunchExecutable = _default_launch_executable,
    show_error: ShowError = _default_show_error,
) -> int:
    """Finish one update and write a create-only result receipt."""

    started_utc = _utc_now()
    installer_exit_code: int | None = None
    installed_digest: str | None = None
    marker_version: str | None = None
    registry_version: str | None = None
    new_launched = False
    old_relaunched = False
    error_message: str | None = None
    status = "failed"
    previous_executable: tuple[Path, str] | None = None

    try:
        if request.result_json_path.exists() or request.result_json_path.is_symlink():
            raise UpdateBridgeError("update result path already exists")
        wait_for_parent(request.parent_pid, request.parent_wait_timeout_seconds)
        previous_executable = _capture_previous_executable(
            request.old_executable_path
        )
        installer = _verify_installer(request)
        install_log = request.install_log_path.expanduser().resolve(strict=False)
        install_log.parent.mkdir(parents=True, exist_ok=True)
        installer_exit_code = int(
            run_installer(_installer_arguments(installer, install_log=install_log))
        )
        if installer_exit_code not in _ACCEPTED_INSTALLER_EXIT_CODES:
            raise UpdateBridgeError(
                f"installer exited with unsupported code {installer_exit_code}"
            )
        installed_executable, installed_digest = _verify_installed_executable(request)
        marker_version = _verify_installation_marker(
            installed_executable,
            target_version=request.target_version,
        )
        registry_version = read_uninstall_version()
        if registry_version != request.target_version:
            raise UpdateBridgeError("uninstall registration does not match the target version")
        launch_executable(installed_executable)
        new_launched = True
        status = "succeeded"
    except Exception as exc:
        error_message = str(exc) or exc.__class__.__name__
        try:
            old_executable = _unchanged_previous_executable(previous_executable)
            if old_executable is not None:
                launch_executable(old_executable)
                old_relaunched = True
        except Exception as relaunch_exc:
            error_message += f"; previous KYNO could not be reopened: {relaunch_exc}"
        try:
            show_error(error_message)
        except Exception as display_exc:
            error_message += f"; error dialog failed: {display_exc}"

    receipt: dict[str, object] = {
        "schema_version": 1,
        "receipt_kind": "kyno_windows_update_bridge_result",
        "status": status,
        "target_version": request.target_version,
        "parent_pid": request.parent_pid,
        "installer_path": str(request.installer_path.expanduser().resolve(strict=False)),
        "installer_size_bytes": request.installer_size,
        "installer_sha256": request.installer_sha256,
        "installer_exit_code": installer_exit_code,
        "install_log_path": str(request.install_log_path.expanduser().resolve(strict=False)),
        "installed_executable_path": str(
            request.installed_executable_path.expanduser().resolve(strict=False)
        ),
        "installed_executable_sha256": installed_digest,
        "marker_version": marker_version,
        "registry_path": rf"HKCU\{_UNINSTALL_REGISTRY_PATH}",
        "registry_display_version": registry_version,
        "new_executable_launched": new_launched,
        "old_executable_relaunched": old_relaunched,
        "error": error_message,
        "started_utc": started_utc,
        "finished_utc": _utc_now(),
    }
    try:
        _write_result_create_only(request.result_json_path, receipt)
    except Exception as receipt_exc:
        try:
            show_error(
                f"{error_message or 'update completed'}; "
                f"result receipt failed: {receipt_exc}"
            )
        except Exception:
            pass
        return 2
    return 0 if status == "succeeded" else 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Complete a verified KYNO Windows update after its parent exits."
    )
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--installer-size", type=int, required=True)
    parser.add_argument("--installer-sha256", required=True)
    parser.add_argument("--installed-executable", type=Path, required=True)
    parser.add_argument("--installed-executable-sha256", required=True)
    parser.add_argument("--target-version", required=True)
    parser.add_argument("--old-executable", type=Path, required=True)
    parser.add_argument("--install-log", type=Path, required=True)
    parser.add_argument("--result-json", type=Path, required=True)
    parser.add_argument("--parent-wait-timeout-seconds", type=float, default=120.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the bridge command-line entry point."""

    arguments = _argument_parser().parse_args(argv)
    try:
        request = UpdateBridgeRequest(
            parent_pid=arguments.parent_pid,
            installer_path=arguments.installer,
            installer_size=arguments.installer_size,
            installer_sha256=arguments.installer_sha256,
            installed_executable_path=arguments.installed_executable,
            installed_executable_sha256=arguments.installed_executable_sha256,
            target_version=arguments.target_version,
            old_executable_path=arguments.old_executable,
            install_log_path=arguments.install_log,
            result_json_path=arguments.result_json,
            parent_wait_timeout_seconds=arguments.parent_wait_timeout_seconds,
        )
    except UpdateBridgeError as exc:
        _default_show_error(str(exc))
        return 2
    return run_update_bridge(request)


if __name__ == "__main__":  # pragma: no cover - exercised through the script entry.
    raise SystemExit(main())
