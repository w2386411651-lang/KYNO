from __future__ import annotations

import inspect
from dataclasses import fields

from il18_screen.af3_remote import (
    AF3_DOWNLOAD_SIZE_RULES,
    AF3_RESULT_MODE_ORDER,
    Af3RemoteJob,
    Af3RemoteService,
)
from il18_screen.boltz_remote import (
    BOLTZ_DOWNLOAD_SIZE_RULES,
    BOLTZ_RESULT_MODE_ORDER,
    BoltzRemoteJob,
    BoltzRemoteService,
)
from il18_screen.gui import BatchApp

EXPECTED_DOWNLOAD_MODES = ("balanced", "minimal", "complete")
EXPECTED_DOWNLOAD_SIZE_FIELDS = {
    "download_balanced_bytes",
    "download_minimal_bytes",
    "download_complete_bytes",
    "download_logs_bytes",
}


def test_af3_and_boltz_expose_one_shared_download_contract() -> None:
    assert AF3_RESULT_MODE_ORDER == EXPECTED_DOWNLOAD_MODES
    assert BOLTZ_RESULT_MODE_ORDER == EXPECTED_DOWNLOAD_MODES
    assert tuple(AF3_DOWNLOAD_SIZE_RULES) == EXPECTED_DOWNLOAD_MODES
    assert tuple(BOLTZ_DOWNLOAD_SIZE_RULES) == EXPECTED_DOWNLOAD_MODES

    for service_type in (Af3RemoteService, BoltzRemoteService):
        download = inspect.signature(service_type.download)
        assert download.parameters["result_mode"].default == "balanced"
        assert callable(getattr(service_type, "summarize_job", None))


def test_af3_and_boltz_project_records_carry_all_download_size_estimates() -> None:
    for job_type in (Af3RemoteJob, BoltzRemoteJob):
        field_names = {field.name for field in fields(job_type)}
        assert EXPECTED_DOWNLOAD_SIZE_FIELDS <= field_names


def test_af3_and_boltz_gui_expose_download_modes_and_task_details() -> None:
    task_center_sources = (
        inspect.getsource(BatchApp._build_alphafold_tab),
        inspect.getsource(BatchApp._build_boltz_server_workspace),
    )
    for source in task_center_sources:
        assert 'text="下载内容"' in source

    detail_sources = (
        inspect.getsource(BatchApp._build_af3_server_details_page),
        inspect.getsource(BatchApp._build_boltz_server_details_page),
    )
    for source in detail_sources:
        assert 'text="任务详情"' in source

    for engine in ("af3", "boltz"):
        assert callable(getattr(BatchApp, f"_refresh_{engine}_result_mode_options"))
        assert callable(getattr(BatchApp, f"_open_{engine}_server_project_details"))
