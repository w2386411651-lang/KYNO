from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Any, cast

import pytest

import il18_screen.gui as gui_module
from il18_screen.af3_remote import Af3ServerProfile
from il18_screen.esmfold2_panel import EsmFold2Panel
from il18_screen.gui import BatchApp


class Value:
    def __init__(self, value: Any = "") -> None:
        self.value = value

    def set(self, value: Any) -> None:
        self.value = value

    def get(self) -> Any:
        return self.value


def test_af3_login_reads_form_only_on_owner_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = cast(Any, object.__new__(BatchApp))
    app.events = queue.Queue()
    app.project_root = tmp_path
    app.af3_server_status = Value()
    app._set_af3_server_busy = lambda _busy: None
    owner = threading.get_ident()
    profile = Af3ServerProfile(
        host="fixture.invalid", username="researcher", authentication="password", password="test"
    )

    def read_form() -> Af3ServerProfile:
        assert threading.get_ident() == owner, "login read Tk form from its SSH worker"
        return profile

    app._current_af3_server_profile = read_form
    monkeypatch.setattr(gui_module, "profile_readiness_message", lambda _profile: "")
    connection_threads: list[int] = []
    session = object()

    def connect(*_args: Any, **_kwargs: Any) -> object:
        connection_threads.append(threading.get_ident())
        return session

    monkeypatch.setattr(gui_module.ParamikoBoltzSession, "connect", connect)
    app._login_af3_server()
    kind, result = app.events.get(timeout=3)

    assert (kind, result) == ("af3_server_connected", session)
    assert connection_threads and connection_threads[0] != owner


@pytest.mark.parametrize("engine", ["main", "esmfold2"])
def test_transfer_burst_yields_before_draining_all_messages(engine: str) -> None:
    panel_type = BatchApp if engine == "main" else EsmFold2Panel
    app = cast(Any, object.__new__(panel_type))
    app._destroyed = False
    app.events = queue.Queue()
    app.personal_update_progress = Value()
    app.personal_update_status = Value()
    app.transfer_status = Value()
    scheduled: list[tuple[int, Any]] = []
    app.after = lambda delay, callback: scheduled.append((delay, callback))
    for index in range(5000):
        event = ("personal_update_progress", (index, 5000, 1.0)) if engine == "main" else (
            "transfer", (index, 5000)
        )
        app.events.put(event)

    app._drain_events()

    assert app.events.qsize() >= 4900, "one UI turn consumed the whole progress burst"
    assert scheduled and scheduled[0][0] > 0
    turns = 0
    while not app.events.empty():
        app._drain_events()
        turns += 1
        assert turns < 5001
    if engine == "main":
        assert app.personal_update_progress.value == pytest.approx(99.98)
    else:
        assert "99%" in app.transfer_status.value


@pytest.mark.parametrize("engine", ["main", "esmfold2"])
def test_display_failure_does_not_disable_future_worker_messages(engine: str) -> None:
    panel_type = BatchApp if engine == "main" else EsmFold2Panel
    app = cast(Any, object.__new__(panel_type))
    app._destroyed = False
    app.events = queue.Queue()
    app.personal_update_progress = Value()
    scheduled: list[tuple[int, Any]] = []
    app.after = lambda delay, callback: scheduled.append((delay, callback))

    class FailingDisplay(Value):
        def set(self, value: Any) -> None:
            raise RuntimeError("display callback failed")

    app.personal_update_status = FailingDisplay()
    app.transfer_status = FailingDisplay()
    event = ("personal_update_progress", (1, 2, 1.0)) if engine == "main" else (
        "transfer", (1, 2)
    )
    app.events.put(event)
    app.events.put(event)

    with pytest.raises(RuntimeError, match="display callback failed"):
        app._drain_events()

    assert scheduled, "a failed display permanently stopped the worker event pump"
    app.personal_update_status = Value()
    app.transfer_status = Value()
    scheduled[0][1]()
    assert app.events.empty()


def test_file_preview_delivers_its_result_without_calling_tk_from_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = cast(Any, object.__new__(BatchApp))
    app.events = queue.Queue()
    app.af3_tool_source = Value(str(tmp_path))
    app.af3_tool_output = Value("")
    app.af3_tool_status = Value()
    app._set_af3_tool_busy = lambda _busy: None
    scheduler_threads: list[int] = []
    app.after = lambda *_args: scheduler_threads.append(threading.get_ident())
    finished: list[int] = []
    app._finish_af3_tool = lambda *_args: finished.append(threading.get_ident())
    real_thread = threading.Thread
    workers: list[threading.Thread] = []

    def start_thread(**kwargs: Any) -> threading.Thread:
        thread = real_thread(**kwargs)
        workers.append(thread)
        return thread

    monkeypatch.setattr(gui_module.threading, "Thread", start_thread)
    app._run_af3_file_tool(preview=True)
    workers[0].join(timeout=3)
    assert not workers[0].is_alive()
    assert scheduler_threads == [], "a file worker called the Tk scheduler"
    assert not app.events.empty()
    app._drain_events()
    assert finished == [threading.get_ident()]
