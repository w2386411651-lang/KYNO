import inspect
import json
import queue
import tkinter as tk
from datetime import UTC, datetime
from pathlib import Path
from tkinter import ttk
from typing import cast

import pytest

import il18_screen.gui as gui_module
from il18_screen.af3_remote import Af3RemoteJob, Af3ServerProfile
from il18_screen.application_settings import ApplicationSettings
from il18_screen.boltz_remote import BoltzRemoteJob
from il18_screen.boltz_runner import BoltzProviderConfig, BoltzRunOptions, BoltzRunResult
from il18_screen.esmfold2_remote import EsmFold2Parameters, EsmFold2ServerProfile
from il18_screen.gui import (
    BatchApp,
    RoundedNavigationButton,
    _format_personal_update_progress,
    _make_scrollable_workspace,
    _normalized_submission_job_names,
    _reconcile_tree_rows,
    _selected_ranked_detail_row,
    boltz_job_elapsed_seconds,
    disable_spinbox_mousewheel,
    format_elapsed_time,
    format_server_timestamp,
    format_storage_size,
    install_parameter_mousewheel_guard,
)
from il18_screen.ranked_results import (
    LatestRequestGate,
    RankedResultMarkStore,
    RankedResultsReview,
)
from il18_screen.text_table_tool import Af3ServerEntity
from il18_screen.windows_personal_update import PersonalInstallerAsset, PersonalRelease


class _Value:
    def __init__(self, value: object) -> None:
        self.value = value

    def get(self) -> object:
        return self.value

    def set(self, value: object) -> None:
        self.value = value


class _SelectionTree:
    def __init__(self, *selected: str) -> None:
        self.selected = selected

    def selection(self) -> tuple[str, ...]:
        return self.selected


class _StateButton:
    def __init__(self) -> None:
        self.state = "unknown"

    def configure(self, *, state: str) -> None:
        self.state = state


def test_ranked_detail_selection_uses_internal_page_rows() -> None:
    rows = [{"candidate_name": "first"}, {"candidate_name": "second"}]

    assert _selected_ranked_detail_row(
        cast(ttk.Treeview, _SelectionTree("candidate_1")),
        cast(ttk.Treeview, _SelectionTree()),
        rows,
    ) == {"candidate_name": "second"}
    assert (
        _selected_ranked_detail_row(
            cast(ttk.Treeview, _SelectionTree("candidate_outside")),
            cast(ttk.Treeview, _SelectionTree()),
            rows,
        )
        is None
    )


def test_af3_detail_download_button_stays_disabled_while_download_is_busy() -> None:
    app = object.__new__(BatchApp)
    button = _StateButton()
    app._af3_server_details_active = True
    app._af3_detail_download_busy = True
    app.af3_server_detail_download_button = cast(ttk.Button, button)
    app._selected_af3_detail_row = lambda: {"top_model_path": "candidate/model.cif"}  # type: ignore[method-assign]

    app._refresh_prediction_structure_download_button("af3")
    assert button.state == "disabled"

    app._af3_detail_download_busy = False
    app._refresh_prediction_structure_download_button("af3")
    assert button.state == "normal"








def test_blank_settings_do_not_synthesize_machine_bound_esmfold2_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    class _Panel:
        def __init__(self, _parent: object, **kwargs: object) -> None:
            captured.update(kwargs)

        def pack(self, **_kwargs: object) -> None:
            pass

    app = object.__new__(BatchApp)
    app.application_settings = ApplicationSettings(
        af3_host="",
        af3_username="",
        af3_private_key_path="",
        af3_ssh_port="",
    )
    app._workspace_scroll_canvases = {}
    app.project_root = tmp_path
    app._research_workspace_paths = lambda: type(  # type: ignore[method-assign]
        "ResearchPaths",
        (),
        {"root": tmp_path},
    )()
    monkeypatch.setattr(
        gui_module,
        "_make_scrollable_workspace",
        lambda _tab: (object(), object()),
    )
    monkeypatch.setattr(gui_module, "EsmFold2Panel", _Panel)

    app._build_esmfold2_tab(cast(ttk.Frame, object()))

    profile = captured["default_profile"]
    assert isinstance(profile, EsmFold2ServerProfile)
    assert profile.host == ""
    assert profile.username == ""
    assert profile.private_key_path == ""
    assert profile.port == 22
    assert captured["default_parameters"] == EsmFold2Parameters()
    assert captured["default_model"] == "full"
    assert captured["default_seed_count"] == 5


def test_blank_af3_runtime_profile_does_not_synthesize_connection_defaults() -> None:
    app = object.__new__(BatchApp)
    app.__dict__.update(
        {
            "af3_server_host": _TextValue(""),
            "af3_server_port": _TextValue(""),
            "af3_server_username": _TextValue(""),
            "af3_server_authentication": _TextValue("ssh_key"),
            "af3_server_private_key": _TextValue(""),
            "af3_server_password": _TextValue(""),
            "af3_server_workspace": _TextValue(""),
            "af3_directory_layout": _TextValue(""),
            "af3_target_slug": _TextValue(""),
            "af3_server_scheduler": _TextValue("direct"),
            "af3_server_launcher": _TextValue(""),
        }
    )

    profile = app._current_af3_server_profile()

    assert profile.host == ""
    assert profile.username == ""
    assert profile.private_key_path == ""
    assert profile.port == 0
    assert profile.directory_layout == ""
    assert profile.target_slug == ""


class _TextValue:
    def __init__(self, value: str = "") -> None:
        self.value = value

    def get(self, *_args: object) -> str:
        return self.value


class _Button:
    def __init__(self) -> None:
        self.state = "disabled"

    def configure(self, *, state: str) -> None:
        self.state = state


























def test_manual_personal_update_check_runs_off_the_ui_thread_and_queues_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = PersonalRelease(
        version="0.5.5",
        asset=PersonalInstallerAsset(
            name="KYNO-Setup-0.5.5-x64.exe",
            download_url=(
                "https://github.com/w2386411651-lang/windows-release-channel/"
                "releases/download/v0.5.5/KYNO-Setup-0.5.5-x64.exe"
            ),
            size=123,
            sha256="a" * 64,
        ),
    )

    class _ImmediateThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            self.target = target
            assert daemon is True

        def start(self) -> None:
            self.target()  # type: ignore[operator]

    monkeypatch.setattr(gui_module.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        gui_module,
        "check_for_personal_update",
        lambda current_version: release,
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app.personal_update_busy = False
    app.personal_update_available = True
    app.personal_update_status = _Value("")
    app.personal_update_button = _Button()

    app._check_personal_update(manual=True)

    assert app.personal_update_status.get() == "正在检查更新……"
    assert app.events.get_nowait() == ("personal_update_checked", (True, release))


def test_personal_update_progress_text_includes_size_speed_and_eta() -> None:
    assert _format_personal_update_progress(
        received_bytes=64 * 1024 * 1024,
        total_bytes=256 * 1024 * 1024,
        elapsed_seconds=8.0,
    ) == "下载 25% | 64.0 / 256.0 MB | 8.0 MB/s | 剩余约 24 秒"


def test_personal_update_progress_event_updates_status_and_bar_value() -> None:
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app.events.put(
        (
            "personal_update_progress",
            (64 * 1024 * 1024, 256 * 1024 * 1024, 8.0),
        )
    )
    app.personal_update_progress = _Value(0.0)
    app.personal_update_status = _Value("")
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert app.personal_update_progress.get() == 25.0
    assert (
        app.personal_update_status.get()
        == "下载 25% | 64.0 / 256.0 MB | 8.0 MB/s | 剩余约 24 秒"
    )


def test_verified_update_requires_download_confirmation_before_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = PersonalRelease(
        version="0.5.5",
        asset=PersonalInstallerAsset(
            name="KYNO-Setup-0.5.5-x64.exe",
            download_url=(
                "https://github.com/w2386411651-lang/windows-release-channel/"
                "releases/download/v0.5.5/KYNO-Setup-0.5.5-x64.exe"
            ),
            size=123,
            sha256="a" * 64,
        ),
    )
    confirmations: list[str] = []
    downloads: list[object] = []
    monkeypatch.setattr(
        gui_module.messagebox,
        "askyesno",
        lambda title, _message, **_kwargs: confirmations.append(title) or True,
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app.events.put(("personal_update_checked", (True, release)))
    app.personal_update_busy = True
    app.personal_update_status = _Value("")
    app.personal_update_button = _Button()
    app.processing_control = None
    app._download_personal_update = lambda value: downloads.append(value)  # type: ignore[method-assign]
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert confirmations == ["发现 KYNO 新版本"]
    assert downloads == [release]
    assert app.personal_update_status.get() == "发现新版本 v0.5.5"


def test_downloaded_installer_requires_second_confirmation_before_launch_and_exit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    installer = tmp_path / "KYNO-Setup-0.5.5-x64.exe"
    installer.write_bytes(b"verified-installer")
    installer_asset = PersonalInstallerAsset(
        name=installer.name,
        download_url=(
            "https://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.5/KYNO-Setup-0.5.5-x64.exe"
        ),
        size=installer.stat().st_size,
        sha256="a" * 64,
    )
    confirmations: list[str] = []
    launched: list[tuple[Path, PersonalInstallerAsset]] = []
    exited: list[bool] = []
    monkeypatch.setattr(
        gui_module.messagebox,
        "askyesno",
        lambda title, _message, **_kwargs: confirmations.append(title) or True,
    )
    monkeypatch.setattr(
        gui_module,
        "launch_personal_installer",
        lambda path, asset: launched.append((path, asset)),
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app.events.put(("personal_update_downloaded", (installer, installer_asset)))
    app.personal_update_busy = True
    app.personal_update_status = _Value("")
    app.personal_update_progress = _Value(0.0)
    app.personal_update_button = _Button()
    app.processing_control = None
    app.destroy = lambda: exited.append(True)  # type: ignore[method-assign]
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert confirmations == ["升级 KYNO"]
    assert launched == [(installer, installer_asset)]
    assert exited == [True]


def test_non_installed_runtime_does_not_enter_the_personal_update_channel() -> None:
    app = object.__new__(BatchApp)
    app.personal_update_available = False
    app.personal_update_busy = False
    app.personal_update_status = _Value("")
    app.personal_update_button = _Button()

    app._check_personal_update(manual=True)

    assert app.personal_update_status.get() == "此版本不使用个人安装版更新通道"
    assert app.personal_update_busy is False


@pytest.mark.parametrize(
    "busy_attribute",
    (
        "_af3_server_operation_busy",
        "_af3_server_summary_loading",
        "_af3_detail_download_busy",
        "_boltz_server_operation_busy",
        "_boltz_server_summary_loading",
        "_boltz_detail_download_busy",
        "_boltz_local_operation_busy",
        "_af3_tool_operation_busy",
        "_server_detail_export_busy",
    ),
)
def test_personal_update_waits_for_prediction_and_transfer_work(
    busy_attribute: str,
) -> None:
    app = object.__new__(BatchApp)
    app.processing_control = None
    app.esmfold2_panel = type("_EsmPanel", (), {"_busy": False})()
    setattr(app, busy_attribute, True)

    assert app._personal_update_blocking_reason() == "仍有预测、同步或文件任务正在运行"


def test_personal_update_waits_for_esmfold2_work() -> None:
    app = object.__new__(BatchApp)
    app.processing_control = None
    app.esmfold2_panel = type("_EsmPanel", (), {"_busy": True})()

    assert app._personal_update_blocking_reason() == "仍有预测、同步或文件任务正在运行"






@pytest.fixture(scope="module")
def gui_tk_root() -> tk.Tk:
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


def test_configured_server_port_text_preserves_blank_and_valid_values() -> None:
    assert gui_module._configured_server_port_text("") == ""
    assert gui_module._configured_server_port_text("  ") == ""
    assert gui_module._configured_server_port_text("22") == "22"
    assert gui_module._configured_server_port_text("not-a-port") == "not-a-port"


def test_persist_application_settings_allows_blank_ports_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app = object.__new__(BatchApp)
    paths = gui_module.KynoWorkspacePaths.from_root(tmp_path / "nanobody")
    app.research_workspace_root = _Value(str(paths.root))
    app.project_root = tmp_path
    app._research_workspace_paths = lambda: paths  # type: ignore[method-assign]
    app._legacy_workspace_locations = lambda: []  # type: ignore[method-assign]
    monkeypatch.setattr(gui_module, "ensure_workspace", lambda *_args, **_kwargs: None)
    saved: list[gui_module.ApplicationSettings] = []
    monkeypatch.setattr(
        gui_module,
        "save_application_settings",
        lambda path, settings: saved.append(settings) or path,
    )

    blank = gui_module.ApplicationSettings(af3_ssh_port="", boltz_server_ssh_port="")
    app._current_application_settings = lambda: blank  # type: ignore[method-assign]
    assert app._persist_application_settings() == app._application_settings_path
    assert saved[-1].af3_ssh_port == ""
    assert saved[-1].boltz_server_ssh_port == ""

    valid = gui_module.ApplicationSettings(
        af3_ssh_port="22", boltz_server_ssh_port="22"
    )
    app._current_application_settings = lambda: valid  # type: ignore[method-assign]
    app._persist_application_settings()
    assert saved[-1].af3_ssh_port == "22"
    assert saved[-1].boltz_server_ssh_port == "22"

    invalid = gui_module.ApplicationSettings(
        af3_ssh_port="not-a-port", boltz_server_ssh_port="22"
    )
    app._current_application_settings = lambda: invalid  # type: ignore[method-assign]
    previous_save_count = len(saved)
    with pytest.raises(ValueError):
        app._persist_application_settings()
    assert len(saved) == previous_save_count


def test_portable_export_status_does_not_reveal_the_windows_user_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "private-user" / "kyno_preferences.json"
    app = object.__new__(BatchApp)
    app.application_settings_status = _Value("")
    app._current_application_settings = (  # type: ignore[method-assign]
        lambda: ApplicationSettings()
    )
    monkeypatch.setattr(
        gui_module.filedialog,
        "asksaveasfilename",
        lambda **_kwargs: str(destination),
    )

    app._export_portable_application_settings()

    assert destination.is_file()
    assert app.application_settings_status.get() == "偏好已导出：kyno_preferences.json"
    assert "private-user" not in str(app.application_settings_status.get())


def test_saving_settings_applies_esmfold2_defaults_to_the_open_panel(
    tmp_path: Path,
) -> None:
    app = object.__new__(BatchApp)
    settings = gui_module.ApplicationSettings(esmfold2_seed_count=8)
    applied: list[gui_module.ApplicationSettings] = []
    app.application_settings = settings
    app.application_settings_status = _Value("")
    app.boltz_server_status = _Value("")
    app._persist_application_settings = (  # type: ignore[method-assign]
        lambda: tmp_path / "application_settings.json"
    )
    app._apply_prediction_preferences = applied.append  # type: ignore[method-assign]
    app._refresh_af3_server_readiness = lambda: None  # type: ignore[method-assign]
    app._current_boltz_server_profile = (  # type: ignore[method-assign]
        lambda: gui_module.BoltzServerProfile()
    )

    app._save_all_application_settings()

    assert applied == [settings]
    assert app.application_settings_status.get().startswith("已保存：")




class _FakePage:
    def __init__(self) -> None:
        self.packed = False

    def pack(self, **_kwargs: object) -> None:
        self.packed = True

    def pack_forget(self) -> None:
        self.packed = False


def test_completed_af3_project_details_are_loaded_asynchronously_without_download(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    job = Af3RemoteJob(
        job_id="completed_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/completed_af3",
    )
    calls: list[str] = []

    class _Service:
        def summarize_job(self, selected: Af3RemoteJob) -> dict[str, object]:
            calls.append(selected.job_id)
            return {"candidates": [{"candidate_name": "candidate_1"}]}

    class _ImmediateThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            self.target = target
            self.daemon = daemon

        def start(self) -> None:
            self.target()  # type: ignore[operator]

    monkeypatch.setattr(gui_module.threading, "Thread", _ImmediateThread)  # type: ignore[attr-defined]
    app = object.__new__(BatchApp)
    app.af3_server_service = _Service()
    app.af3_server_current_job = job
    app._af3_server_operation_busy = False
    app._af3_server_summary_loading = False
    app._af3_server_summary_gate = LatestRequestGate()
    app.af3_server_mark_store = RankedResultMarkStore(tmp_path / "af3-marks.json")
    app.af3_server_status = _Value("")
    app.events = queue.Queue()
    operation_busy_changes: list[bool] = []
    app._set_af3_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    summary_loading_changes: list[bool] = []
    app._set_af3_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )

    app._open_af3_server_project_details()

    assert calls == [job.job_id]
    assert operation_busy_changes == []
    assert summary_loading_changes == [True]
    kind, payload = app.events.get_nowait()
    assert kind == "af3_server_summary"
    assert payload[0] == job
    assert isinstance(payload[2], RankedResultsReview)
    assert "download" not in inspect.getsource(BatchApp._open_af3_server_project_details)


def test_completed_boltz_project_details_use_a_separate_loading_state(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    job = BoltzRemoteJob(
        job_id="completed_b2",
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir="/srv/boltz/jobs/completed_b2",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
    )
    calls: list[str] = []

    class _Service:
        def summarize_job(self, selected: BoltzRemoteJob) -> dict[str, object]:
            calls.append(selected.job_id)
            return {"candidates": [{"candidate_name": "candidate_1"}]}

    class _ImmediateThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            self.target = target
            self.daemon = daemon

        def start(self) -> None:
            self.target()  # type: ignore[operator]

    monkeypatch.setattr(gui_module.threading, "Thread", _ImmediateThread)  # type: ignore[attr-defined]
    app = object.__new__(BatchApp)
    app.boltz_server_service = _Service()
    app.boltz_server_current_job = job
    app._boltz_server_operation_busy = False
    app._boltz_server_summary_loading = False
    app._boltz_server_summary_gate = LatestRequestGate()
    app.boltz_server_mark_store = RankedResultMarkStore(tmp_path / "boltz-marks.json")
    app.boltz_server_status = _Value("")
    app.events = queue.Queue()
    operation_busy_changes: list[bool] = []
    app._set_boltz_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    summary_loading_changes: list[bool] = []
    app._set_boltz_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )

    app._open_boltz_server_project_details()

    assert calls == [job.job_id]
    assert operation_busy_changes == []
    assert summary_loading_changes == [True]
    kind, payload = app.events.get_nowait()
    assert kind == "boltz_server_summary"
    assert payload[0] == job
    assert isinstance(payload[2], RankedResultsReview)


def test_af3_summary_completion_releases_only_the_summary_loading_state() -> None:
    job = Af3RemoteJob(
        job_id="completed_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/completed_af3",
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app._af3_server_summary_gate = LatestRequestGate()
    generation = app._af3_server_summary_gate.start(job.job_id)
    app.events.put(("af3_server_summary", (job, {"candidates": []}, generation)))
    app.af3_server_status = _Value("")
    operation_busy_changes: list[bool] = []
    app._set_af3_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    summary_loading_changes: list[bool] = []
    app._set_af3_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )
    shown: list[tuple[Af3RemoteJob, dict[str, object]]] = []
    app._show_af3_server_summary = (  # type: ignore[method-assign]
        lambda selected, payload: shown.append((selected, payload))
    )
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert operation_busy_changes == []
    assert summary_loading_changes == [False]
    assert shown == [(job, {"candidates": []})]


def test_boltz_summary_completion_releases_only_the_summary_loading_state() -> None:
    job = BoltzRemoteJob(
        job_id="completed_b2",
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir="/srv/boltz/jobs/completed_b2",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app._boltz_server_summary_gate = LatestRequestGate()
    generation = app._boltz_server_summary_gate.start(job.job_id)
    app.events.put(("boltz_server_summary", (job, {"candidates": []}, generation)))
    app.boltz_server_status = _Value("")
    operation_busy_changes: list[bool] = []
    app._set_boltz_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    summary_loading_changes: list[bool] = []
    app._set_boltz_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )
    shown: list[tuple[BoltzRemoteJob, dict[str, object]]] = []
    app._show_boltz_server_summary = (  # type: ignore[method-assign]
        lambda selected, payload: shown.append((selected, payload))
    )
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert operation_busy_changes == []
    assert summary_loading_changes == [False]
    assert shown == [(job, {"candidates": []})]


def test_af3_submission_selects_the_new_job_before_reenabling_actions() -> None:
    submitted = Af3RemoteJob(
        job_id="8ucd_20260811_mda_af3",
        status="submitted",
        remote_job_dir="/srv/kyno-af3/jobs/8ucd_20260811_mda_af3",
    )
    app = object.__new__(BatchApp)
    app.events = queue.Queue()
    app.events.put(("af3_server_submitted", [submitted]))
    app.af3_server_current_job = None
    app.af3_job_status = _Value("")
    app.af3_server_status = _Value("")
    busy_snapshots: list[tuple[bool, Af3RemoteJob | None]] = []
    destination_snapshots: list[Af3RemoteJob | None] = []
    app._refresh_af3_server_download_destination = (  # type: ignore[method-assign]
        lambda: destination_snapshots.append(app.af3_server_current_job)
    )
    app._set_af3_server_busy = (  # type: ignore[method-assign]
        lambda value: busy_snapshots.append((value, app.af3_server_current_job))
    )
    app.after = lambda *_args: None  # type: ignore[method-assign]

    app._drain_events()

    assert app.af3_server_current_job == submitted
    assert destination_snapshots == [submitted]
    assert busy_snapshots == [(False, submitted)]


def test_opening_af3_project_details_does_not_scan_preserved_local_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_path = tmp_path / "submitted.json"
    input_path.write_text(
        json.dumps(
            {
                "name": "candidate_1",
                "sequences": [
                    {"protein": {"id": "A", "sequence": "TARGETSEQ"}},
                    {"protein": {"id": "B", "sequence": "VHHSEQ"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    job = Af3RemoteJob(
        job_id="completed_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/completed_af3",
        local_input=str(input_path),
    )
    payload = {
        "candidates": [
            {
                "rank": 1,
                "candidate_name": "candidate_1",
                "model_count": 1,
                "pair_iptm_min": 0.7,
            }
        ]
    }
    monkeypatch.setattr(
        gui_module,
        "_af3_job_input_sequences",
        lambda _job: (_ for _ in ()).throw(AssertionError("opening details scanned inputs")),
    )

    prepared_review = gui_module._prepare_af3_server_result_review(
        job,
        payload,
        marked_names=set(),
    )

    assert prepared_review.page(1).total_rows == 1
    assert all(
        not column.key.startswith("input_sequence:")
        for column in prepared_review.export_columns
    )


def test_af3_project_details_export_recovers_sequences_from_preserved_local_input(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "submitted.json"
    input_path.write_text(
        json.dumps(
            {
                "name": "candidate_1",
                "sequences": [
                    {"protein": {"id": "A", "sequence": "TARGETSEQ"}},
                    {"protein": {"id": "B", "sequence": "VHHSEQ"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    job = Af3RemoteJob(
        job_id="completed_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/completed_af3",
        local_input=str(input_path),
    )
    review = RankedResultsReview(
        [{"candidate_name": "candidate_1", "pair_iptm_min": 0.7}],
    )

    export_review = gui_module._prepare_af3_server_result_export(job, review)
    exported = export_review.export_csv(tmp_path / "details.csv")
    text = exported.read_text(encoding="utf-8-sig")

    assert "TARGETSEQ" in text
    assert "VHHSEQ" in text


def test_opening_prepared_af3_project_details_never_scans_inputs_on_the_ui_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Af3RemoteJob(
        job_id="large_completed_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/large_completed_af3",
        local_input=str(tmp_path / "large-input-directory"),
    )
    prepared_review = RankedResultsReview(
        [{"candidate_name": "candidate_1", "pair_iptm_min": 0.7}],
        input_sequences_by_candidate={"candidate_1": (("A", "TARGETSEQ"),)},
    )

    def fail_if_scanned(_job: Af3RemoteJob) -> dict[str, tuple[tuple[str, str], ...]]:
        raise AssertionError("the UI thread must not scan prediction inputs")

    monkeypatch.setattr(gui_module, "_af3_job_input_sequences", fail_if_scanned)
    app = object.__new__(BatchApp)
    app.af3_server_main_page = _FakePage()
    app.af3_server_details_page = _FakePage()
    app._build_af3_server_details_page = lambda: None  # type: ignore[method-assign]

    app._show_af3_server_summary(
        job,
        {"candidates": [{"candidate_name": "candidate_1", "pair_iptm_min": 0.7}]},
        prepared_review=prepared_review,
    )

    assert app.af3_server_result_review is prepared_review
    assert app.af3_server_details_page.packed
    assert not app.af3_server_main_page.packed


@pytest.mark.parametrize("row_count", [1, 1815])
def test_boltz_details_page_keeps_tk_event_loop_responsive(
    gui_tk_root: tk.Tk,
    row_count: int,
) -> None:
    """One-row and large server tasks must both return control to Tk."""

    window = tk.Toplevel(gui_tk_root)
    try:
        window.geometry("1100x700+30+30")
        app = object.__new__(BatchApp)
        app.boltz_server_main_page = ttk.Frame(window)
        app.boltz_server_main_page.pack(fill="both", expand=True)
        app.boltz_server_details_page = ttk.Frame(window)
        app.boltz_server_detail_page_number = 1
        app.boltz_server_detail_page_size = 100
        app._boltz_detail_search_binding_added = True
        app._boltz_detail_download_busy = False
        rows = [
            {
                "rank": index + 1,
                "candidate_name": f"candidate_{index:04d}",
                "model_count": 15,
                "ptm": 0.95,
                "iptm": 0.92,
                "pair_iptm_min": 0.90 - index / 100_000,
                "iptm_mean": 0.91,
                "iptm_std": 0.02,
                "status": "completed",
                "top_model_path": f"predictions/candidate_{index:04d}.cif",
            }
            for index in range(row_count)
        ]
        review = RankedResultsReview(rows)
        review.prepare(page_size=100)
        job = BoltzRemoteJob(
            job_id="4i77_20260827_ky9832-affinity_b2_global5seed3sample",
            scheduler="direct",
            scheduler_id="1",
            remote_job_dir="/srv/kyno/projects/vhh/il13/boltz2/jobs/fixture",
            local_input="",
            status="completed",
            submitted_at="2026-08-27T00:00:00Z",
        )

        app._show_boltz_server_summary(
            job,
            {"candidates": rows},
            prepared_review=review,
        )
        app.boltz_server_detail_fixed_tree.selection_set("candidate_0")
        app.boltz_server_detail_fixed_tree.event_generate("<<TreeviewSelect>>")

        heartbeats: list[int] = []

        def heartbeat() -> None:
            heartbeats.append(len(heartbeats) + 1)
            if len(heartbeats) < 3:
                window.after(15, heartbeat)
            else:
                window.quit()

        window.after(0, heartbeat)
        window.after(1500, window.quit)
        window.mainloop()

        assert heartbeats == [1, 2, 3]
        assert len(app.boltz_server_detail_rows) == min(row_count, 100)
    finally:
        window.destroy()


def test_single_candidate_af3_details_page_keeps_tk_event_loop_responsive(
    gui_tk_root: tk.Tk,
) -> None:
    window = tk.Toplevel(gui_tk_root)
    try:
        window.geometry("1100x700+30+30")
        app = object.__new__(BatchApp)
        app.af3_server_main_page = ttk.Frame(window)
        app.af3_server_main_page.pack(fill="both", expand=True)
        app.af3_server_details_page = ttk.Frame(window)
        app.af3_server_detail_page_number = 1
        app.af3_server_detail_page_size = 100
        app._af3_detail_search_binding_added = True
        app._af3_detail_download_busy = False
        rows = [
            {
                "rank": 1,
                "candidate_name": "candidate_0000",
                "model_count": 1,
                "ptm": 0.95,
                "iptm": 0.92,
                "pair_iptm_min": 0.90,
                "status": "completed",
                "top_model_path": "predictions/candidate_0000.cif",
            }
        ]
        review = RankedResultsReview(rows)
        review.prepare(page_size=100)
        job = Af3RemoteJob(
            job_id="single_candidate_af3",
            status="completed",
            remote_job_dir="/srv/kyno/projects/vhh/il13/alphafold3/jobs/fixture",
        )

        app._show_af3_server_summary(
            job,
            {"candidates": rows},
            prepared_review=review,
        )
        app.af3_server_detail_fixed_tree.selection_set("candidate_0")
        app.af3_server_detail_fixed_tree.event_generate("<<TreeviewSelect>>")

        heartbeats: list[int] = []

        def heartbeat() -> None:
            heartbeats.append(len(heartbeats) + 1)
            if len(heartbeats) < 3:
                window.after(15, heartbeat)
            else:
                window.quit()

        window.after(0, heartbeat)
        window.after(1500, window.quit)
        window.mainloop()

        assert heartbeats == [1, 2, 3]
        assert len(app.af3_server_detail_rows) == 1
    finally:
        window.destroy()


def test_af3_project_list_exposes_details_button_and_double_click() -> None:
    source = inspect.getsource(BatchApp._build_alphafold_tab)
    drain_source = inspect.getsource(BatchApp._drain_events)

    assert "self.af3_server_details_button" in source
    assert 'text="详情"' in source
    assert '"<Double-1>"' in source
    assert "self._open_af3_server_project_details" in source
    assert 'kind == "af3_server_summary"' in drain_source
    assert "self._af3_server_summary_gate.is_current" in drain_source


def test_gui_submission_names_are_user_chosen_and_safely_normalized(
    tmp_path: Path,
) -> None:
    af3 = tmp_path / "8ucd_20260811_md500-1000_af3_recheck.json"
    b2 = tmp_path / "8ucd_20260811_mda_b2.yaml"

    assert _normalized_submission_job_names([af3], None, engine="af3") == [af3.stem]
    assert _normalized_submission_job_names([b2], [b2.stem], engine="b2") == [b2.stem]
    assert _normalized_submission_job_names([af3], ["STEAP1 batch"], engine="af3") == [
        "steap1-batch"
    ]
    assert _normalized_submission_job_names([af3], ["IL13_20260824"], engine="b2") == [
        "il13_20260824"
    ]

    af3_source = inspect.getsource(BatchApp._submit_af3_json_paths)
    b2_source = inspect.getsource(BatchApp._submit_boltz_server_job)
    assert "_normalized_submission_job_names" in af3_source
    assert "normalize_job_name" in b2_source

    af3_workspace = inspect.getsource(BatchApp._build_alphafold_tab)
    boltz_workspace = inspect.getsource(BatchApp._build_boltz_server_workspace)
    assert "_JOB_NAME_HINT" not in af3_workspace
    assert "_JOB_NAME_HINT" not in boltz_workspace
    assert 'text="任务名称"' in af3_workspace
    assert 'text="任务名称"' in boltz_workspace


def test_fixed75_family_existing_directory_remains_one_batch_submission(
    tmp_path: Path,
) -> None:
    source = tmp_path / "8ucd_20260814_mda_af3_family"
    source.mkdir()
    for index in range(2):
        (source / f"{index:04d}.json").write_text(
            json.dumps({"name": f"candidate-{index}"}),
            encoding="utf-8",
        )

    assert gui_module._collect_af3_existing_submission_sources(
        source,
        scoring_profile="fixed75_vhh",
        msa_reuse_mode="vhh-family",
    ) == [source.resolve()]
    assert gui_module._collect_af3_existing_submission_sources(
        source,
        scoring_profile="fixed75_vhh",
        msa_reuse_mode="exact",
    ) == [source / "0000.json", source / "0001.json"]


def test_existing_fixed75_family_directory_reaches_submitter_without_expansion(
    tmp_path: Path,
) -> None:
    source = tmp_path / "8ucd_20260814_mda_af3_family"
    source.mkdir()
    for index in range(2):
        (source / f"{index:04d}.json").write_text(
            json.dumps({"name": f"candidate-{index}"}),
            encoding="utf-8",
        )
    app = object.__new__(BatchApp)
    app.af3_server_service = object()
    app.af3_existing_json_source = _Value(str(source))
    app._selected_af3_scoring_profile = lambda: "fixed75_vhh"  # type: ignore[method-assign]
    app._selected_af3_msa_reuse_mode = lambda: "vhh-family"  # type: ignore[method-assign]
    submitted: list[Path] = []
    submitted_profiles: list[str] = []
    app._submit_af3_json_paths = (  # type: ignore[method-assign]
        lambda paths, *, job_names=None, scoring_profile: (
            submitted.extend(paths),
            submitted_profiles.append(scoring_profile),
        )
    )

    app._submit_existing_af3_json()

    assert submitted == [source.resolve()]
    assert submitted_profiles == ["fixed75_vhh"]


def test_af3_submission_captures_scoring_profile_before_background_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_path = tmp_path / "8ucd_20260814_mda_af3_family.json"
    input_path.write_text("{}", encoding="utf-8")
    deferred: list[object] = []
    submitted_profiles: list[str] = []

    class _DeferredThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            deferred.append(target)
            assert daemon is True

        def start(self) -> None:
            return

    class _Service:
        def submit(self, *_args: object, scoring_profile: str, **_kwargs: object) -> object:
            submitted_profiles.append(scoring_profile)
            return object()

    selected_profile = _Value("fixed75_vhh")
    app = object.__new__(BatchApp)
    app.af3_server_service = _Service()
    app._current_af3_server_profile = lambda: Af3ServerProfile()  # type: ignore[method-assign]
    app._selected_af3_scoring_profile = selected_profile.get  # type: ignore[method-assign]
    app.af3_num_diffusion_samples = _Value("5")
    app.af3_num_recycles = _Value("10")
    app.af3_max_template_date = _Value("2022-09-28")
    app.af3_shard_size = _Value("25")
    app.af3_remember_msa = _Value(False)
    app.af3_msa_reuse_mode = _Value("仅完全相同序列")
    app.af3_run_mode = _Value("完整预测")
    app.af3_job_status = _Value("")
    app.af3_server_status = _Value("")
    app.events = queue.Queue()
    app._set_af3_server_busy = lambda _busy: None  # type: ignore[method-assign]
    monkeypatch.setattr(gui_module.threading, "Thread", _DeferredThread)

    app._submit_af3_json_paths([input_path])
    selected_profile.set("standard")
    assert len(deferred) == 1
    deferred[0]()  # type: ignore[operator]

    assert submitted_profiles == ["fixed75_vhh"]


class _FakeCombobox:
    def __init__(self) -> None:
        self.values: tuple[str, ...] = ()
        self.index = -1

    def configure(self, *, values: tuple[str, ...]) -> None:
        self.values = values

    def current(self, index: int | None = None) -> int:
        if index is not None:
            self.index = index
        return self.index


class _FakeTree:
    def __init__(self) -> None:
        self.order: list[str] = []
        self.values: dict[str, tuple[str, ...]] = {}
        self.insert_count = 0
        self.update_count = 0
        self.delete_count = 0

    def get_children(self, _parent: str = "") -> tuple[str, ...]:
        return tuple(self.order)

    def exists(self, item_id: str) -> bool:
        return item_id in self.values

    def insert(
        self,
        _parent: str,
        index: str | int,
        *,
        iid: str,
        values: tuple[object, ...],
    ) -> None:
        self.insert_count += 1
        self.values[iid] = tuple(str(value) for value in values)
        if index == "end":
            self.order.append(iid)
        else:
            self.order.insert(int(index), iid)

    def item(
        self,
        item_id: str,
        option: str | None = None,
        **changes: tuple[object, ...],
    ) -> tuple[str, ...] | None:
        if "values" in changes:
            self.update_count += 1
            self.values[item_id] = tuple(str(value) for value in changes["values"])
        if option == "values":
            return self.values[item_id]
        return None

    def delete(self, *item_ids: str) -> None:
        self.delete_count += len(item_ids)
        for item_id in item_ids:
            self.values.pop(item_id, None)
            self.order.remove(item_id)

    def move(self, item_id: str, _parent: str, index: int) -> None:
        self.order.remove(item_id)
        self.order.insert(index, item_id)


def test_af3_download_size_options_refresh_when_the_selected_task_changes() -> None:
    first = Af3RemoteJob(
        job_id="first",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/first",
        download_balanced_bytes=10 * 1024**2,
        download_minimal_bytes=5 * 1024**2,
        download_complete_bytes=20 * 1024**2,
    )
    second = Af3RemoteJob(
        job_id="second",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/second",
        download_balanced_bytes=30 * 1024**2,
        download_minimal_bytes=15 * 1024**2,
        download_complete_bytes=60 * 1024**2,
    )
    app = object.__new__(BatchApp)
    app.af3_server_projects = [first, second]
    app.af3_server_checked_job_ids = set()
    app.af3_server_current_job = first
    app.af3_server_include_logs = _Value(False)
    app.af3_server_result_mode = _Value("minimal")
    app.af3_server_result_mode_display = _Value("")
    app.af3_server_result_mode_picker = _FakeCombobox()

    app._refresh_af3_result_mode_options()
    first_values = app.af3_server_result_mode_picker.values
    app.af3_server_current_job = second
    app._refresh_af3_result_mode_options()

    assert first_values != app.af3_server_result_mode_picker.values
    assert app.af3_server_result_mode.get() == "minimal"
    assert app.af3_server_result_mode_display.get() == "最佳模型（约 15.0 MB）"


def test_open_workspace_creates_the_navigator_and_opens_it(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    app = object.__new__(BatchApp)
    app.project_root = tmp_path / "KYINNO"
    app.research_workspace_root = _Value(
        str(tmp_path / "AWork" / "workspace" / "nanobody")
    )
    opened: list[Path] = []
    monkeypatch.setattr(gui_module, "_open_path", opened.append)  # type: ignore[attr-defined]

    app._open_research_workspace()

    navigator = tmp_path / "AWork" / "workspace" / "nanobody" / "_kyno_workspace"
    assert opened == [navigator]
    assert (navigator / "00_all-projects.url").is_file()


def test_app_uses_a_saved_research_root_and_falls_back_to_the_awork_default(
) -> None:
    source = inspect.getsource(BatchApp.__init__)

    assert "preferences.research_workspace_root.strip() or str(default_nanobody_root())" in source


def test_af3_direct_task_shows_the_resolved_canonical_input_parent(
    tmp_path: Path,
) -> None:
    canonical = tmp_path / "Desktop" / "AWork" / "workspace" / "nanobody"
    task_name = "8ucd_20260811_mda_af3"
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(canonical))
    app.af3_direct_task_name = _Value(task_name)
    app.af3_direct_input_destination = _Value("")

    app._refresh_af3_direct_input_destination()

    assert Path(app.af3_direct_input_destination.get()) == (
        canonical / "8ucd" / task_name / "input"
    )




def test_boltz_local_task_shows_canonical_results_without_reusing_history(
    tmp_path: Path,
) -> None:
    canonical = tmp_path / "Desktop" / "AWork" / "workspace" / "nanobody"
    history = tmp_path / "Documents" / "KYINNO" / "outputs" / "boltz2"
    task_name = "8ucd_20260811_mda_b2"
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(canonical))
    app.boltz_input = _Value(str(tmp_path / f"{task_name}.yaml"))
    app.boltz_output = _Value(str(history))
    app.boltz_local_result_destination = _Value("")

    app._refresh_boltz_local_result_destination()

    assert Path(app.boltz_local_result_destination.get()) == (
        canonical / "8ucd" / task_name / "results"
    )
    assert Path(app.boltz_output.get()) == history


def test_server_record_paths_use_the_research_workspace(tmp_path: Path) -> None:
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(tmp_path / "nanobody"))

    assert app._server_record_dir("af3") == (
        tmp_path / "nanobody" / "_kyno_workspace" / "server_records" / "af3"
    )
    assert app._server_record_dir("b2") == (
        tmp_path / "nanobody" / "_kyno_workspace" / "server_records" / "b2"
    )


def test_download_parent_always_uses_the_canonical_research_workspace(
    tmp_path: Path,
) -> None:
    root = tmp_path / "nanobody"
    (root / "8UCD").mkdir(parents=True)
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(root))
    app.af3_server_download_dir = _Value(str(root))
    app.boltz_server_download_dir = _Value(str(root))

    assert app._download_parent("8ucd_20260811_mda_af3", engine="af3") == root / "8UCD"


def test_af3_selected_job_shows_its_resolved_download_parent(tmp_path: Path) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(root))
    app.af3_server_current_job = Af3RemoteJob(
        job_id="8ucd_20260811_mda_af3",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/8ucd_20260811_mda_af3",
    )
    app.af3_server_download_destination = _Value("")

    app._refresh_af3_server_download_destination()

    assert Path(app.af3_server_download_destination.get()) == root / "8ucd"


def test_boltz_selected_job_shows_its_resolved_download_parent(tmp_path: Path) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(root))
    app.boltz_server_current_job = BoltzRemoteJob(
        job_id="8ucd_20260811_mda_b2",
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir="/srv/boltz/jobs/8ucd_20260811_mda_b2",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
    )
    app.boltz_server_download_destination = _Value("")

    app._refresh_boltz_server_download_destination()

    assert Path(app.boltz_server_download_destination.get()) == root / "8ucd"


def test_new_direct_af3_task_ignores_a_legacy_output_field(
    tmp_path: Path,
) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    legacy_output = tmp_path / "Documents" / "KYINNO" / "outputs"
    task_name = "8ucd_20260811_mda_af3"
    app = object.__new__(BatchApp)
    app.af3_server_service = object()
    app.research_workspace_root = _Value(str(root))
    app.af3_job_output = _Value(str(legacy_output))
    app.af3_direct_task_name = _Value(task_name)
    app.af3_model_seeds = _Value("")
    app._current_af3_direct_entities = lambda: [  # type: ignore[method-assign]
        Af3ServerEntity("protein", "ACDEFGHIKLMNPQRSTVWY")
    ]
    app._current_af3_server_profile = (  # type: ignore[method-assign]
        lambda: Af3ServerProfile()
    )
    submitted: list[Path] = []
    app._submit_af3_json_paths = (  # type: ignore[method-assign]
        lambda paths, *, job_names=None: submitted.extend(paths)
    )

    app._submit_direct_af3_prediction()

    expected_parent = root / "8ucd" / task_name / "input"
    assert len(submitted) == 1
    assert expected_parent in submitted[0].parents
    assert submitted[0].is_file()
    assert not legacy_output.exists()


def test_new_batch_af3_task_ignores_a_custom_output_field(
    tmp_path: Path,
) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    custom_output = tmp_path / "custom-af3-output"
    task_name = "8ucd_20260811_mdb_af3"
    table = tmp_path / "paired.csv"
    sequence = "ACDEFGHIKLMNPQRSTVWY"
    table.write_text(
        "rank,task_name,entity_1_order,entity_1_type,entity_1_copies,"
        "entity_1_value,entity_1_use_template,entity_2_order,entity_2_type,"
        "entity_2_copies,entity_2_value,entity_2_use_template,entity_3_order,"
        "entity_3_type,entity_3_copies,entity_3_value,entity_3_use_template\n"
        f"1,candidate_1,1,Protein,1,{sequence},false,2,Protein,1,{sequence},"
        f"false,3,Protein,1,{sequence},false\n",
        encoding="utf-8-sig",
    )
    app = object.__new__(BatchApp)
    app.af3_server_service = object()
    app.research_workspace_root = _Value(str(root))
    app.af3_job_output = _Value(str(custom_output))
    app.af3_direct_task_name = _Value(task_name)
    app.af3_paired_batch_source = _Value(str(table))
    app.af3_model_seeds = _Value("")
    app.af3_use_structure_template = _Value(False)
    app.af3_job_status = _Value("")
    app._current_af3_server_profile = (  # type: ignore[method-assign]
        lambda: Af3ServerProfile()
    )
    submitted: list[Path] = []
    app._submit_af3_json_paths = (  # type: ignore[method-assign]
        lambda paths, *, job_names=None: submitted.extend(paths)
    )

    app._submit_af3_paired_batch()

    expected_parent = root / "8ucd" / task_name / "input"
    assert len(submitted) == 1
    assert expected_parent in submitted[0].parents
    assert submitted[0].is_file()
    assert not custom_output.exists()






def test_new_local_boltz_run_uses_canonical_results_without_changing_input(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    custom_output = tmp_path / "custom-boltz-output"
    task_name = "8ucd_20260811_mda_b2"
    selected_input = tmp_path / f"{task_name}.yaml"
    selected_input.write_text("version: 1\n", encoding="utf-8")
    captured: list[BoltzRunOptions] = []

    class _ImmediateThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            self.target = target
            self.daemon = daemon

        def start(self) -> None:
            self.target()  # type: ignore[operator]

    def run_prediction(
        _provider: BoltzProviderConfig,
        options: BoltzRunOptions,
        **_kwargs: object,
    ) -> BoltzRunResult:
        captured.append(options)
        return BoltzRunResult(
            provider="native",
            output_dir=str(Path(options.output_dir) / task_name),
            return_code=0,
            cancelled=False,
        )

    monkeypatch.setattr(gui_module.threading, "Thread", _ImmediateThread)  # type: ignore[attr-defined]
    monkeypatch.setattr(gui_module, "run_boltz_prediction", run_prediction)  # type: ignore[attr-defined]
    app = object.__new__(BatchApp)
    app.research_workspace_root = _Value(str(root))
    app.boltz_input = _Value(str(selected_input))
    app.boltz_output = _Value(str(custom_output))
    app.boltz_local_result_destination = _Value("stale")
    app.boltz_status = _Value("")
    app.events = queue.Queue()
    app._boltz_options_from_controls = (  # type: ignore[method-assign]
        lambda input_path, output_dir: BoltzRunOptions(
            input_path=input_path,
            output_dir=output_dir,
        )
    )
    app._begin_boltz_runtime_tracking = lambda: None  # type: ignore[method-assign]
    app._set_boltz_busy = lambda _value: None  # type: ignore[method-assign]
    app._append_boltz_log = lambda _value: None  # type: ignore[method-assign]
    app._boltz_provider_config = (  # type: ignore[method-assign]
        lambda: BoltzProviderConfig(provider="native")
    )

    app._run_boltz_prediction()

    expected_results = root / "8ucd" / task_name / "results"
    assert len(captured) == 1
    assert Path(captured[0].output_dir) == expected_results
    assert app.boltz_local_result_destination.get() == str(expected_results)
    assert app.boltz_output.get() == str(custom_output)
    assert app.boltz_input.get() == str(selected_input)
    assert not custom_output.exists()
    assert app._download_parent("legacy-job", engine="b2") == (
        root / "_kyno_workspace" / "downloads" / "b2"
    )


def test_local_boltz_run_expands_independent_seeds_into_separate_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_path = tmp_path / "candidate.yaml"
    input_path.write_text("version: 1\n", encoding="utf-8")
    captured: list[BoltzRunOptions] = []

    class _ImmediateThread:
        def __init__(self, *, target: object, daemon: bool) -> None:
            self.target = target
            self.daemon = daemon

        def start(self) -> None:
            self.target()  # type: ignore[operator]

    def run_prediction(
        _provider: BoltzProviderConfig,
        options: BoltzRunOptions,
        **_kwargs: object,
    ) -> BoltzRunResult:
        captured.append(options)
        return BoltzRunResult(
            provider="native",
            output_dir=str(options.output_dir),
            return_code=0,
            cancelled=False,
        )

    monkeypatch.setattr(gui_module.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(gui_module, "run_boltz_prediction", run_prediction)
    app = object.__new__(BatchApp)
    app.__dict__.update(
        {
            "research_workspace_root": _Value(str(tmp_path / "nanobody")),
            "boltz_input": _Value(str(input_path)),
            "boltz_output": _Value("unused"),
            "boltz_local_result_destination": _Value(""),
            "boltz_status": _Value(""),
            "boltz_seed": _Value("7"),
            "boltz_seed_count": _Value("3"),
            "events": queue.Queue(),
        }
    )
    app._boltz_options_from_controls = (  # type: ignore[method-assign]
        lambda selected_input, output: BoltzRunOptions(
            input_path=selected_input,
            output_dir=output,
            seed=7,
        )
    )
    app._begin_boltz_runtime_tracking = lambda: None  # type: ignore[method-assign]
    app._set_boltz_busy = lambda _value: None  # type: ignore[method-assign]
    app._append_boltz_log = lambda _value: None  # type: ignore[method-assign]
    app._boltz_provider_config = lambda: BoltzProviderConfig(provider="native")  # type: ignore[method-assign]

    app._run_boltz_prediction()

    assert [options.seed for options in captured] == [7, 8, 9]
    assert [Path(options.output_dir).name for options in captured] == [
        "seed_7",
        "seed_8",
        "seed_9",
    ]


def test_switching_af3_project_invalidates_an_inflight_details_request() -> None:
    old = Af3RemoteJob(
        job_id="old",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/old",
    )
    new = Af3RemoteJob(
        job_id="new",
        status="completed",
        remote_job_dir="/srv/kyno-af3/jobs/new",
    )

    class _SelectionTree:
        @staticmethod
        def selection() -> tuple[str, ...]:
            return ("new",)

        @staticmethod
        def focus() -> str:
            return "new"

    app = object.__new__(BatchApp)
    app.af3_server_project_tree = _SelectionTree()
    app.af3_server_visible_projects = [new]
    app.af3_server_current_job = old
    app.af3_server_status = _Value("")
    app._af3_server_operation_busy = True
    app._af3_server_summary_loading = True
    app._af3_server_summary_gate = LatestRequestGate()
    generation = app._af3_server_summary_gate.start(old.job_id)
    operation_busy_changes: list[bool] = []
    app._set_af3_server_busy = (  # type: ignore[method-assign]
        operation_busy_changes.append
    )
    summary_loading_changes: list[tuple[bool, Af3RemoteJob | None]] = []
    app._set_af3_server_summary_loading = (  # type: ignore[method-assign]
        lambda value: summary_loading_changes.append(
            (value, app.af3_server_current_job)
        )
    )
    app._refresh_af3_result_mode_options = lambda: None  # type: ignore[method-assign]
    app._refresh_af3_server_runtime_display = lambda: None  # type: ignore[method-assign]
    app._refresh_af3_server_download_destination = lambda: None  # type: ignore[method-assign]
    control_refreshes: list[Af3RemoteJob | None] = []
    app._refresh_af3_server_controls = (  # type: ignore[method-assign]
        lambda: control_refreshes.append(app.af3_server_current_job)
    )

    app._select_af3_server_project()

    assert app.af3_server_current_job == new
    assert not app._af3_server_summary_gate.is_current(old.job_id, generation)
    assert app._af3_server_operation_busy is True
    assert operation_busy_changes == []
    assert summary_loading_changes == [(False, new)]
    assert control_refreshes == [new]


def test_switching_af3_project_refreshes_real_actions_without_unlocking_operation(
    gui_tk_root: tk.Tk,
) -> None:
    root = ttk.Frame(gui_tk_root)
    try:
        old = Af3RemoteJob(
            job_id="old",
            status="running",
            remote_job_dir="/srv/kyno-af3/jobs/old",
        )
        new = Af3RemoteJob(
            job_id="new",
            status="completed",
            remote_job_dir="/srv/kyno-af3/jobs/new",
        )
        app = object.__new__(BatchApp)
        app.af3_server_project_tree = ttk.Treeview(root)
        for job in (old, new):
            app.af3_server_project_tree.insert("", "end", iid=job.job_id)
        app.af3_server_project_tree.selection_set(new.job_id)
        app.af3_server_project_tree.focus(new.job_id)
        app.af3_server_projects = [old, new]
        app.af3_server_visible_projects = [old, new]
        app.af3_server_checked_job_ids = set()
        app.af3_server_current_job = old
        app.af3_server_service = object()
        app.af3_server_status = _Value("")
        app._af3_server_operation_busy = False
        app._af3_server_summary_loading = False
        app._af3_server_summary_gate = LatestRequestGate()
        app.af3_server_progress = ttk.Progressbar(root)
        for name in (
            "af3_login_button",
            "af3_logout_button",
            "af3_server_sync_button",
            "af3_submit_button",
            "af3_paired_batch_submit_button",
            "af3_existing_submit_button",
            "af3_server_download_button",
            "af3_server_details_button",
            "af3_server_cancel_button",
            "af3_server_retry_button",
            "af3_server_delete_button",
        ):
            setattr(app, name, ttk.Button(root))
        app._refresh_af3_server_download_destination = lambda: None  # type: ignore[method-assign]
        app._refresh_af3_result_mode_options = lambda: None  # type: ignore[method-assign]
        app._refresh_af3_server_runtime_display = lambda: None  # type: ignore[method-assign]

        app._refresh_af3_server_controls()
        assert str(app.af3_server_details_button["state"]) == "disabled"

        app._select_af3_server_project()

        assert str(app.af3_server_details_button["state"]) == "normal"
        assert str(app.af3_server_download_button["state"]) == "normal"
        assert app._af3_server_operation_busy is False

        app.af3_server_current_job = old
        app._af3_server_operation_busy = True
        app._refresh_af3_server_controls()
        app._select_af3_server_project()

        assert app._af3_server_operation_busy is True
        assert str(app.af3_server_details_button["state"]) == "disabled"
        assert str(app.af3_server_download_button["state"]) == "disabled"
    finally:
        root.destroy()


def test_switching_boltz_project_only_cancels_its_inflight_details_request() -> None:
    old = BoltzRemoteJob(
        job_id="old",
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir="/srv/boltz/jobs/old",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
    )
    new = BoltzRemoteJob(
        job_id="new",
        scheduler="direct",
        scheduler_id="2",
        remote_job_dir="/srv/boltz/jobs/new",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:01:00Z",
    )

    class _SelectionTree:
        @staticmethod
        def selection() -> tuple[str, ...]:
            return ("new",)

        @staticmethod
        def focus() -> str:
            return "new"

    app = object.__new__(BatchApp)
    app.boltz_server_project_tree = _SelectionTree()
    app.boltz_server_visible_projects = [new]
    app.boltz_server_current_job = old
    app.boltz_server_history = _Value("")
    app.boltz_server_status = _Value("")
    app._boltz_server_operation_busy = True
    app._boltz_server_summary_loading = True
    app._boltz_server_summary_gate = LatestRequestGate()
    generation = app._boltz_server_summary_gate.start(old.job_id)
    operation_busy_changes: list[bool] = []
    app._set_boltz_server_busy = (  # type: ignore[method-assign]
        operation_busy_changes.append
    )
    summary_loading_changes: list[tuple[bool, BoltzRemoteJob | None]] = []
    app._set_boltz_server_summary_loading = (  # type: ignore[method-assign]
        lambda value: summary_loading_changes.append(
            (value, app.boltz_server_current_job)
        )
    )
    app._refresh_boltz_result_mode_options = lambda: None  # type: ignore[method-assign]
    app._refresh_boltz_server_runtime_display = lambda: None  # type: ignore[method-assign]
    app._refresh_boltz_server_download_destination = lambda: None  # type: ignore[method-assign]
    control_refreshes: list[BoltzRemoteJob | None] = []
    app._refresh_boltz_server_controls = (  # type: ignore[method-assign]
        lambda: control_refreshes.append(app.boltz_server_current_job)
    )

    app._select_boltz_server_project()

    assert app.boltz_server_current_job == new
    assert not app._boltz_server_summary_gate.is_current(old.job_id, generation)
    assert app._boltz_server_operation_busy is True
    assert operation_busy_changes == []
    assert summary_loading_changes == [(False, new)]
    assert control_refreshes == [new]


def test_switching_boltz_project_refreshes_real_actions_without_unlocking_operation(
    gui_tk_root: tk.Tk,
) -> None:
    root = ttk.Frame(gui_tk_root)
    try:
        old = BoltzRemoteJob(
            job_id="old",
            scheduler="direct",
            scheduler_id="1",
            remote_job_dir="/srv/boltz/jobs/old",
            local_input="",
            status="running",
            submitted_at="2026-08-11T00:00:00Z",
        )
        new = BoltzRemoteJob(
            job_id="new",
            scheduler="direct",
            scheduler_id="2",
            remote_job_dir="/srv/boltz/jobs/new",
            local_input="",
            status="completed",
            submitted_at="2026-08-11T00:01:00Z",
        )
        app = object.__new__(BatchApp)
        app.boltz_server_project_tree = ttk.Treeview(root)
        for job in (old, new):
            app.boltz_server_project_tree.insert("", "end", iid=job.job_id)
        app.boltz_server_project_tree.selection_set(new.job_id)
        app.boltz_server_project_tree.focus(new.job_id)
        app.boltz_server_projects = [old, new]
        app.boltz_server_visible_projects = [old, new]
        app.boltz_server_checked_job_ids = set()
        app.boltz_server_current_job = old
        app.boltz_server_service = object()
        app.boltz_server_history = _Value("")
        app.boltz_server_status = _Value("")
        app._boltz_server_operation_busy = False
        app._boltz_server_summary_loading = False
        app._boltz_server_summary_gate = LatestRequestGate()
        app.boltz_server_progress = ttk.Progressbar(root)
        for name in (
            "boltz_server_login_button",
            "boltz_server_logout_button",
            "boltz_server_check_button",
            "boltz_server_repair_cuda_button",
            "boltz_server_submit_button",
            "boltz_server_sync_button",
            "boltz_server_cancel_button",
            "boltz_server_download_button",
            "boltz_server_details_button",
            "boltz_server_delete_button",
        ):
            setattr(app, name, ttk.Button(root))
        app._refresh_boltz_server_download_destination = lambda: None  # type: ignore[method-assign]
        app._refresh_boltz_result_mode_options = lambda: None  # type: ignore[method-assign]
        app._refresh_boltz_server_runtime_display = lambda: None  # type: ignore[method-assign]

        app._refresh_boltz_server_controls()
        assert str(app.boltz_server_details_button["state"]) == "disabled"

        app._select_boltz_server_project()

        assert str(app.boltz_server_details_button["state"]) == "normal"
        assert str(app.boltz_server_download_button["state"]) == "normal"
        assert app._boltz_server_operation_busy is False

        app.boltz_server_current_job = old
        app._boltz_server_operation_busy = True
        app._refresh_boltz_server_controls()
        app._select_boltz_server_project()

        assert app._boltz_server_operation_busy is True
        assert str(app.boltz_server_details_button["state"]) == "disabled"
        assert str(app.boltz_server_download_button["state"]) == "disabled"
    finally:
        root.destroy()


def test_af3_logout_invalidates_details_and_clears_both_busy_states() -> None:
    app = object.__new__(BatchApp)
    app.af3_server_session = None
    app.af3_server_service = object()
    app._af3_server_sync_in_progress = True
    app._af3_server_summary_gate = LatestRequestGate()
    generation = app._af3_server_summary_gate.start("old")
    app.af3_server_status = _Value("")
    operation_busy_changes: list[bool] = []
    summary_loading_changes: list[bool] = []
    app._set_af3_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    app._set_af3_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )

    app._logout_af3_server()

    assert not app._af3_server_summary_gate.is_current("old", generation)
    assert app.af3_server_service is None
    assert operation_busy_changes == [False]
    assert summary_loading_changes == [False]


def test_boltz_logout_invalidates_details_and_clears_both_busy_states() -> None:
    app = object.__new__(BatchApp)
    app.boltz_server_session = None
    app.boltz_server_service = object()
    app._boltz_server_sync_in_progress = True
    app._boltz_server_summary_gate = LatestRequestGate()
    generation = app._boltz_server_summary_gate.start("old")
    app.boltz_server_status = _Value("")
    operation_busy_changes: list[bool] = []
    summary_loading_changes: list[bool] = []
    app._set_boltz_server_busy = operation_busy_changes.append  # type: ignore[method-assign]
    app._set_boltz_server_summary_loading = (  # type: ignore[method-assign]
        summary_loading_changes.append
    )

    app._logout_boltz_server()

    assert not app._boltz_server_summary_gate.is_current("old", generation)
    assert app.boltz_server_service is None
    assert operation_busy_changes == [False]
    assert summary_loading_changes == [False]


def test_sidebar_exposes_a_persistent_open_workspace_action() -> None:
    source = inspect.getsource(BatchApp._build_sidebar)

    assert 'text="打开工作区"' in source
    assert "command=self._open_research_workspace" in source

    settings_source = inspect.getsource(BatchApp._build_settings_tab)
    assert '"科研工作区"' in settings_source
    assert (
        '"科研根目录", self.research_workspace_root, "workspace_destination"'
        in settings_source
    )
    assert "command=self._open_research_workspace" in settings_source
    assert 'text="应用统一路径"' not in settings_source
    assert '("任务目录", self.af3_direct_input_destination' in settings_source
    assert '("结果目录", self.boltz_local_result_destination' in settings_source
    assert '("下载目录", self.af3_server_download_destination' in settings_source
    assert '("下载目录", self.boltz_server_download_destination' in settings_source
    assert "（自动）" not in settings_source
    assert "历史生成目录" not in settings_source
    assert "历史输出目录" not in settings_source
    assert "历史下载目录" not in settings_source
    assert '{"workspace_destination", "history_folder"}' in settings_source
    assert '"readonly"' in settings_source
    assert 'text="打开文件夹"' in settings_source

    drop_source = inspect.getsource(BatchApp._install_local_path_input_support)
    for history_attribute in (
        "af3_job_output",
        "af3_server_download_dir",
        "boltz_output",
        "boltz_server_download_dir",
    ):
        assert history_attribute not in drop_source


def test_legacy_analysis_workspace_is_removed_from_the_desktop() -> None:
    init_source = inspect.getsource(BatchApp.__init__)
    ui_source = inspect.getsource(BatchApp._build_ui)

    assert 'self.analysis_mode = tk.StringVar(value="custom_fab")' not in init_source
    assert '"analysis": analysis_tab' not in ui_source
    assert "科研分析" not in ui_source
    assert not hasattr(BatchApp, "_preview")
    assert not hasattr(BatchApp, "_run")
    assert not hasattr(BatchApp, "_open_navigator")
    assert "IL-18＋VHH（7AL7表位）" not in ui_source
    assert "IL-18＋VHH界面能量" not in ui_source
    assert "界面能量范围" not in ui_source
    assert "自定义靶蛋白＋Fab（重/轻链）" not in ui_source
    assert 'text="靶蛋白＋Fab"' not in ui_source
    assert "结构叠合、表位比较与评分" not in ui_source


def test_removed_analysis_routes_stay_absent_while_vhh_code_is_retained() -> None:
    assert not hasattr(BatchApp, "_backend_changed")
    assert not hasattr(BatchApp, "_contacts_only_changed")
    assert not hasattr(BatchApp, "_use_boltz_output_for_analysis")
    assert "转到结果分析" not in inspect.getsource(BatchApp._build_boltz_predict_tab)
    assert hasattr(BatchApp, "_build_vhh_admission_tab")


def test_primary_workspaces_do_not_show_long_internal_explanations() -> None:
    ui_source = inspect.getsource(BatchApp._build_ui)
    af3_source = inspect.getsource(BatchApp._build_alphafold_tab)
    about_source = inspect.getsource(BatchApp._build_about_tab)

    for internal_explanation in (
        "长名称自动缩短并保留原名",
        "这是读取方式",
        "这是长期写入开关",
        "fixed75 批次按输入证据识别",
        "界面能量预筛",
    ):
        assert internal_explanation not in ui_source + af3_source + about_source


def test_boltz_project_center_has_no_dedicated_epitope_workflow() -> None:
    source = inspect.getsource(BatchApp._build_boltz_server_workspace)
    converter_source = inspect.getsource(BatchApp._build_text_table_tab)

    assert 'text="表位分析"' not in source
    assert "指定表位引导" not in converter_source
    assert "指定表位强约束" not in converter_source
    assert not hasattr(BatchApp, "_open_boltz_server_epitope_analysis")
    assert not hasattr(BatchApp, "_run_boltz_epitope_analysis")


def test_retired_specialized_analysis_modules_are_removed() -> None:
    source_root = Path(__file__).resolve().parents[1] / "src" / "il18_screen"
    retired_modules = {
        "af3.py",
        "analysis.py",
        "boltz_reporting.py",
        "config.py",
        "mdanalysis_backend.py",
        "pdbfixer_backend.py",
        "pipeline.py",
        "ranking.py",
        "reference.py",
        "report.py",
        "structure.py",
        "tool_status.py",
    }

    assert not {name for name in retired_modules if (source_root / name).exists()}


def test_refreshing_workspace_paths_preserves_history_and_updates_resolved_destinations(
    tmp_path: Path,
) -> None:
    root = tmp_path / "AWork" / "workspace" / "nanobody"
    af3_task = "8ucd_20260811_mda_af3"
    b2_task = "8ucd_20260811_mda_b2"
    app = object.__new__(BatchApp)
    app.project_root = tmp_path / "KYINNO"
    app.research_workspace_root = _Value(str(root))
    app.af3_existing_json_source = _Value("old-af3-input")
    app.af3_job_output = _Value("old-af3-prepared")
    app.af3_server_download_dir = _Value("old-af3-download")
    app.boltz_input = _Value(str(tmp_path / f"{b2_task}.yaml"))
    app.boltz_output = _Value("old-b2-output")
    app.boltz_server_download_dir = _Value("old-b2-download")
    app.af3_direct_task_name = _Value(af3_task)
    app.af3_direct_input_destination = _Value("stale")
    app.af3_server_current_job = Af3RemoteJob(
        job_id=af3_task,
        status="completed",
        remote_job_dir=f"/srv/kyno-af3/jobs/{af3_task}",
    )
    app.af3_server_download_destination = _Value("stale")
    app.boltz_local_result_destination = _Value("stale")
    app.boltz_server_current_job = BoltzRemoteJob(
        job_id=b2_task,
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir=f"/srv/boltz/jobs/{b2_task}",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
    )
    app.boltz_server_download_destination = _Value("stale")

    app._apply_research_workspace_defaults()

    navigator = root / "_kyno_workspace"
    assert app.af3_existing_json_source.get() == "old-af3-input"
    assert app.af3_job_output.get() == "old-af3-prepared"
    assert app.af3_server_download_dir.get() == "old-af3-download"
    assert app.boltz_output.get() == "old-b2-output"
    assert app.boltz_server_download_dir.get() == "old-b2-download"
    assert Path(app.af3_direct_input_destination.get()) == (
        root / "8ucd" / af3_task / "input"
    )
    assert Path(app.af3_server_download_destination.get()) == root / "8ucd"
    assert Path(app.boltz_local_result_destination.get()) == (
        root / "8ucd" / b2_task / "results"
    )
    assert Path(app.boltz_server_download_destination.get()) == root / "8ucd"
    assert (navigator / "workspace_manifest.json").is_file()


def test_app_initializes_the_persisted_research_workspace_before_building_ui() -> None:
    source = inspect.getsource(BatchApp.__init__)

    variable_index = source.index("self.research_workspace_root = tk.StringVar")
    ensure_index = source.index("ensure_workspace(")
    build_index = source.index("self._build_ui()")
    assert variable_index < ensure_index < build_index

    settings_source = inspect.getsource(BatchApp._current_application_settings)
    assert "research_workspace_root=self.research_workspace_root.get().strip()" in settings_source

    vhh_source = inspect.getsource(BatchApp._build_vhh_admission_tab)
    assert "research_root=self._research_workspace_paths().root" in vhh_source


class _BindableSpinbox:
    def __init__(self) -> None:
        self.bindings: dict[str, object] = {}

    def bind(self, sequence: str, callback: object, add: str | None = None) -> None:
        self.bindings[sequence] = callback


class _ClassBindableRoot:
    def __init__(self) -> None:
        self.bindings: dict[tuple[str, str], object] = {}

    def bind_class(
        self,
        class_name: str,
        sequence: str,
        callback: object,
        add: str | None = None,
    ) -> None:
        self.bindings[(class_name, sequence)] = callback


def test_server_project_tree_reconcile_updates_only_changed_rows() -> None:
    tree = _FakeTree()
    first_rows = [
        ("job_a", ("运行中", "job_a", "10%")),
        ("job_b", ("已完成", "job_b", "100%")),
    ]

    _reconcile_tree_rows(tree, first_rows)  # type: ignore[arg-type]
    _reconcile_tree_rows(tree, first_rows)  # type: ignore[arg-type]

    assert tree.insert_count == 2
    assert tree.update_count == 0
    assert tree.delete_count == 0

    _reconcile_tree_rows(  # type: ignore[arg-type]
        tree,
        [
            ("job_b", ("已完成", "job_b", "100%")),
            ("job_a", ("运行中", "job_a", "20%")),
        ],
    )

    assert tree.order == ["job_b", "job_a"]
    assert tree.update_count == 1


def test_server_resource_spinboxes_ignore_mousewheel_value_changes() -> None:
    spinbox = _BindableSpinbox()

    disable_spinbox_mousewheel(spinbox)  # type: ignore[arg-type]

    assert set(spinbox.bindings) == {"<MouseWheel>", "<Button-4>", "<Button-5>"}
    for callback in spinbox.bindings.values():
        assert callable(callback)
        assert callback(object()) == "break"  # type: ignore[operator]


def test_all_parameter_input_controls_ignore_mousewheel_value_changes() -> None:
    root = _ClassBindableRoot()

    install_parameter_mousewheel_guard(root)  # type: ignore[arg-type]

    assert set(root.bindings) == {
        (widget_class, event)
        for widget_class in ("Spinbox", "TSpinbox", "TCombobox")
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>")
    }
    for callback in root.bindings.values():
        assert callable(callback)
        assert callback(object()) == "break"  # type: ignore[operator]


def test_scrollable_workspace_coalesces_a_large_windows_wheel_burst(
    gui_tk_root: tk.Tk,
) -> None:
    root = tk.Toplevel(gui_tk_root)
    try:
        root.geometry("640x420+20+20")
        parent = ttk.Frame(root)
        parent.pack(fill="both", expand=True)
        content, canvas = _make_scrollable_workspace(parent)
        entries: list[ttk.Entry] = []
        for _index in range(240):
            entry = ttk.Entry(content)
            entry.pack(fill="x")
            entries.append(entry)
        root.update()

        for _index in range(120):
            entries[0].event_generate("<MouseWheel>", delta=-120)
        root.after(30, root.quit)
        root.mainloop()

        assert 0 < canvas.yview()[0] < 0.25
    finally:
        root.destroy()


def test_sidebar_navigation_uses_a_native_button_instead_of_a_canvas(
    gui_tk_root: tk.Tk,
) -> None:
    root = tk.Toplevel(gui_tk_root)
    try:
        button = RoundedNavigationButton(root, "科研分析", lambda: None)
        assert isinstance(button, tk.Button)
        assert not isinstance(button, tk.Canvas)
    finally:
        root.destroy()


def test_runtime_duration_format_is_stable_for_live_display() -> None:
    assert format_elapsed_time(0) == "00:00:00"
    assert format_elapsed_time(65) == "00:01:05"
    assert format_elapsed_time(3661.9) == "01:01:01"


def test_server_project_storage_uses_readable_units() -> None:
    assert format_storage_size(0) == "0 B"
    assert format_storage_size(1024) == "1.0 KB"
    assert format_storage_size(7 * 1024**2) == "7.0 MB"
    assert format_storage_size(3 * 1024**3) == "3.0 GB"


def test_format_server_timestamp_converts_to_beijing_time() -> None:
    assert format_server_timestamp("2026-08-06T02:35:06+00:00") == "2026-08-06 10:35"
    assert format_server_timestamp("2026-08-06T10:35:06+08:00") == "2026-08-06 10:35"
    assert format_server_timestamp("2026-08-05T18:30:00Z") == "2026-08-06 02:30"
    assert format_server_timestamp("") == "—"
    assert format_server_timestamp("invalid-time") == "invalid-time"


def test_remote_job_duration_is_live_until_a_terminal_timestamp_exists() -> None:
    running = BoltzRemoteJob(
        job_id="running",
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir="/srv/jobs/running",
        local_input="",
        status="running",
        submitted_at="2026-07-29T10:00:00+00:00",
    )
    completed = BoltzRemoteJob(
        job_id="completed",
        scheduler="direct",
        scheduler_id="2",
        remote_job_dir="/srv/jobs/completed",
        local_input="",
        status="completed",
        submitted_at="2026-07-29T10:00:00+00:00",
        finished_at="2026-07-29T10:03:15+00:00",
    )

    assert boltz_job_elapsed_seconds(
        running, now=datetime(2026, 7, 29, 10, 1, 5, tzinfo=UTC)
    ) == 65
    assert boltz_job_elapsed_seconds(completed) == 195
