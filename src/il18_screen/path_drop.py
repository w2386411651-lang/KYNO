"""Portable validation and preview logic for dropped local paths."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

PathKind = Literal["file", "folder", "either"]


@dataclass(frozen=True)
class PathContentsPreview:
    """A compact, safe-to-display summary of a selected path."""

    path: Path
    kind: PathKind
    matching_file_count: int
    entries: tuple[str, ...]
    omitted_entry_count: int


def initialize_tk_file_drop(root: object) -> bool:
    """Load the TkDND extension for an existing Tk root, when available.

    The application must remain usable if the optional extension cannot be
    loaded from a source checkout or a damaged frozen build.  In that case the
    normal "Select..." buttons remain the safe fallback.
    """

    try:
        from tkinterdnd2 import TkinterDnD  # type: ignore[import-untyped]

        TkinterDnD.require(root)
    except Exception:
        return False
    return True


def enable_file_drop(
    widget: object,
    on_paths: Callable[[list[str | bytes]], None],
) -> bool:
    """Enable Explorer file drops through TkDND for one entry-like widget.

    ``windnd`` subclasses the Windows window procedure for every entry.  That
    native hook can terminate a frozen Tk application before Python can handle
    an exception.  TkDND instead delivers a normal Tk ``<<Drop>>`` event.
    """

    if getattr(widget, "_kyno_file_drop_registered", False):
        return True
    try:
        from tkinterdnd2 import COPY, DND_FILES
    except ImportError:
        return False
    register = getattr(widget, "drop_target_register", None)
    bind = getattr(widget, "dnd_bind", None)
    after_idle = getattr(widget, "after_idle", None)
    tk_app = getattr(widget, "tk", None)
    splitlist = getattr(tk_app, "splitlist", None)
    if (
        not callable(register)
        or not callable(bind)
        or not callable(after_idle)
        or not callable(splitlist)
    ):
        return False

    def dispatch(event: object) -> str:
        try:
            raw_data = str(getattr(event, "data", ""))
            paths = list(splitlist(raw_data)) if raw_data else []
            if paths:
                # Keep the same UI scheduling behavior as a normal button
                # action, but never run application work in the TkDND event.
                after_idle(lambda: on_paths(paths))
        except Exception:
            return "refuse_drop"
        return str(COPY)

    try:
        register(DND_FILES)
        bind("<<Drop>>", dispatch)
        cast(Any, widget)._kyno_file_drop_registered = True
    except Exception:
        return False
    return True


def select_dropped_path(
    dropped_paths: list[str | bytes],
    *,
    expected_kind: PathKind,
    allowed_suffixes: set[str] | None = None,
) -> Path:
    """Validate one native drag-and-drop path for a path input control."""

    if len(dropped_paths) != 1:
        raise ValueError("一次请拖入一个文件或文件夹")
    raw = dropped_paths[0]
    decoded = raw.decode("mbcs") if isinstance(raw, bytes) else raw
    path = Path(decoded).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"拖入的路径不存在：{path}")
    if expected_kind == "file" and not path.is_file():
        raise ValueError("这里需要拖入文件，而不是文件夹")
    if expected_kind == "folder" and not path.is_dir():
        raise ValueError("这里需要拖入文件夹，而不是单个文件")
    if path.is_file() and allowed_suffixes:
        suffixes = {suffix.casefold() for suffix in allowed_suffixes}
        if path.suffix.casefold() not in suffixes:
            formatted = "、".join(sorted(suffixes))
            raise ValueError(f"这里不接受 {path.suffix or '无扩展名'} 文件；需要：{formatted}")
    return path


def inspect_path_contents(
    path: Path,
    *,
    allowed_suffixes: set[str] | None = None,
    maximum_entries: int = 80,
) -> PathContentsPreview:
    """Return visible folder contents, optionally filtering to useful files.

    The folder itself is never filtered away.  If a tool accepts YAML files, a
    YAML folder preview explicitly lists YAML files instead of only directories.
    """

    location = path.expanduser()
    if not location.exists():
        raise FileNotFoundError(f"路径不存在：{location}")
    if location.is_file():
        return PathContentsPreview(
            path=location,
            kind="file",
            matching_file_count=1,
            entries=(location.name,),
            omitted_entry_count=0,
        )

    suffixes = {suffix.casefold() for suffix in allowed_suffixes or set()}
    visible: list[str] = []
    matching_count = 0
    all_children = sorted(
        location.iterdir(),
        key=lambda item: (not item.is_dir(), item.name.casefold()),
    )
    for child in all_children:
        is_match = child.is_dir() or not suffixes or child.suffix.casefold() in suffixes
        if child.is_file() and (not suffixes or child.suffix.casefold() in suffixes):
            matching_count += 1
        if is_match and len(visible) < maximum_entries:
            visible.append(f"{child.name}/" if child.is_dir() else child.name)
    displayable_count = sum(
        1
        for child in all_children
        if child.is_dir() or not suffixes or child.suffix.casefold() in suffixes
    )
    omitted = max(0, displayable_count - len(visible))
    return PathContentsPreview(
        path=location,
        kind="folder",
        matching_file_count=matching_count,
        entries=tuple(visible),
        omitted_entry_count=omitted,
    )
