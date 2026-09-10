from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from il18_screen.windows_update_bridge import (
    UpdateBridgeRequest,
    run_update_bridge,
)


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize("installer_exit_code", [0, 3010])
def test_bridge_completes_and_receipts_one_verified_update(
    tmp_path: Path,
    installer_exit_code: int,
) -> None:
    installer_body = b"verified inno installer"
    installed_body = b"verified installed KYNO executable"
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installed_executable = tmp_path / "Programs" / "KYNO" / "KYNO.exe"
    marker = installed_executable.parent / "kyno_installation.json"
    install_log = tmp_path / "update" / "install.log"
    result_json = tmp_path / "update" / "result.json"
    old_executable = tmp_path / "old" / "KYNO.exe"
    installer.write_bytes(installer_body)
    old_executable.parent.mkdir()
    old_executable.write_bytes(b"old executable")

    waited: list[tuple[int, float]] = []
    installer_arguments: list[list[str]] = []
    launched: list[Path] = []
    errors: list[str] = []

    def wait_for_parent(pid: int, timeout_seconds: float) -> None:
        waited.append((pid, timeout_seconds))

    def run_installer(arguments: list[str]) -> int:
        installer_arguments.append(arguments)
        installed_executable.parent.mkdir(parents=True)
        installed_executable.write_bytes(installed_body)
        marker.write_text(
            json.dumps(
                {
                    "distribution_mode": "per-user-installer",
                    "schema_version": 2,
                    "version": "0.5.11",
                }
            ),
            encoding="utf-8",
        )
        install_log.parent.mkdir(parents=True, exist_ok=True)
        install_log.write_text("Inno Setup completed", encoding="utf-8")
        return installer_exit_code

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=len(installer_body),
        installer_sha256=_sha256(installer_body),
        installed_executable_path=installed_executable,
        installed_executable_sha256=_sha256(installed_body),
        target_version="0.5.11",
        old_executable_path=old_executable,
        install_log_path=install_log,
        result_json_path=result_json,
        parent_wait_timeout_seconds=45.0,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=wait_for_parent,
        run_installer=run_installer,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=launched.append,
        show_error=errors.append,
    )

    assert exit_code == 0
    assert waited == [(8123, 45.0)]
    assert installer_arguments and installer_arguments[0][0] == str(installer.resolve())
    assert f"/LOG={install_log.resolve()}" in installer_arguments[0]
    assert launched == [installed_executable.resolve()]
    assert errors == []
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["status"] == "succeeded"
    assert receipt["target_version"] == "0.5.11"
    assert receipt["installer_exit_code"] == installer_exit_code
    assert receipt["installed_executable_sha256"] == _sha256(installed_body)
    assert receipt["marker_version"] == "0.5.11"
    assert receipt["registry_display_version"] == "0.5.11"
    assert receipt["new_executable_launched"] is True
    assert receipt["old_executable_relaunched"] is False
    assert list(result_json.parent.glob(".result.json.*.tmp")) == []


def test_bridge_has_an_independent_command_line_entry() -> None:
    source_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [
            sys.executable,
            str(source_root / "scripts" / "kyinno_update_bridge.py"),
            "--help",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "--parent-pid" in completed.stdout
    assert "--installed-executable-sha256" in completed.stdout


def test_bridge_never_reopens_an_unverified_replacement_as_the_old_version(
    tmp_path: Path,
) -> None:
    installer_body = b"installer"
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    executable = tmp_path / "Programs" / "KYNO" / "KYNO.exe"
    install_log = tmp_path / "update" / "failed-install.log"
    result_json = tmp_path / "update" / "result.json"
    installer.write_bytes(installer_body)
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"verified old executable")

    launched: list[Path] = []

    def install_unverified_replacement(_arguments: list[str]) -> int:
        executable.write_bytes(b"unverified replacement")
        (executable.parent / "kyno_installation.json").write_text(
            '{"distribution_mode":"per-user-installer",'
            '"schema_version":2,"version":"0.5.11"}\n',
            encoding="utf-8",
        )
        install_log.parent.mkdir(parents=True, exist_ok=True)
        install_log.write_text("installation ended", encoding="utf-8")
        return 0

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=len(installer_body),
        installer_sha256=_sha256(installer_body),
        installed_executable_path=executable,
        installed_executable_sha256=_sha256(b"expected new executable"),
        target_version="0.5.11",
        old_executable_path=executable,
        install_log_path=install_log,
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda _pid, _timeout: None,
        run_installer=install_unverified_replacement,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=launched.append,
        show_error=lambda _message: None,
    )

    assert exit_code == 1
    assert launched == []
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["old_executable_relaunched"] is False
    assert "SHA-256" in receipt["error"]


def test_bridge_rejects_a_changed_installer_before_start_and_preserves_log(
    tmp_path: Path,
) -> None:
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installer.write_bytes(b"changed installer")
    old_executable = tmp_path / "old" / "KYNO.exe"
    old_executable.parent.mkdir()
    old_executable.write_bytes(b"old executable")
    install_log = tmp_path / "logs" / "install.log"
    install_log.parent.mkdir()
    install_log.write_text("previous failure details", encoding="utf-8")
    result_json = tmp_path / "result.json"
    runner_calls: list[list[str]] = []
    launched: list[Path] = []
    errors: list[str] = []

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=installer.stat().st_size,
        installer_sha256=_sha256(b"expected installer"),
        installed_executable_path=tmp_path / "Programs" / "KYNO" / "KYNO.exe",
        installed_executable_sha256=_sha256(b"expected executable"),
        target_version="0.5.11",
        old_executable_path=old_executable,
        install_log_path=install_log,
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda _pid, _timeout: None,
        run_installer=lambda arguments: runner_calls.append(arguments) or 0,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=launched.append,
        show_error=errors.append,
    )

    assert exit_code == 1
    assert runner_calls == []
    assert launched == [old_executable.resolve()]
    assert errors and "installer size or SHA-256" in errors[0]
    assert install_log.read_text(encoding="utf-8") == "previous failure details"
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["installer_exit_code"] is None
    assert receipt["old_executable_relaunched"] is True


def test_bridge_preserves_inno_failure_log_and_exit_code(tmp_path: Path) -> None:
    installer_body = b"installer"
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installer.write_bytes(installer_body)
    old_executable = tmp_path / "old" / "KYNO.exe"
    old_executable.parent.mkdir()
    old_executable.write_bytes(b"old executable")
    install_log = tmp_path / "logs" / "inno-failure.log"
    result_json = tmp_path / "result.json"
    launched: list[Path] = []

    def fail_install(_arguments: list[str]) -> int:
        install_log.parent.mkdir(parents=True, exist_ok=True)
        install_log.write_text("Inno rollback details", encoding="utf-8")
        return 1603

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=len(installer_body),
        installer_sha256=_sha256(installer_body),
        installed_executable_path=tmp_path / "Programs" / "KYNO" / "KYNO.exe",
        installed_executable_sha256=_sha256(b"expected executable"),
        target_version="0.5.11",
        old_executable_path=old_executable,
        install_log_path=install_log,
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda _pid, _timeout: None,
        run_installer=fail_install,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=launched.append,
        show_error=lambda _message: None,
    )

    assert exit_code == 1
    assert install_log.read_text(encoding="utf-8") == "Inno rollback details"
    assert launched == [old_executable.resolve()]
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["installer_exit_code"] == 1603
    assert "unsupported code 1603" in receipt["error"]


@pytest.mark.parametrize(
    ("installed_body", "marker_version", "registry_version", "error_fragment"),
    [
        (b"wrong executable", "0.5.11", "0.5.11", "executable SHA-256"),
        (b"expected executable", "0.5.10", "0.5.11", "installation marker"),
        (b"expected executable", "0.5.11", "0.5.10", "uninstall registration"),
    ],
)
def test_bridge_requires_all_three_post_install_checks(
    tmp_path: Path,
    installed_body: bytes,
    marker_version: str,
    registry_version: str,
    error_fragment: str,
) -> None:
    installer_body = b"installer"
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installer.write_bytes(installer_body)
    installed_executable = tmp_path / "Programs" / "KYNO" / "KYNO.exe"
    old_executable = tmp_path / "old" / "KYNO.exe"
    old_executable.parent.mkdir()
    old_executable.write_bytes(b"old executable")
    install_log = tmp_path / "logs" / "install.log"
    result_json = tmp_path / "result.json"
    launched: list[Path] = []

    def install(_arguments: list[str]) -> int:
        installed_executable.parent.mkdir(parents=True)
        installed_executable.write_bytes(installed_body)
        (installed_executable.parent / "kyno_installation.json").write_text(
            json.dumps(
                {
                    "distribution_mode": "per-user-installer",
                    "schema_version": 2,
                    "version": marker_version,
                }
            ),
            encoding="utf-8",
        )
        return 0

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=len(installer_body),
        installer_sha256=_sha256(installer_body),
        installed_executable_path=installed_executable,
        installed_executable_sha256=_sha256(b"expected executable"),
        target_version="0.5.11",
        old_executable_path=old_executable,
        install_log_path=install_log,
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda _pid, _timeout: None,
        run_installer=install,
        read_uninstall_version=lambda: registry_version,
        launch_executable=launched.append,
        show_error=lambda _message: None,
    )

    assert exit_code == 1
    assert launched == [old_executable.resolve()]
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert error_fragment in receipt["error"]


def test_bridge_never_overwrites_an_existing_result_receipt(tmp_path: Path) -> None:
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installer.write_bytes(b"installer")
    result_json = tmp_path / "result.json"
    result_json.write_text("do not replace", encoding="utf-8")
    wait_calls: list[int] = []
    runner_calls: list[list[str]] = []

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=installer.stat().st_size,
        installer_sha256=_sha256(b"installer"),
        installed_executable_path=tmp_path / "Programs" / "KYNO" / "KYNO.exe",
        installed_executable_sha256=_sha256(b"expected executable"),
        target_version="0.5.11",
        old_executable_path=tmp_path / "old" / "KYNO.exe",
        install_log_path=tmp_path / "install.log",
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda pid, _timeout: wait_calls.append(pid),
        run_installer=lambda arguments: runner_calls.append(arguments) or 0,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=lambda _path: None,
        show_error=lambda _message: None,
    )

    assert exit_code == 2
    assert wait_calls == []
    assert runner_calls == []
    assert result_json.read_text(encoding="utf-8") == "do not replace"


def test_bridge_preserves_failure_receipt_when_previous_executable_cannot_be_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installer = tmp_path / "KYNO-Setup-0.5.11-x64.exe"
    installer.write_bytes(b"installer")
    executable = tmp_path / "KYNO.exe"
    executable.write_bytes(b"previous executable")
    result_json = tmp_path / "result.json"
    launched: list[Path] = []
    errors: list[str] = []
    original_open = Path.open

    def fail_install(_arguments: list[str]) -> int:
        def unavailable_open(path: Path, *args: object, **kwargs: object) -> object:
            if path == executable:
                raise PermissionError("previous executable is temporarily locked")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", unavailable_open)
        return 1603

    request = UpdateBridgeRequest(
        parent_pid=8123,
        installer_path=installer,
        installer_size=installer.stat().st_size,
        installer_sha256=_sha256(b"installer"),
        installed_executable_path=executable,
        installed_executable_sha256=_sha256(b"expected executable"),
        target_version="0.5.11",
        old_executable_path=executable,
        install_log_path=tmp_path / "install.log",
        result_json_path=result_json,
    )

    exit_code = run_update_bridge(
        request,
        wait_for_parent=lambda _pid, _timeout: None,
        run_installer=fail_install,
        read_uninstall_version=lambda: "0.5.11",
        launch_executable=launched.append,
        show_error=errors.append,
    )

    assert exit_code == 1
    assert launched == []
    receipt = json.loads(result_json.read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["installer_exit_code"] == 1603
    assert receipt["old_executable_relaunched"] is False
    assert "unsupported code 1603" in receipt["error"]
    assert "previous KYNO" in receipt["error"]
    assert errors == [receipt["error"]]
