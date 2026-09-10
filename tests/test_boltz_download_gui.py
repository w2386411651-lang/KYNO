from __future__ import annotations

import inspect

from il18_screen.boltz_remote import BoltzRemoteJob
from il18_screen.gui import BatchApp


class _Value:
    def __init__(self, value: object) -> None:
        self.value = value

    def get(self) -> object:
        return self.value

    def set(self, value: object) -> None:
        self.value = value


class _Picker:
    def __init__(self) -> None:
        self.values: tuple[str, ...] = ()
        self.index = -1

    def configure(self, *, values: tuple[str, ...]) -> None:
        self.values = values

    def current(self, index: int | None = None) -> int:
        if index is not None:
            self.index = index
        return self.index


def _job(job_id: str, *, balanced: int, minimal: int, complete: int) -> BoltzRemoteJob:
    return BoltzRemoteJob(
        job_id=job_id,
        scheduler="direct",
        scheduler_id="1",
        remote_job_dir=f"/srv/jobs/{job_id}",
        local_input="",
        status="completed",
        submitted_at="2026-08-11T00:00:00Z",
        download_balanced_bytes=balanced,
        download_minimal_bytes=minimal,
        download_complete_bytes=complete,
        download_logs_bytes=1024**2,
    )


def test_boltz_gui_exposes_three_sized_download_modes_and_submits_the_stable_key() -> None:
    first = _job(
        "8ucd_20260811_mda_b2",
        balanced=20 * 1024**2,
        minimal=5 * 1024**2,
        complete=80 * 1024**2,
    )
    second = _job(
        "8ucd_20260811_mdb_b2",
        balanced=30 * 1024**2,
        minimal=7 * 1024**2,
        complete=120 * 1024**2,
    )
    app = object.__new__(BatchApp)
    app.boltz_server_projects = [first, second]
    app.boltz_server_checked_job_ids = {first.job_id, second.job_id}
    app.boltz_server_current_job = first
    app.boltz_include_logs = _Value(True)
    app.boltz_server_result_mode = _Value("minimal")
    app.boltz_server_result_mode_display = _Value("")
    app.boltz_server_result_mode_picker = _Picker()

    app._refresh_boltz_result_mode_options()

    assert app.boltz_server_result_mode_picker.values == (
        "标准结果（约 52.0 MB）",
        "最佳模型（约 14.0 MB）",
        "完整研究归档（约 202.0 MB）",
    )
    assert app.boltz_server_result_mode_display.get() == "最佳模型（约 14.0 MB）"

    build_source = inspect.getsource(BatchApp._build_boltz_server_workspace)
    download_source = inspect.getsource(BatchApp._download_boltz_server_job)
    settings_source = inspect.getsource(BatchApp._current_application_settings)
    assert 'text="下载内容"' in build_source
    assert "_refresh_boltz_result_mode_options" in build_source
    assert "result_mode=result_mode" in download_source
    assert "boltz_server_result_mode=" in settings_source
