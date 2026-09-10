from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from il18_screen.esmfold2_panel import EsmFold2Panel
from il18_screen.esmfold2_remote import (
    EsmFold2RemoteJob,
    EsmFold2RemoteService,
    EsmFold2ServerProfile,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk interaction contract")


@pytest.fixture(scope="module")
def tk_root() -> Iterator[tk.Tk]:
    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()


@pytest.fixture
def completed_panel(
    tmp_path: Path,
    tk_root: tk.Tk,
) -> Iterator[tuple[EsmFold2Panel, EsmFold2RemoteJob]]:
    panel = EsmFold2Panel(
        tk_root,
        project_root=tmp_path / "app",
        research_root=tmp_path / "research",
        default_profile=EsmFold2ServerProfile(),
    )
    try:
        # A connected UI state only; no method on the service is invoked.
        panel.service = cast(EsmFold2RemoteService, object())
        job = EsmFold2RemoteJob(
            job_id="completed--20260910T010203Z--abcdef",
            job_name="completed",
            model="fast",
            status="completed",
            progress_percent=100,
            record_count=1,
            total_residues=20,
            submitted_at="2026-09-10T01:02:03Z",
            updated_at="2026-09-10T01:03:03Z",
            remote_job_dir="/srv/jobs/completed--20260910T010203Z--abcdef",
        )
        panel.jobs = [job]
        panel._render_jobs()
        panel.tree.selection_set(job.job_id)
        panel.tree.focus(job.job_id)
        panel._selection_changed()
        yield panel, job
    finally:
        panel.destroy()


def test_sync_preserves_selected_completed_job_and_download_action(
    completed_panel: tuple[EsmFold2Panel, EsmFold2RemoteJob],
) -> None:
    panel, job = completed_panel
    panel._set_busy(True, "正在同步")
    updated_job = replace(job, size_bytes=1024, updated_at="2026-09-10T01:04:03Z")
    panel.events.put(("synced", [updated_job]))
    panel._drain_events()

    assert panel.tree.selection() == (job.job_id,)
    assert panel.tree.focus() == job.job_id
    assert panel._selected_job() == updated_job
    assert str(panel.download_button.cget("state")) == "normal"
    assert panel.status.get() == "已同步 1 个 ESMFold2 任务。"


@pytest.mark.parametrize("change", ("filtered", "removed"))
def test_unavailable_selection_is_cleared_without_selecting_a_different_job(
    completed_panel: tuple[EsmFold2Panel, EsmFold2RemoteJob],
    change: str,
) -> None:
    panel, job = completed_panel
    other = replace(
        job,
        job_id="another--20260910T010203Z--abcdef",
        job_name="another",
        remote_job_dir="/srv/jobs/another--20260910T010203Z--abcdef",
    )
    panel.jobs = [job, other]
    panel._render_jobs()
    if change == "filtered":
        panel.job_search.set("another")
    else:
        panel.events.put(("synced", [other]))
        panel._drain_events()

    assert panel.tree.get_children() == (other.job_id,)
    assert panel.tree.selection() == ()
    assert panel.tree.focus() == ""
    assert panel._selected_job() is None
    assert str(panel.download_button.cget("state")) == "disabled"


def test_downloaded_result_open_failure_is_visible_and_keeps_ui_responsive(
    completed_panel: tuple[EsmFold2Panel, EsmFold2RemoteJob],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel, job = completed_panel
    downloaded = panel.download_dir / job.job_id
    downloaded.mkdir()
    messages: list[str] = []

    def fail_to_open(_path: Path) -> None:
        raise OSError("shell-open-unavailable")

    def show_message(title: str, message: str, **_options: object) -> None:
        messages.append(f"{title}: {message}")

    monkeypatch.setattr("il18_screen.esmfold2_panel.os.startfile", fail_to_open)
    monkeypatch.setattr("il18_screen.esmfold2_panel.messagebox.showwarning", show_message)
    monkeypatch.setattr("il18_screen.esmfold2_panel.messagebox.showerror", show_message)
    panel._set_busy(True, "正在下载")
    panel.events.put(("downloaded", downloaded))
    panel.events.put(("transfer", (1, 1)))

    panel._drain_events()

    # The UI pump yields after 8 ms; allow the next scheduled turn to deliver progress.
    if not panel.events.empty():
        panel._drain_events()

    assert messages and "打开" in messages[0]
    assert str(downloaded) in messages[0]
    assert panel.status.get().startswith("结果已下载并通过 SHA")
    assert panel._busy is False
    assert "100%" in panel.transfer_status.get()
    assert panel.events.empty()
    assert downloaded.is_dir()


def test_logging_out_disables_download_for_a_preserved_selection(
    completed_panel: tuple[EsmFold2Panel, EsmFold2RemoteJob],
) -> None:
    panel, _job = completed_panel
    panel._logout()
    assert panel._selected_job() is not None
    assert str(panel.download_button.cget("state")) == "disabled"


def test_destroying_panel_cancels_its_scheduled_worker_event_poll(
    completed_panel: tuple[EsmFold2Panel, EsmFold2RemoteJob],
) -> None:
    panel, _job = completed_panel
    root = panel.master
    errors: list[str] = []
    root.tk.createcommand("bgerror", errors.append)
    panel.destroy()
    root.after(200, root.quit)
    root.mainloop()
    assert errors == [], "destroyed ESMFold2 panel left a live Tcl polling callback"
