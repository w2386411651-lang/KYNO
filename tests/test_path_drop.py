import sys
import types
from pathlib import Path

from il18_screen.path_drop import enable_file_drop, inspect_path_contents, select_dropped_path


def test_folder_drop_preview_lists_matching_yaml_files_without_hiding_them(tmp_path: Path) -> None:
    folder = tmp_path / "yaml_batch"
    folder.mkdir()
    (folder / "candidate_a.yaml").write_text("version: 1\n", encoding="utf-8")
    (folder / "candidate_b.yml").write_text("version: 1\n", encoding="utf-8")
    (folder / "notes.txt").write_text("note\n", encoding="utf-8")

    selected = select_dropped_path([str(folder)], expected_kind="folder")
    preview = inspect_path_contents(selected, allowed_suffixes={".yaml", ".yml"})

    assert selected == folder
    assert preview.kind == "folder"
    assert preview.matching_file_count == 2
    assert preview.entries == ("candidate_a.yaml", "candidate_b.yml")


def test_file_only_path_field_rejects_a_folder_drop(tmp_path: Path) -> None:
    try:
        select_dropped_path([str(tmp_path)], expected_kind="file")
    except ValueError as exc:
        assert "文件" in str(exc)
    else:
        raise AssertionError("Expected a folder drop to be rejected for a file-only field")


def test_tkdnd_drop_is_deferred_and_registered_only_once(monkeypatch: object) -> None:
    """The GUI must use TkDND events, never the crashing windnd WndProc hook."""

    fake_tkdnd = types.SimpleNamespace(DND_FILES="DND_Files", COPY="copy")
    monkeypatch.setitem(sys.modules, "tkinterdnd2", fake_tkdnd)  # type: ignore[attr-defined]

    class FakeTk:
        @staticmethod
        def splitlist(raw_data: str) -> tuple[str, ...]:
            assert raw_data == "{C:/input folder/model 0.cif}"
            return ("C:/input folder/model 0.cif",)

    class FakeWidget:
        def __init__(self) -> None:
            self.tk = FakeTk()
            self.registrations: list[str] = []
            self.bindings: list[tuple[str, object]] = []
            self.idle_callbacks: list[object] = []

        def drop_target_register(self, kind: str) -> None:
            self.registrations.append(kind)

        def dnd_bind(self, event_name: str, callback: object) -> None:
            self.bindings.append((event_name, callback))

        def after_idle(self, callback: object) -> None:
            self.idle_callbacks.append(callback)

    widget = FakeWidget()
    received: list[list[str]] = []
    assert enable_file_drop(widget, received.append)
    assert enable_file_drop(widget, received.append)
    assert widget.registrations == ["DND_Files"]
    assert len(widget.bindings) == 1

    callback = widget.bindings[0][1]
    result = callback(types.SimpleNamespace(data="{C:/input folder/model 0.cif}"))  # type: ignore[operator]
    assert result == "copy"
    assert received == []
    assert len(widget.idle_callbacks) == 1
    widget.idle_callbacks[0]()  # type: ignore[operator]
    assert received == [["C:/input folder/model 0.cif"]]
