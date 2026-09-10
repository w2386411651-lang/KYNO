from __future__ import annotations

# ruff: noqa: E501
import ctypes
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk
from typing import Any, Literal, cast

import sv_ttk
import yaml
from PIL import Image, ImageTk

from . import __version__
from .af3_file_tool import (
    CandidateModelZeroMatch,
    StructureFileRecord,
    StructureFolderPreview,
    export_candidate_model_zero_matches,
    export_selected_structure_files,
    extract_af3_model_cifs,
    match_candidate_files,
    match_candidate_model_zero_files,
    parse_candidate_identifiers,
    scan_structure_files,
)
from .af3_remote import (
    AF3_RESULT_MODE_ORDER,
    Af3MsaReuseMode,
    Af3RemoteJob,
    Af3RemoteService,
    Af3ResultMode,
    Af3RunParameters,
    Af3ServerProfile,
    af3_result_mode_labels,
    collect_af3_task_json_paths,
    filter_af3_remote_jobs,
    profile_readiness_message,
    save_af3_server_profile,
)
from .af3_scoring_profiles import (
    AF3_SCORING_PROFILE_LABELS,
    AF3_SCORING_PROFILE_ORDER,
    FIXED75_VHH_PROFILE,
    STANDARD_AF3_PROFILE,
    normalize_af3_scoring_profile,
)
from .application_settings import (
    ApplicationSettings,
    bootstrap_application_settings,
    export_portable_settings,
    import_portable_settings,
    save_application_settings,
)
from .boltz_remote import (
    BOLTZ_RESULT_MODE_ORDER,
    BoltzRemoteEnvironmentStatus,
    BoltzRemoteJob,
    BoltzRemoteResources,
    BoltzRemoteService,
    BoltzResultMode,
    BoltzServerProfile,
    ParamikoBoltzSession,
    boltz_result_mode_labels,
    filter_boltz_remote_jobs,
    is_ssh_connection_failure,
    load_boltz_remote_job,
)
from .boltz_remote import (
    profile_readiness_message as boltz_server_readiness_message,
)
from .boltz_runner import (
    BoltzEnvironmentStatus,
    BoltzProviderConfig,
    BoltzRunOptions,
    boltz_task_name_from_input,
    inspect_boltz_environment,
    parse_boltz_progress_percent,
    run_boltz_prediction,
    validate_boltz_yaml_input,
    write_boltz_protein_yaml_batch,
)
from .branding import render_sidebar_logo
from .contact_table_tool import export_contact_csv
from .desktop_distribution import is_personal_installer_runtime, resolve_runtime_root
from .esmfold2_panel import EsmFold2Panel
from .esmfold2_remote import EsmFold2Parameters, EsmFold2ServerProfile
from .input_sequences import resolve_prediction_input_sequences
from .job_naming import normalize_job_name
from .path_drop import (
    PathContentsPreview,
    PathKind,
    enable_file_drop,
    initialize_tk_file_drop,
    inspect_path_contents,
    select_dropped_path,
)
from .prediction_inputs import (
    PredictionTask,
    expand_seed_values,
    read_prediction_batch,
    write_af3_prediction_batch,
    write_boltz_prediction_batch,
    write_prediction_batch_template,
)
from .prediction_ui import PredictionEntityList
from .ranked_results import (
    AF3_FIXED75_RESULT_COLUMNS,
    RANKED_RESULT_COLUMNS,
    LatestRequestGate,
    RankedResultMarkStore,
    RankedResultsReview,
)
from .release_notes import RELEASE_NOTES
from .sequence_deduplication import (
    deduplicate_protein_table,
    parse_fasta_for_deduplication,
)
from .sequence_properties_ui import SequencePropertiesPanel
from .server_projects import (
    ServerProject,
    server_project_elapsed_seconds,
)
from .server_projects import (
    format_storage_size as _format_server_storage_size,
)
from .text_table_tool import (
    AF3_SERVER_BATCH_LIMIT,
    AF3_YAML_BATCH_LIMIT,
    Af3ServerEntity,
    DelimiterName,
    ParsedTextTable,
    parse_text_table,
    read_text_file,
    write_af3_json_from_boltz_yaml_batch,
    write_af3_server_direct_json,
    write_af3_server_json_batches,
    write_table_csv,
    write_table_xlsx,
)
from .ui_events import pending_ui_events
from .ui_layout import fit_window_to_screen
from .vhh_precomplex_panel import VhhPrecomplexPanel
from .windows_personal_update import (
    PersonalRelease,
)
from .windows_personal_update import (
    check_for_update as check_for_personal_update,
)
from .windows_personal_update import (
    download_installer as download_personal_installer,
)
from .windows_personal_update import (
    launch_installer as launch_personal_installer,
)
from .windows_single_instance import acquire_single_instance
from .workspace_paths import (
    KynoWorkspacePaths,
    default_nanobody_root,
    ensure_workspace,
)

APP_TITLE = "KYNO"
KYNO_FULL_NAME = "Kyinno Intelligent Research Assistant"
KYINNO_WEBSITE = "https://www.kyinno.com/"

_SIDEBAR_BG = "#063b63"
_SIDEBAR_ACTIVE = "#0c65c8"
_SIDEBAR_TEXT = "#f7fbff"
_SIDEBAR_MUTED = "#b7d2e8"
_APP_BG = "#f3f3f3"
_TEXT_PRIMARY = "#1b1b1b"
_TEXT_SECONDARY = "#5d5d5d"
_ACCENT = "#0f6cbd"
_SIDEBAR_HOVER = "#0a507d"
def _configured_server_port_text(value: str) -> str:
    """Keep an unset port visibly unset until the user provides one."""

    return value.strip()


def _normalized_submission_job_names(
    paths: list[Path],
    requested_names: list[str] | None,
    *,
    engine: str,
) -> list[str]:
    """Normalize user-chosen names without requiring project-specific tokens."""

    if requested_names is not None and len(requested_names) != len(paths):
        raise ValueError("任务名称数量必须与提交的输入数量一致")
    if engine not in {"af3", "b2"}:
        raise ValueError("任务引擎必须是 af3 或 b2")
    raw_names = requested_names or [path.stem for path in paths]
    return [normalize_job_name(name) for name in raw_names]


def _boltz_job_input_sequences(job: BoltzRemoteJob) -> dict[str, tuple[tuple[str, str], ...]]:
    """Read preserved local input only when exporting a server job review."""

    if not job.local_input.strip():
        return {}
    source = Path(job.local_input).expanduser()
    return resolve_prediction_input_sequences(source, source_tool="Boltz-2")


def _af3_job_input_sequences(job: Af3RemoteJob) -> dict[str, tuple[tuple[str, str], ...]]:
    """Read preserved local AF3 input only for an explicit details export."""

    if not job.local_input.strip():
        return {}
    source = Path(job.local_input).expanduser()
    return resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")


def _prepare_af3_server_result_review(
    job: Af3RemoteJob,
    payload: dict[str, Any],
    *,
    marked_names: set[str],
) -> RankedResultsReview:
    """Prepare all disk reads and whole-batch ranking away from the Tk thread."""

    candidates = payload.get("candidates")
    rows = [row for row in candidates if isinstance(row, dict)] if isinstance(
        candidates, list
    ) else []
    fixed75 = (
        normalize_af3_scoring_profile(payload.get("scoring_profile"))
        == FIXED75_VHH_PROFILE
    )
    review = RankedResultsReview(
        rows,
        marked_names=marked_names,
        columns=AF3_FIXED75_RESULT_COLUMNS if fixed75 else RANKED_RESULT_COLUMNS,
        default_sort_column="local_interface_score" if fixed75 else "pair_iptm_min",
    )
    review.prepare(page_size=100)
    return review


def _prepare_boltz_server_result_review(
    job: BoltzRemoteJob,
    payload: dict[str, Any],
    *,
    marked_names: set[str],
) -> RankedResultsReview:
    """Prepare Boltz input recovery and whole-batch ranking off the Tk thread."""

    candidates = payload.get("candidates")
    rows = [row for row in candidates if isinstance(row, dict)] if isinstance(
        candidates, list
    ) else []
    review = RankedResultsReview(
        rows,
        marked_names=marked_names,
    )
    review.prepare(page_size=100)
    return review


def _prepare_af3_server_result_export(
    job: Af3RemoteJob,
    review: RankedResultsReview,
) -> RankedResultsReview:
    return review.with_input_sequences(_af3_job_input_sequences(job))


def _prepare_boltz_server_result_export(
    job: BoltzRemoteJob,
    review: RankedResultsReview,
) -> RankedResultsReview:
    return review.with_input_sequences(_boltz_job_input_sequences(job))

SIDEBAR_MIN_WIDTH = 190
WORKSPACE_MIN_WIDTH = 700
APP_MIN_WIDTH = 900
APP_MIN_HEIGHT = 620
NAVIGATION_LABELS = {
    "alphafold": "AlphaFold 3",
    "esmfold2": "ESMFold2",
    "boltz_predict": "Boltz-2",
    "af3_extract": "文件提取",
    "text_table": "文本转换",
    "sequence_properties": "序列分析",
    "settings": "设置",
}
RELEASE_HIDDEN_WORKSPACE_KEYS = frozenset({"vhh_admission"})
DEFAULT_WORKSPACE_TAB = "alphafold"
AF3_RUN_MODE_FULL_LABEL = "完整预测"
AF3_RUN_MODE_INFERENCE_LABEL = "推理模式"
AF3_RUN_MODE_LABELS: dict[str, Literal["full", "inference"]] = {
    AF3_RUN_MODE_FULL_LABEL: "full",
    AF3_RUN_MODE_INFERENCE_LABEL: "inference",
}
AF3_MSA_REUSE_MODE_EXACT_LABEL = "仅完全相同序列"
AF3_MSA_REUSE_MODE_LABELS: dict[str, Af3MsaReuseMode] = {
    "禁用复用": "none",
    AF3_MSA_REUSE_MODE_EXACT_LABEL: "exact",
    "完全相同＋VHH 家族复用（实验）": "vhh-family",
}
def af3_msa_reuse_mode_label(mode: str) -> str:
    """Return a safe non-technical label for a stored reuse mode."""

    return next(
        (
            label
            for label, stored_mode in AF3_MSA_REUSE_MODE_LABELS.items()
            if stored_mode == mode
        ),
        AF3_MSA_REUSE_MODE_EXACT_LABEL,
    )


def _collect_af3_existing_submission_sources(
    source: Path,
    *,
    scoring_profile: str,
    msa_reuse_mode: Af3MsaReuseMode,
) -> list[Path]:
    """Keep one fixed75 family directory intact so it receives one batch plan."""

    resolved = source.expanduser().resolve()
    json_paths = collect_af3_task_json_paths(resolved)
    if (
        resolved.is_dir()
        and normalize_af3_scoring_profile(scoring_profile) == FIXED75_VHH_PROFILE
        and msa_reuse_mode == "vhh-family"
    ):
        return [resolved]
    return json_paths


def persist_af3_msa_reuse_mode_preference(
    path: Path,
    settings: ApplicationSettings,
    selected_label: str,
) -> ApplicationSettings:
    """Persist only the selected MSA-read policy, leaving other settings intact."""

    updated = replace(
        settings,
        af3_msa_reuse_mode=AF3_MSA_REUSE_MODE_LABELS.get(selected_label, "exact"),
    )
    save_application_settings(path, updated)
    return updated
STRUCTURE_FORMAT_ALL_LABEL = "全部"
STRUCTURE_ROLE_ALL_LABEL = "全部"
STRUCTURE_ROLE_MODEL_LABEL = "正式模型"
STRUCTURE_ROLE_TEMPLATE_LABEL = "模板"
STRUCTURE_FORMAT_LABELS = (STRUCTURE_FORMAT_ALL_LABEL, "CIF", "PDB")
STRUCTURE_ROLE_LABELS = (
    STRUCTURE_ROLE_ALL_LABEL,
    STRUCTURE_ROLE_MODEL_LABEL,
    STRUCTURE_ROLE_TEMPLATE_LABEL,
)
TEXT_DELIMITER_LABELS: dict[str, DelimiterName] = {
    "自动识别": "auto",
    "制表符": "tab",
    "逗号": "comma",
    "连续空白": "space",
    "名称/序列交替换行": "name_sequence_lines",
}
TEXT_DELIMITER_RESULT_LABELS = {
    "\t": "制表符",
    ",": "逗号",
    "whitespace": "连续空白",
    "name_sequence_lines": "名称/序列交替换行",
}
SCROLLABLE_WORKSPACE_KEYS = frozenset(
    {
        "vhh_admission",
        "alphafold",
        "esmfold2",
        "boltz_local",
        "boltz_server",
        "af3_extract",
        "text_table",
        "sequence_properties",
        "settings",
        "about",
    }
)

_PARAMETER_MOUSEWHEEL_EVENTS = ("<MouseWheel>", "<Button-4>", "<Button-5>")
_PARAMETER_INPUT_WIDGET_CLASSES = ("Spinbox", "TSpinbox", "TCombobox")

_WINDOWS_RDW_INVALIDATE = 0x0001
_WINDOWS_RDW_ERASE = 0x0004
_WINDOWS_RDW_ALLCHILDREN = 0x0080
_WINDOWS_RDW_UPDATENOW = 0x0100


def _reconcile_tree_rows(
    tree: ttk.Treeview,
    rows: list[tuple[str, tuple[object, ...]]],
) -> None:
    """Update a Treeview without destroying unchanged rows and selections."""

    desired_ids = [item_id for item_id, _values in rows]
    desired_set = set(desired_ids)
    stale_ids = [item_id for item_id in tree.get_children("") if item_id not in desired_set]
    if stale_ids:
        tree.delete(*stale_ids)

    for item_id, values in rows:
        normalized = tuple(str(value) for value in values)
        if not tree.exists(item_id):
            tree.insert("", "end", iid=item_id, values=values)
        else:
            current = tuple(str(value) for value in tree.item(item_id, "values"))
            if current != normalized:
                tree.item(item_id, values=values)

    current_order = list(tree.get_children(""))
    if current_order == desired_ids:
        return
    for index, item_id in enumerate(desired_ids):
        current_index = current_order.index(item_id)
        if current_index == index:
            continue
        tree.move(item_id, "", index)
        current_order.pop(current_index)
        current_order.insert(index, item_id)


def _selected_ranked_detail_row(
    primary_tree: ttk.Treeview,
    secondary_tree: ttk.Treeview,
    rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Resolve one visible ranked-result row without trusting table text."""

    selected = primary_tree.selection() or secondary_tree.selection()
    if not selected:
        return None
    match = re.fullmatch(r"candidate_(\d+)", str(selected[0]))
    if match is None:
        return None
    index = int(match.group(1))
    if index >= len(rows):
        return None
    return rows[index]


def _synchronize_ranked_detail_selection(
    source: ttk.Treeview,
    target: ttk.Treeview,
) -> tuple[str, ...]:
    """Mirror one selection without creating reciprocal Treeview events forever."""

    desired = tuple(source.selection()[:1])
    current = tuple(target.selection())
    if current == desired:
        return desired
    if current:
        target.selection_remove(*current)
    if desired:
        target.selection_set(desired[0])
        target.focus(desired[0])
    return desired


def _about_information_column_count(width: int) -> int:
    """Use a single column before the information panels become cramped."""

    return 1 if int(width) < 760 else 2


def _apply_application_theme(root: tk.Misc) -> ttk.Style:
    """Prefer the native Windows renderer to avoid slow image-theme repaints."""

    style = ttk.Style(root)
    if sys.platform == "win32" and "vista" in style.theme_names():
        style.theme_use("vista")
    else:
        sv_ttk.set_theme("light")
        style = ttk.Style(root)
    return style


def _ignore_parameter_mousewheel(_event: tk.Event[tk.Misc]) -> str:
    """Keep parameter values stable when a user scrolls over an input control."""

    return "break"


def disable_spinbox_mousewheel(spinbox: tk.Misc) -> None:
    """Prevent an accidental mouse-wheel gesture from changing a numeric value."""

    for sequence in _PARAMETER_MOUSEWHEEL_EVENTS:
        spinbox.bind(sequence, _ignore_parameter_mousewheel, add="+")


def install_parameter_mousewheel_guard(root: tk.Misc) -> None:
    """Disable wheel-based value changes for every numeric or choice parameter input."""

    for widget_class in _PARAMETER_INPUT_WIDGET_CLASSES:
        for sequence in _PARAMETER_MOUSEWHEEL_EVENTS:
            root.bind_class(widget_class, sequence, _ignore_parameter_mousewheel)


def _make_scrollable_workspace(
    parent: tk.Misc,
    *,
    background: str = _APP_BG,
) -> tuple[ttk.Frame, tk.Canvas]:
    """Create a full-width workspace that remains reachable on small displays."""

    canvas = tk.Canvas(parent, highlightthickness=0, bg=background)
    scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    content = ttk.Frame(canvas)
    content_window = canvas.create_window((0, 0), window=content, anchor="nw")

    layout_after_id: str | None = None
    requested_width = 1
    applied_width = 1

    wheel_tag = f"KYNOScrollablePage{id(canvas)}"

    def attach_wheel_tag(widget: tk.Misc) -> None:
        tags = list(widget.bindtags())
        if wheel_tag not in tags:
            tags.insert(1, wheel_tag)
            widget.bindtags(tuple(tags))
        for child in widget.winfo_children():
            attach_wheel_tag(child)

    def apply_layout_refresh() -> None:
        nonlocal layout_after_id, applied_width
        layout_after_id = None
        if requested_width != applied_width:
            applied_width = requested_width
            canvas.itemconfigure(content_window, width=max(1, applied_width))
        attach_wheel_tag(content)
        bounds = canvas.bbox("all")
        if bounds is not None:
            canvas.configure(scrollregion=bounds)

    def schedule_layout_refresh(
        _event: tk.Event[tk.Misc] | None = None,
        *,
        delay_ms: int = 0,
        replace_pending: bool = False,
    ) -> None:
        nonlocal layout_after_id
        if replace_pending and layout_after_id is not None:
            try:
                parent.after_cancel(layout_after_id)
            except tk.TclError:
                pass
            layout_after_id = None
        if layout_after_id is None:
            layout_after_id = (
                parent.after(delay_ms, apply_layout_refresh)
                if delay_ms
                else parent.after_idle(apply_layout_refresh)
            )

    def canvas_resized(event: tk.Event[tk.Misc]) -> None:
        nonlocal requested_width
        requested_width = max(1, event.width)
        # A maximization or live resize can emit dozens of Configure events.
        # Resize the large embedded form only after the window geometry settles.
        schedule_layout_refresh(delay_ms=45, replace_pending=True)

    content.bind("<Configure>", schedule_layout_refresh)
    canvas.bind("<Configure>", canvas_resized)

    pending_scroll_units = 0
    scroll_after_id: str | None = None

    def flush_scroll() -> None:
        nonlocal pending_scroll_units, scroll_after_id
        units = pending_scroll_units
        pending_scroll_units = 0
        scroll_after_id = None
        if units:
            canvas.yview_scroll(units, "units")

    def scroll_page(event: tk.Event[tk.Misc]) -> str | None:
        # Preserve native wheel handling inside text boxes, tables and selectors.
        if isinstance(
            event.widget,
            (
                tk.Canvas,
                tk.Listbox,
                tk.Text,
                ttk.Combobox,
                ttk.Spinbox,
                ttk.Treeview,
            ),
        ):
            return None
        nonlocal pending_scroll_units, scroll_after_id
        delta = int(getattr(event, "delta", 0))
        button_value = getattr(event, "num", 0)
        try:
            button_number = int(button_value)
        except (TypeError, ValueError):
            button_number = 0
        if delta or button_number in {4, 5}:
            direction = -1 if delta > 0 or button_number == 4 else 1
            magnitude = max(1, min(3, abs(delta) // 120)) if delta else 1
            pending_scroll_units = max(
                -4,
                min(4, pending_scroll_units + direction * magnitude),
            )
            if scroll_after_id is None:
                # Coalesce one display frame of wheel events without making the
                # page feel unresponsive on dense forms.
                scroll_after_id = parent.after(16, flush_scroll)
            return "break"
        return None

    canvas.bind_class(wheel_tag, "<MouseWheel>", scroll_page)
    canvas.bind_class(wheel_tag, "<Button-4>", scroll_page)
    canvas.bind_class(wheel_tag, "<Button-5>", scroll_page)
    schedule_layout_refresh()
    return content, canvas


def _blend_hex_color(start: str, end: str, progress: float) -> str:
    ratio = min(1.0, max(0.0, progress))
    start_rgb = tuple(int(start[index : index + 2], 16) for index in (1, 3, 5))
    end_rgb = tuple(int(end[index : index + 2], 16) for index in (1, 3, 5))
    mixed = tuple(
        round(left + (right - left) * ratio) for left, right in zip(start_rgb, end_rgb, strict=True)
    )
    return "#" + "".join(f"{channel:02x}" for channel in mixed)


def _rounded_rectangle_points(width: int, height: int, radius: int) -> tuple[int, ...]:
    """Return stable Tk spline anchors for a symmetric rounded rectangle."""
    left, top = 1, 1
    right, bottom = max(left, width - 1), max(top, height - 1)
    safe_radius = max(0, min(radius, (right - left) // 2, (bottom - top) // 2))
    return (
        left + safe_radius,
        top,
        left + safe_radius,
        top,
        right - safe_radius,
        top,
        right - safe_radius,
        top,
        right,
        top,
        right,
        top + safe_radius,
        right,
        top + safe_radius,
        right,
        bottom - safe_radius,
        right,
        bottom - safe_radius,
        right,
        bottom,
        right - safe_radius,
        bottom,
        right - safe_radius,
        bottom,
        left + safe_radius,
        bottom,
        left + safe_radius,
        bottom,
        left,
        bottom,
        left,
        bottom - safe_radius,
        left,
        bottom - safe_radius,
        left,
        top + safe_radius,
        left,
        top + safe_radius,
        left,
        top,
    )


class RoundedNavigationButton(tk.Button):
    """Stable native navigation button without a separately repainted canvas."""

    def __init__(self, master: tk.Misc, text: str, command: Callable[[], None]) -> None:
        self._selected = False
        self._hovered = False
        super().__init__(
            master,
            text=text,
            command=command,
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_TEXT,
            activebackground=_SIDEBAR_HOVER,
            activeforeground=_SIDEBAR_TEXT,
            disabledforeground=_SIDEBAR_MUTED,
            anchor="w",
            padx=18,
            pady=7,
            relief="flat",
            overrelief="flat",
            borderwidth=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=1,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._refresh_color()

    def _on_enter(self, _event: tk.Event[tk.Misc]) -> None:
        self._hovered = True
        self._refresh_color()

    def _on_leave(self, _event: tk.Event[tk.Misc]) -> None:
        self._hovered = False
        self._refresh_color()

    def _refresh_color(self) -> None:
        color = (
            _SIDEBAR_ACTIVE
            if self._selected
            else (_SIDEBAR_HOVER if self._hovered else _SIDEBAR_BG)
        )
        self.configure(bg=color, activebackground=color)


def ui_asset_path(name: str) -> Path:
    """Return a bundled UI asset in both source and PyInstaller builds."""

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(str(bundle_root)) / "assets" / name
    return Path(__file__).resolve().parents[2] / "assets" / name


def format_elapsed_time(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


_BEIJING_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")


def format_server_timestamp(value: str) -> str:
    """Render an ISO server timestamp in Beijing time without double shifting."""

    text = value.strip()
    if not text:
        return "—"
    normalized = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return text.replace("T", " ")[:16]
    if parsed.tzinfo is None:
        return parsed.strftime("%Y-%m-%d %H:%M")
    return parsed.astimezone(_BEIJING_TIMEZONE).strftime("%Y-%m-%d %H:%M")


def format_storage_size(size_bytes: int) -> str:
    """Format server-side project storage without hiding small non-zero jobs."""

    return _format_server_storage_size(size_bytes)


def _format_personal_update_progress(
    *,
    received_bytes: int,
    total_bytes: int,
    elapsed_seconds: float,
) -> str:
    if total_bytes <= 0:
        return "正在下载更新……"
    received = min(max(0, received_bytes), total_bytes)
    percent = received * 100.0 / total_bytes
    received_mb = received / (1024 * 1024)
    total_mb = total_bytes / (1024 * 1024)
    prefix = f"下载 {percent:.0f}% | {received_mb:.1f} / {total_mb:.1f} MB"
    if received == 0 or elapsed_seconds <= 0:
        return prefix
    bytes_per_second = received / elapsed_seconds
    speed_mb = bytes_per_second / (1024 * 1024)
    if received >= total_bytes:
        return f"{prefix} | {speed_mb:.1f} MB/s | 正在完成校验"
    remaining_seconds = max(0, round((total_bytes - received) / bytes_per_second))
    if remaining_seconds < 60:
        remaining = f"{remaining_seconds} 秒"
    elif remaining_seconds < 3600:
        minutes, seconds = divmod(remaining_seconds, 60)
        remaining = f"{minutes} 分 {seconds} 秒"
    else:
        hours, remainder = divmod(remaining_seconds, 3600)
        minutes = remainder // 60
        remaining = f"{hours} 小时 {minutes} 分"
    return f"{prefix} | {speed_mb:.1f} MB/s | 剩余约 {remaining}"


def boltz_job_elapsed_seconds(
    job: BoltzRemoteJob,
    *,
    now: datetime | None = None,
) -> float | None:
    """Return live or final wall time for one remote job when timestamps exist."""

    return server_project_elapsed_seconds(job, now=now)


def load_af3_json_target_defaults(config_path: Path) -> tuple[str, str]:
    """Load the visible AF3 JSON target defaults without fixing them in the GUI code."""

    try:
        raw: dict[str, Any] = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return "", ""
    target = raw.get("target", {})
    if not isinstance(target, dict):
        return "", ""
    return str(target.get("name", "")).strip(), str(target.get("sequence", "")).strip()


def find_project_root() -> Path:
    return resolve_runtime_root()


def _open_path(path: Path) -> None:
    os.startfile(path)  # type: ignore[attr-defined]


def read_candidate_list_text(path: Path) -> str:
    """Decode a user candidate list without silently replacing identifiers."""

    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        try:
            return path.read_text(encoding="gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("候选名单不是有效的 UTF-8 或 GB18030 文本") from exc


class BatchApp(tk.Tk):
    # These widgets and Tk variables are initialized by lazy workspace builders.
    # Declaring their stable types here keeps those builders independent while
    # allowing shared settings and result actions to remain type checked.
    af3_server_download_destination: tk.StringVar
    af3_server_download_dir: tk.StringVar
    af3_server_result_mode: tk.StringVar
    af3_server_compact_after_download: tk.BooleanVar
    boltz_server_host: tk.StringVar
    boltz_server_port: tk.StringVar
    boltz_server_username: tk.StringVar
    boltz_server_authentication: tk.StringVar
    boltz_server_private_key: tk.StringVar
    boltz_server_workspace: tk.StringVar
    boltz_server_executable: tk.StringVar
    boltz_server_cache: tk.StringVar
    boltz_server_scheduler: tk.StringVar
    boltz_server_partition: tk.StringVar
    boltz_server_account: tk.StringVar
    boltz_server_qos: tk.StringVar
    boltz_server_download_destination: tk.StringVar
    boltz_server_download_dir: tk.StringVar
    boltz_server_result_mode: tk.StringVar
    boltz_server_status: tk.StringVar
    boltz_server_detail_job: BoltzRemoteJob
    boltz_server_detail_fixed_tree: ttk.Treeview
    boltz_server_detail_data_tree: ttk.Treeview
    boltz_server_detail_download_button: ttk.Button
    _boltz_detail_download_busy: bool

    def __init__(self, project_root: Path) -> None:
        super().__init__()
        self._windows_redraw_after_id: str | None = None
        self._active_workspace_tab = DEFAULT_WORKSPACE_TAB
        self._startup_alpha_hidden = False
        if sys.platform == "win32":
            try:
                # Keep the first expensive widget mapping out of sight. The window
                # remains mapped, so native theme resources are genuinely warmed.
                self.attributes("-alpha", 0.0)
                self._startup_alpha_hidden = True
            except tk.TclError:
                pass
        install_parameter_mousewheel_guard(self)
        self._file_drop_available = initialize_tk_file_drop(self)
        self.project_root = project_root
        self.application_settings = bootstrap_application_settings(project_root)
        preferences = self.application_settings
        self.af3_first_seed = tk.StringVar(value=str(preferences.af3_first_seed))
        self.af3_seed_count = tk.StringVar(value=str(preferences.af3_seed_count))
        self.af3_num_diffusion_samples = tk.StringVar(
            value=str(preferences.af3_num_diffusion_samples)
        )
        self.af3_num_recycles = tk.StringVar(value=str(preferences.af3_num_recycles))
        self.af3_max_template_date = tk.StringVar(value=preferences.af3_max_template_date)
        self.esmfold2_default_model = tk.StringVar(value=preferences.esmfold2_default_model)
        self.esmfold2_first_seed = tk.StringVar(value=str(preferences.esmfold2_first_seed))
        self.esmfold2_seed_count = tk.StringVar(value=str(preferences.esmfold2_seed_count))
        self.esmfold2_num_diffusion_samples = tk.StringVar(
            value=str(preferences.esmfold2_num_diffusion_samples)
        )
        self.esmfold2_num_loops = tk.StringVar(value=str(preferences.esmfold2_num_loops))
        self.esmfold2_num_sampling_steps = tk.StringVar(
            value=str(preferences.esmfold2_num_sampling_steps)
        )
        self.esmfold2_lm_dropout = tk.StringVar(value=str(preferences.esmfold2_lm_dropout))
        self.boltz_seed = tk.StringVar(value=str(preferences.boltz_first_seed))
        self.boltz_seed_count = tk.StringVar(value=str(preferences.boltz_seed_count))
        self.boltz_num_diffusion_samples = tk.StringVar(
            value=str(preferences.boltz_num_diffusion_samples)
        )
        self.boltz_num_recycles = tk.StringVar(value=str(preferences.boltz_num_recycles))
        self.boltz_num_sampling_steps = tk.StringVar(
            value=str(preferences.boltz_num_sampling_steps)
        )
        self.boltz_max_parallel_samples = tk.StringVar(
            value=str(preferences.boltz_max_parallel_samples)
        )
        self.research_workspace_root = tk.StringVar(
            value=preferences.research_workspace_root.strip() or str(default_nanobody_root())
        )
        self.af3_directory_layout = tk.StringVar(
            value=preferences.af3_directory_layout
        )
        self.af3_target_slug = tk.StringVar(value=preferences.af3_target_slug)
        self.boltz_server_directory_layout = tk.StringVar(
            value=preferences.boltz_server_directory_layout
        )
        self.boltz_server_target_slug = tk.StringVar(
            value=preferences.boltz_server_target_slug
        )
        self.research_paths = self._research_workspace_paths()
        self._workspace_init_error = ""
        try:
            ensure_workspace(
                self.research_paths,
                legacy_locations=self._legacy_workspace_locations(),
            )
        except OSError as exc:
            self._workspace_init_error = str(exc)
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.title(APP_TITLE)
        try:
            self.iconbitmap(  # type: ignore[no-untyped-call]
                default=str(ui_asset_path("KYNO_k_icon.ico"))
            )
        except tk.TclError:
            pass
        fit_window_to_screen(
            self,
            desired_width=1240,
            desired_height=860,
            minimum_width=APP_MIN_WIDTH,
            minimum_height=APP_MIN_HEIGHT,
        )
        self.configure(bg=_APP_BG)

        self.personal_update_available = bool(getattr(sys, "frozen", False)) and (
            is_personal_installer_runtime(
                Path(sys.executable).resolve().parent,
                expected_version=__version__,
            )
        )
        self.personal_update_status = tk.StringVar(value=f"当前版本 v{__version__}")
        self.personal_update_progress = tk.DoubleVar(value=0.0)
        self.personal_update_busy = False
        self.personal_update_button: ttk.Button | None = None
        self.personal_update_progress_bar: ttk.Progressbar | None = None
        self._path_drop_specs: dict[
            str, tuple[tk.StringVar, PathKind, set[str] | None, str]
        ] = {}
        self._path_drop_last_values: dict[str, str] = {}
        self._path_drop_registered_widgets: set[str] = set()
        self._path_preview_dialog: tk.Toplevel | None = None
        self._path_preview_path: Path | None = None
        self._path_preview_title = tk.StringVar()
        self._path_preview_summary = tk.StringVar()
        self._path_preview_tree: ttk.Treeview | None = None

        self._build_ui()
        self.update_idletasks()
        if self._startup_alpha_hidden:
            try:
                self.attributes("-alpha", 1.0)
            except tk.TclError:
                pass
        self.bind("<Configure>", self._window_geometry_changed, add="+")
        self.after(50, self._force_windows_redraw)
        self.after(100, self._apply_windows_rounded_corners)
        self.after(100, self._drain_events)
        self.after(1000, self._tick_runtime)
        if self.personal_update_available:
            self.after(1800, lambda: self._check_personal_update(manual=False))

    def destroy(self) -> None:
        """Close a persistent server login before KYNO exits."""

        self._destroyed = True

        if self._windows_redraw_after_id is not None:
            try:
                self.after_cancel(self._windows_redraw_after_id)
            except tk.TclError:
                pass
            self._windows_redraw_after_id = None
        session = getattr(self, "boltz_server_session", None)
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        af3_session = getattr(self, "af3_server_session", None)
        if af3_session is not None:
            try:
                af3_session.close()
            except Exception:
                pass
        super().destroy()

    def _build_ui(self) -> None:
        style = _apply_application_theme(self)
        style.configure("TLabel", font=("Microsoft YaHei UI", 10))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(14, 7))
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(16, 8))
        style.configure("TEntry", padding=(8, 7), font=("Microsoft YaHei UI", 10))
        style.configure("TSpinbox", padding=(8, 6), font=("Microsoft YaHei UI", 10))
        style.configure("TCombobox", padding=(8, 6), font=("Microsoft YaHei UI", 10))
        style.configure("TCheckbutton", padding=(2, 3), font=("Microsoft YaHei UI", 10))
        style.configure("TRadiobutton", padding=(2, 3), font=("Microsoft YaHei UI", 10))
        style.configure("Horizontal.TProgressbar", thickness=7)
        style.configure(
            "ServerJobs.Treeview",
            font=("Microsoft YaHei UI", 10),
            rowheight=34,
            borderwidth=0,
        )
        style.configure(
            "ServerJobs.Treeview.Heading",
            font=("Microsoft YaHei UI", 9, "bold"),
            padding=(8, 8),
        )
        style.configure(
            "Section.TLabelframe.Label",
            font=("Microsoft YaHei UI", 11, "bold"),
            foreground=_TEXT_PRIMARY,
        )

        self.main_split = tk.PanedWindow(
            self,
            orient="horizontal",
            background="#d6dadd",
            borderwidth=0,
            relief="flat",
            sashwidth=6,
            sashrelief="flat",
            showhandle=False,
            opaqueresize=False,
        )
        self.main_split.pack(fill="both", expand=True)

        sidebar = tk.Frame(
            self.main_split,
            bg=_SIDEBAR_BG,
            width=220,
            highlightthickness=0,
        )
        sidebar.pack_propagate(False)
        self._build_sidebar(sidebar)

        content = ttk.Frame(self.main_split, padding=(24, 18, 24, 18))
        self.main_split.add(
            sidebar,
            minsize=SIDEBAR_MIN_WIDTH,
            width=220,
            stretch="never",
        )
        self.main_split.add(
            content,
            minsize=WORKSPACE_MIN_WIDTH,
            stretch="always",
        )

        self.workspace = ttk.Frame(content)
        self.workspace.pack(fill="both", expand=True)
        vhh_admission_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        alphafold_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        esmfold2_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        boltz_predict_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        af3_extract_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        text_table_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        sequence_properties_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        settings_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        about_tab = ttk.Frame(self.workspace, padding=(0, 4, 0, 0))
        self._workspace_tabs: dict[str, ttk.Frame] = {
            "vhh_admission": vhh_admission_tab,
            "alphafold": alphafold_tab,
            "esmfold2": esmfold2_tab,
            "boltz_predict": boltz_predict_tab,
            "af3_extract": af3_extract_tab,
            "text_table": text_table_tab,
            "sequence_properties": sequence_properties_tab,
            "settings": settings_tab,
            "about": about_tab,
        }
        self._workspace_scroll_canvases: dict[str, tk.Canvas] = {}
        self._workspace_tab_builders: dict[str, Callable[[ttk.Frame], None]] = {
            "vhh_admission": self._build_vhh_admission_tab,
            "esmfold2": self._build_esmfold2_tab,
            "af3_extract": self._build_af3_extract_tab,
            "text_table": self._build_text_table_tab,
            "sequence_properties": self._build_sequence_properties_tab,
            "about": self._build_about_tab,
        }
        self._built_workspace_tabs: set[str] = set()
        self._build_alphafold_tab(alphafold_tab)
        self._build_boltz_predict_tab(boltz_predict_tab)
        self._build_settings_tab(settings_tab)
        self._built_workspace_tabs.update({"alphafold", "boltz_predict", "settings"})
        self._show_workspace_tab(DEFAULT_WORKSPACE_TAB)
        self.after_idle(lambda: self.main_split.sash_place(0, 220, 0))
        self.after_idle(self._install_local_path_input_support)

    def _install_local_path_input_support(self) -> None:
        """Attach one native drop/preview behavior to every local path field."""

        raw_specs: tuple[tuple[str, PathKind, set[str] | None, str], ...] = (
            ("af3_server_private_key", "file", {".pem", ".ppk", ".key"}, "AF3 SSH 私钥"),
            (
                "af3_paired_batch_source",
                "file",
                {".csv", ".tsv", ".xlsx", ".xlsm"},
                "AF3 VH/VL 批量预测表",
            ),
            ("af3_existing_json_source", "either", {".json"}, "AF3 JSON 来源"),
            ("boltz_input", "either", {".yaml", ".yml"}, "Boltz YAML 输入"),
            (
                "boltz_general_batch_source",
                "file",
                {".csv", ".tsv", ".xlsx", ".xlsm"},
                "Boltz 通用批量预测表",
            ),
            ("boltz_server_private_key", "file", {".pem", ".ppk", ".key"}, "Boltz SSH 私钥"),
            ("af3_tool_source", "folder", None, "结构文件来源目录"),
            ("af3_tool_output", "folder", None, "结构提取输出目录"),
        )
        for attribute, expected_kind, suffixes, label in raw_specs:
            variable = getattr(self, attribute, None)
            if not isinstance(variable, tk.StringVar):
                continue
            key = str(variable)
            if key in self._path_drop_specs:
                continue
            self._path_drop_specs[key] = (variable, expected_kind, suffixes, label)
            self._path_drop_last_values[key] = variable.get().strip()
            variable.trace_add("write", lambda *_args, item_key=key: self._path_value_changed(item_key))

        for widget in self._iter_descendant_widgets(self):
            if not isinstance(widget, (tk.Entry, ttk.Entry)):
                continue
            key = str(widget.cget("textvariable"))
            if key not in self._path_drop_specs:
                continue
            widget_key = str(widget)
            if widget_key in self._path_drop_registered_widgets:
                continue
            enable_file_drop(
                widget,
                partial(self._accept_dropped_local_path, key),
            )
            widget.bind(  # type: ignore[call-overload]
                "<Button-3>",
                partial(self._show_registered_path_preview_from_event, key),
                add="+",
            )
            self._path_drop_registered_widgets.add(widget_key)
        text_source_entry = getattr(self, "text_tool_source_entry", None)
        if text_source_entry is not None and str(text_source_entry) not in self._path_drop_registered_widgets:
            enable_file_drop(text_source_entry, self._accept_dropped_text_tool_file)
            self._path_drop_registered_widgets.add(str(text_source_entry))

    @staticmethod
    def _iter_descendant_widgets(widget: tk.Misc) -> list[tk.Misc]:
        children: list[tk.Misc] = []
        for child in widget.winfo_children():
            children.append(child)
            children.extend(BatchApp._iter_descendant_widgets(child))
        return children

    def _accept_dropped_local_path(self, key: str, paths: list[str | bytes]) -> None:
        variable, expected_kind, suffixes, label = self._path_drop_specs[key]
        try:
            selected = select_dropped_path(
                paths,
                expected_kind=expected_kind,
                allowed_suffixes=suffixes,
            )
        except Exception as exc:
            messagebox.showerror("无法读取拖入路径", f"{label}：{exc}", parent=self)
            return
        variable.set(str(selected))

    def _show_registered_path_preview_from_event(
        self,
        key: str,
        _event: tk.Event[tk.Misc],
    ) -> None:
        self._show_registered_path_preview(key)

    def _path_value_changed(self, key: str) -> None:
        variable, _expected_kind, _suffixes, _label = self._path_drop_specs[key]
        value = variable.get().strip()
        if value == self._path_drop_last_values.get(key):
            return
        self._path_drop_last_values[key] = value
        if value:
            self.after_idle(partial(self._show_registered_path_preview, key))

    def _show_registered_path_preview(self, key: str) -> None:
        variable, _expected_kind, suffixes, label = self._path_drop_specs[key]
        value = variable.get().strip()
        if not value:
            return
        try:
            preview = inspect_path_contents(Path(value), allowed_suffixes=suffixes)
        except (OSError, ValueError):
            return
        if preview.kind != "folder":
            return
        self._show_folder_contents_preview(label, preview)

    def _show_folder_contents_preview(self, label: str, preview: PathContentsPreview) -> None:
        dialog = self._path_preview_dialog
        if dialog is None or not dialog.winfo_exists():
            dialog = tk.Toplevel(self)
            dialog.title("文件夹内容预览")
            fit_window_to_screen(
                dialog,
                desired_width=660,
                desired_height=440,
                minimum_width=480,
                minimum_height=300,
            )
            dialog.transient(self)
            dialog.columnconfigure(0, weight=1)
            dialog.rowconfigure(2, weight=1)
            ttk.Label(dialog, textvariable=self._path_preview_title).grid(
                row=0, column=0, sticky="w", padx=16, pady=(14, 4)
            )
            ttk.Label(
                dialog,
                textvariable=self._path_preview_summary,
                foreground=_TEXT_SECONDARY,
                wraplength=610,
            ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 10))
            frame = ttk.Frame(dialog)
            frame.grid(row=2, column=0, sticky="nsew", padx=16)
            frame.rowconfigure(0, weight=1)
            frame.columnconfigure(0, weight=1)
            tree = ttk.Treeview(frame, columns=("content",), show="headings")
            tree.heading("content", text="可用内容")
            tree.column("content", width=560, minwidth=260, stretch=True)
            tree.grid(row=0, column=0, sticky="nsew")
            scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            scrollbar.grid(row=0, column=1, sticky="ns")
            tree.configure(yscrollcommand=scrollbar.set)
            actions = ttk.Frame(dialog)
            actions.grid(row=3, column=0, sticky="ew", padx=16, pady=14)
            ttk.Button(actions, text="打开文件夹", command=self._open_previewed_folder).pack(
                side="left"
            )
            ttk.Button(actions, text="关闭", command=dialog.withdraw).pack(side="right")
            self._path_preview_dialog = dialog
            self._path_preview_tree = tree
        self._path_preview_title.set(f"{label}：{preview.path}")
        self._path_preview_path = preview.path
        detail = f"已显示 {len(preview.entries)} 项"
        if preview.matching_file_count:
            detail += f"；其中可用文件 {preview.matching_file_count} 个"
        if preview.omitted_entry_count:
            detail += f"；另有 {preview.omitted_entry_count} 项未显示"
        self._path_preview_summary.set(detail)
        if self._path_preview_tree is not None:
            self._path_preview_tree.delete(*self._path_preview_tree.get_children())
            if preview.entries:
                for item in preview.entries:
                    self._path_preview_tree.insert("", "end", values=(item,))
            else:
                self._path_preview_tree.insert("", "end", values=("此文件夹暂无符合当前用途的文件",))
        dialog.deiconify()
        dialog.lift()
        dialog.focus_set()

    def _open_previewed_folder(self) -> None:
        if self._path_preview_path is not None:
            _open_path(self._path_preview_path)

    def _build_sidebar(self, sidebar: tk.Frame) -> None:
        """Build the persistent left navigation without changing page behavior."""

        logo_area = tk.Frame(sidebar, bg=_SIDEBAR_BG, height=64)
        logo_area.pack(fill="x", padx=22, pady=(12, 10))
        logo_area.pack_propagate(False)
        logo_file = ui_asset_path("KYINNO_logo_white.png")
        try:
            with Image.open(logo_file) as source:
                logo_source = source.convert("RGBA")
        except (OSError, ValueError):
            logo_source = None
        self._logo_source_image = logo_source
        self._logo_render_cache: dict[tuple[int, int], ImageTk.PhotoImage] = {}
        self._logo_image: ImageTk.PhotoImage | None = None

        if logo_source is not None:
            logo_label = tk.Label(
                logo_area,
                bg=_SIDEBAR_BG,
                borderwidth=0,
                highlightthickness=0,
            )
            logo_label.pack(fill="both", expand=True, anchor="w")

            def resize_logo(event: tk.Event[tk.Misc]) -> None:
                available_width = max(16, event.width)
                available_height = max(16, event.height)
                key = (available_width, available_height)
                image = self._logo_render_cache.get(key)
                if image is None and self._logo_source_image is not None:
                    try:
                        rendered = render_sidebar_logo(
                            self._logo_source_image,
                            available_width=available_width,
                            available_height=available_height,
                        )
                    except ValueError:
                        return
                    image = ImageTk.PhotoImage(rendered, master=self)
                    self._logo_render_cache.clear()
                    self._logo_render_cache[key] = image
                if image is not None:
                    self._logo_image = image
                    logo_label.configure(image=image)

            logo_area.bind("<Configure>", resize_logo, add="+")
        else:
            tk.Label(
                logo_area,
                text="KYINNO\nBiotechnology",
                bg=_SIDEBAR_BG,
                fg=_SIDEBAR_TEXT,
                justify="left",
                font=("Segoe UI", 18, "bold"),
            ).pack(anchor="w")

        tk.Frame(sidebar, bg="#2c6388", height=1).pack(fill="x", padx=18)
        tk.Label(
            sidebar,
            text="导航",
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_MUTED,
            anchor="w",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(fill="x", padx=22, pady=(10, 6))

        self._nav_buttons: dict[str, RoundedNavigationButton] = {}
        for page_key, label in NAVIGATION_LABELS.items():
            self._add_sidebar_button(sidebar, page_key, label)

        tk.Frame(sidebar, bg="#2c6388", height=1).pack(fill="x", padx=18, pady=(8, 6))
        tk.Button(
            sidebar,
            text="打开工作区",
            command=self._open_research_workspace,
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_TEXT,
            activebackground="#0a527f",
            activeforeground="#ffffff",
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
            relief="flat",
            borderwidth=0,
            cursor="hand2",
            padx=22,
            pady=8,
        ).pack(fill="x")

        spacer = tk.Frame(sidebar, bg=_SIDEBAR_BG)
        spacer.pack(fill="both", expand=True)
        tk.Frame(sidebar, bg="#2c6388", height=1).pack(fill="x", padx=18)
        about_button = tk.Button(
            sidebar,
            text="关于 KYNO",
            command=lambda: self._show_workspace_tab("about"),
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_MUTED,
            activebackground=_SIDEBAR_BG,
            activeforeground=_SIDEBAR_TEXT,
            font=("Microsoft YaHei UI", 9),
            anchor="w",
            relief="flat",
            borderwidth=0,
            cursor="hand2",
            padx=22,
            pady=7,
        )
        about_button.pack(fill="x", pady=(7, 0))
        full_name_label = tk.Label(
            sidebar,
            text=KYNO_FULL_NAME,
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_MUTED,
            anchor="w",
            justify="left",
            font=("Segoe UI", 8),
            wraplength=170,
        )
        full_name_label.pack(fill="x", padx=22, pady=(0, 5))
        website_link = tk.Label(
            sidebar,
            text="© KYINNO Biotechnology",
            bg=_SIDEBAR_BG,
            fg=_SIDEBAR_MUTED,
            anchor="w",
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        website_link.pack(fill="x", padx=22, pady=(0, 4))
        website_link.bind("<Button-1>", lambda _event: self._open_kyinno_website())
        version_label = tk.Label(
            sidebar,
            text=f"版本 v{__version__}",
            bg=_SIDEBAR_BG,
            fg="#9fc4dc",
            anchor="w",
            font=("Segoe UI", 8),
        )
        version_label.pack(fill="x", padx=22, pady=(0, 20))

        self._sidebar_footer_compact: bool | None = None

        def resize_sidebar_footer(event: tk.Event[tk.Misc]) -> None:
            compact = event.height < 700
            if compact == self._sidebar_footer_compact:
                return
            self._sidebar_footer_compact = compact
            if compact:
                full_name_label.pack_forget()
                website_link.pack_forget()
                about_button.configure(pady=3)
                version_label.pack_configure(pady=(0, 6))
            else:
                about_button.configure(pady=7)
                version_label.pack_configure(pady=(0, 20))
                full_name_label.pack(
                    fill="x",
                    padx=22,
                    pady=(0, 5),
                    before=version_label,
                )
                website_link.pack(
                    fill="x",
                    padx=22,
                    pady=(0, 4),
                    before=version_label,
                )
            self._schedule_windows_redraw(20)

        sidebar.bind("<Configure>", resize_sidebar_footer, add="+")

    def _add_sidebar_button(self, sidebar: tk.Frame, page_key: str, label: str) -> None:
        button = RoundedNavigationButton(
            sidebar,
            text=label,
            command=lambda: self._show_workspace_tab(page_key),
        )
        button.pack(fill="x", padx=10, pady=2)
        self._nav_buttons[page_key] = button

    def _build_sequence_properties_tab(self, tab: ttk.Frame) -> None:
        sequence_content, sequence_canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["sequence_properties"] = sequence_canvas
        self.sequence_properties_panel = SequencePropertiesPanel(
            sequence_content,
            self.project_root,
        )
        self.sequence_properties_panel.pack(fill="both", expand=True)

    def _build_vhh_admission_tab(self, tab: ttk.Frame) -> None:
        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["vhh_admission"] = canvas
        self.vhh_admission_panel = VhhPrecomplexPanel(
            content,
            research_root=self._research_workspace_paths().root,
        )
        self.vhh_admission_panel.pack(fill="both", expand=True)

    def _build_esmfold2_tab(self, tab: ttk.Frame) -> None:
        preferences = self.application_settings

        def configured_value(name: str, fallback: object) -> str:
            variable = self.__dict__.get(name)
            return variable.get() if variable is not None else str(fallback)

        try:
            port = int(preferences.af3_ssh_port) if preferences.af3_ssh_port else 22
        except ValueError:
            port = 22
        if not 1 <= port <= 65535:
            port = 22
        default_profile = EsmFold2ServerProfile(
            host=preferences.af3_host,
            port=port,
            username=preferences.af3_username,
            authentication=(
                "password"
                if preferences.af3_authentication == "password"
                else "ssh_key"
            ),
            private_key_path=preferences.af3_private_key_path,
        )
        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["esmfold2"] = canvas
        self.esmfold2_panel = EsmFold2Panel(
            content,
            project_root=self.project_root,
            research_root=self._research_workspace_paths().root,
            default_profile=default_profile,
            default_parameters=EsmFold2Parameters(
                num_loops=int(
                    configured_value("esmfold2_num_loops", preferences.esmfold2_num_loops)
                ),
                num_sampling_steps=int(
                    configured_value(
                        "esmfold2_num_sampling_steps",
                        preferences.esmfold2_num_sampling_steps,
                    )
                ),
                num_diffusion_samples=int(
                    configured_value(
                        "esmfold2_num_diffusion_samples",
                        preferences.esmfold2_num_diffusion_samples,
                    )
                ),
                seed=int(
                    configured_value("esmfold2_first_seed", preferences.esmfold2_first_seed)
                ),
                lm_dropout=float(
                    configured_value("esmfold2_lm_dropout", preferences.esmfold2_lm_dropout)
                ),
            ),
            default_model=cast(
                Literal["fast", "full"],
                configured_value(
                    "esmfold2_default_model",
                    preferences.esmfold2_default_model,
                ),
            ),
            default_seed_count=int(
                configured_value("esmfold2_seed_count", preferences.esmfold2_seed_count)
            ),
        )
        self.esmfold2_panel.pack(fill="both", expand=True)

    def _show_workspace_tab(self, page_key: str) -> None:
        if page_key not in self._built_workspace_tabs:
            builder = self._workspace_tab_builders.get(page_key)
            if builder is not None:
                builder(self._workspace_tabs[page_key])
                self._built_workspace_tabs.add(page_key)
                self._install_local_path_input_support()
        for tab in self._workspace_tabs.values():
            tab.pack_forget()
        self._workspace_tabs[page_key].pack(fill="both", expand=True)
        self._active_workspace_tab = page_key
        for key, button in self._nav_buttons.items():
            button.set_selected(key == page_key)
        self._schedule_windows_redraw(20)

    def _open_kyinno_website(self) -> None:
        webbrowser.open_new_tab(KYINNO_WEBSITE)

    def _research_workspace_paths(self) -> KynoWorkspacePaths:
        value = self.research_workspace_root.get().strip()
        return KynoWorkspacePaths.from_root(
            Path(value).expanduser() if value else default_nanobody_root()
        )

    def _server_record_dir(self, engine: str) -> Path:
        paths = self._research_workspace_paths()
        if engine == "af3":
            return paths.server_records_af3
        if engine == "b2":
            return paths.server_records_b2
        raise ValueError(f"未知预测引擎：{engine}")

    def _download_parent(self, job_name: str, *, engine: str) -> Path:
        paths = self._research_workspace_paths()
        if engine not in {"af3", "b2"}:
            raise ValueError(f"未知预测引擎：{engine}")
        return paths.download_parent(job_name, engine=engine)

    def _legacy_workspace_locations(self) -> dict[str, Path]:
        return {
            "old_kyno_outputs": self.project_root / "outputs",
            "old_analysis_runs": self.project_root / "workspace" / "runs",
            "old_af3_downloads": (
                self.project_root / "workspace" / "server_downloads" / "alphafold"
            ),
            "old_af3_downloads_alt": (
                self.project_root / "workspace" / "server_downloads" / "alphafold3"
            ),
            "old_b2_downloads": (
                self.project_root / "workspace" / "server_downloads" / "boltz2"
            ),
            "old_af3_jobs": self.project_root / "workspace" / "af3_jobs",
        }

    def _open_research_workspace(self) -> None:
        try:
            navigator = ensure_workspace(
                self._research_workspace_paths(),
                legacy_locations=self._legacy_workspace_locations(),
            )
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法打开工作区", str(exc), parent=self)
            return
        _open_path(navigator)

    def _open_workspace_destination(self, variable: tk.StringVar) -> None:
        path = Path(variable.get().strip()).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("无法打开文件夹", str(exc), parent=self)
            return
        _open_path(path)

    def _open_history_path(self, variable: tk.StringVar) -> None:
        value = variable.get().strip()
        path = Path(value).expanduser() if value else None
        if path is None or not path.exists():
            messagebox.showinfo(
                "历史路径不存在",
                "这条旧路径仅用于查找历史文件，当前位置不存在。",
                parent=self,
            )
            return
        _open_path(path)

    def _refresh_af3_direct_input_destination(self, *_args: object) -> None:
        paths = self._research_workspace_paths()
        task_name = self.af3_direct_task_name.get().strip()
        try:
            destination = paths.new_task_input_parent(task_name, engine="af3")
        except ValueError:
            destination = paths.prepared_af3
        self.af3_direct_input_destination.set(str(destination))

    def _refresh_boltz_local_result_destination(self, *_args: object) -> None:
        paths = self._research_workspace_paths()
        input_value = self.boltz_input.get().strip()
        if not input_value:
            destination = paths.local_results_b2
        else:
            task_name = boltz_task_name_from_input(input_value)
            try:
                destination = paths.new_task_results_parent(task_name, engine="b2")
            except ValueError:
                destination = paths.local_results_b2
        self.boltz_local_result_destination.set(str(destination))

    def _refresh_af3_server_download_destination(self) -> None:
        job = self.af3_server_current_job
        destination = (
            self._download_parent(job.job_id, engine="af3")
            if job is not None
            else self._research_workspace_paths().fallback_download_af3
        )
        self.af3_server_download_destination.set(str(destination))

    def _refresh_boltz_server_download_destination(self) -> None:
        job = self.boltz_server_current_job
        destination = (
            self._download_parent(job.job_id, engine="b2")
            if job is not None
            else self._research_workspace_paths().fallback_download_b2
        )
        self.boltz_server_download_destination.set(str(destination))

    def _apply_research_workspace_defaults(self) -> None:
        """Point every user-data field at the selected research workspace."""

        paths = self._research_workspace_paths()
        ensure_workspace(
            paths,
            legacy_locations=self._legacy_workspace_locations(),
        )
        self.research_paths = paths
        self._refresh_af3_direct_input_destination()
        self._refresh_af3_server_download_destination()
        self._refresh_boltz_local_result_destination()
        self._refresh_boltz_server_download_destination()

    def _build_settings_tab(self, tab: ttk.Frame) -> None:
        """Build the sole durable editor for service addresses and working paths."""

        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["settings"] = canvas
        self.application_settings_status = tk.StringVar()

        ttk.Label(
            content,
            text="连接与文件位置",
            font=("Microsoft YaHei UI", 18, "bold"),
        ).pack(anchor="w", pady=(14, 4))
        def choose_path(variable: tk.StringVar, kind: str, title: str) -> None:
            if kind == "folder":
                chosen = filedialog.askdirectory(parent=self, title=title)
            else:
                chosen = filedialog.askopenfilename(parent=self, title=title)
            if chosen:
                variable.set(chosen)

        def open_displayed_path(variable: tk.StringVar, kind: str) -> None:
            if kind == "history_folder":
                self._open_history_path(variable)
            else:
                self._open_workspace_destination(variable)

        def add_group(
            title: str,
            rows: tuple[tuple[str, tk.StringVar, str], ...],
        ) -> None:
            frame = ttk.LabelFrame(
                content, text=title, padding=14, style="Section.TLabelframe"
            )
            frame.pack(fill="x", pady=(0, 12))
            frame.columnconfigure(1, weight=1)
            for row_index, (label, variable, kind) in enumerate(rows):
                ttk.Label(frame, text=label).grid(
                    row=row_index, column=0, sticky="w", pady=4
                )
                ttk.Entry(
                    frame,
                    textvariable=variable,
                    state=(
                        "readonly"
                        if kind in {"workspace_destination", "history_folder"}
                        else "normal"
                    ),
                ).grid(
                    row=row_index,
                    column=1,
                    sticky="ew",
                    padx=(12, 8),
                    pady=4,
                )
                if kind in {"file", "folder"}:
                    ttk.Button(
                        frame,
                        text="选择…",
                        command=partial(choose_path, variable, kind, label),
                    ).grid(row=row_index, column=2, pady=4)
                elif kind in {"workspace_destination", "history_folder"}:
                    ttk.Button(
                        frame,
                        text="打开文件夹",
                        command=partial(open_displayed_path, variable, kind),
                    ).grid(row=row_index, column=2, pady=4)

        def add_prediction_group(
            title: str,
            rows: tuple[tuple[str, tk.StringVar, tuple[str, ...] | None], ...],
        ) -> None:
            frame = ttk.LabelFrame(
                content,
                text=title,
                padding=14,
                style="Section.TLabelframe",
            )
            frame.pack(fill="x", pady=(0, 12))
            frame.columnconfigure(1, weight=1)
            frame.columnconfigure(3, weight=1)
            for index, (label, variable, choices) in enumerate(rows):
                row_index, pair_index = divmod(index, 2)
                label_column = pair_index * 2
                ttk.Label(frame, text=label).grid(
                    row=row_index,
                    column=label_column,
                    sticky="w",
                    pady=4,
                )
                if choices is None:
                    widget: ttk.Entry | ttk.Combobox = ttk.Entry(
                        frame,
                        textvariable=variable,
                        width=16,
                    )
                else:
                    widget = ttk.Combobox(
                        frame,
                        textvariable=variable,
                        values=choices,
                        state="readonly",
                        width=14,
                    )
                widget.grid(
                    row=row_index,
                    column=label_column + 1,
                    sticky="ew",
                    padx=(8, 18 if pair_index == 0 else 0),
                    pady=4,
                )

        add_group(
            "科研工作区",
            (("科研根目录", self.research_workspace_root, "workspace_destination"),),
        )
        workspace_actions = ttk.Frame(content)
        workspace_actions.pack(fill="x", pady=(0, 12))
        ttk.Button(
            workspace_actions,
            text="打开工作区",
            command=self._open_research_workspace,
            style="Accent.TButton",
        ).pack(side="left")
        add_prediction_group(
            "AlphaFold 3 默认参数",
            (
                ("起始种子", self.af3_first_seed, None),
                ("种子数", self.af3_seed_count, None),
                ("扩散样本", self.af3_num_diffusion_samples, None),
                ("循环次数", self.af3_num_recycles, None),
                ("模板截止日期", self.af3_max_template_date, None),
            ),
        )
        add_prediction_group(
            "ESMFold2 默认参数",
            (
                ("模型", self.esmfold2_default_model, ("full", "fast")),
                ("起始种子", self.esmfold2_first_seed, None),
                ("种子数", self.esmfold2_seed_count, None),
                ("扩散样本", self.esmfold2_num_diffusion_samples, None),
                ("循环次数", self.esmfold2_num_loops, None),
                ("采样步数", self.esmfold2_num_sampling_steps, None),
                ("LM dropout", self.esmfold2_lm_dropout, None),
            ),
        )
        add_prediction_group(
            "Boltz-2 默认参数",
            (
                ("起始种子", self.boltz_seed, None),
                ("种子数", self.boltz_seed_count, None),
                ("扩散样本", self.boltz_num_diffusion_samples, None),
                ("循环次数", self.boltz_num_recycles, None),
                ("采样步数", self.boltz_num_sampling_steps, None),
                ("样本并行", self.boltz_max_parallel_samples, None),
            ),
        )
        add_group(
            "AlphaFold 3",
            (
                ("服务器地址", self.af3_server_host, "text"),
                ("SSH 端口", self.af3_server_port, "text"),
                ("用户名", self.af3_server_username, "text"),
                ("SSH 私钥", self.af3_server_private_key, "file"),
                ("目录模式", self.af3_directory_layout, "text"),
                ("靶点代号", self.af3_target_slug, "text"),
                ("工作目录", self.af3_server_workspace, "text"),
                ("提交脚本", self.af3_server_launcher, "text"),
                ("JSON 来源", self.af3_existing_json_source, "folder"),
                ("任务目录", self.af3_direct_input_destination, "workspace_destination"),
                ("下载目录", self.af3_server_download_destination, "workspace_destination"),
            ),
        )
        add_group(
            "本地 Boltz-2",
            (
                ("Boltz 程序", self.boltz_executable, "file"),
                ("模型缓存", self.boltz_cache, "folder"),
                ("YAML 来源", self.boltz_input, "folder"),
                ("结果目录", self.boltz_local_result_destination, "workspace_destination"),
            ),
        )
        add_group(
            "Boltz-2 服务器",
            (
                ("服务器地址", self.boltz_server_host, "text"),
                ("SSH 端口", self.boltz_server_port, "text"),
                ("用户名", self.boltz_server_username, "text"),
                ("SSH 私钥", self.boltz_server_private_key, "file"),
                ("目录模式", self.boltz_server_directory_layout, "text"),
                ("靶点代号", self.boltz_server_target_slug, "text"),
                ("工作目录", self.boltz_server_workspace, "text"),
                ("Boltz 程序", self.boltz_server_executable, "text"),
                ("模型缓存", self.boltz_server_cache, "text"),
                ("下载目录", self.boltz_server_download_destination, "workspace_destination"),
            ),
        )
        actions = ttk.Frame(content)
        actions.pack(fill="x", pady=(0, 12))
        ttk.Button(
            actions,
            text="保存设置",
            command=self._save_all_application_settings,
            style="Accent.TButton",
        ).pack(side="left")
        ttk.Button(
            actions,
            text="导出偏好",
            command=self._export_portable_application_settings,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            actions,
            text="导入偏好",
            command=self._import_portable_application_settings,
        ).pack(side="left", padx=(8, 0))
        ttk.Label(
            actions,
            textvariable=self.application_settings_status,
            foreground=_TEXT_SECONDARY,
            wraplength=720,
        ).pack(side="left", padx=(12, 0))

    def _selected_af3_msa_reuse_mode(self) -> Af3MsaReuseMode:
        return AF3_MSA_REUSE_MODE_LABELS.get(
            self.af3_msa_reuse_mode.get(),
            "exact",
        )

    def _selected_af3_scoring_profile(self) -> str:
        variable = self.__dict__.get("af3_scoring_profile")
        selected_label = variable.get() if variable is not None else ""
        for profile_id, label in AF3_SCORING_PROFILE_LABELS.items():
            if label == selected_label:
                return profile_id
        return STANDARD_AF3_PROFILE

    def _persist_af3_msa_reuse_mode_selection(
        self,
        _event: tk.Event[tk.Misc] | None = None,
    ) -> None:
        previous_settings = self.application_settings
        try:
            self.application_settings = persist_af3_msa_reuse_mode_preference(
                self._application_settings_path,
                previous_settings,
                self.af3_msa_reuse_mode.get(),
            )
        except OSError as exc:
            self.af3_msa_reuse_mode.set(
                af3_msa_reuse_mode_label(previous_settings.af3_msa_reuse_mode)
            )
            messagebox.showerror(
                "无法保存 MSA 复用方式",
                str(exc),
                parent=self,
            )

    def _persist_af3_scoring_profile_selection(
        self,
        _event: tk.Event[tk.Misc] | None = None,
    ) -> None:
        previous_settings = self.application_settings
        try:
            updated = replace(
                previous_settings,
                af3_scoring_profile=self._selected_af3_scoring_profile(),
            )
            self.application_settings = updated
            save_application_settings(self._application_settings_path, updated)
        except OSError as exc:
            self.af3_scoring_profile.set(
                AF3_SCORING_PROFILE_LABELS[
                    normalize_af3_scoring_profile(previous_settings.af3_scoring_profile)
                ]
            )
            messagebox.showerror("无法保存评分策略", str(exc), parent=self)

    def _current_application_settings(self) -> ApplicationSettings:
        def integer(variable: tk.StringVar, label: str) -> int:
            try:
                return int(variable.get().strip())
            except ValueError as exc:
                raise ValueError(f"{label}必须是整数") from exc

        def decimal(variable: tk.StringVar, label: str) -> float:
            try:
                return float(variable.get().strip())
            except ValueError as exc:
                raise ValueError(f"{label}必须是数字") from exc

        return ApplicationSettings(
            research_workspace_root=self.research_workspace_root.get().strip(),
            boltz_local_executable=self.boltz_executable.get().strip(),
            boltz_local_cache_dir=self.boltz_cache.get().strip(),
            boltz_local_input_path=self.boltz_input.get().strip(),
            boltz_local_output_dir=self.boltz_output.get().strip(),
            af3_host=self.af3_server_host.get().strip(),
            af3_ssh_port=self.af3_server_port.get().strip(),
            af3_username=self.af3_server_username.get().strip(),
            af3_authentication=self.af3_server_authentication.get(),
            af3_private_key_path=self.af3_server_private_key.get().strip(),
            af3_remote_workspace=self.af3_server_workspace.get().strip(),
            af3_directory_layout=self.af3_directory_layout.get().strip(),
            af3_target_slug=self.af3_target_slug.get().strip(),
            af3_scheduler=self.af3_server_scheduler.get(),
            af3_launcher_command=self.af3_server_launcher.get().strip(),
            af3_json_input_path=self.af3_existing_json_source.get().strip(),
            af3_local_job_dir=self.af3_job_output.get().strip(),
            af3_download_dir=self.af3_server_download_dir.get().strip(),
            af3_result_mode=(
                self.af3_server_result_mode.get()
                if self.af3_server_result_mode.get() in AF3_RESULT_MODE_ORDER
                else "balanced"
            ),
            af3_compact_after_download=self.af3_server_compact_after_download.get(),
            af3_msa_reuse_mode=self._selected_af3_msa_reuse_mode(),
            af3_scoring_profile=self._selected_af3_scoring_profile(),
            af3_first_seed=integer(self.af3_first_seed, "AlphaFold 3 起始种子"),
            af3_seed_count=integer(self.af3_seed_count, "AlphaFold 3 种子数"),
            af3_num_diffusion_samples=integer(
                self.af3_num_diffusion_samples,
                "AlphaFold 3 扩散样本",
            ),
            af3_num_recycles=integer(self.af3_num_recycles, "AlphaFold 3 循环次数"),
            af3_max_template_date=self.af3_max_template_date.get().strip(),
            esmfold2_default_model=self.esmfold2_default_model.get().strip(),
            esmfold2_first_seed=integer(self.esmfold2_first_seed, "ESMFold2 起始种子"),
            esmfold2_seed_count=integer(self.esmfold2_seed_count, "ESMFold2 种子数"),
            esmfold2_num_diffusion_samples=integer(
                self.esmfold2_num_diffusion_samples,
                "ESMFold2 扩散样本",
            ),
            esmfold2_num_loops=integer(self.esmfold2_num_loops, "ESMFold2 循环次数"),
            esmfold2_num_sampling_steps=integer(
                self.esmfold2_num_sampling_steps,
                "ESMFold2 采样步数",
            ),
            esmfold2_lm_dropout=decimal(self.esmfold2_lm_dropout, "ESMFold2 LM dropout"),
            boltz_first_seed=integer(self.boltz_seed, "Boltz-2 起始种子"),
            boltz_seed_count=integer(self.boltz_seed_count, "Boltz-2 种子数"),
            boltz_num_diffusion_samples=integer(
                self.boltz_num_diffusion_samples,
                "Boltz-2 扩散样本",
            ),
            boltz_num_recycles=integer(self.boltz_num_recycles, "Boltz-2 循环次数"),
            boltz_num_sampling_steps=integer(
                self.boltz_num_sampling_steps,
                "Boltz-2 采样步数",
            ),
            boltz_max_parallel_samples=integer(
                self.boltz_max_parallel_samples,
                "Boltz-2 样本并行",
            ),
            boltz_server_host=self.boltz_server_host.get().strip(),
            boltz_server_ssh_port=self.boltz_server_port.get().strip(),
            boltz_server_username=self.boltz_server_username.get().strip(),
            boltz_server_authentication=self.boltz_server_authentication.get(),
            boltz_server_private_key_path=self.boltz_server_private_key.get().strip(),
            boltz_server_remote_workspace=self.boltz_server_workspace.get().strip(),
            boltz_server_directory_layout=(
                self.boltz_server_directory_layout.get().strip()
            ),
            boltz_server_target_slug=self.boltz_server_target_slug.get().strip(),
            boltz_server_executable=self.boltz_server_executable.get().strip(),
            boltz_server_cache_dir=self.boltz_server_cache.get().strip(),
            boltz_server_scheduler=self.boltz_server_scheduler.get(),
            boltz_server_slurm_partition=self.boltz_server_partition.get().strip(),
            boltz_server_slurm_account=self.boltz_server_account.get().strip(),
            boltz_server_slurm_qos=self.boltz_server_qos.get().strip(),
            boltz_server_download_dir=self.boltz_server_download_dir.get().strip(),
            boltz_server_result_mode=(
                self.boltz_server_result_mode.get()
                if self.boltz_server_result_mode.get() in BOLTZ_RESULT_MODE_ORDER
                else "balanced"
            ),
        )

    def _persist_application_settings(self) -> Path:
        paths = self._research_workspace_paths()
        ensure_workspace(
            paths,
            legacy_locations=self._legacy_workspace_locations(),
        )
        self.research_workspace_root.set(str(paths.root))
        self.research_paths = paths
        settings = self._current_application_settings()
        for label, value in (
            ("AF3 SSH 端口", settings.af3_ssh_port),
            ("Boltz-2 SSH 端口", settings.boltz_server_ssh_port),
        ):
            if not value:
                continue
            try:
                port = int(value)
            except ValueError as exc:
                raise ValueError(f"{label}必须是 1–65535 的整数或留空") from exc
            if not 1 <= port <= 65535:
                raise ValueError(f"{label}必须是 1–65535 的整数或留空")
        path = save_application_settings(self._application_settings_path, settings)
        self.application_settings = settings
        return path

    def _save_all_application_settings(self) -> None:
        try:
            path = self._persist_application_settings()
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存设置", str(exc), parent=self)
            return
        self._apply_prediction_preferences(self.application_settings)
        self.application_settings_status.set(f"已保存：{path}")
        self._refresh_af3_server_readiness()
        self.boltz_server_status.set(
            "未登录：" + boltz_server_readiness_message(self._current_boltz_server_profile())
        )

    def _apply_prediction_preferences(self, settings: ApplicationSettings) -> None:
        """Apply portable model preferences without touching paths or server sessions."""

        values = (
            (self.af3_first_seed, settings.af3_first_seed),
            (self.af3_seed_count, settings.af3_seed_count),
            (self.af3_num_diffusion_samples, settings.af3_num_diffusion_samples),
            (self.af3_num_recycles, settings.af3_num_recycles),
            (self.af3_max_template_date, settings.af3_max_template_date),
            (self.esmfold2_default_model, settings.esmfold2_default_model),
            (self.esmfold2_first_seed, settings.esmfold2_first_seed),
            (self.esmfold2_seed_count, settings.esmfold2_seed_count),
            (
                self.esmfold2_num_diffusion_samples,
                settings.esmfold2_num_diffusion_samples,
            ),
            (self.esmfold2_num_loops, settings.esmfold2_num_loops),
            (
                self.esmfold2_num_sampling_steps,
                settings.esmfold2_num_sampling_steps,
            ),
            (self.esmfold2_lm_dropout, settings.esmfold2_lm_dropout),
            (self.boltz_seed, settings.boltz_first_seed),
            (self.boltz_seed_count, settings.boltz_seed_count),
            (self.boltz_num_diffusion_samples, settings.boltz_num_diffusion_samples),
            (self.boltz_num_recycles, settings.boltz_num_recycles),
            (self.boltz_num_sampling_steps, settings.boltz_num_sampling_steps),
            (self.boltz_max_parallel_samples, settings.boltz_max_parallel_samples),
        )
        for variable, value in values:
            variable.set(str(value))
        self.af3_server_result_mode.set(settings.af3_result_mode)
        self.af3_server_compact_after_download.set(settings.af3_compact_after_download)
        self.af3_msa_reuse_mode.set(af3_msa_reuse_mode_label(settings.af3_msa_reuse_mode))
        scoring_profile = normalize_af3_scoring_profile(settings.af3_scoring_profile)
        self.af3_scoring_profile.set(AF3_SCORING_PROFILE_LABELS[scoring_profile])
        self.boltz_server_result_mode.set(settings.boltz_server_result_mode)
        self._refresh_af3_result_mode_options()
        self._refresh_boltz_result_mode_options()
        panel = self.__dict__.get("esmfold2_panel")
        if panel is not None and hasattr(panel, "apply_prediction_defaults"):
            panel.apply_prediction_defaults(
                model=settings.esmfold2_default_model,
                parameters=EsmFold2Parameters(
                    num_loops=settings.esmfold2_num_loops,
                    num_sampling_steps=settings.esmfold2_num_sampling_steps,
                    num_diffusion_samples=settings.esmfold2_num_diffusion_samples,
                    seed=settings.esmfold2_first_seed,
                    lm_dropout=settings.esmfold2_lm_dropout,
                ),
                seed_count=settings.esmfold2_seed_count,
            )

    def _export_portable_application_settings(self) -> None:
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="导出 KYNO 偏好",
            defaultextension=".json",
            initialfile="kyno_preferences.json",
            filetypes=[("KYNO 偏好", "*.json")],
        )
        if not chosen:
            return
        try:
            path = export_portable_settings(Path(chosen), self._current_application_settings())
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法导出偏好", str(exc), parent=self)
            return
        self.application_settings_status.set(f"偏好已导出：{path.name}")

    def _import_portable_application_settings(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="导入 KYNO 偏好",
            filetypes=[("KYNO 偏好", "*.json"), ("所有文件", "*.*")],
        )
        if not chosen:
            return
        try:
            current = self._current_application_settings()
            updated = import_portable_settings(Path(chosen), current)
            save_application_settings(self._application_settings_path, updated)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法导入偏好", str(exc), parent=self)
            return
        self.application_settings = updated
        self._apply_prediction_preferences(updated)
        self.application_settings_status.set("偏好已导入，当前电脑的路径和登录资料保持不变。")

    def _build_about_tab(self, tab: ttk.Frame) -> None:
        """Build the in-workspace company and product information page."""

        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["about"] = canvas
        container = ttk.Frame(content)
        container.pack(fill="both", expand=True, pady=(14, 0))

        logo_panel = tk.Frame(
            container, bg="#ffffff", highlightbackground="#d9dfe6", highlightthickness=1
        )
        logo_panel.pack(fill="x")
        try:
            logo = tk.PhotoImage(file=str(ui_asset_path("KYINNO_logo_color.png"))).subsample(3, 3)
        except tk.TclError:
            logo = None
        self._about_logo_image = logo
        if logo is not None:
            tk.Label(logo_panel, image=logo, bg="#ffffff", borderwidth=0).pack(pady=(24, 8))
        else:
            tk.Label(
                logo_panel,
                text="KYINNO Biotechnology",
                bg="#ffffff",
                fg="#063755",
                font=("Segoe UI", 22, "bold"),
            ).pack(pady=(28, 14))
        tk.Label(
            logo_panel,
            text="Kyinno Intelligent Research Assistant",
            bg="#ffffff",
            fg=_TEXT_SECONDARY,
            font=("Segoe UI", 10),
        ).pack(pady=(0, 22))

        company = ttk.LabelFrame(
            container, text="公司简介", padding=16, style="Section.TLabelframe"
        )
        company.pack(fill="x", pady=14)
        ttk.Label(
            company,
            text=(
                "KYINNO Biotechnology 致力于用计算、自动化和结构生物学工具，"
                "帮助研发团队更高效地整理预测结果、复核结构界面并沉淀可追溯的研究资料。"
            ),
            wraplength=620,
            justify="left",
        ).pack(fill="x", anchor="w")

        information = ttk.Frame(container)
        information.pack(fill="x")
        information.columnconfigure(0, weight=1)
        information.columnconfigure(1, weight=1)
        product = ttk.LabelFrame(
            information, text="产品介绍", padding=16, style="Section.TLabelframe"
        )
        product_label = ttk.Label(
            product,
            text=(
                "KYNO 是面向结构预测结果的本地研究助手。它可处理 AlphaFold 3、Boltz-2 "
                "和普通 PDB/CIF 文件，并提供结构复核、文件提取及任务表转换。"
            ),
            wraplength=440,
            justify="left",
        )
        product_label.pack(fill="both", anchor="w")
        software = ttk.LabelFrame(
            information, text="软件信息", padding=16, style="Section.TLabelframe"
        )
        ttk.Label(
            software,
            text=(
                f"软件名称：KYNO\n"
                f"完整名称：{KYNO_FULL_NAME}\n"
                f"当前版本：v{__version__}"
            ),
            justify="left",
        ).pack(fill="both", anchor="w")

        information_columns: int | None = None

        def layout_information(event: tk.Event[tk.Misc]) -> None:
            nonlocal information_columns
            columns = _about_information_column_count(event.width)
            panel_width = max(240, event.width if columns == 1 else event.width // 2)
            product_label.configure(wraplength=max(220, panel_width - 54))
            if columns == information_columns:
                return
            information_columns = columns
            product.grid_forget()
            software.grid_forget()
            if columns == 1:
                product.grid(row=0, column=0, columnspan=2, sticky="ew")
                software.grid(
                    row=1,
                    column=0,
                    columnspan=2,
                    sticky="ew",
                    pady=(12, 0),
                )
            else:
                product.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
                software.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

        information.bind("<Configure>", layout_information, add="+")

        history = ttk.LabelFrame(
            container, text="更新日志", padding=12, style="Section.TLabelframe"
        )
        history.pack(fill="both", expand=True, pady=(14, 0))
        history.columnconfigure(0, weight=1)
        history.rowconfigure(0, weight=1)
        release_text = tk.Text(
            history,
            wrap="word",
            height=10,
            padx=12,
            pady=8,
            borderwidth=0,
            font=("Microsoft YaHei UI", 10),
            bg="#ffffff",
            fg=_TEXT_PRIMARY,
        )
        release_scroll = ttk.Scrollbar(history, orient="vertical", command=release_text.yview)
        release_text.configure(yscrollcommand=release_scroll.set)
        release_text.grid(row=0, column=0, sticky="nsew")
        release_scroll.grid(row=0, column=1, sticky="ns")
        release_text.tag_configure(
            "version", font=("Microsoft YaHei UI", 10, "bold"), foreground=_ACCENT
        )
        release_text.tag_configure("note", spacing3=8)
        for version, note in RELEASE_NOTES:
            release_text.insert("end", f"v{version}  ", "version")
            release_text.insert("end", note + "\n", "note")
        release_text.configure(state="disabled")

        footer = ttk.Frame(container)
        footer.pack(fill="x", pady=(10, 0))
        footer.columnconfigure(1, weight=1)
        self.personal_update_button = ttk.Button(
            footer,
            text="检查更新",
            command=lambda: self._check_personal_update(manual=True),
            state="normal" if self.personal_update_available else "disabled",
        )
        self.personal_update_button.grid(row=0, column=0, sticky="w")
        ttk.Label(
            footer,
            textvariable=self.personal_update_status,
            foreground=_TEXT_SECONDARY,
        ).grid(row=0, column=1, sticky="w", padx=(10, 10))
        ttk.Button(footer, text="访问 KYINNO 官网", command=self._open_kyinno_website).grid(
            row=0, column=2, sticky="e"
        )
        self.personal_update_progress_bar = ttk.Progressbar(
            footer,
            maximum=100.0,
            variable=self.personal_update_progress,
            mode="determinate",
        )
        self.personal_update_progress_bar.grid(
            row=1,
            column=0,
            columnspan=3,
            sticky="ew",
            pady=(8, 0),
        )
        self.personal_update_progress_bar.grid_remove()

    def _set_personal_update_busy(self, busy: bool) -> None:
        self.personal_update_busy = busy
        button = self.personal_update_button
        if button is not None:
            button.configure(state="disabled" if busy else "normal")

    def _personal_update_blocking_reason(self) -> str | None:
        if self.__dict__.get("processing_control") is not None:
            return "仍有预测、同步或文件任务正在运行"
        busy_attributes = (
            "_af3_server_operation_busy",
            "_af3_server_summary_loading",
            "_af3_detail_download_busy",
            "_boltz_server_operation_busy",
            "_boltz_server_summary_loading",
            "_boltz_detail_download_busy",
            "_boltz_local_operation_busy",
            "_af3_tool_operation_busy",
            "_server_detail_export_busy",
        )
        if any(bool(self.__dict__.get(name, False)) for name in busy_attributes):
            return "仍有预测、同步或文件任务正在运行"
        if bool(self.__dict__.get("_server_detail_export_busy_engines", set())):
            return "仍有预测、同步或文件任务正在运行"
        esmfold2_panel = self.__dict__.get("esmfold2_panel")
        if esmfold2_panel is not None and bool(getattr(esmfold2_panel, "_busy", False)):
            return "仍有预测、同步或文件任务正在运行"
        return None

    def _set_personal_update_progress_visible(self, visible: bool) -> None:
        progress_bar = self.__dict__.get("personal_update_progress_bar")
        if progress_bar is None:
            return
        if visible:
            progress_bar.grid()
        else:
            progress_bar.grid_remove()

    def _reset_personal_update_progress(self) -> None:
        progress = self.__dict__.get("personal_update_progress")
        if progress is not None:
            progress.set(0.0)
        self._set_personal_update_progress_visible(False)

    def _check_personal_update(self, *, manual: bool) -> None:
        if not self.personal_update_available:
            self.personal_update_status.set("此版本不使用个人安装版更新通道")
            return
        if self.personal_update_busy:
            if manual:
                self.personal_update_status.set("更新检查正在进行……")
            return
        self._reset_personal_update_progress()
        self._set_personal_update_busy(True)
        self.personal_update_status.set("正在检查更新……")

        def worker() -> None:
            try:
                release = check_for_personal_update(__version__)
            except Exception as exc:
                self.events.put(("personal_update_error", (manual, str(exc))))
                return
            self.events.put(("personal_update_checked", (manual, release)))

        threading.Thread(target=worker, daemon=True).start()

    def _download_personal_update(self, release: PersonalRelease) -> None:
        self._set_personal_update_busy(True)
        self.personal_update_progress.set(0.0)
        self._set_personal_update_progress_visible(True)
        self.personal_update_status.set(f"正在下载并校验 v{release.version}……")

        def worker() -> None:
            started_at = time.monotonic()

            def report_progress(received: int, total: int) -> None:
                self.events.put(
                    (
                        "personal_update_progress",
                        (received, total, time.monotonic() - started_at),
                    )
                )

            try:
                path = download_personal_installer(
                    release.asset,
                    on_progress=report_progress,
                )
            except Exception as exc:
                self.events.put(("personal_update_error", (True, str(exc))))
                return
            self.events.put(("personal_update_downloaded", (path, release.asset)))

        threading.Thread(target=worker, daemon=True).start()

    def _top_level_window_handle(self) -> int:
        hwnd = int(self.winfo_id())
        if sys.platform == "win32":
            get_parent = ctypes.windll.user32.GetParent  # type: ignore[attr-defined]
            get_parent.argtypes = [ctypes.c_void_p]
            get_parent.restype = ctypes.c_void_p
            parent = get_parent(ctypes.c_void_p(hwnd))
            if parent:
                hwnd = int(parent)
        return hwnd

    def _window_geometry_changed(self, event: tk.Event[tk.Misc]) -> None:
        if event.widget is self:
            # Tk already redraws its children while resizing.  Only invalidate
            # the top-level after the resize burst settles; forcing every native
            # child to erase synchronously causes black frames and long stalls.
            self._schedule_windows_redraw(140)

    def _schedule_windows_redraw(self, delay_ms: int = 30) -> None:
        if self._windows_redraw_after_id is not None:
            try:
                self.after_cancel(self._windows_redraw_after_id)
            except tk.TclError:
                pass
        self._windows_redraw_after_id = self.after(
            max(0, delay_ms), self._force_windows_redraw
        )

    def _force_windows_redraw(self) -> None:
        self._windows_redraw_after_id = None
        if sys.platform != "win32" or not self.winfo_exists():
            return
        try:
            redraw_window = ctypes.windll.user32.RedrawWindow  # type: ignore[attr-defined]
            redraw_window.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            redraw_window.restype = ctypes.c_bool
            redraw_window(
                ctypes.c_void_p(self._top_level_window_handle()),
                None,
                None,
                (
                    _WINDOWS_RDW_INVALIDATE
                    | _WINDOWS_RDW_ERASE
                    | _WINDOWS_RDW_ALLCHILDREN
                    | _WINDOWS_RDW_UPDATENOW
                ),
            )
        except (AttributeError, OSError, tk.TclError, ValueError):
            pass

    def _apply_windows_rounded_corners(self) -> None:
        """Ask Windows 11 to use its standard rounded top-level window corners."""

        if sys.platform != "win32":
            return
        try:
            hwnd = self._top_level_window_handle()
            preference = ctypes.c_int(2)  # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(  # type: ignore[attr-defined]
                hwnd,
                33,  # DWMWA_WINDOW_CORNER_PREFERENCE
                ctypes.byref(preference),
                ctypes.sizeof(preference),
            )
        except (AttributeError, OSError, tk.TclError):
            pass

    @property
    def _application_settings_path(self) -> Path:
        return self.project_root / "workspace" / "settings" / "application_settings.json"

    def _create_server_project_tree(
        self,
        parent: ttk.Frame,
        *,
        on_select: Callable[[tk.Event[tk.Misc] | None], None],
        checked_ids: set[str],
        height: int = 10,
    ) -> ttk.Treeview:
        """Create the shared AlphaFold/Boltz-2 server-project table."""

        columns = (
            "checked",
            "status",
            "name",
            "progress",
            "elapsed",
            "storage",
            "submitted",
            "modified",
            "models",
            "input",
        )
        tree = ttk.Treeview(
            parent,
            columns=columns,
            show="headings",
            height=height,
            selectmode="extended",
            style="ServerJobs.Treeview",
        )
        for column, heading, width, anchor in (
            ("checked", "选择", 52, "center"),
            ("status", "状态", 82, "center"),
            ("name", "任务名称", 220, "w"),
            ("progress", "进度", 70, "center"),
            ("elapsed", "总时长", 88, "center"),
            ("storage", "存储占用", 86, "center"),
            ("submitted", "提交时间", 145, "center"),
            ("modified", "更新时间", 145, "center"),
            ("models", "模型数", 64, "center"),
            ("input", "输入文件", 180, "w"),
        ):
            tree.heading(column, text=heading)
            tree.column(  # type: ignore[call-overload]
                column,
                width=width,
                minwidth=42 if column == "checked" else 60,
                anchor=anchor,
                stretch=column in {"name", "input"},
            )
        vertical = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        tree.bind("<<TreeviewSelect>>", on_select)
        tree.bind(
            "<Button-1>",
            lambda event: self._toggle_server_project_check(
                tree, checked_ids, event, on_select
            ),
            add="+",
        )
        tree.bind("<Double-1>", on_select)
        return tree

    @staticmethod
    def _server_project_values(
        project: ServerProject | BoltzRemoteJob,
        *,
        checked: bool = False,
    ) -> tuple[object, ...]:
        labels = {
            "completed": "已完成",
            "running": "运行中",
            "submitted": "已提交",
            "queued": "排队中",
            "pending": "等待中",
            "failed": "失败",
            "cancelled": "已停止",
            "unknown": "待确认",
            "orphaned": "遗留任务",
        }
        submitted = format_server_timestamp(project.submitted_at)
        modified = format_server_timestamp(project.modified_at)
        elapsed = server_project_elapsed_seconds(project)
        progress = (
            f"{project.progress_percent}%"
            if project.progress_percent is not None
            else ("100%" if project.status == "completed" else "—")
        )
        return (
            "☑" if checked else "☐",
            labels.get(project.status, project.status),
            project.job_id,
            progress,
            format_elapsed_time(elapsed) if elapsed is not None else "—",
            format_storage_size(project.size_bytes),
            submitted,
            modified,
            project.model_count if project.model_count else "—",
            project.input_name or "—",
        )

    @staticmethod
    def _toggle_server_project_check(
        tree: ttk.Treeview,
        checked_ids: set[str],
        event: tk.Event[tk.Misc],
        on_select: Callable[[tk.Event[tk.Misc] | None], None],
    ) -> str | None:
        """Toggle only the square column while preserving ordinary row selection."""

        if tree.identify_region(event.x, event.y) != "cell":
            return None
        if tree.identify_column(event.x) != "#1":
            return None
        row_id = tree.identify_row(event.y)
        if not row_id:
            return "break"
        if row_id in checked_ids:
            checked_ids.remove(row_id)
            tree.set(row_id, "checked", "☐")
            tree.selection_remove(row_id)
        else:
            checked_ids.add(row_id)
            tree.set(row_id, "checked", "☑")
            tree.selection_add(row_id)
            tree.focus(row_id)
        on_select(None)
        return "break"

    def _build_alphafold_tab(self, tab: ttk.Frame) -> None:
        """Build the AlphaFold server workspace and shared project center."""

        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["alphafold"] = canvas
        self.af3_server_main_page = ttk.Frame(content)
        self.af3_server_main_page.pack(fill="both", expand=True)
        self.af3_server_details_page = ttk.Frame(content)
        self._af3_server_details_active = False
        self._af3_detail_search_binding_added = False
        self._af3_server_summary_gate = LatestRequestGate()
        self.af3_server_detail_page_number = 1
        self.af3_server_detail_page_size = 100
        self.af3_server_detail_rows: list[dict[str, Any]] = []
        self._af3_detail_download_busy = False
        tab = self.af3_server_main_page

        preferences = self.application_settings
        try:
            af3_port = int(preferences.af3_ssh_port) if preferences.af3_ssh_port else 0
        except ValueError:
            af3_port = 0
        profile = Af3ServerProfile(
            host=preferences.af3_host,
            port=af3_port,
            username=preferences.af3_username,
            authentication=(
                "password"
                if preferences.af3_authentication == "password"
                else "ssh_key"
            ),
            private_key_path=preferences.af3_private_key_path,
            remote_workspace=preferences.af3_remote_workspace,
            directory_layout=preferences.af3_directory_layout,
            target_slug=preferences.af3_target_slug,
            scheduler=("slurm" if preferences.af3_scheduler == "slurm" else "direct"),
            launcher_command=preferences.af3_launcher_command,
        )
        self.af3_server_host = tk.StringVar(value=profile.host)
        self.af3_server_port = tk.StringVar(
            value=_configured_server_port_text(preferences.af3_ssh_port)
        )
        self.af3_server_username = tk.StringVar(value=profile.username)
        self.af3_server_authentication = tk.StringVar(value=profile.authentication)
        self.af3_server_private_key = tk.StringVar(value=profile.private_key_path)
        self.af3_server_password = tk.StringVar()
        self.af3_server_workspace = tk.StringVar(value=profile.remote_workspace)
        self.af3_server_scheduler = tk.StringVar(value=profile.scheduler)
        self.af3_server_launcher = tk.StringVar(value=profile.launcher_command)
        self.af3_server_status = tk.StringVar()
        self.af3_direct_task_name = tk.StringVar()
        self.af3_direct_input_destination = tk.StringVar()
        self.af3_direct_task_name.trace_add(
            "write",
            self._refresh_af3_direct_input_destination,
        )
        self._refresh_af3_direct_input_destination()
        self.af3_batch_source = tk.StringVar()
        self.af3_paired_batch_source = self.af3_batch_source
        self.af3_job_output = tk.StringVar(value=preferences.af3_local_job_dir)
        self.af3_existing_json_source = tk.StringVar(value=preferences.af3_json_input_path)
        self.af3_use_structure_template = tk.BooleanVar(value=True)
        self.af3_run_mode = tk.StringVar(value=AF3_RUN_MODE_FULL_LABEL)
        self.af3_shard_size = tk.StringVar(value="25")
        self.af3_msa_reuse_mode = tk.StringVar(
            value=af3_msa_reuse_mode_label(preferences.af3_msa_reuse_mode)
        )
        self.af3_remember_msa = tk.BooleanVar(value=True)
        self.af3_scoring_profile = tk.StringVar(
            value=AF3_SCORING_PROFILE_LABELS[
                normalize_af3_scoring_profile(preferences.af3_scoring_profile)
            ]
        )
        self.af3_job_status = tk.StringVar()
        self.af3_entity_editors: list[dict[str, Any]] = []
        self.af3_server_session: ParamikoBoltzSession | None = None
        self.af3_server_service: Af3RemoteService | None = None
        self.af3_server_projects: list[Af3RemoteJob] = []
        self.af3_server_visible_projects: list[Af3RemoteJob] = []
        self.af3_server_current_job: Af3RemoteJob | None = None
        self.af3_server_project_search = tk.StringVar()
        self.af3_server_project_filter = tk.StringVar(value="all")
        self.af3_server_project_page_size = tk.StringVar(value="10")
        self.af3_server_project_page_text = tk.StringVar(value="0 个任务")
        self.af3_server_project_storage_text = tk.StringVar(value="任务占用：0 B")
        self.af3_server_runtime_status = tk.StringVar(value="所选任务总时长：未选择任务")
        self.af3_server_download_dir = tk.StringVar(value=preferences.af3_download_dir)
        self.af3_server_download_destination = tk.StringVar()
        self._refresh_af3_server_download_destination()
        self.af3_server_include_logs = tk.BooleanVar(value=False)
        result_mode = (
            preferences.af3_result_mode
            if preferences.af3_result_mode in AF3_RESULT_MODE_ORDER
            else "balanced"
        )
        self.af3_server_result_mode = tk.StringVar(value=result_mode)
        self.af3_server_result_mode_display = tk.StringVar()
        self.af3_server_compact_after_download = tk.BooleanVar(
            value=preferences.af3_compact_after_download
        )
        self.af3_server_project_page = 1
        self.af3_server_checked_job_ids: set[str] = set()
        self.af3_server_mark_store = RankedResultMarkStore(
            self.project_root / "workspace" / "settings" / "af3_result_marks.json"
        )
        self._af3_server_sync_in_progress = False
        self._af3_server_operation_busy = False
        self._af3_server_summary_loading = False

        connection = ttk.LabelFrame(
            tab, text="服务器登录", padding=16, style="Section.TLabelframe"
        )
        connection.pack(fill="x", pady=14)
        connection.columnconfigure(1, weight=1)
        ttk.Label(connection, text="服务器地址").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(connection, textvariable=self.af3_server_host, width=30).grid(
            row=0, column=1, sticky="ew", padx=(8, 0), pady=5
        )
        ttk.Label(connection, text="SSH 端口").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Spinbox(
            connection,
            from_=1,
            to=65535,
            width=8,
            textvariable=self.af3_server_port,
        ).grid(row=1, column=1, sticky="w", padx=(8, 0), pady=5)
        ttk.Label(connection, text="用户名").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(connection, textvariable=self.af3_server_username).grid(
            row=2, column=1, sticky="ew", padx=(8, 0), pady=5
        )
        ttk.Label(connection, text="调度方式").grid(row=3, column=0, sticky="w", pady=5)
        scheduler_frame = ttk.Frame(connection)
        scheduler_frame.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=5)
        ttk.Radiobutton(
            scheduler_frame, text="直接运行", variable=self.af3_server_scheduler, value="direct"
        ).pack(side="left")
        ttk.Radiobutton(
            scheduler_frame, text="Slurm", variable=self.af3_server_scheduler, value="slurm"
        ).pack(side="left", padx=(12, 0))

        ttk.Label(connection, text="认证方式").grid(row=4, column=0, sticky="w", pady=5)
        auth_frame = ttk.Frame(connection)
        auth_frame.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=5)
        ttk.Radiobutton(
            auth_frame,
            text="SSH 私钥",
            variable=self.af3_server_authentication,
            value="ssh_key",
            command=self._af3_authentication_changed,
        ).pack(side="left")
        ttk.Radiobutton(
            auth_frame,
            text="密码",
            variable=self.af3_server_authentication,
            value="password",
            command=self._af3_authentication_changed,
        ).pack(side="left", padx=(12, 0))
        ttk.Label(connection, text="远程工作目录").grid(row=5, column=0, sticky="w", pady=5)
        ttk.Entry(connection, textvariable=self.af3_server_workspace).grid(
            row=5, column=1, sticky="ew", padx=(8, 0), pady=5
        )

        ttk.Label(connection, text="私钥文件").grid(row=6, column=0, sticky="w", pady=5)
        key_frame = ttk.Frame(connection)
        key_frame.grid(row=6, column=1, sticky="ew", padx=(8, 0), pady=5)
        key_frame.columnconfigure(0, weight=1)
        self.af3_key_entry = ttk.Entry(key_frame, textvariable=self.af3_server_private_key)
        self.af3_key_entry.grid(row=0, column=0, sticky="ew")
        self.af3_key_button = ttk.Button(
            key_frame, text="选择…", command=self._choose_af3_private_key
        )
        self.af3_key_button.grid(row=0, column=1, padx=(8, 0))
        ttk.Label(connection, text="密码").grid(row=7, column=0, sticky="w", pady=5)
        self.af3_password_entry = ttk.Entry(
            connection, textvariable=self.af3_server_password, show="●"
        )
        self.af3_password_entry.grid(row=7, column=1, sticky="ew", padx=(8, 0), pady=5)

        ttk.Label(connection, text="提交脚本").grid(row=8, column=0, sticky="w", pady=5)
        ttk.Entry(connection, textvariable=self.af3_server_launcher).grid(
            row=8, column=1, sticky="ew", padx=(8, 0), pady=5
        )
        connection_actions = ttk.Frame(connection)
        connection_actions.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(9, 0))
        ttk.Button(
            connection_actions, text="保存登录资料", command=self._save_af3_server_profile
        ).pack(side="left")
        self.af3_login_button = ttk.Button(
            connection_actions,
            text="登录",
            command=self._login_af3_server,
        )
        self.af3_login_button.pack(side="left", padx=(8, 0))
        self.af3_logout_button = ttk.Button(
            connection_actions,
            text="退出登录",
            command=self._logout_af3_server,
            state="disabled",
        )
        self.af3_logout_button.pack(side="left", padx=(8, 0))
        ttk.Label(
            connection,
            textvariable=self.af3_server_status,
            foreground=_TEXT_SECONDARY,
            wraplength=620,
            justify="left",
        ).grid(row=10, column=0, columnspan=2, sticky="w", pady=(8, 0))

        projects = ttk.LabelFrame(
            tab, text="服务器任务", padding=14, style="Section.TLabelframe"
        )
        projects.pack(fill="both", expand=True)
        project_toolbar = ttk.Frame(projects)
        project_toolbar.pack(fill="x")
        ttk.Label(project_toolbar, text="搜索任务").pack(side="left")
        project_search = ttk.Entry(
            project_toolbar,
            textvariable=self.af3_server_project_search,
            width=34,
        )
        project_search.pack(side="left", fill="x", expand=True, padx=(8, 0))
        project_search.bind("<KeyRelease>", self._filter_af3_server_projects)
        project_refresh = ttk.Frame(projects)
        project_refresh.pack(fill="x", pady=(8, 0))
        self.af3_server_sync_button = ttk.Button(
            project_refresh,
            text="同步",
            command=self._sync_af3_server_projects,
            state="disabled",
        )
        self.af3_server_sync_button.pack(side="left")
        status_controls = ttk.Frame(projects)
        status_controls.pack(fill="x", pady=(8, 0))
        for label, value in (
            ("全部", "all"),
            ("已完成", "completed"),
            ("运行中", "active"),
            ("失败", "failed"),
            ("已停止", "cancelled"),
        ):
            ttk.Radiobutton(
                status_controls,
                text=label,
                variable=self.af3_server_project_filter,
                value=value,
                command=self._reset_af3_server_project_page,
            ).pack(side="left", padx=(0, 8))
        project_actions = ttk.Frame(projects)
        project_actions.pack(fill="x", pady=(8, 0))
        self.af3_server_delete_button = ttk.Button(
            project_actions,
            text="删除任务",
            command=self._delete_af3_server_job,
            state="disabled",
        )
        self.af3_server_delete_button.pack(side="left")
        self.af3_server_cancel_button = ttk.Button(
            project_actions,
            text="停止任务",
            command=self._cancel_af3_server_job,
            state="disabled",
        )
        self.af3_server_cancel_button.pack(side="left", padx=(8, 0))
        self.af3_server_retry_button = ttk.Button(
            project_actions,
            text="重试任务",
            command=self._retry_af3_server_job,
            state="disabled",
        )
        self.af3_server_retry_button.pack(side="left", padx=(8, 0))
        self.af3_server_download_button = ttk.Button(
            project_actions,
            text="下载结果",
            command=self._download_af3_server_job,
            state="disabled",
        )
        self.af3_server_download_button.pack(side="left", padx=(8, 0))
        self.af3_server_details_button = ttk.Button(
            project_actions,
            text="详情",
            command=self._open_af3_server_project_details,
            state="disabled",
        )
        self.af3_server_details_button.pack(side="left", padx=(8, 0))
        project_scoring = ttk.Frame(projects)
        project_scoring.pack(fill="x", pady=(8, 0))
        ttk.Label(project_scoring, text="评分").pack(side="left")
        project_scoring_profile_picker = ttk.Combobox(
            project_scoring,
            textvariable=self.af3_scoring_profile,
            values=tuple(
                AF3_SCORING_PROFILE_LABELS[profile_id]
                for profile_id in AF3_SCORING_PROFILE_ORDER
            ),
            state="readonly",
            width=24,
        )
        project_scoring_profile_picker.pack(side="left", padx=(6, 0))
        project_scoring_profile_picker.bind(
            "<<ComboboxSelected>>",
            self._persist_af3_scoring_profile_selection,
            add="+",
        )
        ttk.Checkbutton(
            project_scoring,
            text="下载日志",
            variable=self.af3_server_include_logs,
            command=self._refresh_af3_result_mode_options,
        ).pack(side="left", padx=(12, 0))

        retention = ttk.Frame(projects)
        retention.pack(fill="x", pady=(8, 0))
        ttk.Label(retention, text="下载内容").pack(side="left")
        self.af3_server_result_mode_picker = ttk.Combobox(
            retention,
            textvariable=self.af3_server_result_mode_display,
            state="readonly",
            width=34,
        )
        self.af3_server_result_mode_picker.pack(side="left", padx=(8, 14))
        self.af3_server_result_mode_picker.bind(
            "<<ComboboxSelected>>", self._select_af3_result_mode
        )
        self._refresh_af3_result_mode_options()
        ttk.Checkbutton(
            retention,
            text="下载后清理服务器",
            variable=self.af3_server_compact_after_download,
        ).pack(side="left")
        download_destination = ttk.Frame(projects)
        download_destination.pack(fill="x", pady=(8, 0))
        ttk.Label(download_destination, text="下载目录").pack(side="left")
        ttk.Entry(
            download_destination,
            textvariable=self.af3_server_download_destination,
            state="readonly",
        ).pack(side="left", fill="x", expand=True, padx=(8, 0))
        ttk.Button(
            download_destination,
            text="打开文件夹",
            command=lambda: self._open_workspace_destination(
                self.af3_server_download_destination
            ),
        ).pack(side="left", padx=(8, 0))

        project_table = ttk.Frame(projects)
        project_table.pack(fill="both", expand=True, pady=(10, 0))
        self.af3_server_project_tree = self._create_server_project_tree(
            project_table,
            on_select=self._select_af3_server_project,
            checked_ids=self.af3_server_checked_job_ids,
            height=8,
        )
        self.af3_server_project_tree.bind(
            "<Double-1>",
            self._open_af3_server_project_details,
        )
        project_footer = ttk.Frame(projects)
        project_footer.pack(fill="x", pady=(10, 0))
        ttk.Label(
            project_footer,
            textvariable=self.af3_server_project_storage_text,
            foreground=_TEXT_SECONDARY,
        ).pack(side="left")
        ttk.Label(
            project_footer,
            textvariable=self.af3_server_runtime_status,
            foreground=_TEXT_SECONDARY,
        ).pack(side="left", padx=(18, 0))
        pagination = ttk.Frame(projects)
        pagination.pack(fill="x", pady=(6, 0))
        ttk.Label(
            pagination,
            textvariable=self.af3_server_project_page_text,
        ).pack(side="right", padx=(12, 0))
        self.af3_server_next_page_button = ttk.Button(
            pagination,
            text="下一页",
            command=lambda: self._change_af3_server_project_page(1),
            state="disabled",
        )
        self.af3_server_next_page_button.pack(side="right", padx=(8, 0))
        self.af3_server_previous_page_button = ttk.Button(
            pagination,
            text="上一页",
            command=lambda: self._change_af3_server_project_page(-1),
            state="disabled",
        )
        self.af3_server_previous_page_button.pack(side="right")
        ttk.Combobox(
            pagination,
            textvariable=self.af3_server_project_page_size,
            values=("10", "20", "50"),
            state="readonly",
            width=5,
        ).pack(side="right", padx=(8, 4))
        ttk.Label(pagination, text="每页").pack(side="right")
        self.af3_server_project_page_size.trace_add(
            "write", lambda *_args: self._reset_af3_server_project_page()
        )
        self.af3_server_progress = ttk.Progressbar(projects, mode="indeterminate")
        self.af3_server_progress.pack(fill="x", pady=(8, 0))

        jobs = ttk.LabelFrame(
            tab, text="任务提交", padding=16, style="Section.TLabelframe"
        )
        jobs.pack(fill="x", pady=(14, 0))
        jobs.columnconfigure(0, weight=1)

        task_frame = ttk.Frame(jobs)
        task_frame.grid(row=1, column=0, sticky="ew", pady=(12, 6))
        task_frame.columnconfigure(1, weight=1)
        ttk.Label(task_frame, text="任务名称").grid(row=0, column=0, sticky="w")
        ttk.Entry(task_frame, textvariable=self.af3_direct_task_name).grid(
            row=0, column=1, sticky="ew", padx=(10, 0)
        )
        ttk.Label(task_frame, text="任务目录").grid(
            row=1, column=0, sticky="w", pady=(8, 0)
        )
        destination_row = ttk.Frame(task_frame)
        destination_row.grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(8, 0))
        destination_row.columnconfigure(0, weight=1)
        ttk.Entry(
            destination_row,
            textvariable=self.af3_direct_input_destination,
            state="readonly",
        ).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            destination_row,
            text="打开文件夹",
            command=lambda: self._open_workspace_destination(
                self.af3_direct_input_destination
            ),
        ).grid(row=0, column=1, padx=(8, 0))

        entity_toolbar = ttk.Frame(jobs)
        entity_toolbar.grid(row=2, column=0, sticky="ew", pady=(6, 4))
        ttk.Label(entity_toolbar, text="任务实体", font=("Microsoft YaHei UI", 10, "bold")).pack(
            side="left"
        )
        ttk.Button(
            entity_toolbar,
            text="＋ 添加实体",
            command=self._add_af3_entity_editor,
        ).pack(side="right")
        self.af3_entities_container = PredictionEntityList(
            jobs,
            allowed_types=("Protein", "DNA", "RNA", "Ligand", "Ion"),
        )
        self.af3_entities_container.grid(row=3, column=0, sticky="ew")
        self.af3_entity_editors = self.af3_entities_container.editors

        settings = ttk.LabelFrame(jobs, text="预测参数", padding=(10, 8))
        settings.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        settings.columnconfigure(1, weight=1)
        ttk.Label(settings, text="起始种子").grid(row=0, column=0, sticky="w")
        seed_frame = ttk.Frame(settings)
        seed_frame.grid(row=0, column=1, sticky="ew", padx=(10, 0))
        ttk.Spinbox(
            seed_frame,
            from_=0,
            to=2**31 - 1,
            textvariable=self.af3_first_seed,
            width=10,
        ).pack(side="left")
        ttk.Label(seed_frame, text="种子数").pack(side="left", padx=(14, 6))
        ttk.Spinbox(
            seed_frame,
            from_=1,
            to=100,
            textvariable=self.af3_seed_count,
            width=6,
        ).pack(side="left")
        ttk.Checkbutton(
            seed_frame, text="使用结构模板", variable=self.af3_use_structure_template
        ).pack(side="left", padx=(14, 0))
        ttk.Label(settings, text="运行阶段").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Combobox(
            settings,
            textvariable=self.af3_run_mode,
            values=tuple(AF3_RUN_MODE_LABELS),
            state="readonly",
            width=24,
        ).grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(8, 0))
        sample_frame = ttk.Frame(settings)
        sample_frame.grid(row=2, column=1, sticky="w", padx=(10, 0), pady=(8, 0))
        ttk.Label(settings, text="采样设置").grid(
            row=2, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Label(sample_frame, text="扩散样本").pack(side="left")
        ttk.Spinbox(
            sample_frame,
            from_=1,
            to=999,
            textvariable=self.af3_num_diffusion_samples,
            width=6,
        ).pack(side="left", padx=(8, 14))
        ttk.Label(sample_frame, text="循环次数").pack(side="left")
        ttk.Spinbox(
            sample_frame,
            from_=1,
            to=999,
            textvariable=self.af3_num_recycles,
            width=6,
        ).pack(side="left", padx=(8, 0))
        ttk.Label(settings, text="模板截止日期").grid(
            row=3, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Combobox(
            settings,
            textvariable=self.af3_max_template_date,
            values=("2021-09-30", "2022-09-28"),
            width=16,
        ).grid(
            row=3, column=1, sticky="w", padx=(10, 0), pady=(8, 0)
        )
        ttk.Label(settings, text="每片任务数").grid(
            row=4, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Spinbox(
            settings,
            from_=1,
            to=25,
            textvariable=self.af3_shard_size,
            width=8,
        ).grid(row=4, column=1, sticky="w", padx=(10, 0), pady=(8, 0))
        ttk.Label(settings, text="MSA 复用").grid(
            row=5, column=0, sticky="w", pady=(8, 0)
        )
        msa_reuse_mode_picker = ttk.Combobox(
            settings,
            textvariable=self.af3_msa_reuse_mode,
            values=tuple(AF3_MSA_REUSE_MODE_LABELS),
            state="readonly",
            width=28,
        )
        msa_reuse_mode_picker.grid(
            row=5, column=1, sticky="ew", padx=(10, 0), pady=(8, 0)
        )
        msa_reuse_mode_picker.bind(
            "<<ComboboxSelected>>",
            self._persist_af3_msa_reuse_mode_selection,
            add="+",
        )
        ttk.Checkbutton(
            settings,
            text="记住新 MSA",
            variable=self.af3_remember_msa,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(settings, text="结果评分").grid(
            row=7, column=0, sticky="w", pady=(8, 0)
        )
        scoring_profile_picker = ttk.Combobox(
            settings,
            textvariable=self.af3_scoring_profile,
            values=tuple(
                AF3_SCORING_PROFILE_LABELS[profile_id]
                for profile_id in AF3_SCORING_PROFILE_ORDER
            ),
            state="readonly",
            width=28,
        )
        scoring_profile_picker.grid(
            row=7, column=1, sticky="ew", padx=(10, 0), pady=(8, 0)
        )
        scoring_profile_picker.bind(
            "<<ComboboxSelected>>",
            self._persist_af3_scoring_profile_selection,
            add="+",
        )
        job_actions = ttk.Frame(jobs)
        job_actions.grid(row=6, column=0, sticky="ew", pady=(12, 0))
        self.af3_submit_button = ttk.Button(
            job_actions,
            text="提交单条任务",
            state="disabled",
            command=self._submit_direct_af3_prediction,
        )
        self.af3_submit_button.pack(side="left")

        paired_batch = ttk.LabelFrame(jobs, text="批量任务", padding=12)
        paired_batch.grid(row=7, column=0, sticky="ew", pady=(16, 0))
        paired_batch.columnconfigure(0, weight=1)
        ttk.Entry(paired_batch, textvariable=self.af3_paired_batch_source).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(
            paired_batch,
            text="选择表格…",
            command=self._choose_af3_paired_batch_source,
        ).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(
            paired_batch,
            text="下载横向模板…",
            command=self._save_af3_paired_batch_template,
        ).grid(row=0, column=2, padx=(8, 0))
        self.af3_paired_batch_submit_button = ttk.Button(
            paired_batch,
            text="生成并提交",
            state="disabled",
            command=self._submit_af3_paired_batch,
        )
        self.af3_paired_batch_submit_button.grid(row=1, column=0, sticky="w", pady=(10, 0))

        ttk.Separator(jobs, orient="horizontal").grid(
            row=8, column=0, sticky="ew", pady=(16, 12)
        )
        existing = ttk.LabelFrame(jobs, text="提交已有 JSON", padding=12)
        existing.grid(row=9, column=0, sticky="ew")
        existing.columnconfigure(0, weight=1)
        ttk.Entry(existing, textvariable=self.af3_existing_json_source).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(existing, text="选择 JSON…", command=self._choose_af3_existing_json_file).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(existing, text="选择文件夹…", command=self._choose_af3_existing_json_folder).grid(
            row=0, column=2, padx=(8, 0)
        )
        self.af3_existing_submit_button = ttk.Button(
            existing,
            text="提交已有 JSON",
            state="disabled",
            command=self._submit_existing_af3_json,
        )
        self.af3_existing_submit_button.grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Label(
            jobs,
            textvariable=self.af3_job_status,
            foreground=_TEXT_SECONDARY,
            wraplength=680,
            justify="left",
        ).grid(row=10, column=0, sticky="w", pady=(8, 0))

        # Build order is kept local for readability; repacking places projects after submission.
        projects.pack_forget()
        projects.pack(fill="both", expand=True, pady=(14, 0))
        self._af3_authentication_changed()
        self._refresh_af3_server_readiness()
        self._set_af3_server_busy(False)

    def _add_af3_entity_editor(self, entity_type: str = "Protein") -> None:
        self.af3_entities_container.add_entity(entity_type)

    def _remove_af3_entity_editor(self, editor: dict[str, Any]) -> None:
        if len(self.af3_entity_editors) <= 1:
            messagebox.showinfo("至少一个实体", "AlphaFold 任务至少需要保留一个实体。", parent=self)
            return
        self.af3_entities_container.remove_entity(editor)

    def _relayout_af3_entity_editors(self) -> None:
        self.af3_entities_container._relayout()

    def _current_af3_direct_entities(self) -> list[Af3ServerEntity]:
        return [
            Af3ServerEntity(
                entity.entity_type,  # type: ignore[arg-type]
                entity.value,
                count=entity.copies,
                use_template=entity.use_template,
            )
            for entity in self.af3_entities_container.entities(
                use_template=self.af3_use_structure_template.get()
            )
        ]

    def _choose_af3_paired_batch_source(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择 AlphaFold 3 横向批量预测表",
            filetypes=[
                ("批量预测表", "*.csv *.tsv *.xlsx *.xlsm"),
                ("所有文件", "*.*"),
            ],
        )
        if chosen:
            self.af3_paired_batch_source.set(chosen)

    def _save_af3_paired_batch_template(self) -> None:
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="保存三模型通用横向批量预测表模板",
            defaultextension=".csv",
            initialfile="prediction_tasks_horizontal_template.csv",
            filetypes=[
                ("CSV（Excel可直接打开）", "*.csv"),
                ("Excel 工作簿", "*.xlsx"),
            ],
        )
        if not chosen:
            return
        try:
            path = write_prediction_batch_template(Path(chosen))
        except Exception as exc:
            messagebox.showerror("模板生成失败", str(exc), parent=self)
            return
        self.af3_paired_batch_source.set(str(path))
        self.af3_job_status.set(f"批量模板已保存：{path}")

    def _submit_af3_paired_batch(self) -> None:
        if self.af3_server_service is None:
            messagebox.showerror("尚未登录", "请先登录AlphaFold服务器。", parent=self)
            return
        source = Path(self.af3_paired_batch_source.get().strip()).expanduser()
        batch_name = self.af3_direct_task_name.get().strip() or "af3_batch"
        safe_task_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", batch_name).strip("_.-") or "af3_batch"
        audit_dir = self._research_workspace_paths().new_task_input_parent(
            batch_name,
            engine="af3",
        ) / (
            f"{safe_task_name}_{datetime.now():%Y%m%d_%H%M%S}"
        )
        try:
            tasks = read_prediction_batch(source, engine="alphafold3")
            input_path = write_af3_prediction_batch(
                audit_dir,
                tasks=tasks,
                model_seeds=tuple(self._current_af3_model_seeds()),
            )
        except Exception as exc:
            messagebox.showerror("AF3批量任务准备失败", str(exc), parent=self)
            return
        paths = sorted(input_path.glob("*.json"))
        job_names = [
            str(json.loads(path.read_text(encoding="utf-8"))[0]["name"])
            for path in paths
        ]
        self.af3_job_status.set(f"已生成 {len(paths)} 个 AlphaFold 3 任务。")
        self._submit_af3_json_paths(paths, job_names=job_names)

    def _choose_af3_existing_json_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择已有 AlphaFold JSON",
            filetypes=[("AlphaFold JSON", "*.json"), ("所有文件", "*.*")],
        )
        if chosen:
            self.af3_existing_json_source.set(chosen)

    def _choose_af3_existing_json_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择包含 AlphaFold JSON 的文件夹")
        if chosen:
            self.af3_existing_json_source.set(chosen)

    def _current_af3_server_profile(self) -> Af3ServerProfile:
        try:
            port = int(self.af3_server_port.get().strip())
        except ValueError:
            port = 0
        authentication = self.af3_server_authentication.get()
        scheduler = self.af3_server_scheduler.get()
        return Af3ServerProfile(
            host=self.af3_server_host.get(),
            port=port,
            username=self.af3_server_username.get(),
            authentication="password" if authentication == "password" else "ssh_key",
            private_key_path=self.af3_server_private_key.get(),
            password=self.af3_server_password.get(),
            remote_workspace=self.af3_server_workspace.get(),
            directory_layout=self.af3_directory_layout.get(),
            target_slug=self.af3_target_slug.get(),
            scheduler="slurm" if scheduler == "slurm" else "direct",
            launcher_command=self.af3_server_launcher.get(),
        )

    def _refresh_af3_server_readiness(self) -> None:
        self.af3_server_status.set("")

    def _af3_authentication_changed(self) -> None:
        using_key = self.af3_server_authentication.get() == "ssh_key"
        self.af3_key_entry.configure(state="normal" if using_key else "disabled")
        self.af3_key_button.configure(state="normal" if using_key else "disabled")
        self.af3_password_entry.configure(state="disabled" if using_key else "normal")
        self._refresh_af3_server_readiness()

    def _choose_af3_private_key(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择 SSH 私钥文件",
            filetypes=[("SSH 私钥", "*.pem *.key id_*"), ("所有文件", "*.*")],
        )
        if chosen:
            self.af3_server_private_key.set(chosen)
            self._refresh_af3_server_readiness()

    def _save_af3_server_profile(self) -> None:
        try:
            path = self._persist_application_settings()
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存服务器资料", str(exc), parent=self)
            return
        self._refresh_af3_server_readiness()
        self.af3_job_status.set(f"服务器资料已保存：{path.name}")
        self.application_settings_status.set(f"已保存：{path}")

    def _show_af3_login_not_ready(self) -> None:
        messagebox.showinfo(
            "等待服务器部署",
            "AF3 服务器尚未配置。",
            parent=self,
        )

    def _af3_connection_profile(self) -> BoltzServerProfile:
        profile = self._current_af3_server_profile()
        return BoltzServerProfile(
            host=profile.host,
            port=profile.port,
            username=profile.username,
            authentication=profile.authentication,
            private_key_path=profile.private_key_path,
            password=profile.password,
            remote_workspace=profile.remote_workspace,
            scheduler=profile.scheduler,
        )

    def _set_af3_server_busy(self, busy: bool) -> None:
        self._af3_server_operation_busy = busy
        self._refresh_af3_server_controls()

    def _set_af3_server_summary_loading(self, loading: bool) -> None:
        if getattr(self, "_af3_server_summary_loading", False) == loading:
            return
        self._af3_server_summary_loading = loading
        self._refresh_af3_server_controls()

    def _refresh_af3_server_controls(self) -> None:
        busy = self._af3_server_operation_busy or self._af3_server_summary_loading
        if busy:
            self.af3_server_progress.stop()
            self.af3_server_progress.configure(mode="indeterminate", maximum=100, value=0)
            self.af3_server_progress.start(12)
        else:
            self.af3_server_progress.stop()
            self.af3_server_progress.configure(mode="indeterminate", maximum=100, value=0)
        connected = self.af3_server_service is not None
        action_jobs = self._selected_af3_server_jobs()
        self.af3_login_button.configure(state="disabled" if busy or connected else "normal")
        self.af3_logout_button.configure(state="normal" if connected and not busy else "disabled")
        self.af3_server_sync_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.af3_submit_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.af3_paired_batch_submit_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.af3_existing_submit_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.af3_server_download_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and any(job.status == "completed" for job in action_jobs)
                else "disabled"
            )
        )
        self.af3_server_details_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and self.af3_server_current_job is not None
                and self.af3_server_current_job.status == "completed"
                else "disabled"
            )
        )
        self.af3_server_cancel_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and any(
                    job.status in {"submitted", "queued", "pending", "running"}
                    for job in action_jobs
                )
                else "disabled"
            )
        )
        self.af3_server_retry_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and any(job.status == "failed" for job in action_jobs)
                else "disabled"
            )
        )
        self.af3_server_delete_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and bool(action_jobs)
                and all(
                    job.status not in {"submitted", "queued", "pending", "running"}
                    for job in action_jobs
                )
                else "disabled"
            )
        )

    def _login_af3_server(self) -> None:
        profile = self._current_af3_server_profile()
        readiness = profile_readiness_message(profile)
        if readiness:
            messagebox.showerror("服务器资料不完整", readiness, parent=self)
            return
        self._set_af3_server_busy(True)
        self.af3_server_status.set("正在通过 SSH 登录 AlphaFold 服务器……")
        connection_profile = self._af3_connection_profile()

        def work() -> None:
            try:
                session = ParamikoBoltzSession.connect(
                    connection_profile,
                    known_hosts_path=self.project_root
                    / "workspace"
                    / "settings"
                    / "ssh_known_hosts",
                )
                self.events.put(("af3_server_connected", session))
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _logout_af3_server(self) -> None:
        self._af3_server_summary_gate.invalidate()
        if self.af3_server_session is not None:
            self.af3_server_session.close()
        self.af3_server_session = None
        self.af3_server_service = None
        self._af3_server_sync_in_progress = False
        self._set_af3_server_summary_loading(False)
        self._set_af3_server_busy(False)
        self.af3_server_status.set("已退出登录。")

    def _invalidate_af3_server_connection(self) -> None:
        """Release a broken transport so the next login always creates a fresh session."""

        self._af3_server_summary_gate.invalidate()
        session = self.af3_server_session
        self.af3_server_session = None
        self.af3_server_service = None
        self._af3_server_sync_in_progress = False
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        self._set_af3_server_summary_loading(False)
        self._set_af3_server_busy(False)

    def _selected_af3_server_statuses(self) -> set[str]:
        selected = self.af3_server_project_filter.get()
        if selected == "active":
            return {"submitted", "queued", "pending", "running", "unknown"}
        if selected == "all":
            return set()
        return {selected}

    def _reset_af3_server_project_page(self) -> None:
        self.af3_server_project_page = 1
        self._render_af3_server_projects()

    def _filter_af3_server_projects(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        self._reset_af3_server_project_page()

    def _change_af3_server_project_page(self, delta: int) -> None:
        self.af3_server_project_page = max(1, self.af3_server_project_page + delta)
        self._render_af3_server_projects()

    def _render_af3_server_projects(self) -> None:
        selected_job_id = (
            self.af3_server_current_job.job_id if self.af3_server_current_job is not None else ""
        )
        try:
            page_size = int(self.af3_server_project_page_size.get())
        except ValueError:
            page_size = 10
        visible, total, page_count = filter_af3_remote_jobs(
            self.af3_server_projects,
            query=self.af3_server_project_search.get(),
            statuses=self._selected_af3_server_statuses(),
            page=self.af3_server_project_page,
            page_size=page_size,
        )
        self.af3_server_project_page = min(max(1, self.af3_server_project_page), page_count)
        self.af3_server_visible_projects = visible
        self.af3_server_checked_job_ids.intersection_update(
            job.job_id for job in self.af3_server_projects
        )
        tree = self.af3_server_project_tree
        _reconcile_tree_rows(
            tree,
            [
                (
                    job.job_id,
                    self._server_project_values(
                        job, checked=job.job_id in self.af3_server_checked_job_ids
                    ),
                )
                for job in visible
            ],
        )
        if total:
            start = (self.af3_server_project_page - 1) * page_size + 1
            end = start + len(visible) - 1
            page_text = (
                f"{start}–{end} / {total} 个任务　第 {self.af3_server_project_page}/{page_count} 页"
            )
        else:
            page_text = "0 个任务"
        self.af3_server_project_page_text.set(page_text)
        self.af3_server_project_storage_text.set(
            "任务占用："
            + format_storage_size(sum(job.size_bytes for job in self.af3_server_projects))
        )
        self.af3_server_previous_page_button.configure(
            state="normal" if self.af3_server_project_page > 1 else "disabled"
        )
        self.af3_server_next_page_button.configure(
            state=("normal" if self.af3_server_project_page < page_count and total else "disabled")
        )
        selected_job = next(
            (job for job in visible if job.job_id == selected_job_id),
            None,
        )
        self.af3_server_current_job = selected_job
        self._refresh_af3_server_download_destination()
        for job_id in self.af3_server_checked_job_ids:
            if tree.exists(job_id):
                tree.selection_add(job_id)
        if selected_job is not None and tree.exists(selected_job.job_id):
            tree.selection_add(selected_job.job_id)
            tree.focus(selected_job.job_id)
        self._refresh_af3_result_mode_options()
        self._refresh_af3_server_runtime_display()

    def _refresh_af3_result_mode_options(self) -> None:
        mode = self.af3_server_result_mode.get()
        if mode not in AF3_RESULT_MODE_ORDER:
            mode = "balanced"
            self.af3_server_result_mode.set(mode)
        labels = af3_result_mode_labels(
            self._selected_af3_server_jobs(),
            include_logs=bool(self.af3_server_include_logs.get()),
        )
        values = tuple(labels[item] for item in AF3_RESULT_MODE_ORDER)
        self.af3_server_result_mode_picker.configure(values=values)
        self.af3_server_result_mode_picker.current(AF3_RESULT_MODE_ORDER.index(mode))
        self.af3_server_result_mode_display.set(labels[cast(Af3ResultMode, mode)])

    def _select_af3_result_mode(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        index = self.af3_server_result_mode_picker.current()
        if 0 <= index < len(AF3_RESULT_MODE_ORDER):
            self.af3_server_result_mode.set(AF3_RESULT_MODE_ORDER[index])
        self._refresh_af3_result_mode_options()

    def _select_af3_server_project(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        selected = self.af3_server_project_tree.selection()
        if not selected:
            return
        focused = self.af3_server_project_tree.focus()
        job_id = focused if focused in selected else selected[-1]
        job = next(
            (item for item in self.af3_server_visible_projects if item.job_id == job_id),
            None,
        )
        if job is None:
            return
        previous_job_id = (
            self.af3_server_current_job.job_id
            if self.af3_server_current_job is not None
            else None
        )
        self.af3_server_current_job = job
        self._refresh_af3_server_download_destination()
        if previous_job_id != job.job_id:
            self._af3_server_summary_gate.invalidate()
            self._set_af3_server_summary_loading(False)
        self._refresh_af3_server_controls()
        self.af3_server_status.set(
            f"已选择 {job.job_id}；状态：{job.status}，模型：{job.model_count} 个，"
            f"存储：{format_storage_size(job.size_bytes)}。"
        )
        self._refresh_af3_result_mode_options()
        self._refresh_af3_server_runtime_display()

    def _selected_af3_server_jobs(self) -> list[Af3RemoteJob]:
        if self.af3_server_checked_job_ids:
            return [
                job
                for job in self.af3_server_projects
                if job.job_id in self.af3_server_checked_job_ids
            ]
        return [self.af3_server_current_job] if self.af3_server_current_job is not None else []

    def _open_af3_server_project_details(
        self,
        event: tk.Event[tk.Misc] | None = None,
    ) -> None:
        if event is not None:
            row_id = self.af3_server_project_tree.identify_row(event.y)
            if row_id:
                self.af3_server_project_tree.selection_set(row_id)
                self.af3_server_project_tree.focus(row_id)
                self._select_af3_server_project()
        service = self.af3_server_service
        job = self.af3_server_current_job
        if (
            service is None
            or job is None
            or self._af3_server_operation_busy
            or self._af3_server_summary_loading
        ):
            return
        if job.status != "completed":
            messagebox.showinfo(
                "暂时没有可查看的结果",
                "任务完成后才能读取各候选的置信度并生成排名。",
                parent=self,
            )
            return
        self._set_af3_server_summary_loading(True)
        request_generation = self._af3_server_summary_gate.start(job.job_id)
        effective_profile = self._selected_af3_scoring_profile()
        self.af3_server_status.set(
            f"正在读取 {job.job_id} 的候选评分；不会下载 CIF 或其他大文件……"
        )

        def work() -> None:
            try:
                try:
                    payload = service.summarize_job(
                        job,
                        scoring_profile=effective_profile,
                    )
                except TypeError as exc:
                    if "scoring_profile" not in str(exc):
                        raise
                    payload = service.summarize_job(job)
                prepared_review = _prepare_af3_server_result_review(
                    job,
                    payload,
                    marked_names=self.af3_server_mark_store.load(job.job_id),
                )
                self.events.put(
                    (
                        "af3_server_summary",
                        (job, payload, prepared_review, request_generation),
                    )
                )
            except Exception as exc:
                self.events.put(
                    ("af3_server_summary_error", (job, exc, request_generation))
                )

        threading.Thread(target=work, daemon=True).start()

    def _show_af3_server_summary(
        self,
        job: Af3RemoteJob,
        payload: dict[str, Any],
        *,
        prepared_review: RankedResultsReview | None = None,
    ) -> None:
        if prepared_review is None:
            candidates = payload.get("candidates")
            rows = [row for row in candidates if isinstance(row, dict)] if isinstance(
                candidates, list
            ) else []
            marked_names = self.af3_server_mark_store.load(job.job_id)
            prepared_review = RankedResultsReview(
                rows,
                marked_names=marked_names,
                columns=(
                    AF3_FIXED75_RESULT_COLUMNS
                    if normalize_af3_scoring_profile(payload.get("scoring_profile"))
                    == FIXED75_VHH_PROFILE
                    else RANKED_RESULT_COLUMNS
                ),
                default_sort_column=(
                    "local_interface_score"
                    if normalize_af3_scoring_profile(payload.get("scoring_profile"))
                    == FIXED75_VHH_PROFILE
                    else "pair_iptm_min"
                ),
            )
        self.af3_server_result_review = prepared_review
        self.af3_server_detail_job = job
        self.af3_server_detail_page_number = 1
        self._build_af3_server_details_page()
        self.af3_server_main_page.pack_forget()
        self.af3_server_details_page.pack(fill="both", expand=True)
        self._af3_server_details_active = True

    def _build_af3_server_details_page(self) -> None:
        page = self.af3_server_details_page
        for child in page.winfo_children():
            child.destroy()
        review: RankedResultsReview = self.af3_server_result_review
        job: Af3RemoteJob = self.af3_server_detail_job

        header = ttk.Frame(page, padding=(16, 14, 16, 8))
        header.pack(fill="x")
        ttk.Button(header, text="← 返回", command=self._close_af3_server_details).pack(
            side="left"
        )
        ttk.Label(
            header,
            text="任务详情",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(side="left", padx=(12, 0))
        ttk.Label(header, text=job.job_id, foreground=_TEXT_SECONDARY).pack(
            side="left", padx=(10, 0)
        )

        controls = ttk.Frame(page, padding=(16, 2, 16, 8))
        controls.pack(fill="x")
        filters = ttk.Frame(controls)
        filters.pack(fill="x")
        actions = ttk.Frame(controls)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Label(filters, text="搜索").pack(side="left")
        search = ttk.Entry(filters, width=32)
        search.pack(side="left", padx=(8, 12))
        ttk.Label(filters, text="排序指标").pack(side="left")
        sort_labels = {column.heading: column.key for column in review.columns}
        default_heading = next(
            column.heading for column in review.columns if column.key == review.sort_column
        )
        sort_value = tk.StringVar(value=default_heading)
        sort_box = ttk.Combobox(
            filters,
            state="readonly",
            width=18,
            values=tuple(sort_labels),
            textvariable=sort_value,
        )
        sort_box.pack(side="left", padx=(8, 4))
        ttk.Button(filters, text="升序", command=lambda: apply_sort(False)).pack(side="left")
        ttk.Button(filters, text="降序", command=lambda: apply_sort(True)).pack(
            side="left", padx=(6, 12)
        )
        self.af3_server_detail_export_buttons = []
        for label, output_format in (("导出 CSV", "csv"), ("导出 Excel", "xlsx")):
            button = ttk.Button(
                actions,
                text=label,
                command=partial(self._export_server_details, "af3", output_format),
            )
            button.pack(side="right", padx=(0, 8) if output_format == "xlsx" else 0)
            self.af3_server_detail_export_buttons.append(button)
        self.af3_server_detail_mark_button = ttk.Button(
            actions,
            text="标记候选",
            command=self._toggle_af3_detail_mark,
            state="disabled",
        )
        self.af3_server_detail_mark_button.pack(side="right", padx=(0, 8))
        self.af3_server_detail_download_button = ttk.Button(
            actions,
            text="下载所选结构",
            command=self._download_selected_af3_detail_structure,
            state="disabled",
        )
        self.af3_server_detail_download_button.pack(side="right", padx=(0, 8))

        table_frame = ttk.Frame(page, padding=(16, 0, 16, 8))
        table_frame.pack(fill="both", expand=True)
        fixed_columns = ("rank", "marked", "candidate_name")
        flexible_columns = tuple(
            column.key for column in review.columns if column.key not in fixed_columns
        )
        fixed_tree = ttk.Treeview(
            table_frame,
            columns=fixed_columns,
            show="headings",
            selectmode="browse",
            style="ServerJobs.Treeview",
        )
        data_tree = ttk.Treeview(
            table_frame,
            columns=flexible_columns,
            show="headings",
            selectmode="browse",
            style="ServerJobs.Treeview",
        )
        vertical = ttk.Scrollbar(table_frame, orient="vertical")
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=data_tree.xview)
        data_tree.configure(xscrollcommand=horizontal.set)
        fixed_tree.grid(row=0, column=0, sticky="nsew")
        data_tree.grid(row=0, column=1, sticky="nsew")
        vertical.grid(row=0, column=2, sticky="ns")
        horizontal.grid(row=1, column=1, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(1, weight=1)
        fixed_tree.tag_configure("marked", background="#FFF2CC")
        data_tree.tag_configure("marked", background="#FFF2CC")
        self.af3_server_detail_fixed_tree = fixed_tree
        self.af3_server_detail_data_tree = data_tree
        self._af3_detail_syncing = False

        columns_by_key = {column.key: column for column in review.columns}

        def apply_sort_key(key: str) -> None:
            review.sort_by(key)
            sort_value.set(columns_by_key[key].heading)
            self.af3_server_detail_page_number = 1
            render()

        for tree, keys in ((fixed_tree, fixed_columns), (data_tree, flexible_columns)):
            for key in keys:
                column = columns_by_key[key]
                tree.column(
                    key,
                    width=column.width,
                    minwidth=54,
                    anchor="w" if key == "candidate_name" else "center",
                    stretch=key == "candidate_name",
                )
                tree.heading(
                    key,
                    text=column.heading,
                    command=partial(apply_sort_key, key),
                )

        def sync_selection(source: ttk.Treeview, target: ttk.Treeview) -> None:
            if self._af3_detail_syncing:
                return
            self._af3_detail_syncing = True
            try:
                selected = _synchronize_ranked_detail_selection(source, target)
                self.af3_server_detail_mark_button.configure(
                    state="normal" if selected else "disabled"
                )
                row = _selected_ranked_detail_row(
                    source,
                    target,
                    self.af3_server_detail_rows,
                )
                self.af3_server_detail_download_button.configure(
                    state=(
                        "normal"
                        if row is not None
                        and str(row.get("top_model_path", "")).strip()
                        and not getattr(self, "_af3_detail_download_busy", False)
                        else "disabled"
                    )
                )
            finally:
                self._af3_detail_syncing = False

        fixed_tree.bind("<<TreeviewSelect>>", lambda _event: sync_selection(fixed_tree, data_tree))
        data_tree.bind("<<TreeviewSelect>>", lambda _event: sync_selection(data_tree, fixed_tree))

        def yscroll(*args: str) -> None:
            fixed_tree.yview(*args)
            data_tree.yview(*args)

        vertical.configure(command=yscroll)

        def on_fixed_yview(first: float, last: float) -> None:
            vertical.set(first, last)
            data_tree.yview_moveto(first)

        fixed_tree.configure(yscrollcommand=on_fixed_yview)

        def on_wheel(event: tk.Event[tk.Misc]) -> str:
            units = -1 if int(getattr(event, "delta", 0)) > 0 else 1
            if int(event.state) & 0x0001:
                data_tree.xview_scroll(units, "units")
            else:
                fixed_tree.yview_scroll(units, "units")
                data_tree.yview_scroll(units, "units")
            return "break"

        for tree in (fixed_tree, data_tree):
            tree.bind("<MouseWheel>", on_wheel)
            tree.bind("<Shift-MouseWheel>", on_wheel)
            tree.bind("<Double-1>", lambda _event: self._toggle_af3_detail_mark())

        page_text = tk.StringVar()
        page_size_value = tk.StringVar(value=str(self.af3_server_detail_page_size))
        previous_page_button: ttk.Button
        next_page_button: ttk.Button

        def render() -> None:
            fixed_tree.delete(*fixed_tree.get_children())
            data_tree.delete(*data_tree.get_children())
            result_page = review.page(
                self.af3_server_detail_page_number,
                page_size=self.af3_server_detail_page_size,
            )
            self.af3_server_detail_page_number = result_page.page_number
            for index, row in enumerate(result_page.rows):
                item_id = f"candidate_{index}"
                tags = ("marked",) if row.get("marked") else ()
                fixed_tree.insert(
                    "",
                    "end",
                    iid=item_id,
                    values=tuple(
                        review.display_value(key, row.get(key)) for key in fixed_columns
                    ),
                    tags=tags,
                )
                data_tree.insert(
                    "",
                    "end",
                    iid=item_id,
                    values=tuple(
                        review.display_value(key, row.get(key)) for key in flexible_columns
                    ),
                    tags=tags,
                )
            self.af3_server_detail_rows = result_page.rows
            page_text.set(
                f"{result_page.first_row_number}-{result_page.last_row_number} / "
                f"{result_page.total_rows}，第 {result_page.page_number} / "
                f"{result_page.total_pages} 页"
            )
            previous_page_button.configure(
                state="normal" if result_page.page_number > 1 else "disabled"
            )
            next_page_button.configure(
                state=(
                    "normal"
                    if result_page.page_number < result_page.total_pages
                    else "disabled"
                )
            )
            self.af3_server_detail_mark_button.configure(state="disabled")
            self.af3_server_detail_download_button.configure(state="disabled")

        def apply_sort(descending: bool) -> None:
            review.sort_by(sort_labels[sort_value.get()], descending=descending)
            self.af3_server_detail_page_number = 1
            render()

        def apply_search(*_args: object) -> None:
            review.set_query(search.get())
            self.af3_server_detail_page_number = 1
            render()

        def change_page(delta: int) -> None:
            self.af3_server_detail_page_number += delta
            render()

        def change_page_size(_event: object | None = None) -> None:
            try:
                self.af3_server_detail_page_size = int(page_size_value.get())
            except ValueError:
                self.af3_server_detail_page_size = 100
                page_size_value.set("100")
            self.af3_server_detail_page_number = 1
            render()

        search.bind("<KeyRelease>", apply_search)
        sort_box.bind("<<ComboboxSelected>>", lambda _event: apply_sort(True))
        self._af3_detail_search = search
        if not self._af3_detail_search_binding_added:
            self.bind("<Control-f>", self._focus_af3_detail_search, add="+")
            self._af3_detail_search_binding_added = True

        footer = ttk.Frame(page, padding=(16, 2, 16, 14))
        footer.pack(fill="x")
        pagination = ttk.Frame(footer)
        pagination.pack(side="right")
        ttk.Label(pagination, text="每页").pack(side="left")
        page_size_box = ttk.Combobox(
            pagination,
            state="readonly",
            width=5,
            values=("50", "100", "200"),
            textvariable=page_size_value,
        )
        page_size_box.pack(side="left", padx=(6, 10))
        page_size_box.bind("<<ComboboxSelected>>", change_page_size)
        previous_page_button = ttk.Button(
            pagination,
            text="上一页",
            command=lambda: change_page(-1),
        )
        previous_page_button.pack(side="left")
        next_page_button = ttk.Button(
            pagination,
            text="下一页",
            command=lambda: change_page(1),
        )
        next_page_button.pack(side="left", padx=(6, 10))
        ttk.Label(pagination, textvariable=page_text).pack(side="left")
        self._af3_detail_render = render
        render()

    def _close_af3_server_details(self) -> None:
        self.af3_server_details_page.pack_forget()
        self.af3_server_main_page.pack(fill="both", expand=True)
        self._af3_server_details_active = False

    def _focus_af3_detail_search(self, _event: tk.Event[tk.Misc]) -> str | None:
        if not self._af3_server_details_active:
            return None
        self._af3_detail_search.focus_set()
        self._af3_detail_search.selection_range(0, "end")
        return "break"

    def _selected_af3_detail_candidate_name(self) -> str | None:
        row = self._selected_af3_detail_row()
        if row is None:
            return None
        return str(row.get("candidate_name", "")).strip() or None

    def _selected_af3_detail_row(self) -> dict[str, Any] | None:
        return _selected_ranked_detail_row(
            self.af3_server_detail_fixed_tree,
            self.af3_server_detail_data_tree,
            self.af3_server_detail_rows,
        )

    def _selected_boltz_detail_row(self) -> dict[str, Any] | None:
        return _selected_ranked_detail_row(
            self.boltz_server_detail_fixed_tree,
            self.boltz_server_detail_data_tree,
            self.boltz_server_detail_rows,
        )

    def _refresh_prediction_structure_download_button(
        self,
        engine: Literal["af3", "b2"],
    ) -> None:
        if engine == "af3":
            active = self._af3_server_details_active
            row = self._selected_af3_detail_row() if active else None
            button = self.af3_server_detail_download_button
            busy = getattr(self, "_af3_detail_download_busy", False)
        else:
            active = self._boltz_server_details_active
            row = self._selected_boltz_detail_row() if active else None
            button = self.boltz_server_detail_download_button
            busy = getattr(self, "_boltz_detail_download_busy", False)
        button.configure(
            state=(
                "normal"
                if row is not None
                and str(row.get("top_model_path", "")).strip()
                and not busy
                else "disabled"
            )
        )

    def _download_selected_af3_detail_structure(self) -> None:
        self._download_selected_prediction_structure("af3")

    def _download_selected_boltz_detail_structure(self) -> None:
        self._download_selected_prediction_structure("b2")

    def _download_selected_prediction_structure(
        self,
        engine: Literal["af3", "b2"],
    ) -> None:
        if engine == "af3" and self._af3_detail_download_busy:
            return
        if engine == "b2" and self._boltz_detail_download_busy:
            return
        job: Any
        service: Any
        if engine == "af3":
            row = self._selected_af3_detail_row()
            job = self.af3_server_detail_job
            service = self.af3_server_service
            status = self.af3_server_status
            button = self.af3_server_detail_download_button
            engine_label = "AlphaFold 3"
        else:
            row = self._selected_boltz_detail_row()
            job = self.boltz_server_detail_job
            service = self.boltz_server_service
            status = self.boltz_server_status
            button = self.boltz_server_detail_download_button
            engine_label = "Boltz-2"
        if row is None:
            messagebox.showwarning("请选择候选", "请先在详情表中选择一个候选。", parent=self)
            return
        if service is None:
            messagebox.showerror(
                "服务器未连接",
                f"请先重新登录 {engine_label} 服务器。",
                parent=self,
            )
            return
        relative_path = str(row.get("top_model_path", "")).strip()
        if not relative_path:
            messagebox.showwarning(
                "没有可下载结构",
                "该候选没有经过汇总确认的最佳预测结构。",
                parent=self,
            )
            return
        candidate_name = str(row.get("candidate_name", "candidate")).strip()
        safe_candidate = re.sub(r"[^A-Za-z0-9_.-]+", "_", candidate_name).strip("_.-")
        safe_candidate = (safe_candidate or "candidate")[:72]
        remote_name = PurePosixPath(relative_path).name
        remote_suffix = PurePosixPath(remote_name).suffix
        remote_stem = re.sub(
            r"[^A-Za-z0-9_.-]+",
            "_",
            PurePosixPath(remote_name).stem,
        ).strip("_.-") or "model"
        initial_stem = f"{safe_candidate}_{remote_stem}"[: 180 - len(remote_suffix)]
        initial_name = f"{initial_stem}{remote_suffix}"
        destination_parent = self._download_parent(job.job_id, engine=engine)
        try:
            destination_parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(
                "无法准备下载目录",
                str(exc),
                parent=self,
            )
            return
        destination = filedialog.asksaveasfilename(
            parent=self,
            title="保存所选预测结构",
            initialdir=str(destination_parent),
            initialfile=initial_name,
            defaultextension=PurePosixPath(remote_name).suffix,
            filetypes=[("预测结构", "*.cif *.pdb"), ("所有文件", "*.*")],
        )
        if not destination:
            return
        if engine == "af3":
            self._af3_detail_download_busy = True
        else:
            self._boltz_detail_download_busy = True
        button.configure(state="disabled")
        status.set(f"正在校验并下载 {candidate_name} 的原始预测结构……")

        def work() -> None:
            try:
                receipt = service.download_prediction_structure(
                    job,
                    relative_path=relative_path,
                    destination=Path(destination),
                )
                self.events.put(
                    (
                        "prediction_structure_downloaded",
                        (engine, job.job_id, candidate_name, receipt),
                    )
                )
            except Exception as exc:
                self.events.put(
                    (
                        "prediction_structure_download_error",
                        (engine, job.job_id, exc),
                    )
                )

        threading.Thread(target=work, daemon=True).start()

    def _toggle_af3_detail_mark(self) -> None:
        candidate_name = self._selected_af3_detail_candidate_name()
        if not candidate_name:
            return
        review: RankedResultsReview = self.af3_server_result_review
        review.toggle_mark(candidate_name)
        self.af3_server_mark_store.save(
            self.af3_server_detail_job.job_id,
            review.marked_names,
        )
        self._af3_detail_render()

    def _refresh_af3_server_runtime_display(self) -> None:
        current = self.af3_server_current_job
        if current is None:
            self.af3_server_runtime_status.set("所选任务总时长：未选择任务")
        else:
            elapsed = server_project_elapsed_seconds(current)
            state = (
                "已结束"
                if current.status in {"completed", "failed", "cancelled", "orphaned"}
                else "实时"
            )
            self.af3_server_runtime_status.set(
                f"所选任务总时长："
                f"{format_elapsed_time(elapsed) if elapsed is not None else '不可用'}"
                f"（{state}）"
            )
        jobs_by_id = {job.job_id: job for job in self.af3_server_visible_projects}
        for item_id in self.af3_server_project_tree.get_children():
            job = jobs_by_id.get(str(item_id))
            if job is None:
                continue
            elapsed = server_project_elapsed_seconds(job)
            self.af3_server_project_tree.set(
                item_id,
                "elapsed",
                format_elapsed_time(elapsed) if elapsed is not None else "—",
            )

    def _sync_af3_server_projects(self, *, automatic: bool = False) -> None:
        if self.af3_server_service is None or self._af3_server_sync_in_progress:
            return
        self._af3_server_sync_in_progress = True
        service = self.af3_server_service
        profile = self._current_af3_server_profile()
        if not automatic:
            self._set_af3_server_busy(True)
            self.af3_server_status.set(
                f"正在同步服务器任务：{profile.remote_workspace.rstrip('/')}/jobs"
            )

        def work() -> None:
            try:
                jobs = service.sync_jobs(profile)
                self.events.put(("af3_server_synced", (jobs, automatic)))
            except Exception as exc:
                self.events.put(
                    (
                        "af3_server_background_sync_error"
                        if automatic
                        else "af3_server_error",
                        exc,
                    )
                )

        threading.Thread(target=work, daemon=True).start()

    def _cancel_af3_server_job(self) -> None:
        service = self.af3_server_service
        jobs = [
            job
            for job in self._selected_af3_server_jobs()
            if job.status in {"submitted", "queued", "pending", "running", "unknown"}
        ]
        if service is None or not jobs:
            return
        if not messagebox.askyesno(
            "停止服务器任务",
            f"确定停止选中的 {len(jobs)} 个 AlphaFold 任务吗？\n已生成的文件会保留。",
            parent=self,
        ):
            return
        self._set_af3_server_busy(True)
        self.af3_server_status.set(f"正在停止 {len(jobs)} 个任务……")

        def work() -> None:
            try:
                cancelled = [service.cancel(job) for job in jobs]
                self.events.put(("af3_server_cancelled", cancelled))
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _retry_af3_server_job(self) -> None:
        service = self.af3_server_service
        jobs = [job for job in self._selected_af3_server_jobs() if job.status == "failed"]
        if service is None or not jobs:
            return
        self._set_af3_server_busy(True)
        self.af3_server_status.set(f"正在重新排队 {len(jobs)} 个失败任务……")

        def work() -> None:
            try:
                retried = [service.retry(job) for job in jobs]
                self.events.put(("af3_server_retried", retried))
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _delete_af3_server_job(self) -> None:
        service = self.af3_server_service
        jobs = self._selected_af3_server_jobs()
        if service is None or not jobs:
            return
        active = [
            job
            for job in jobs
            if job.status in {"submitted", "queued", "pending", "running"}
        ]
        if active:
            messagebox.showwarning(
                "任务仍在运行",
                f"选中的任务中有 {len(active)} 个仍在运行，请先停止后再删除。",
                parent=self,
            )
            return
        names = "\n".join(f"• {job.job_id}" for job in jobs[:12])
        if len(jobs) > 12:
            names += f"\n……以及另外 {len(jobs) - 12} 个任务"
        confirmed = messagebox.askyesno(
            "永久删除服务器任务",
            (
                f"确定永久删除选中的 {len(jobs)} 个 AlphaFold 任务吗？\n\n{names}\n\n"
                "服务器上的输入、日志和结果都会删除，无法恢复；本机下载副本会保留。"
            ),
            icon="warning",
            parent=self,
        )
        if not confirmed:
            return
        profile = self._current_af3_server_profile()
        self._set_af3_server_busy(True)
        self.af3_server_status.set(f"正在删除 {len(jobs)} 个服务器任务……")

        def work() -> None:
            try:
                for job in jobs:
                    service.delete_job(profile, job)
                refreshed = service.sync_jobs(profile)
                self.events.put(
                    ("af3_server_deleted", ([job.job_id for job in jobs], refreshed))
                )
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _download_af3_server_job(self) -> None:
        service = self.af3_server_service
        jobs = [job for job in self._selected_af3_server_jobs() if job.status == "completed"]
        if service is None or not jobs:
            return
        result_mode = cast(Af3ResultMode, self.af3_server_result_mode.get())
        if result_mode not in AF3_RESULT_MODE_ORDER:
            result_mode = "balanced"
        compact_after_download = self.af3_server_compact_after_download.get()
        profile = self._current_af3_server_profile()
        self._set_af3_server_busy(True)
        self.af3_server_status.set(f"正在下载 {len(jobs)} 个任务……")

        def work() -> None:
            try:
                paths: list[Path] = []
                for index, job in enumerate(jobs, start=1):
                    self.events.put(
                        ("af3_server_batch_progress", (index, len(jobs), job.job_id))
                    )
                    path = service.download(
                        job,
                        self._download_parent(job.job_id, engine="af3"),
                        include_logs=self.af3_server_include_logs.get(),
                        result_mode=result_mode,
                        scoring_profile=self._selected_af3_scoring_profile(),
                        progress_callback=lambda phase, done, total: self.events.put(
                            ("af3_server_transfer_progress", (phase, done, total))
                        ),
                    )
                    paths.append(path)
                    if compact_after_download:
                        service.compact_remote_job(
                            profile,
                            job,
                            result_mode=result_mode,
                        )
                self.events.put(
                    ("af3_server_downloaded", (paths, compact_after_download))
                )
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _show_af3_server_transfer_progress(self, phase: str, done: int, total: int) -> None:
        self.af3_server_progress.stop()
        percent = 100 if total <= 0 else min(100, max(0, round(done * 100 / total)))
        self.af3_server_progress.configure(mode="determinate", maximum=100, value=percent)
        label = "上传任务" if phase == "upload" else "下载结果"
        self.af3_server_status.set(
            f"{label}：{percent}%｜{format_storage_size(done)} / {format_storage_size(total)}"
        )

    def _submit_direct_af3_prediction(self) -> None:
        """Validate generic entities, retain one local audit JSON, and submit it."""

        if self.af3_server_service is None:
            messagebox.showerror("尚未登录", "请先登录 AlphaFold 服务器。", parent=self)
            return

        task_name = self.af3_direct_task_name.get().strip()
        if not task_name:
            messagebox.showerror("缺少任务名称", "请填写这次 AlphaFold 任务的名称。", parent=self)
            return

        safe_task_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_name).strip("_.-") or "af3"
        audit_dir = self._research_workspace_paths().new_task_input_parent(
            task_name,
            engine="af3",
        ) / (
            f"{safe_task_name}_{datetime.now():%Y%m%d_%H%M%S}"
        )
        try:
            input_path = write_af3_server_direct_json(
                audit_dir,
                task_name=task_name,
                entities=self._current_af3_direct_entities(),
                model_seeds=self._current_af3_model_seeds(),
            )
            save_af3_server_profile(
                audit_dir / "server_profile.json", self._current_af3_server_profile()
            )
        except Exception as exc:
            messagebox.showerror("单条 AF3 任务准备失败", str(exc), parent=self)
            return

        self._submit_af3_json_paths([input_path], job_names=[task_name])

    def _submit_existing_af3_json(self) -> None:
        if self.af3_server_service is None:
            messagebox.showerror("尚未登录", "请先登录 AlphaFold 服务器。", parent=self)
            return
        source = Path(self.af3_existing_json_source.get().strip()).expanduser()
        try:
            scoring_profile = self._selected_af3_scoring_profile()
            paths = _collect_af3_existing_submission_sources(
                source,
                scoring_profile=scoring_profile,
                msa_reuse_mode=self._selected_af3_msa_reuse_mode(),
            )
        except Exception as exc:
            messagebox.showerror("已有 JSON 无法提交", str(exc), parent=self)
            return
        self._submit_af3_json_paths(paths, scoring_profile=scoring_profile)

    def _submit_af3_json_paths(
        self,
        paths: list[Path],
        *,
        job_names: list[str] | None = None,
        scoring_profile: str | None = None,
    ) -> None:
        """Submit validated JSON inputs through one shared progress-aware path."""

        service = self.af3_server_service
        if service is None:
            messagebox.showerror("尚未登录", "请先登录 AlphaFold 服务器。", parent=self)
            return
        profile = self._current_af3_server_profile()
        try:
            validated_job_names = _normalized_submission_job_names(
                paths,
                job_names,
                engine="af3",
            )
            run_parameters = Af3RunParameters(
                num_diffusion_samples=int(self.af3_num_diffusion_samples.get().strip()),
                num_recycles=int(self.af3_num_recycles.get().strip()),
                max_template_date=self.af3_max_template_date.get().strip(),
                shard_size=int(self.af3_shard_size.get().strip()),
                remember_msa=bool(self.af3_remember_msa.get()),
                msa_reuse_mode=AF3_MSA_REUSE_MODE_LABELS[
                    self.af3_msa_reuse_mode.get()
                ],
            ).validated()
            mode = AF3_RUN_MODE_LABELS[self.af3_run_mode.get()]
            selected_scoring_profile = (
                self._selected_af3_scoring_profile()
                if scoring_profile is None
                else scoring_profile
            )
        except (KeyError, ValueError) as exc:
            messagebox.showerror("AF3 参数无效", str(exc), parent=self)
            return
        def source_size(path: Path) -> int:
            if path.is_file():
                return path.stat().st_size
            return sum(item.stat().st_size for item in path.glob("*.json") if item.is_file())

        total_size = sum(source_size(path) for path in paths)
        self._set_af3_server_busy(True)
        self.af3_job_status.set(f"正在提交 {len(paths)} 份已有/直接输入 JSON……")
        self.af3_server_status.set("正在上传 AlphaFold 任务。")

        def work() -> None:
            try:
                submitted: list[Af3RemoteJob] = []
                completed_bytes = 0
                for index, input_path in enumerate(paths):
                    input_size = source_size(input_path)
                    job_name = validated_job_names[index]

                    def progress(
                        _phase: str,
                        done: int,
                        _file_total: int,
                        *,
                        offset: int = completed_bytes,
                    ) -> None:
                        self.events.put(
                            (
                                "af3_server_transfer_progress",
                                ("upload", offset + done, total_size),
                            )
                        )

                    submitted.append(
                        service.submit(
                            profile,
                            input_path=input_path,
                            mode=mode,
                            run_parameters=run_parameters,
                            job_id=job_name,
                            progress_callback=progress,
                            scoring_profile=selected_scoring_profile,
                        )
                    )
                    completed_bytes += input_size
                self.events.put(("af3_server_submitted", submitted))
            except Exception as exc:
                self.events.put(("af3_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _parse_af3_model_seeds(value: str) -> list[int]:
        stripped = value.strip()
        if not stripped:
            return []
        parts = [part.strip() for part in stripped.split(",")]
        if any(not part or not part.isdecimal() for part in parts):
            raise ValueError("模型种子请填写非负整数，并用英文逗号分隔，例如 1,2,3。")
        return [int(part) for part in parts]

    def _current_af3_model_seeds(self) -> list[int]:
        first_seed_variable = self.__dict__.get("af3_first_seed")
        seed_count_variable = self.__dict__.get("af3_seed_count")
        if first_seed_variable is None or seed_count_variable is None:
            return [0]
        try:
            first_seed = int(first_seed_variable.get().strip())
            seed_count = int(seed_count_variable.get().strip())
        except ValueError as exc:
            raise ValueError("随机种子和种子数必须是整数") from exc
        return list(expand_seed_values(first_seed, seed_count))

    def _build_boltz_predict_tab(self, tab: ttk.Frame) -> None:
        preferences = self.application_settings
        self.boltz_provider = tk.StringVar(value="auto")
        self.boltz_wsl_distribution = tk.StringVar(value="Ubuntu-24.04")
        self.boltz_executable = tk.StringVar(value=preferences.boltz_local_executable)
        self.boltz_cache = tk.StringVar(value=preferences.boltz_local_cache_dir)
        self.boltz_input = tk.StringVar(value=preferences.boltz_local_input_path)
        self.boltz_output = tk.StringVar(value=preferences.boltz_local_output_dir)
        self.boltz_local_result_destination = tk.StringVar()
        self.boltz_input.trace_add(
            "write",
            self._refresh_boltz_local_result_destination,
        )
        self._refresh_boltz_local_result_destination()
        self.boltz_preset = tk.StringVar(value="standard")
        self.boltz_output_format = tk.StringVar(value="mmcif")
        self.boltz_accelerator = tk.StringVar(value="gpu")
        self.boltz_devices = tk.StringVar(value="1")
        self.boltz_preprocessing_threads = tk.StringVar(
            value=str(max(1, min(16, (os.cpu_count() or 4) // 2)))
        )
        self.boltz_no_kernels = tk.BooleanVar(value=True)
        self.boltz_override = tk.BooleanVar(value=False)
        self.boltz_use_msa_server = tk.BooleanVar(value=False)
        self.boltz_use_potentials = tk.BooleanVar(value=False)
        self.boltz_write_full_pae = tk.BooleanVar(value=False)
        self.boltz_write_full_pde = tk.BooleanVar(value=False)
        self.boltz_retain_top_model_only = tk.BooleanVar(value=False)
        self.boltz_remove_processed = tk.BooleanVar(value=False)
        self.boltz_include_logs = tk.BooleanVar(value=False)
        self.boltz_manual_job_name = tk.StringVar()
        self.boltz_general_batch_name = tk.StringVar(value="boltz_batch")
        self.boltz_general_batch_source = tk.StringVar()
        self.boltz_advanced_summary = tk.StringVar()
        self.boltz_status = tk.StringVar()
        self.boltz_runtime_status = tk.StringVar(value="任务总时长：未开始")
        self._boltz_started_at: float | None = None
        self._boltz_finished_at: float | None = None
        self.boltz_cancel_event = threading.Event()
        self.boltz_process: Any | None = None
        self.boltz_last_output: Path | None = None

        workspace = ttk.Notebook(tab)
        workspace.pack(fill="both", expand=True, pady=(8, 0))
        local_tab = ttk.Frame(workspace)
        server_tab = ttk.Frame(workspace)
        workspace.add(local_tab, text="本机运行")
        workspace.add(server_tab, text="Ubuntu 服务器")

        local_content, local_canvas = _make_scrollable_workspace(
            local_tab,
            background="#fbfbfb",
        )
        self._workspace_scroll_canvases["boltz_local"] = local_canvas
        tab = local_content

        self._build_boltz_manual_pair_controls(
            tab,
            context="local",
            action_text="开始预测",
            action_command=lambda: self._run_manual_boltz_prediction(context="local"),
        )
        self._build_boltz_general_batch_controls(
            tab,
            action_text="生成并预测",
            action_command=self._run_boltz_general_batch_prediction,
        )
        environment = ttk.LabelFrame(tab, text="计算环境", padding=16, style="Section.TLabelframe")
        environment.pack(fill="x", pady=(12, 0))
        environment.columnconfigure(1, weight=1)
        ttk.Label(environment, text="运行方式").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Combobox(
            environment,
            textvariable=self.boltz_provider,
            values=("auto", "wsl", "native"),
            state="readonly",
            width=16,
        ).grid(row=0, column=1, sticky="w", pady=5)
        ttk.Label(environment, text="WSL 发行版").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Entry(environment, textvariable=self.boltz_wsl_distribution).grid(
            row=1, column=1, sticky="ew", pady=5
        )
        ttk.Label(environment, text="Boltz 程序").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(environment, textvariable=self.boltz_executable).grid(
            row=2, column=1, sticky="ew", pady=5
        )
        ttk.Label(environment, text="模型缓存").grid(row=3, column=0, sticky="w", pady=5)
        ttk.Entry(environment, textvariable=self.boltz_cache).grid(
            row=3, column=1, sticky="ew", pady=5
        )
        job = ttk.LabelFrame(tab, text="预测任务", padding=16, style="Section.TLabelframe")
        job.pack(fill="x", pady=(12, 0))
        job.columnconfigure(1, weight=1)
        ttk.Label(job, text="YAML / 文件夹").grid(row=0, column=0, sticky="w", pady=5)
        input_row = ttk.Frame(job)
        input_row.grid(row=0, column=1, sticky="ew", pady=5)
        input_row.columnconfigure(0, weight=1)
        ttk.Entry(input_row, textvariable=self.boltz_input).grid(row=0, column=0, sticky="ew")
        ttk.Button(input_row, text="文件…", command=self._choose_boltz_input_file).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(input_row, text="文件夹…", command=self._choose_boltz_input_folder).grid(
            row=0, column=2, padx=(8, 0)
        )
        ttk.Label(job, text="结果目录").grid(
            row=1, column=0, sticky="w", pady=5
        )
        output_row = ttk.Frame(job)
        output_row.grid(row=1, column=1, sticky="ew", pady=5)
        output_row.columnconfigure(0, weight=1)
        ttk.Entry(
            output_row,
            textvariable=self.boltz_local_result_destination,
            state="readonly",
        ).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            output_row,
            text="打开文件夹",
            command=lambda: self._open_workspace_destination(
                self.boltz_local_result_destination
            ),
        ).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Label(job, text="预测参数").grid(row=2, column=0, sticky="nw", pady=5)
        self._build_boltz_sampling_controls(job, row=2, column=1)
        ttk.Label(job, text="结构格式").grid(row=3, column=0, sticky="w", pady=5)
        ttk.Combobox(
            job,
            textvariable=self.boltz_output_format,
            values=("mmcif", "pdb"),
            state="readonly",
            width=16,
        ).grid(row=3, column=1, sticky="w", pady=5)
        advanced_row = ttk.Frame(job)
        advanced_row.grid(row=4, column=1, sticky="w", pady=(5, 0))
        ttk.Button(
            advanced_row,
            text="高级参数…",
            command=self._open_boltz_advanced_settings,
        ).pack(side="left")
        ttk.Label(
            advanced_row,
            textvariable=self.boltz_advanced_summary,
            foreground=_TEXT_SECONDARY,
        ).pack(side="left", padx=(10, 0))
        self._refresh_boltz_advanced_summary()

        actions = ttk.Frame(tab)
        actions.pack(fill="x", pady=12)
        self.boltz_check_button = ttk.Button(
            actions, text="检查环境", command=self._check_boltz_environment
        )
        self.boltz_check_button.pack(side="left")
        self.boltz_run_button = ttk.Button(
            actions,
            text="开始预测",
            command=self._run_boltz_prediction,
            style="Accent.TButton",
        )
        self.boltz_run_button.pack(side="left", padx=(8, 0))
        self.boltz_stop_button = ttk.Button(
            actions, text="停止", command=self._stop_boltz_prediction, state="disabled"
        )
        self.boltz_stop_button.pack(side="left", padx=(8, 0))
        self.boltz_open_button = ttk.Button(
            actions, text="打开输出", command=self._open_boltz_output, state="disabled"
        )
        self.boltz_open_button.pack(side="left", padx=(8, 0))

        status_panel = ttk.LabelFrame(
            tab, text="运行状态", padding=(14, 10), style="Section.TLabelframe"
        )
        status_panel.pack(fill="both", expand=True)
        ttk.Label(status_panel, textvariable=self.boltz_status, wraplength=620).pack(
            fill="x", anchor="w"
        )
        ttk.Label(
            status_panel,
            textvariable=self.boltz_runtime_status,
            foreground=_TEXT_SECONDARY,
        ).pack(fill="x", anchor="w", pady=(4, 0))
        self.boltz_progress = ttk.Progressbar(status_panel, mode="indeterminate")
        self.boltz_progress.pack(fill="x", pady=(8, 10))
        self.boltz_log = tk.Text(
            status_panel,
            height=12,
            wrap="word",
            bg="#101828",
            fg="#e6edf7",
            insertbackground="white",
            font=("Consolas", 9),
        )
        self.boltz_log.pack(fill="both", expand=True)

        self._build_boltz_server_workspace(server_tab)

    def _build_boltz_manual_pair_controls(
        self,
        parent: ttk.Frame,
        *,
        context: Literal["local", "server"],
        action_text: str,
        action_command: Callable[[], None],
    ) -> None:
        """Build one generic protein-entity task for local or server Boltz."""

        manual = ttk.LabelFrame(
            parent,
            text="单条任务",
            padding=14,
            style="Section.TLabelframe",
        )
        manual.pack(fill="x", pady=(12, 0), padx=(4, 4))
        manual.columnconfigure(1, weight=1)
        ttk.Label(manual, text="任务名称").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(manual, textvariable=self.boltz_manual_job_name).grid(
            row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4
        )
        entity_toolbar = ttk.Frame(manual)
        entity_toolbar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 4))
        ttk.Label(entity_toolbar, text="任务实体", font=("Microsoft YaHei UI", 10, "bold")).pack(
            side="left"
        )
        entities = PredictionEntityList(manual, allowed_types=("Protein",))
        setattr(self, f"boltz_{context}_entities", entities)
        ttk.Button(
            entity_toolbar,
            text="＋ 添加实体",
            command=entities.add_entity,
        ).pack(side="right")
        entities.grid(row=2, column=0, columnspan=3, sticky="ew")
        controls = ttk.Frame(manual)
        controls.grid(row=3, column=1, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(
            controls,
            text="生成 YAML",
            command=lambda: self._prepare_manual_boltz_input(context=context),
        ).pack(
            side="left"
        )
        ttk.Button(
            controls,
            text=action_text,
            command=action_command,
            style="Accent.TButton",
        ).pack(side="left", padx=(8, 0))

    def _build_boltz_general_batch_controls(
        self,
        parent: ttk.Frame,
        *,
        action_text: str,
        action_command: Callable[[], None],
    ) -> None:
        """Build the shared arbitrary-target Boltz table entry."""

        panel = ttk.LabelFrame(
            parent,
            text="批量任务",
            padding=14,
            style="Section.TLabelframe",
        )
        panel.pack(fill="x", pady=(12, 0), padx=(4, 4))
        panel.columnconfigure(1, weight=1)
        ttk.Label(panel, text="任务名称").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(panel, textvariable=self.boltz_general_batch_name).grid(
            row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(panel, text="批量表格").grid(row=1, column=0, sticky="w", pady=4)
        table_row = ttk.Frame(panel)
        table_row.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)
        table_row.columnconfigure(0, weight=1)
        ttk.Entry(table_row, textvariable=self.boltz_general_batch_source).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(
            table_row,
            text="选择表格…",
            command=self._choose_boltz_general_batch_source,
        ).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(
            table_row,
            text="下载横向模板…",
            command=self._save_boltz_general_batch_template,
        ).grid(row=0, column=2, padx=(8, 0))
        actions = ttk.Frame(panel)
        actions.grid(row=2, column=1, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(
            actions,
            text="生成 YAML",
            command=self._prepare_boltz_general_batch,
        ).pack(side="left")
        ttk.Button(
            actions,
            text=action_text,
            command=action_command,
            style="Accent.TButton",
        ).pack(side="left", padx=(8, 0))

    def _build_boltz_sampling_controls(
        self,
        parent: tk.Misc,
        *,
        row: int,
        column: int,
    ) -> ttk.Frame:
        """Place the real Boltz-2 sampling controls in a compact shared grid."""

        panel = ttk.Frame(parent)
        panel.grid(row=row, column=column, sticky="ew", padx=(8, 0), pady=5)
        fields = (
            ("起始种子", self.boltz_seed, 0, 2**31 - 1),
            ("种子数", self.boltz_seed_count, 1, 100),
            ("扩散样本", self.boltz_num_diffusion_samples, 1, 999),
            ("循环次数", self.boltz_num_recycles, 1, 999),
            ("采样步数", self.boltz_num_sampling_steps, 1, 9999),
            ("样本并行", self.boltz_max_parallel_samples, 1, 16),
        )
        for index, (label, variable, minimum, maximum) in enumerate(fields):
            field_row, field_column = divmod(index, 2)
            label_column = field_column * 2
            ttk.Label(panel, text=label).grid(
                row=field_row,
                column=label_column,
                sticky="w",
                pady=3,
            )
            spinbox = ttk.Spinbox(
                panel,
                from_=minimum,
                to=maximum,
                textvariable=variable,
                width=10,
            )
            spinbox.grid(
                row=field_row,
                column=label_column + 1,
                sticky="w",
                padx=(6, 18),
                pady=3,
            )
            disable_spinbox_mousewheel(spinbox)
        return panel

    def _build_boltz_server_workspace(self, tab: ttk.Frame) -> None:
        content, canvas = _make_scrollable_workspace(
            tab,
            background="#fbfbfb",
        )
        self._workspace_scroll_canvases["boltz_server"] = canvas
        self.boltz_server_main_page = ttk.Frame(content)
        self.boltz_server_main_page.pack(fill="both", expand=True)
        self.boltz_server_details_page = ttk.Frame(content)
        self._boltz_server_details_active = False
        self._boltz_detail_search_binding_added = False
        self._boltz_server_summary_gate = LatestRequestGate()
        self.boltz_server_detail_page_number = 1
        self.boltz_server_detail_page_size = 100
        self.boltz_server_detail_rows: list[dict[str, Any]] = []
        self._boltz_detail_download_busy = False
        tab = self.boltz_server_main_page

        preferences = self.application_settings
        try:
            boltz_port = (
                int(preferences.boltz_server_ssh_port)
                if preferences.boltz_server_ssh_port
                else 0
            )
        except ValueError:
            boltz_port = 0
        profile = BoltzServerProfile(
            host=preferences.boltz_server_host,
            port=boltz_port,
            username=preferences.boltz_server_username,
            authentication=(
                "password"
                if preferences.boltz_server_authentication == "password"
                else "ssh_key"
            ),
            private_key_path=preferences.boltz_server_private_key_path,
            remote_workspace=preferences.boltz_server_remote_workspace,
            directory_layout=preferences.boltz_server_directory_layout,
            target_slug=preferences.boltz_server_target_slug,
            boltz_executable=preferences.boltz_server_executable,
            cache_dir=preferences.boltz_server_cache_dir,
            scheduler=(
                "slurm" if preferences.boltz_server_scheduler == "slurm" else "direct"
            ),
            slurm_partition=preferences.boltz_server_slurm_partition,
            slurm_account=preferences.boltz_server_slurm_account,
            slurm_qos=preferences.boltz_server_slurm_qos,
        )
        self.boltz_server_host = tk.StringVar(value=profile.host)
        self.boltz_server_port = tk.StringVar(
            value=_configured_server_port_text(preferences.boltz_server_ssh_port)
        )
        self.boltz_server_username = tk.StringVar(value=profile.username)
        self.boltz_server_authentication = tk.StringVar(value=profile.authentication)
        self.boltz_server_private_key = tk.StringVar(value=profile.private_key_path)
        self.boltz_server_password = tk.StringVar()
        self.boltz_server_workspace = tk.StringVar(value=profile.remote_workspace)
        self.boltz_server_executable = tk.StringVar(value=profile.boltz_executable)
        self.boltz_server_cache = tk.StringVar(value=profile.cache_dir)
        self.boltz_server_scheduler = tk.StringVar(value=profile.scheduler)
        self.boltz_server_partition = tk.StringVar(value=profile.slurm_partition)
        self.boltz_server_account = tk.StringVar(value=profile.slurm_account)
        self.boltz_server_qos = tk.StringVar(value=profile.slurm_qos)
        self.boltz_server_cpus = tk.StringVar(value="8")
        self.boltz_server_memory = tk.StringVar(value="48")
        self.boltz_server_time = tk.StringVar(value="12:00:00")
        self.boltz_server_gpus = tk.StringVar(value="1")
        self.boltz_server_job_name = tk.StringVar()
        self.boltz_server_history = tk.StringVar()
        self.boltz_server_project_search = tk.StringVar()
        self.boltz_server_project_filter = tk.StringVar(value="all")
        self.boltz_server_project_page_size = tk.StringVar(value="10")
        self.boltz_server_project_page_text = tk.StringVar(value="0 个任务")
        self.boltz_server_project_storage_text = tk.StringVar(value="任务占用：0 B")
        self.boltz_server_runtime_status = tk.StringVar(value="所选任务总时长：未选择任务")
        self._boltz_server_sync_in_progress = False
        self._boltz_server_operation_busy = False
        self._boltz_server_summary_loading = False
        self.boltz_server_project_page = 1
        self.boltz_server_projects: list[BoltzRemoteJob] = []
        self.boltz_server_visible_projects: list[BoltzRemoteJob] = []
        preferred_result_mode = preferences.boltz_server_result_mode
        if preferred_result_mode not in BOLTZ_RESULT_MODE_ORDER:
            preferred_result_mode = "balanced"
        self.boltz_server_result_mode = tk.StringVar(value=preferred_result_mode)
        self.boltz_server_result_mode_display = tk.StringVar()
        self.boltz_server_download_dir = tk.StringVar(
            value=preferences.boltz_server_download_dir
        )
        self.boltz_server_status = tk.StringVar()
        self.boltz_server_session: ParamikoBoltzSession | None = None
        self.boltz_server_service: BoltzRemoteService | None = None
        self.boltz_server_current_job: BoltzRemoteJob | None = None
        self.boltz_server_download_destination = tk.StringVar()
        self._refresh_boltz_server_download_destination()
        self.boltz_server_checked_job_ids: set[str] = set()
        self.boltz_server_mark_store = RankedResultMarkStore(
            self.project_root / "workspace" / "settings" / "boltz_result_marks.json"
        )

        connection = ttk.LabelFrame(
            tab, text="服务器登录", padding=14, style="Section.TLabelframe"
        )
        connection.pack(fill="x", pady=(12, 0), padx=(4, 4))
        connection.columnconfigure(1, weight=1)
        ttk.Label(connection, text="服务器地址").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(connection, textvariable=self.boltz_server_host).grid(
            row=0, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="SSH 端口").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(
            connection, from_=1, to=65535, width=8, textvariable=self.boltz_server_port
        ).grid(row=1, column=1, sticky="w", padx=(8, 0), pady=4)
        ttk.Label(connection, text="用户名").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(connection, textvariable=self.boltz_server_username).grid(
            row=2, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="认证方式").grid(row=3, column=0, sticky="w", pady=4)
        auth = ttk.Frame(connection)
        auth.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=4)
        ttk.Radiobutton(
            auth,
            text="SSH 私钥",
            variable=self.boltz_server_authentication,
            value="ssh_key",
            command=self._boltz_server_auth_changed,
        ).pack(side="left")
        ttk.Radiobutton(
            auth,
            text="密码",
            variable=self.boltz_server_authentication,
            value="password",
            command=self._boltz_server_auth_changed,
        ).pack(side="left", padx=(10, 0))
        ttk.Label(connection, text="私钥文件").grid(row=4, column=0, sticky="w", pady=4)
        key_row = ttk.Frame(connection)
        key_row.grid(row=4, column=1, sticky="ew", padx=(8, 0), pady=4)
        key_row.columnconfigure(0, weight=1)
        self.boltz_server_key_entry = ttk.Entry(key_row, textvariable=self.boltz_server_private_key)
        self.boltz_server_key_entry.grid(row=0, column=0, sticky="ew")
        self.boltz_server_key_button = ttk.Button(
            key_row, text="选择…", command=self._choose_boltz_server_key
        )
        self.boltz_server_key_button.grid(row=0, column=1, padx=(8, 0))
        ttk.Label(connection, text="密码 / 口令").grid(row=5, column=0, sticky="w", pady=4)
        self.boltz_server_password_entry = ttk.Entry(
            connection, textvariable=self.boltz_server_password, show="●"
        )
        self.boltz_server_password_entry.grid(
            row=5, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="工作目录").grid(row=6, column=0, sticky="w", pady=4)
        ttk.Entry(connection, textvariable=self.boltz_server_workspace).grid(
            row=6, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="Boltz 程序").grid(row=7, column=0, sticky="w", pady=4)
        ttk.Entry(connection, textvariable=self.boltz_server_executable).grid(
            row=7, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="模型缓存").grid(row=8, column=0, sticky="w", pady=4)
        ttk.Entry(connection, textvariable=self.boltz_server_cache).grid(
            row=8, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(connection, text="调度方式").grid(row=9, column=0, sticky="w", pady=4)
        scheduler = ttk.Frame(connection)
        scheduler.grid(row=9, column=1, sticky="w", padx=(8, 0), pady=4)
        ttk.Radiobutton(
            scheduler,
            text="直接运行",
            variable=self.boltz_server_scheduler,
            value="direct",
        ).pack(side="left")
        ttk.Radiobutton(
            scheduler,
            text="Slurm",
            variable=self.boltz_server_scheduler,
            value="slurm",
        ).pack(side="left", padx=(10, 0))
        connection_actions = ttk.Frame(connection)
        connection_actions.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(
            connection_actions,
            text="保存资料",
            command=self._save_boltz_server_profile,
        ).pack(side="left")
        self.boltz_server_login_button = ttk.Button(
            connection_actions,
            text="登录",
            command=self._login_boltz_server,
            style="Accent.TButton",
        )
        self.boltz_server_login_button.pack(side="left", padx=(8, 0))
        self.boltz_server_logout_button = ttk.Button(
            connection_actions,
            text="退出登录",
            command=self._logout_boltz_server,
            state="disabled",
        )
        self.boltz_server_logout_button.pack(side="left", padx=(8, 0))
        ttk.Button(
            connection_actions,
            text="导出安装包",
            command=self._export_boltz_server_setup,
        ).pack(side="left", padx=(8, 0))
        projects = ttk.LabelFrame(
            tab, text="服务器任务", padding=14, style="Section.TLabelframe"
        )
        projects.pack(fill="both", expand=True, pady=(10, 0), padx=(4, 4))
        project_toolbar = ttk.Frame(projects)
        project_toolbar.pack(fill="x")
        ttk.Label(project_toolbar, text="搜索任务").pack(side="left")
        project_search = ttk.Entry(
            project_toolbar,
            textvariable=self.boltz_server_project_search,
            width=34,
        )
        project_search.pack(side="left", fill="x", expand=True, padx=(8, 0))
        project_search.bind("<KeyRelease>", self._filter_boltz_server_projects)
        project_refresh = ttk.Frame(projects)
        project_refresh.pack(fill="x", pady=(8, 0))
        self.boltz_server_sync_button = ttk.Button(
            project_refresh,
            text="同步",
            command=self._sync_boltz_server_projects,
            state="disabled",
        )
        self.boltz_server_sync_button.pack(side="left")

        status_controls = ttk.Frame(projects)
        status_controls.pack(fill="x", pady=(8, 0))
        for label, value in (
            ("全部", "all"),
            ("已完成", "completed"),
            ("运行中", "active"),
            ("失败", "failed"),
            ("已停止", "cancelled"),
        ):
            ttk.Radiobutton(
                status_controls,
                text=label,
                variable=self.boltz_server_project_filter,
                value=value,
                command=self._reset_boltz_server_project_page,
            ).pack(side="left", padx=(0, 8))
        project_actions = ttk.Frame(projects)
        project_actions.pack(fill="x", pady=(8, 0))
        self.boltz_server_delete_button = ttk.Button(
            project_actions,
            text="删除任务",
            command=self._delete_boltz_server_job,
            state="disabled",
        )
        self.boltz_server_delete_button.pack(side="left")
        self.boltz_server_cancel_button = ttk.Button(
            project_actions,
            text="停止任务",
            command=self._cancel_boltz_server_job,
            state="disabled",
        )
        self.boltz_server_cancel_button.pack(side="left", padx=(8, 0))
        self.boltz_server_details_button = ttk.Button(
            project_actions,
            text="详情",
            command=self._open_boltz_server_project_details,
            state="disabled",
        )
        self.boltz_server_details_button.pack(side="left", padx=(8, 0))
        download_controls = ttk.Frame(projects)
        download_controls.pack(fill="x", pady=(8, 0))
        ttk.Label(download_controls, text="下载内容").pack(side="left")
        self.boltz_server_result_mode_picker = ttk.Combobox(
            download_controls,
            textvariable=self.boltz_server_result_mode_display,
            state="readonly",
            width=34,
        )
        self.boltz_server_result_mode_picker.pack(side="left", padx=(8, 10))
        self.boltz_server_result_mode_picker.bind(
            "<<ComboboxSelected>>",
            self._select_boltz_result_mode,
        )
        ttk.Checkbutton(
            download_controls,
            text="下载日志",
            variable=self.boltz_include_logs,
            command=self._refresh_boltz_result_mode_options,
        ).pack(side="left")
        self.boltz_server_download_button = ttk.Button(
            download_controls,
            text="下载结果",
            command=self._download_boltz_server_job,
            state="disabled",
        )
        self.boltz_server_download_button.pack(side="right")
        self._refresh_boltz_result_mode_options()

        project_table = ttk.Frame(projects)
        project_table.pack(fill="both", expand=True, pady=(10, 0))
        self.boltz_server_project_tree = self._create_server_project_tree(
            project_table,
            on_select=self._select_boltz_server_project,
            checked_ids=self.boltz_server_checked_job_ids,
            height=10,
        )
        self.boltz_server_project_tree.bind(
            "<Double-1>",
            self._open_boltz_server_project_details,
        )

        project_footer = ttk.Frame(projects)
        project_footer.pack(fill="x", pady=(10, 0))
        self.boltz_server_refresh_button = self.boltz_server_sync_button
        ttk.Label(
            project_footer,
            textvariable=self.boltz_server_project_storage_text,
            foreground=_TEXT_SECONDARY,
        ).pack(side="left")
        ttk.Label(project_footer, textvariable=self.boltz_server_project_page_text).pack(
            side="right", padx=(12, 0)
        )
        self.boltz_server_next_page_button = ttk.Button(
            project_footer,
            text="下一页",
            command=lambda: self._change_boltz_server_project_page(1),
            state="disabled",
        )
        self.boltz_server_next_page_button.pack(side="right", padx=(8, 0))
        self.boltz_server_previous_page_button = ttk.Button(
            project_footer,
            text="上一页",
            command=lambda: self._change_boltz_server_project_page(-1),
            state="disabled",
        )
        self.boltz_server_previous_page_button.pack(side="right")
        ttk.Combobox(
            project_footer,
            textvariable=self.boltz_server_project_page_size,
            values=("10", "20", "50"),
            state="readonly",
            width=5,
        ).pack(side="right", padx=(8, 4))
        ttk.Label(project_footer, text="每页").pack(side="right")
        self.boltz_server_project_page_size.trace_add(
            "write", lambda *_args: self._reset_boltz_server_project_page()
        )

        self._build_boltz_manual_pair_controls(
            tab,
            context="server",
            action_text="生成并上传提交",
            action_command=lambda: self._submit_manual_boltz_server_job(context="server"),
        )
        self._build_boltz_general_batch_controls(
            tab,
            action_text="生成并提交",
            action_command=self._submit_boltz_general_batch_server_job,
        )
        task = ttk.LabelFrame(tab, text="新建任务", padding=14, style="Section.TLabelframe")
        task.pack(fill="x", pady=(10, 0), padx=(4, 4))
        task.columnconfigure(1, weight=1)
        ttk.Label(task, text="YAML / 文件夹").grid(row=0, column=0, sticky="w", pady=4)
        remote_input_row = ttk.Frame(task)
        remote_input_row.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=4)
        remote_input_row.columnconfigure(0, weight=1)
        ttk.Entry(remote_input_row, textvariable=self.boltz_input).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(remote_input_row, text="文件…", command=self._choose_boltz_input_file).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(remote_input_row, text="文件夹…", command=self._choose_boltz_input_folder).grid(
            row=0, column=2, padx=(8, 0)
        )
        ttk.Label(task, text="任务名称").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(task, textvariable=self.boltz_server_job_name).grid(
            row=1, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(task, text="预测参数").grid(row=2, column=0, sticky="nw", pady=4)
        preset_controls = self._build_boltz_sampling_controls(task, row=2, column=1)
        ttk.Button(
            preset_controls,
            text="高级参数…",
            command=self._open_boltz_advanced_settings,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Label(task, text="CPU / 内存").grid(row=3, column=0, sticky="w", pady=4)
        cpu_memory = ttk.Frame(task)
        cpu_memory.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=4)
        cpu_spinbox = ttk.Spinbox(
            cpu_memory, from_=1, to=128, width=7, textvariable=self.boltz_server_cpus
        )
        cpu_spinbox.pack(side="left")
        memory_spinbox = ttk.Spinbox(
            cpu_memory, from_=4, to=1024, width=8, textvariable=self.boltz_server_memory
        )
        memory_spinbox.pack(side="left", padx=(8, 0))
        ttk.Label(task, text="GPU / 时限").grid(row=4, column=0, sticky="w", pady=4)
        gpu_time = ttk.Frame(task)
        gpu_time.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=4)
        gpu_spinbox = ttk.Spinbox(
            gpu_time, from_=0, to=8, width=7, textvariable=self.boltz_server_gpus
        )
        gpu_spinbox.pack(side="left")
        for resource_spinbox in (cpu_spinbox, memory_spinbox, gpu_spinbox):
            disable_spinbox_mousewheel(resource_spinbox)
        ttk.Entry(gpu_time, width=12, textvariable=self.boltz_server_time).pack(
            side="left", padx=(8, 0)
        )
        ttk.Label(task, text="Slurm 分区").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(task, textvariable=self.boltz_server_partition).grid(
            row=5, column=1, sticky="ew", padx=(8, 0), pady=4
        )
        ttk.Label(task, text="账户 / QoS").grid(row=6, column=0, sticky="w", pady=4)
        slurm_extra = ttk.Frame(task)
        slurm_extra.grid(row=6, column=1, sticky="ew", padx=(8, 0), pady=4)
        slurm_extra.columnconfigure(0, weight=1)
        slurm_extra.columnconfigure(1, weight=1)
        ttk.Entry(slurm_extra, textvariable=self.boltz_server_account).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Entry(slurm_extra, textvariable=self.boltz_server_qos).grid(
            row=0, column=1, sticky="ew", padx=(8, 0)
        )
        ttk.Label(task, text="下载目录").grid(
            row=7, column=0, sticky="w", pady=4
        )
        download_row = ttk.Frame(task)
        download_row.grid(row=7, column=1, sticky="ew", padx=(8, 0), pady=4)
        download_row.columnconfigure(0, weight=1)
        ttk.Entry(
            download_row,
            textvariable=self.boltz_server_download_destination,
            state="readonly",
        ).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            download_row,
            text="打开文件夹",
            command=lambda: self._open_workspace_destination(
                self.boltz_server_download_destination
            ),
        ).grid(row=0, column=1, padx=(8, 0))
        actions = ttk.Frame(tab)
        actions.pack(fill="x", padx=4, pady=10)
        self.boltz_server_check_button = ttk.Button(
            actions,
            text="检查服务器",
            command=self._check_boltz_server,
            state="disabled",
        )
        self.boltz_server_check_button.pack(side="left")
        self.boltz_server_repair_cuda_button = ttk.Button(
            actions,
            text="修复 CUDA 加速",
            command=self._repair_boltz_server_cuda,
            state="disabled",
        )
        self.boltz_server_repair_cuda_button.pack(side="left", padx=(8, 0))
        self.boltz_server_submit_button = ttk.Button(
            actions,
            text="上传并提交",
            command=self._submit_boltz_server_job,
            state="disabled",
        )
        self.boltz_server_submit_button.pack(side="left", padx=(8, 0))
        status = ttk.LabelFrame(tab, text="服务器状态", padding=12, style="Section.TLabelframe")
        status.pack(fill="both", expand=True, padx=4)
        ttk.Label(status, textvariable=self.boltz_server_status, wraplength=620).pack(
            fill="x", anchor="w"
        )
        ttk.Label(
            status,
            textvariable=self.boltz_server_runtime_status,
            foreground=_TEXT_SECONDARY,
        ).pack(fill="x", anchor="w", pady=(4, 0))
        self.boltz_server_progress = ttk.Progressbar(status, mode="indeterminate")
        self.boltz_server_progress.pack(fill="x", pady=(8, 8))
        self.boltz_server_log = tk.Text(
            status,
            height=7,
            wrap="word",
            bg="#101828",
            fg="#e6edf7",
            insertbackground="white",
            font=("Consolas", 9),
        )
        self.boltz_server_log.pack(fill="both", expand=True)

        self._boltz_server_auth_changed()
        self.boltz_server_status.set(
            "未登录：" + boltz_server_readiness_message(self._current_boltz_server_profile())
        )

    def _current_boltz_server_profile(self) -> BoltzServerProfile:
        try:
            port = int(self.boltz_server_port.get().strip())
        except ValueError:
            port = 0
        return BoltzServerProfile(
            host=self.boltz_server_host.get(),
            port=port,
            username=self.boltz_server_username.get(),
            authentication=(
                "password" if self.boltz_server_authentication.get() == "password" else "ssh_key"
            ),
            private_key_path=self.boltz_server_private_key.get(),
            password=self.boltz_server_password.get(),
            remote_workspace=self.boltz_server_workspace.get(),
            directory_layout=self.boltz_server_directory_layout.get(),
            target_slug=self.boltz_server_target_slug.get(),
            boltz_executable=self.boltz_server_executable.get(),
            cache_dir=self.boltz_server_cache.get(),
            scheduler=("slurm" if self.boltz_server_scheduler.get() == "slurm" else "direct"),
            slurm_partition=self.boltz_server_partition.get(),
            slurm_account=self.boltz_server_account.get(),
            slurm_qos=self.boltz_server_qos.get(),
        )

    def _boltz_server_auth_changed(self) -> None:
        using_key = self.boltz_server_authentication.get() == "ssh_key"
        self.boltz_server_key_entry.configure(state="normal" if using_key else "disabled")
        self.boltz_server_key_button.configure(state="normal" if using_key else "disabled")

    def _choose_boltz_server_key(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择 SSH 私钥",
            filetypes=[("SSH 私钥", "*.pem *.key id_*"), ("所有文件", "*.*")],
        )
        if chosen:
            self.boltz_server_private_key.set(chosen)

    def _choose_boltz_server_download_dir(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择服务器结果下载目录")
        if chosen:
            self.boltz_server_download_dir.set(chosen)

    def _reset_boltz_server_project_page(self) -> None:
        self.boltz_server_project_page = 1
        self._render_boltz_server_projects()

    def _filter_boltz_server_projects(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        self._reset_boltz_server_project_page()

    def _change_boltz_server_project_page(self, delta: int) -> None:
        self.boltz_server_project_page = max(1, self.boltz_server_project_page + delta)
        self._render_boltz_server_projects()

    def _selected_boltz_server_statuses(self) -> set[str]:
        selected = self.boltz_server_project_filter.get()
        if selected == "active":
            return {"submitted", "queued", "pending", "running", "unknown"}
        if selected == "all":
            return set()
        return {selected}

    def _render_boltz_server_projects(self) -> None:
        if not hasattr(self, "boltz_server_project_tree"):
            return
        selected_job_id = (
            self.boltz_server_current_job.job_id
            if self.boltz_server_current_job is not None
            else ""
        )
        try:
            page_size = int(self.boltz_server_project_page_size.get())
        except ValueError:
            page_size = 10
        visible, total, page_count = filter_boltz_remote_jobs(
            self.boltz_server_projects,
            query=self.boltz_server_project_search.get(),
            statuses=self._selected_boltz_server_statuses(),
            page=self.boltz_server_project_page,
            page_size=page_size,
        )
        self.boltz_server_project_page = min(max(1, self.boltz_server_project_page), page_count)
        self.boltz_server_visible_projects = visible
        self.boltz_server_checked_job_ids.intersection_update(
            job.job_id for job in self.boltz_server_projects
        )
        tree = self.boltz_server_project_tree
        _reconcile_tree_rows(
            tree,
            [
                (
                    job.job_id,
                    self._server_project_values(
                        job, checked=job.job_id in self.boltz_server_checked_job_ids
                    ),
                )
                for job in visible
            ],
        )
        if total:
            start = (self.boltz_server_project_page - 1) * page_size + 1
            end = start + len(visible) - 1
            text = (
                f"{start}–{end} / {total} 个任务　"
                f"第 {self.boltz_server_project_page}/{page_count} 页"
            )
        else:
            text = "0 个任务"
        self.boltz_server_project_page_text.set(text)
        self.boltz_server_project_storage_text.set(
            "任务占用："
            + format_storage_size(sum(max(0, job.size_bytes) for job in self.boltz_server_projects))
        )
        self.boltz_server_previous_page_button.configure(
            state="normal" if self.boltz_server_project_page > 1 else "disabled"
        )
        self.boltz_server_next_page_button.configure(
            state=(
                "normal" if self.boltz_server_project_page < page_count and total else "disabled"
            )
        )
        selected_job = next(
            (job for job in visible if job.job_id == selected_job_id),
            None,
        )
        self.boltz_server_current_job = selected_job
        self._refresh_boltz_server_download_destination()
        for job_id in self.boltz_server_checked_job_ids:
            if tree.exists(job_id):
                tree.selection_add(job_id)
        if selected_job is not None and tree.exists(selected_job.job_id):
            tree.selection_add(selected_job.job_id)
            tree.focus(selected_job.job_id)
        self._refresh_boltz_result_mode_options()
        self._refresh_boltz_server_runtime_display()

    def _refresh_boltz_result_mode_options(self) -> None:
        mode = self.boltz_server_result_mode.get()
        if mode not in BOLTZ_RESULT_MODE_ORDER:
            mode = "balanced"
            self.boltz_server_result_mode.set(mode)
        labels = boltz_result_mode_labels(
            self._selected_boltz_server_jobs(),
            include_logs=bool(self.boltz_include_logs.get()),
        )
        values = tuple(labels[item] for item in BOLTZ_RESULT_MODE_ORDER)
        self.boltz_server_result_mode_picker.configure(values=values)
        self.boltz_server_result_mode_picker.current(BOLTZ_RESULT_MODE_ORDER.index(mode))
        self.boltz_server_result_mode_display.set(labels[cast(BoltzResultMode, mode)])

    def _select_boltz_result_mode(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        index = self.boltz_server_result_mode_picker.current()
        if 0 <= index < len(BOLTZ_RESULT_MODE_ORDER):
            self.boltz_server_result_mode.set(BOLTZ_RESULT_MODE_ORDER[index])
        self._refresh_boltz_result_mode_options()

    def _select_boltz_server_project(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        selected = self.boltz_server_project_tree.selection()
        if not selected:
            return
        focused = self.boltz_server_project_tree.focus()
        job_id = focused if focused in selected else selected[-1]
        job = next(
            (item for item in self.boltz_server_visible_projects if item.job_id == job_id),
            None,
        )
        if job is None:
            return
        changed_job = (
            self.boltz_server_current_job is None
            or self.boltz_server_current_job.job_id != job.job_id
        )
        self.boltz_server_current_job = job
        self._refresh_boltz_server_download_destination()
        if changed_job:
            self._boltz_server_summary_gate.invalidate()
            self._set_boltz_server_summary_loading(False)
        self._refresh_boltz_server_controls()
        self.boltz_server_history.set(job.job_id)
        self.boltz_server_status.set(
            f"已选择 {job.job_id}；状态：{job.status}，模型：{job.model_count} 个，"
            f"存储：{format_storage_size(job.size_bytes)}。"
        )
        self._refresh_boltz_result_mode_options()
        self._refresh_boltz_server_runtime_display()

    def _selected_boltz_server_jobs(self) -> list[BoltzRemoteJob]:
        if self.boltz_server_checked_job_ids:
            return [
                job
                for job in self.boltz_server_projects
                if job.job_id in self.boltz_server_checked_job_ids
            ]
        return [self.boltz_server_current_job] if self.boltz_server_current_job is not None else []

    def _open_boltz_server_project_details(
        self,
        event: tk.Event[tk.Misc] | None = None,
    ) -> None:
        if event is not None:
            row_id = self.boltz_server_project_tree.identify_row(event.y)
            if row_id:
                self.boltz_server_project_tree.selection_set(row_id)
                self.boltz_server_project_tree.focus(row_id)
                self._select_boltz_server_project()
        service = self.boltz_server_service
        job = self.boltz_server_current_job
        if service is None or job is None:
            return
        if self._boltz_server_operation_busy or self._boltz_server_summary_loading:
            return
        if job.status != "completed":
            messagebox.showinfo(
                "暂时没有可查看的结果",
                "任务完成后才能读取各个候选的置信度并生成排名。",
                parent=self,
            )
            return
        self._set_boltz_server_summary_loading(True)
        request_generation = self._boltz_server_summary_gate.start(job.job_id)
        self.boltz_server_status.set(
            f"正在读取 {job.job_id} 的候选评分；旧任务会自动补生成汇总表……"
        )

        def work() -> None:
            try:
                payload = service.summarize_job(job)
                prepared_review = _prepare_boltz_server_result_review(
                    job,
                    payload,
                    marked_names=self.boltz_server_mark_store.load(job.job_id),
                )
                self.events.put(
                    (
                        "boltz_server_summary",
                        (job, payload, prepared_review, request_generation),
                    )
                )
            except Exception as exc:
                self.events.put(
                    ("boltz_server_summary_error", (job, exc, request_generation))
                )

        threading.Thread(target=work, daemon=True).start()

    def _show_boltz_server_summary(
        self,
        job: BoltzRemoteJob,
        payload: dict[str, Any],
        *,
        prepared_review: RankedResultsReview | None = None,
    ) -> None:
        if prepared_review is None:
            candidates = payload.get("candidates")
            rows = [row for row in candidates if isinstance(row, dict)] if isinstance(
                candidates, list
            ) else []
            marked_names = self.boltz_server_mark_store.load(job.job_id)
            prepared_review = RankedResultsReview(
                rows,
                marked_names=marked_names,
            )
        self.boltz_server_result_review = prepared_review
        self.boltz_server_detail_job = job
        self.boltz_server_detail_page_number = 1
        self._build_boltz_server_details_page()
        self.boltz_server_main_page.pack_forget()
        self.boltz_server_details_page.pack(fill="both", expand=True)
        self._boltz_server_details_active = True

    def _build_boltz_server_details_page(self) -> None:
        page = self.boltz_server_details_page
        for child in page.winfo_children():
            child.destroy()
        review: RankedResultsReview = self.boltz_server_result_review
        job: BoltzRemoteJob = self.boltz_server_detail_job

        header = ttk.Frame(page, padding=(16, 14, 16, 8))
        header.pack(fill="x")
        ttk.Button(header, text="← 返回", command=self._close_boltz_server_details).pack(side="left")
        ttk.Label(
            header,
            text="任务详情",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(side="left", padx=(12, 0))
        ttk.Label(header, text=job.job_id, foreground=_TEXT_SECONDARY).pack(
            side="left", padx=(10, 0)
        )

        controls = ttk.Frame(page, padding=(16, 2, 16, 8))
        controls.pack(fill="x")
        filters = ttk.Frame(controls)
        filters.pack(fill="x")
        actions = ttk.Frame(controls)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Label(filters, text="搜索").pack(side="left")
        search = ttk.Entry(filters, width=32)
        search.pack(side="left", padx=(8, 12))
        ttk.Label(filters, text="排序指标").pack(side="left")
        sort_labels = {column.heading: column.key for column in review.columns}
        sort_value = tk.StringVar(value="pair ipTM（保守）")
        sort_box = ttk.Combobox(
            filters,
            state="readonly",
            width=18,
            values=tuple(sort_labels),
            textvariable=sort_value,
        )
        sort_box.pack(side="left", padx=(8, 4))
        ttk.Button(filters, text="升序", command=lambda: apply_sort(False)).pack(side="left")
        ttk.Button(filters, text="降序", command=lambda: apply_sort(True)).pack(
            side="left", padx=(6, 12)
        )
        self.boltz_server_detail_export_buttons = []
        for label, output_format in (("导出 CSV", "csv"), ("导出 Excel", "xlsx")):
            button = ttk.Button(
                actions,
                text=label,
                command=partial(self._export_server_details, "boltz", output_format),
            )
            button.pack(side="right", padx=(0, 8) if output_format == "xlsx" else 0)
            self.boltz_server_detail_export_buttons.append(button)
        self.boltz_server_detail_mark_button = ttk.Button(
            actions,
            text="标记候选",
            command=self._toggle_boltz_detail_mark,
            state="disabled",
        )
        self.boltz_server_detail_mark_button.pack(side="right", padx=(0, 8))
        self.boltz_server_detail_download_button = ttk.Button(
            actions,
            text="下载所选结构",
            command=self._download_selected_boltz_detail_structure,
            state="disabled",
        )
        self.boltz_server_detail_download_button.pack(side="right", padx=(0, 8))

        table_frame = ttk.Frame(page, padding=(16, 0, 16, 8))
        table_frame.pack(fill="both", expand=True)
        fixed_columns = ("rank", "marked", "candidate_name")
        flexible_columns = tuple(
            column.key for column in review.columns if column.key not in fixed_columns
        )
        fixed_tree = ttk.Treeview(
            table_frame,
            columns=fixed_columns,
            show="headings",
            selectmode="browse",
            style="ServerJobs.Treeview",
        )
        data_tree = ttk.Treeview(
            table_frame,
            columns=flexible_columns,
            show="headings",
            selectmode="browse",
            style="ServerJobs.Treeview",
        )
        vertical = ttk.Scrollbar(table_frame, orient="vertical")
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=data_tree.xview)
        data_tree.configure(xscrollcommand=horizontal.set)
        fixed_tree.grid(row=0, column=0, sticky="nsew")
        data_tree.grid(row=0, column=1, sticky="nsew")
        vertical.grid(row=0, column=2, sticky="ns")
        horizontal.grid(row=1, column=1, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=0)
        table_frame.columnconfigure(1, weight=1)
        fixed_tree.tag_configure("marked", background="#FFF2CC")
        data_tree.tag_configure("marked", background="#FFF2CC")
        self.boltz_server_detail_fixed_tree = fixed_tree
        self.boltz_server_detail_data_tree = data_tree
        self._boltz_detail_syncing = False

        columns_by_key = {column.key: column for column in review.columns}

        def apply_sort_key(key: str) -> None:
            review.sort_by(key)
            sort_value.set(columns_by_key[key].heading)
            self.boltz_server_detail_page_number = 1
            render()

        for tree, keys in ((fixed_tree, fixed_columns), (data_tree, flexible_columns)):
            for key in keys:
                column = columns_by_key[key]
                tree.column(
                    key,
                    width=column.width,
                    minwidth=54,
                    anchor="w" if key == "candidate_name" else "center",
                    stretch=key == "candidate_name",
                )
                tree.heading(key, text=column.heading, command=partial(apply_sort_key, key))

        def sync_selection(source: ttk.Treeview, target: ttk.Treeview) -> None:
            if self._boltz_detail_syncing:
                return
            self._boltz_detail_syncing = True
            try:
                selected = _synchronize_ranked_detail_selection(source, target)
                self.boltz_server_detail_mark_button.configure(
                    state="normal" if selected else "disabled"
                )
                row = _selected_ranked_detail_row(
                    source,
                    target,
                    self.boltz_server_detail_rows,
                )
                self.boltz_server_detail_download_button.configure(
                    state=(
                        "normal"
                        if row is not None
                        and str(row.get("top_model_path", "")).strip()
                        and not getattr(self, "_boltz_detail_download_busy", False)
                        else "disabled"
                    )
                )
            finally:
                self._boltz_detail_syncing = False

        fixed_tree.bind("<<TreeviewSelect>>", lambda _event: sync_selection(fixed_tree, data_tree))
        data_tree.bind("<<TreeviewSelect>>", lambda _event: sync_selection(data_tree, fixed_tree))

        def yscroll(*args: str) -> None:
            fixed_tree.yview(*args)
            data_tree.yview(*args)

        vertical.configure(command=yscroll)

        def on_fixed_yview(first: float, last: float) -> None:
            vertical.set(first, last)
            data_tree.yview_moveto(first)

        fixed_tree.configure(yscrollcommand=on_fixed_yview)

        def on_wheel(event: tk.Event[tk.Misc]) -> str:
            delta = int(getattr(event, "delta", 0))
            units = -1 if delta > 0 else 1
            if int(event.state) & 0x0001:
                data_tree.xview_scroll(units, "units")
            else:
                fixed_tree.yview_scroll(units, "units")
                data_tree.yview_scroll(units, "units")
            return "break"

        for tree in (fixed_tree, data_tree):
            tree.bind("<MouseWheel>", on_wheel)
            tree.bind("<Shift-MouseWheel>", on_wheel)
            tree.bind("<Double-1>", lambda _event: self._toggle_boltz_detail_mark())

        page_text = tk.StringVar()
        page_size_value = tk.StringVar(value=str(self.boltz_server_detail_page_size))
        previous_page_button: ttk.Button
        next_page_button: ttk.Button

        def render() -> None:
            fixed_tree.delete(*fixed_tree.get_children())
            data_tree.delete(*data_tree.get_children())
            result_page = review.page(
                self.boltz_server_detail_page_number,
                page_size=self.boltz_server_detail_page_size,
            )
            self.boltz_server_detail_page_number = result_page.page_number
            for index, row in enumerate(result_page.rows):
                item_id = f"candidate_{index}"
                tag = ("marked",) if row.get("marked") else ()
                fixed_tree.insert(
                    "",
                    "end",
                    iid=item_id,
                    values=tuple(
                        review.display_value(key, row.get(key)) for key in fixed_columns
                    ),
                    tags=tag,
                )
                data_tree.insert(
                    "",
                    "end",
                    iid=item_id,
                    values=tuple(
                        review.display_value(key, row.get(key)) for key in flexible_columns
                    ),
                    tags=tag,
                )
            self.boltz_server_detail_rows = result_page.rows
            page_text.set(
                f"{result_page.first_row_number}-{result_page.last_row_number} / "
                f"{result_page.total_rows}，第 {result_page.page_number} / "
                f"{result_page.total_pages} 页"
            )
            previous_page_button.configure(
                state="normal" if result_page.page_number > 1 else "disabled"
            )
            next_page_button.configure(
                state=(
                    "normal"
                    if result_page.page_number < result_page.total_pages
                    else "disabled"
                )
            )
            self.boltz_server_detail_mark_button.configure(state="disabled")
            self.boltz_server_detail_download_button.configure(state="disabled")

        def apply_sort(descending: bool) -> None:
            review.sort_by(sort_labels[sort_value.get()], descending=descending)
            self.boltz_server_detail_page_number = 1
            render()

        def apply_search(*_args: object) -> None:
            review.set_query(search.get())
            self.boltz_server_detail_page_number = 1
            render()

        def change_page(delta: int) -> None:
            self.boltz_server_detail_page_number += delta
            render()

        def change_page_size(_event: object | None = None) -> None:
            try:
                self.boltz_server_detail_page_size = int(page_size_value.get())
            except ValueError:
                self.boltz_server_detail_page_size = 100
                page_size_value.set("100")
            self.boltz_server_detail_page_number = 1
            render()

        search.bind("<KeyRelease>", apply_search)
        sort_box.bind("<<ComboboxSelected>>", lambda _event: apply_sort(True))
        self._boltz_detail_search = search
        if not self._boltz_detail_search_binding_added:
            self.bind("<Control-f>", self._focus_boltz_detail_search, add="+")
            self._boltz_detail_search_binding_added = True

        footer = ttk.Frame(page, padding=(16, 2, 16, 14))
        footer.pack(fill="x")
        pagination = ttk.Frame(footer)
        pagination.pack(side="right")
        ttk.Label(pagination, text="每页").pack(side="left")
        page_size_box = ttk.Combobox(
            pagination,
            state="readonly",
            width=5,
            values=("50", "100", "200"),
            textvariable=page_size_value,
        )
        page_size_box.pack(side="left", padx=(6, 10))
        page_size_box.bind("<<ComboboxSelected>>", change_page_size)
        previous_page_button = ttk.Button(
            pagination,
            text="上一页",
            command=lambda: change_page(-1),
        )
        previous_page_button.pack(side="left")
        next_page_button = ttk.Button(
            pagination,
            text="下一页",
            command=lambda: change_page(1),
        )
        next_page_button.pack(side="left", padx=(6, 10))
        ttk.Label(pagination, textvariable=page_text).pack(side="left")
        self._boltz_detail_render = render
        render()

    def _close_boltz_server_details(self) -> None:
        self.boltz_server_details_page.pack_forget()
        self.boltz_server_main_page.pack(fill="both", expand=True)
        self._boltz_server_details_active = False

    def _focus_boltz_detail_search(self, _event: tk.Event[tk.Misc]) -> str | None:
        if not self._boltz_server_details_active:
            return None
        self._boltz_detail_search.focus_set()
        self._boltz_detail_search.selection_range(0, "end")
        return "break"

    def _selected_boltz_detail_candidate_name(self) -> str | None:
        row = self._selected_boltz_detail_row()
        if row is None:
            return None
        return str(row.get("candidate_name", "")).strip() or None

    def _toggle_boltz_detail_mark(self) -> None:
        candidate_name = self._selected_boltz_detail_candidate_name()
        if not candidate_name:
            return
        review: RankedResultsReview = self.boltz_server_result_review
        review.toggle_mark(candidate_name)
        self.boltz_server_mark_store.save(
            self.boltz_server_detail_job.job_id,
            review.marked_names,
        )
        self._boltz_detail_render()

    def _export_server_details(self, engine: str, output_format: str) -> None:
        if engine == "af3":
            review = self.af3_server_result_review
            status = self.af3_server_status
            export_builder: Callable[[RankedResultsReview], RankedResultsReview] = partial(
                _prepare_af3_server_result_export,
                self.af3_server_detail_job,
            )
        elif engine == "boltz":
            review = self.boltz_server_result_review
            status = self.boltz_server_status
            export_builder = partial(
                _prepare_boltz_server_result_export,
                self.boltz_server_detail_job,
            )
        else:
            raise ValueError(f"不支持的预测引擎：{engine}")
        if output_format == "csv":
            extension = ".csv"
            filetypes = [("CSV 文件", "*.csv")]
            format_label = "CSV"
        elif output_format == "xlsx":
            extension = ".xlsx"
            filetypes = [("Excel 工作簿", "*.xlsx")]
            format_label = "Excel"
        else:
            raise ValueError(f"不支持的导出格式：{output_format}")
        destination = filedialog.asksaveasfilename(
            parent=self,
            title=f"导出任务详情 {format_label}",
            defaultextension=extension,
            filetypes=filetypes,
        )
        if not destination:
            return
        self._set_server_detail_export_busy(engine, True)
        status.set("正在整理任务详情并导出……")

        def work() -> None:
            try:
                export_review = export_builder(review)
                path = (
                    export_review.export_csv(Path(destination))
                    if output_format == "csv"
                    else export_review.export_xlsx(Path(destination))
                )
                self.events.put(
                    ("server_project_details_exported", (engine, format_label, path))
                )
            except Exception as exc:
                self.events.put(("server_project_details_export_error", (engine, exc)))

        threading.Thread(target=work, daemon=True).start()

    def _set_server_detail_export_busy(self, engine: str, busy: bool) -> None:
        busy_engines = self.__dict__.setdefault(
            "_server_detail_export_busy_engines", set()
        )
        if busy:
            busy_engines.add(engine)
        else:
            busy_engines.discard(engine)
        buttons = getattr(self, f"{engine}_server_detail_export_buttons", ())
        for button in buttons:
            button.configure(state="disabled" if busy else "normal")

    def _refresh_boltz_server_runtime_display(self) -> None:
        if not hasattr(self, "boltz_server_runtime_status"):
            return
        current = self.boltz_server_current_job
        if current is None:
            self.boltz_server_runtime_status.set("所选任务总时长：未选择任务")
        else:
            elapsed = boltz_job_elapsed_seconds(current)
            state = (
                "已结束"
                if current.status in {"completed", "failed", "cancelled", "orphaned"}
                else "实时"
            )
            self.boltz_server_runtime_status.set(
                f"所选任务总时长："
                f"{format_elapsed_time(elapsed) if elapsed is not None else '不可用'}"
                f"（{state}）｜进度："
                f"{f'{current.progress_percent}%' if current.progress_percent is not None else '等待服务器日志'}"
                f"｜存储：{format_storage_size(current.size_bytes)}"
            )
        if not hasattr(self, "boltz_server_project_tree"):
            return
        jobs_by_id = {job.job_id: job for job in self.boltz_server_visible_projects}
        for item_id in self.boltz_server_project_tree.get_children():
            job = jobs_by_id.get(str(item_id))
            if job is None:
                continue
            elapsed = boltz_job_elapsed_seconds(job)
            self.boltz_server_project_tree.set(
                item_id,
                "elapsed",
                format_elapsed_time(elapsed) if elapsed is not None else "—",
            )

    def _sync_boltz_server_projects(self, *, automatic: bool = False) -> None:
        if self.boltz_server_service is None or self._boltz_server_sync_in_progress:
            return
        self._boltz_server_sync_in_progress = True
        service = self.boltz_server_service
        profile = self._current_boltz_server_profile()
        if not automatic:
            self._set_boltz_server_busy(True)
            self.boltz_server_status.set(
                f"正在同步服务器任务：{profile.remote_workspace.rstrip('/')}/jobs"
            )

        def work() -> None:
            try:
                jobs = service.sync_jobs(profile)
                self.events.put(("boltz_server_synced", (jobs, automatic)))
            except Exception as exc:
                self.events.put(
                    (
                        "boltz_server_background_sync_error"
                        if automatic
                        else "boltz_server_error",
                        exc,
                    )
                )

        threading.Thread(target=work, daemon=True).start()

    def _delete_boltz_server_job(self) -> None:
        service = self.boltz_server_service
        jobs = self._selected_boltz_server_jobs()
        if service is None or not jobs:
            return
        active = [
            job
            for job in jobs
            if job.status in {"running", "submitted", "queued", "pending"}
        ]
        if active:
            messagebox.showwarning(
                "任务仍在运行",
                f"选中的任务中有 {len(active)} 个仍在运行，请先停止并刷新状态后再删除。",
                parent=self,
            )
            return
        names = "\n".join(f"• {job.job_id}" for job in jobs[:12])
        if len(jobs) > 12:
            names += f"\n……以及另外 {len(jobs) - 12} 个任务"
        confirmed = messagebox.askyesno(
            "永久删除服务器任务",
            (
                f"确定永久删除选中的 {len(jobs)} 个Boltz-2任务吗？\n\n{names}\n\n"
                "服务器上的输入、日志和预测结果都会删除，无法恢复。"
                "已经下载到本机的副本会保留。"
            ),
            icon="warning",
            parent=self,
        )
        if not confirmed:
            return
        profile = self._current_boltz_server_profile()
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set(f"正在删除 {len(jobs)} 个服务器任务……")

        def work() -> None:
            try:
                for job in jobs:
                    service.delete_job(profile, job)
                refreshed = service.sync_jobs(profile)
                self.events.put(
                    ("boltz_server_deleted", ([job.job_id for job in jobs], refreshed))
                )
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _boltz_server_job_ids(self) -> tuple[str, ...]:
        state_dir = self._server_record_dir("b2")
        if not state_dir.is_dir():
            return ()
        paths = sorted(
            state_dir.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        return tuple(path.stem for path in paths)

    def _load_selected_boltz_server_job(self) -> None:
        job_id = self.boltz_server_history.get().strip()
        if not job_id:
            return
        path = self._server_record_dir("b2") / f"{job_id}.json"
        try:
            job = load_boltz_remote_job(path)
        except ValueError as exc:
            messagebox.showerror("任务记录无法读取", str(exc), parent=self)
            return
        self.boltz_server_current_job = job
        self._set_boltz_server_busy(False)
        self.boltz_server_status.set(f"已载入历史任务 {job.job_id}；登录后可刷新或下载。")

    def _export_boltz_server_setup(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择服务器安装包导出位置")
        if not chosen:
            return
        bundle_root = getattr(sys, "_MEIPASS", None)
        source = (
            Path(str(bundle_root)) / "server" / "boltz2"
            if bundle_root
            else self.project_root / "server" / "boltz2"
        )
        destination = Path(chosen) / "KYNO_Boltz2_Server_Setup"
        try:
            shutil.copytree(source, destination, dirs_exist_ok=True)
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        self.boltz_server_status.set(f"服务器安装包已导出：{destination}")
        _open_path(destination)

    def _save_boltz_server_profile(self) -> None:
        try:
            path = self._persist_application_settings()
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存服务器资料", str(exc), parent=self)
            return
        self.boltz_server_status.set(f"资料已保存：{path.name}")
        self.application_settings_status.set(f"已保存：{path}")

    def _set_boltz_server_busy(self, busy: bool) -> None:
        self._boltz_server_operation_busy = busy
        self._refresh_boltz_server_controls()

    def _set_boltz_server_summary_loading(self, loading: bool) -> None:
        if getattr(self, "_boltz_server_summary_loading", False) == loading:
            return
        self._boltz_server_summary_loading = loading
        self._refresh_boltz_server_controls()

    def _refresh_boltz_server_controls(self) -> None:
        busy = self._boltz_server_operation_busy or self._boltz_server_summary_loading
        if busy:
            self.boltz_server_progress.stop()
            self.boltz_server_progress.configure(mode="indeterminate", maximum=100, value=0)
            self.boltz_server_progress.start(12)
        else:
            self.boltz_server_progress.stop()
            self.boltz_server_progress.configure(mode="indeterminate", maximum=100, value=0)
        connected = self.boltz_server_service is not None
        has_job = self.boltz_server_current_job is not None
        action_jobs = self._selected_boltz_server_jobs()
        self.boltz_server_login_button.configure(
            state="disabled" if busy or connected else "normal"
        )
        self.boltz_server_logout_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.boltz_server_check_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.boltz_server_repair_cuda_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.boltz_server_submit_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        self.boltz_server_sync_button.configure(
            state="normal" if connected and not busy else "disabled"
        )
        selected_status = (
            self.boltz_server_current_job.status
            if self.boltz_server_current_job is not None
            else ""
        )
        self.boltz_server_cancel_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and any(
                    job.status in {"submitted", "queued", "pending", "running"}
                    for job in action_jobs
                )
                else "disabled"
            )
        )
        self.boltz_server_download_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and any(job.status == "completed" for job in action_jobs)
                else "disabled"
            )
        )
        self.boltz_server_details_button.configure(
            state=(
                "normal"
                if connected
                and has_job
                and not busy
                and selected_status == "completed"
                else "disabled"
            )
        )
        self.boltz_server_delete_button.configure(
            state=(
                "normal"
                if connected
                and not busy
                and bool(action_jobs)
                and all(
                    job.status not in {"submitted", "queued", "pending", "running"}
                    for job in action_jobs
                )
                else "disabled"
            )
        )

    def _show_boltz_server_transfer_progress(
        self,
        phase: str,
        done: int,
        total: int,
    ) -> None:
        self.boltz_server_progress.stop()
        percent = 100 if total <= 0 else min(100, max(0, round(done * 100 / total)))
        self.boltz_server_progress.configure(
            mode="determinate",
            maximum=100,
            value=percent,
        )
        label = "上传 YAML" if phase == "upload" else "下载结果"
        self.boltz_server_status.set(
            f"{label}：{percent}%｜{format_storage_size(done)} / {format_storage_size(total)}"
        )

    def _append_boltz_server_log(self, message: str) -> None:
        if message:
            self.boltz_server_log.insert("end", message.rstrip() + "\n")
            self.boltz_server_log.see("end")

    def _login_boltz_server(self) -> None:
        profile = self._current_boltz_server_profile()
        readiness = boltz_server_readiness_message(profile)
        if readiness:
            messagebox.showerror("服务器资料不完整", readiness, parent=self)
            return
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set("正在通过 SSH 登录服务器……")

        def work() -> None:
            try:
                session = ParamikoBoltzSession.connect(
                    profile,
                    known_hosts_path=self.project_root
                    / "workspace"
                    / "settings"
                    / "ssh_known_hosts",
                )
                self.events.put(("boltz_server_connected", session))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _logout_boltz_server(self) -> None:
        self._boltz_server_summary_gate.invalidate()
        if self.boltz_server_session is not None:
            self.boltz_server_session.close()
        self.boltz_server_session = None
        self.boltz_server_service = None
        self._boltz_server_sync_in_progress = False
        self._set_boltz_server_summary_loading(False)
        self._set_boltz_server_busy(False)
        self.boltz_server_status.set("已退出登录。")

    def _invalidate_boltz_server_connection(self) -> None:
        """Release a broken transport so the next login always creates a fresh session."""

        self._boltz_server_summary_gate.invalidate()
        session = self.boltz_server_session
        self.boltz_server_session = None
        self.boltz_server_service = None
        self._boltz_server_sync_in_progress = False
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        self._set_boltz_server_summary_loading(False)
        self._set_boltz_server_busy(False)

    def _check_boltz_server(self) -> None:
        if self.boltz_server_service is None:
            return
        service = self.boltz_server_service
        profile = self._current_boltz_server_profile()
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set("正在检查 Boltz、GPU、目录和调度器……")

        def work() -> None:
            try:
                result = service.check_environment(profile)
                self.events.put(("boltz_server_environment", result))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _repair_boltz_server_cuda(self) -> None:
        if self.boltz_server_service is None:
            return
        proceed = messagebox.askyesno(
            "修复 CUDA 加速",
            "KYNO 将在当前 Boltz Python 环境中联网安装与 PyTorch CUDA 主版本匹配的 "
            "NVIDIA cuEquivariance 组件，然后执行导入验证。\n\n"
            "不会修改或删除服务器上的预测任务和实验数据。是否继续？",
            parent=self,
        )
        if not proceed:
            return
        service = self.boltz_server_service
        profile = self._current_boltz_server_profile()
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set("正在安装并验证 cuEquivariance CUDA 加速组件……")

        def work() -> None:
            try:
                result = service.repair_cuda_kernels(profile)
                self.events.put(("boltz_server_cuda_repaired", result))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _boltz_server_resources(self) -> BoltzRemoteResources:
        try:
            resources = BoltzRemoteResources(
                cpus=int(self.boltz_server_cpus.get()),
                memory_gb=int(self.boltz_server_memory.get()),
                time_limit=self.boltz_server_time.get().strip(),
                gpus=int(self.boltz_server_gpus.get()),
            )
        except ValueError as exc:
            raise ValueError("CPU、内存和 GPU 数量必须填写整数。") from exc
        if resources.cpus < 1 or resources.memory_gb < 1 or resources.gpus < 0:
            raise ValueError("CPU/内存必须大于 0，GPU 不能小于 0。")
        if not re.fullmatch(r"\d{1,3}:\d{2}:\d{2}", resources.time_limit):
            raise ValueError("最长时间请填写 HH:MM:SS，例如 12:00:00。")
        return resources

    def _submit_boltz_server_job(self) -> None:
        if self.boltz_server_service is None:
            return
        try:
            input_value = self.boltz_input.get().strip()
            validate_boltz_yaml_input(input_value)
            job_name = normalize_job_name(self.boltz_server_job_name.get())
            self.boltz_server_job_name.set(job_name)
            options = self._boltz_options_from_controls(input_value, "remote-output")
            seeds = (
                self._current_boltz_seed_values()
                if "boltz_seed_count" in self.__dict__
                else (options.seed if options.seed is not None else 0,)
            )
            resources = self._boltz_server_resources()
        except Exception as exc:
            messagebox.showerror("任务参数不完整", str(exc), parent=self)
            return
        service = self.boltz_server_service
        profile = self._current_boltz_server_profile()
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set("正在上传 YAML 并提交 Boltz-2 任务……")

        def work() -> None:
            try:
                submitted = []
                for seed in seeds:
                    child_name = (
                        normalize_job_name(f"{job_name}_seed{seed}")
                        if len(seeds) > 1
                        else job_name
                    )
                    submitted.append(
                        service.submit(
                            profile,
                            options=replace(options, seed=seed),
                            resources=resources,
                            job_id=child_name,
                            progress_callback=lambda phase, done, total: self.events.put(
                                ("boltz_server_transfer_progress", (phase, done, total))
                            ),
                        )
                    )
                self.events.put(("boltz_server_submitted", tuple(submitted)))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _refresh_boltz_server_job(self) -> None:
        if self.boltz_server_service is None or self.boltz_server_current_job is None:
            return
        service = self.boltz_server_service
        job = self.boltz_server_current_job
        self._set_boltz_server_busy(True)

        def work() -> None:
            try:
                refreshed = service.refresh(job)
                log = service.tail_log(refreshed)
                self.events.put(("boltz_server_refreshed", (refreshed, log)))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _cancel_boltz_server_job(self) -> None:
        if self.boltz_server_service is None:
            return
        service = self.boltz_server_service
        jobs = [
            job
            for job in self._selected_boltz_server_jobs()
            if job.status in {"submitted", "queued", "pending", "running", "unknown"}
        ]
        if not jobs:
            return
        if not messagebox.askyesno(
            "停止服务器任务",
            f"确定停止选中的 {len(jobs)} 个Boltz-2任务吗？\n已生成的文件会保留。",
            parent=self,
        ):
            return
        self._set_boltz_server_busy(True)

        def work() -> None:
            try:
                cancelled = [service.cancel(job) for job in jobs]
                self.events.put(("boltz_server_cancelled", cancelled))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _download_boltz_server_job(self) -> None:
        if self.boltz_server_service is None:
            return
        service = self.boltz_server_service
        jobs = [job for job in self._selected_boltz_server_jobs() if job.status == "completed"]
        if not jobs:
            return
        result_mode = cast(BoltzResultMode, self.boltz_server_result_mode.get())
        if result_mode not in BOLTZ_RESULT_MODE_ORDER:
            result_mode = "balanced"
            self.boltz_server_result_mode.set(result_mode)
        self._set_boltz_server_busy(True)
        self.boltz_server_status.set(f"正在生成并下载 {len(jobs)} 个任务的结果……")

        def work() -> None:
            try:
                paths: list[Path] = []
                for index, job in enumerate(jobs, start=1):
                    self.events.put(
                        ("boltz_server_batch_progress", (index, len(jobs), job.job_id))
                    )
                    paths.append(
                        service.download(
                            job,
                            self._download_parent(job.job_id, engine="b2"),
                            include_logs=self.boltz_include_logs.get(),
                            result_mode=result_mode,
                            progress_callback=lambda phase, done, total: self.events.put(
                                ("boltz_server_transfer_progress", (phase, done, total))
                            ),
                        )
                    )
                self.events.put(("boltz_server_downloaded", paths))
            except Exception as exc:
                self.events.put(("boltz_server_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _boltz_provider_config(self) -> BoltzProviderConfig:
        return BoltzProviderConfig(
            provider=self.boltz_provider.get(),  # type: ignore[arg-type]
            wsl_distribution=self.boltz_wsl_distribution.get().strip() or "Ubuntu-24.04",
            executable=self.boltz_executable.get().strip(),
            cache_dir=self.boltz_cache.get().strip(),
        )

    def _append_boltz_log(self, message: str) -> None:
        self.boltz_log.insert("end", message.rstrip() + "\n")
        self.boltz_log.see("end")

    def _set_boltz_busy(self, busy: bool) -> None:
        self._boltz_local_operation_busy = busy
        self.boltz_check_button.configure(state="disabled" if busy else "normal")
        self.boltz_run_button.configure(state="disabled" if busy else "normal")
        self.boltz_stop_button.configure(state="normal" if busy else "disabled")
        if busy:
            self.boltz_progress.stop()
            self.boltz_progress.configure(mode="indeterminate", maximum=100, value=0)
            self.boltz_progress.start(12)
        else:
            self.boltz_progress.stop()
            self.boltz_progress.configure(mode="indeterminate", maximum=100, value=0)

    def _begin_boltz_runtime_tracking(self) -> None:
        self._boltz_started_at = time.monotonic()
        self._boltz_finished_at = None
        self._refresh_boltz_runtime_status()

    def _finish_boltz_runtime_tracking(self) -> None:
        if self._boltz_started_at is not None and self._boltz_finished_at is None:
            self._boltz_finished_at = time.monotonic()
        self._refresh_boltz_runtime_status()

    def _refresh_boltz_runtime_status(self) -> None:
        if not hasattr(self, "boltz_runtime_status"):
            return
        if self._boltz_started_at is None:
            self.boltz_runtime_status.set("任务总时长：未开始")
            return
        effective_now = self._boltz_finished_at or time.monotonic()
        state = "已结束" if self._boltz_finished_at is not None else "运行中"
        self.boltz_runtime_status.set(
            f"任务总时长：{format_elapsed_time(effective_now - self._boltz_started_at)}"
            f"（{state}，每秒更新）"
        )

    def _refresh_boltz_advanced_summary(self) -> None:
        compact_label = "｜计算5个后仅留第1名" if self.boltz_retain_top_model_only.get() else ""
        msa_label = "在线 MSA" if self.boltz_use_msa_server.get() else "单序列 MSA"
        self.boltz_advanced_summary.set(
            f"{self.boltz_accelerator.get().upper()}｜设备 {self.boltz_devices.get()}｜"
            f"预处理线程 {self.boltz_preprocessing_threads.get()}｜{msa_label}{compact_label}"
        )

    def _boltz_online_msa_changed(self) -> None:
        if self.boltz_use_msa_server.get() and not messagebox.askyesno(
            "启用在线 MSA",
            "在线 MSA 会把蛋白序列发送到 MSA 服务。是否继续？",
            parent=self,
        ):
            self.boltz_use_msa_server.set(False)
        self._refresh_boltz_advanced_summary()

    def _open_boltz_advanced_settings(self) -> None:
        dialog = tk.Toplevel(self)
        dialog.title("Boltz-2 高级参数")
        dialog.transient(self)
        fit_window_to_screen(
            dialog,
            desired_width=620,
            desired_height=620,
            minimum_width=540,
            minimum_height=500,
        )
        scroll_content, _canvas = _make_scrollable_workspace(dialog)
        frame = ttk.Frame(scroll_content, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="计算设备").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Combobox(
            frame,
            textvariable=self.boltz_accelerator,
            values=("gpu", "cpu"),
            state="readonly",
            width=14,
        ).grid(row=0, column=1, sticky="w", pady=6)

        ttk.Label(frame, text="设备数量").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Spinbox(frame, from_=1, to=8, textvariable=self.boltz_devices, width=14).grid(
            row=1, column=1, sticky="w", pady=6
        )

        ttk.Label(frame, text="预处理线程").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Spinbox(
            frame,
            from_=1,
            to=64,
            textvariable=self.boltz_preprocessing_threads,
            width=14,
        ).grid(row=2, column=1, sticky="w", pady=6)
        ttk.Checkbutton(
            frame,
            text="兼容模式",
            variable=self.boltz_no_kernels,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 4))
        ttk.Checkbutton(
            frame,
            text="覆盖同名结果",
            variable=self.boltz_override,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            frame,
            text="在线 MSA",
            variable=self.boltz_use_msa_server,
            command=self._boltz_online_msa_changed,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            frame,
            text="推理势能",
            variable=self.boltz_use_potentials,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            frame,
            text="完整 PAE",
            variable=self.boltz_write_full_pae,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            frame,
            text="完整 PDE",
            variable=self.boltz_write_full_pde,
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            frame,
            text="仅保留最佳模型",
            variable=self.boltz_retain_top_model_only,
        ).grid(row=9, column=0, columnspan=2, sticky="w", pady=(12, 4))
        ttk.Checkbutton(
            frame,
            text="删除中间文件",
            variable=self.boltz_remove_processed,
        ).grid(row=10, column=0, columnspan=2, sticky="w", pady=(8, 4))
        ttk.Checkbutton(
            frame,
            text="保留运行日志",
            variable=self.boltz_include_logs,
        ).grid(row=11, column=0, columnspan=2, sticky="w", pady=(8, 4))
        controls = ttk.Frame(frame)
        controls.grid(row=12, column=0, columnspan=2, sticky="ew", pady=(14, 0))

        def save() -> None:
            try:
                self._boltz_options_from_controls("input", "output")
            except ValueError as exc:
                messagebox.showerror("高级设置无效", str(exc), parent=dialog)
                return
            self._refresh_boltz_advanced_summary()
            dialog.destroy()

        ttk.Button(controls, text="保存", command=save, style="Accent.TButton").pack(side="left")
        ttk.Button(controls, text="取消", command=dialog.destroy).pack(side="left", padx=(8, 0))

    def _boltz_options_from_controls(self, input_path: str, output_dir: str) -> BoltzRunOptions:
        def positive_integer(value: str, label: str, maximum: int) -> int:
            try:
                number = int(value.strip())
            except ValueError as exc:
                raise ValueError(f"{label}必须是整数") from exc
            if not 1 <= number <= maximum:
                raise ValueError(f"{label}必须在 1–{maximum} 之间")
            return number

        seed = self._current_boltz_seed_values()[0]
        return BoltzRunOptions(
            input_path=input_path,
            output_dir=output_dir,
            preset=self.boltz_preset.get(),  # type: ignore[arg-type]
            accelerator=self.boltz_accelerator.get(),  # type: ignore[arg-type]
            devices=positive_integer(self.boltz_devices.get(), "设备数量", 8),
            max_parallel_samples=positive_integer(
                self.boltz_max_parallel_samples.get(), "样本并行上限", 16
            ),
            preprocessing_threads=positive_integer(
                self.boltz_preprocessing_threads.get(), "预处理线程", 64
            ),
            output_format=self.boltz_output_format.get(),  # type: ignore[arg-type]
            seed=seed,
            recycling_steps=positive_integer(
                self.boltz_num_recycles.get(), "循环次数", 999
            ),
            sampling_steps=positive_integer(
                self.boltz_num_sampling_steps.get(), "采样步数", 9999
            ),
            diffusion_samples=positive_integer(
                self.boltz_num_diffusion_samples.get(), "扩散样本", 999
            ),
            no_kernels=self.boltz_no_kernels.get(),
            override=self.boltz_override.get(),
            use_msa_server=self.boltz_use_msa_server.get(),
            use_potentials=self.boltz_use_potentials.get(),
            write_full_pae=self.boltz_write_full_pae.get(),
            write_full_pde=self.boltz_write_full_pde.get(),
            retain_top_model_only=self.boltz_retain_top_model_only.get(),
            remove_processed=self.boltz_remove_processed.get(),
            include_logs=self.boltz_include_logs.get(),
        )

    def _current_boltz_seed_values(self) -> tuple[int, ...]:
        """Expand Boltz's single-seed CLI into deterministic independent jobs."""

        try:
            first_seed = int(self.boltz_seed.get().strip())
            seed_count_variable = getattr(self, "boltz_seed_count", None)
            seed_count = int(seed_count_variable.get().strip()) if seed_count_variable else 1
        except ValueError as exc:
            raise ValueError("起始种子和种子数必须是整数") from exc
        return expand_seed_values(first_seed, seed_count)

    def _prepare_manual_boltz_input(
        self,
        *,
        context: Literal["local", "server"] = "local",
        notify: bool = True,
    ) -> Path | None:
        """Create one native Boltz YAML from the shared protein-entity editor."""

        try:
            entities = cast(
                PredictionEntityList,
                getattr(self, f"boltz_{context}_entities"),
            ).entities(use_template=False)
            task = PredictionTask(
                name=self.boltz_manual_job_name.get(),
                entities=entities,
            )
            destination = (
                self._research_workspace_paths().prepared_b2
                / "manual"
                / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            )
            input_dir = write_boltz_prediction_batch(
                destination,
                tasks=(task,),
                msa_mode="auto" if self.boltz_use_msa_server.get() else "empty",
            )
            paths = sorted(input_dir.glob("*.yaml"))
            if len(paths) != 1:
                raise ValueError("单条任务必须生成且只生成一个 YAML")
            path = paths[0]
        except (OSError, ValueError) as exc:
            messagebox.showerror("单条任务无效", str(exc), parent=self)
            return None
        self.boltz_input.set(str(path))
        if notify:
            messagebox.showinfo(
                "已生成 Boltz YAML",
                f"已写入：\n{path}",
                parent=self,
            )
        return path

    def _run_manual_boltz_prediction(
        self,
        *,
        context: Literal["local", "server"] = "local",
    ) -> None:
        if self._prepare_manual_boltz_input(context=context, notify=False) is None:
            return
        self._run_boltz_prediction()

    def _submit_manual_boltz_server_job(
        self,
        *,
        context: Literal["local", "server"] = "server",
    ) -> None:
        if self._prepare_manual_boltz_input(context=context, notify=False) is None:
            return
        if not self.boltz_server_job_name.get().strip():
            self.boltz_server_job_name.set(self.boltz_manual_job_name.get().strip())
        self._submit_boltz_server_job()

    def _choose_boltz_general_batch_source(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择三模型通用横向批量预测表",
            filetypes=[
                ("批量预测表", "*.csv *.tsv *.xlsx *.xlsm"),
                ("CSV/TSV", "*.csv *.tsv"),
                ("Excel", "*.xlsx *.xlsm"),
                ("所有文件", "*.*"),
            ],
        )
        if chosen:
            self.boltz_general_batch_source.set(chosen)

    def _save_boltz_general_batch_template(self) -> None:
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="保存三模型通用横向批量预测表模板",
            defaultextension=".csv",
            initialfile="prediction_tasks_horizontal_template.csv",
            filetypes=[
                ("CSV（Excel可直接打开）", "*.csv"),
                ("Excel 工作簿", "*.xlsx"),
            ],
        )
        if not chosen:
            return
        try:
            path = write_prediction_batch_template(Path(chosen))
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("批量模板生成失败", str(exc), parent=self)
            return
        self.boltz_general_batch_source.set(str(path))
        messagebox.showinfo(
            "已生成批量模板",
            f"已保存：\n{path}",
            parent=self,
        )

    def _prepare_boltz_general_batch(
        self,
        *,
        notify: bool = True,
    ) -> Path | None:
        batch_name = self.boltz_general_batch_name.get().strip() or "boltz_batch"
        source = self.boltz_general_batch_source.get().strip()
        try:
            tasks = read_prediction_batch(Path(source), engine="boltz2")
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            destination = (
                self._research_workspace_paths().prepared_b2
                / "batches"
                / f"{normalize_job_name(batch_name)}_{timestamp}"
            )
            input_dir = write_boltz_prediction_batch(
                destination,
                tasks=tasks,
                msa_mode="auto" if self.boltz_use_msa_server.get() else "empty",
            )
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("Boltz-2 批量 YAML 生成失败", str(exc), parent=self)
            return None
        self.boltz_input.set(str(input_dir))
        if notify:
            messagebox.showinfo(
                "已生成 Boltz-2 批量任务",
                f"输入目录：\n{input_dir}\n\n已生成 {len(tasks)} 个 YAML。",
                parent=self,
            )
        return input_dir

    def _run_boltz_general_batch_prediction(self) -> None:
        if self._prepare_boltz_general_batch(notify=False) is None:
            return
        self._run_boltz_prediction()

    def _submit_boltz_general_batch_server_job(self) -> None:
        if self._prepare_boltz_general_batch(notify=False) is None:
            return
        if not self.boltz_server_job_name.get().strip():
            self.boltz_server_job_name.set(self.boltz_general_batch_name.get().strip())
        self._submit_boltz_server_job()

    def _choose_boltz_input_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择 Boltz YAML",
            filetypes=[("Boltz YAML", "*.yaml *.yml"), ("所有文件", "*.*")],
        )
        if chosen:
            self.boltz_input.set(chosen)

    def _choose_boltz_input_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择 Boltz 输入文件夹")
        if chosen:
            self.boltz_input.set(chosen)

    def _choose_boltz_output(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择 Boltz 输出文件夹")
        if chosen:
            self.boltz_output.set(chosen)

    def _check_boltz_environment(self) -> None:
        self._set_boltz_busy(True)
        self.boltz_stop_button.configure(state="disabled")
        self.boltz_status.set("正在检查 Boltz、CUDA 和模型文件……")

        def work() -> None:
            try:
                status = inspect_boltz_environment(self._boltz_provider_config())
                self.events.put(("boltz_environment", status))
            except Exception as exc:
                self.events.put(("boltz_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _run_boltz_prediction(self) -> None:
        input_value = self.boltz_input.get().strip()
        if not input_value:
            messagebox.showerror("信息不完整", "请选择 Boltz 输入位置。", parent=self)
            return
        task_name = boltz_task_name_from_input(input_value)
        output_value = str(
            self._research_workspace_paths().new_task_results_parent(
                task_name,
                engine="b2",
            )
        )
        self.boltz_local_result_destination.set(output_value)
        if not input_value.startswith("/") and not Path(input_value).exists():
            messagebox.showerror("输入不存在", f"找不到：\n{input_value}", parent=self)
            return
        try:
            yaml_count: int | None = None
            if not input_value.startswith("/"):
                yaml_count = validate_boltz_yaml_input(input_value)
            options = self._boltz_options_from_controls(input_value, output_value)
            seeds = (
                self._current_boltz_seed_values()
                if "boltz_seed_count" in self.__dict__
                else (options.seed if options.seed is not None else 0,)
            )
        except (OSError, ValueError) as exc:
            messagebox.showerror("Boltz-2 输入或设置无效", str(exc), parent=self)
            return
        self.boltz_cancel_event = threading.Event()
        self.boltz_process = None
        self._begin_boltz_runtime_tracking()
        self._set_boltz_busy(True)
        self.boltz_status.set("正在启动 Boltz-2……")
        input_summary = f"（{yaml_count} 个YAML）" if yaml_count is not None else "（WSL路径）"
        self._append_boltz_log(
            f"输入：{input_value} {input_summary}\n输出：{output_value}\n"
            f"设备：{options.accelerator}；并行：{options.max_parallel_samples}；"
            f"种子：{', '.join(str(seed) for seed in seeds)}"
        )
        provider = self._boltz_provider_config()

        def started(process: Any) -> None:
            self.boltz_process = process

        def work() -> None:
            try:
                results = []
                for seed in seeds:
                    if self.boltz_cancel_event.is_set():
                        break
                    seed_output = (
                        Path(output_value) / f"seed_{seed}"
                        if len(seeds) > 1
                        else Path(output_value)
                    )
                    seed_options = replace(
                        options,
                        seed=seed,
                        output_dir=seed_output,
                    )
                    self.events.put(("boltz_log", f"开始独立种子 {seed}"))
                    results.append(
                        run_boltz_prediction(
                            provider,
                            seed_options,
                            callback=lambda value: self.events.put(("boltz_log", value)),
                            cancel_event=self.boltz_cancel_event,
                            process_started=started,
                        )
                    )
                self.events.put(("boltz_complete", (Path(output_value), tuple(results))))
            except Exception as exc:
                self.events.put(("boltz_error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _stop_boltz_prediction(self) -> None:
        self.boltz_cancel_event.set()
        process = self.boltz_process
        if process is not None and process.poll() is None:
            process.terminate()
        self.boltz_status.set("正在停止 Boltz-2；已生成的结果会保留。")

    def _open_boltz_output(self) -> None:
        path = self.boltz_last_output or Path(self.boltz_local_result_destination.get())
        if path.exists():
            _open_path(path)

    def _build_af3_extract_tab(self, tab: ttk.Frame) -> None:
        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["af3_extract"] = canvas
        tab = content
        self.af3_tool_source = tk.StringVar()
        self.af3_tool_output = tk.StringVar()
        self.af3_tool_status = tk.StringVar()
        self.af3_tool_last_output: Path | None = None
        self.structure_tool_preview: StructureFolderPreview | None = None
        self.structure_tool_selected: set[Path] = set()
        self.structure_tool_visible: list[StructureFileRecord] = []
        self.structure_tool_tree_records: dict[str, StructureFileRecord] = {}
        self.structure_tool_search = tk.StringVar()
        self.structure_tool_format = tk.StringVar(value=STRUCTURE_FORMAT_ALL_LABEL)
        self.structure_tool_role = tk.StringVar(value=STRUCTURE_ROLE_ALL_LABEL)
        self.structure_tool_seed_vars = {seed: tk.BooleanVar(value=True) for seed in range(5)}
        self.structure_tool_other_seed = tk.BooleanVar(value=True)
        self.structure_tool_create_manifest = tk.BooleanVar(value=True)
        self.structure_tool_selection_status = tk.StringVar()
        self.candidate_match_status = tk.StringVar()
        self.candidate_model_zero_matches: tuple[CandidateModelZeroMatch, ...] = ()
        self.candidate_match_mode = tk.StringVar(value="model_zero")
        self.candidate_match_extensions = tk.StringVar(value=".cif,.pdb")

        form = ttk.LabelFrame(tab, text="结构文件位置", padding=14, style="Section.TLabelframe")
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="来源目录").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(form, textvariable=self.af3_tool_source).grid(
            row=0, column=1, sticky="ew", padx=(12, 8), pady=6
        )
        ttk.Button(form, text="选择…", command=self._choose_af3_tool_source).grid(
            row=0, column=2, pady=6
        )
        ttk.Label(form, text="导出目录").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(form, textvariable=self.af3_tool_output).grid(
            row=1, column=1, sticky="ew", padx=(12, 8), pady=6
        )
        ttk.Button(form, text="选择…", command=self._choose_af3_tool_output).grid(
            row=1, column=2, pady=6
        )

        actions = ttk.Frame(tab)
        actions.pack(fill="x", pady=14)
        self.af3_tool_preview_button = ttk.Button(
            actions, text="预览", command=lambda: self._run_af3_file_tool(preview=True)
        )
        self.af3_tool_preview_button.grid(row=0, column=0, sticky="w")
        self.af3_tool_extract_button = ttk.Button(
            actions,
            text="导出所选",
            command=self._export_selected_structure_files,
            style="Accent.TButton",
            state="disabled",
        )
        self.af3_tool_extract_button.grid(row=0, column=1, sticky="w", padx=(10, 0))
        self.af3_tool_compat_button = ttk.Button(
            actions,
            text="整理 CIF",
            command=self._run_compatible_structure_extract,
        )
        self.af3_tool_compat_button.grid(row=0, column=2, sticky="w", padx=(10, 0))
        manifest_check = ttk.Checkbutton(
            actions,
            text="导出清单",
            variable=self.structure_tool_create_manifest,
        )
        manifest_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.af3_tool_open_button = ttk.Button(
            actions, text="打开输出", command=self._open_af3_tool_output, state="disabled"
        )
        self.af3_tool_open_button.grid(row=1, column=2, sticky="w", padx=(10, 0), pady=(8, 0))

        candidate_area = ttk.LabelFrame(
            tab,
            text="候选名单",
            padding=12,
            style="Section.TLabelframe",
        )
        candidate_area.pack(fill="x", pady=(0, 14))
        candidate_text_frame = ttk.Frame(candidate_area)
        candidate_text_frame.pack(fill="x")
        self.candidate_match_text = tk.Text(
            candidate_text_frame,
            height=5,
            wrap="none",
            font=("Consolas", 10),
        )
        candidate_text_scroll = ttk.Scrollbar(
            candidate_text_frame, orient="vertical", command=self.candidate_match_text.yview
        )
        self.candidate_match_text.configure(yscrollcommand=candidate_text_scroll.set)
        self.candidate_match_text.grid(row=0, column=0, sticky="nsew")
        candidate_text_scroll.grid(row=0, column=1, sticky="ns")
        candidate_text_frame.columnconfigure(0, weight=1)
        candidate_options = ttk.Frame(candidate_area)
        candidate_options.pack(fill="x", pady=(8, 0))
        ttk.Label(candidate_options, text="提取模式").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            candidate_options,
            text="model_0 结构",
            value="model_zero",
            variable=self.candidate_match_mode,
            command=self._candidate_match_mode_changed,
        ).grid(row=0, column=1, sticky="w", padx=(10, 0))
        ttk.Radiobutton(
            candidate_options,
            text="任意文件",
            value="generic",
            variable=self.candidate_match_mode,
            command=self._candidate_match_mode_changed,
        ).grid(row=0, column=2, sticky="w", padx=(14, 0))
        ttk.Label(candidate_options, text="文件后缀").grid(
            row=1, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Entry(
            candidate_options,
            textvariable=self.candidate_match_extensions,
            width=24,
        ).grid(row=1, column=1, columnspan=2, sticky="w", padx=(10, 0), pady=(8, 0))
        candidate_actions = ttk.Frame(candidate_area)
        candidate_actions.pack(fill="x", pady=(8, 0))
        ttk.Button(
            candidate_actions,
            text="读取名单…",
            command=self._choose_candidate_match_list,
        ).pack(side="left")
        self.candidate_match_preview_button = ttk.Button(
            candidate_actions,
            text="预览匹配",
            command=self._preview_candidate_model_zero_matches,
            style="Accent.TButton",
        )
        self.candidate_match_preview_button.pack(side="left", padx=(8, 0))
        self.candidate_match_export_button = ttk.Button(
            candidate_actions,
            text="导出匹配",
            command=self._export_candidate_model_zero_matches,
            state="disabled",
        )
        self.candidate_match_export_button.pack(side="left", padx=(8, 0))
        match_table_frame = ttk.Frame(candidate_area)
        match_table_frame.pack(fill="x", pady=(8, 0))
        match_columns = ("candidate", "status", "file", "method")
        self.candidate_match_tree = ttk.Treeview(
            match_table_frame,
            columns=match_columns,
            show="headings",
            height=5,
            style="ServerJobs.Treeview",
        )
        for column, heading, width, stretch in (
            ("candidate", "候选编号", 280, True),
            ("status", "匹配状态", 110, False),
            ("file", "匹配文件", 430, True),
            ("method", "匹配方式", 130, False),
        ):
            self.candidate_match_tree.heading(column, text=heading)
            self.candidate_match_tree.column(
                column, width=width, minwidth=80, stretch=stretch, anchor="w"
            )
        candidate_tree_y = ttk.Scrollbar(
            match_table_frame, orient="vertical", command=self.candidate_match_tree.yview
        )
        candidate_tree_x = ttk.Scrollbar(
            match_table_frame, orient="horizontal", command=self.candidate_match_tree.xview
        )
        self.candidate_match_tree.configure(
            yscrollcommand=candidate_tree_y.set, xscrollcommand=candidate_tree_x.set
        )
        self.candidate_match_tree.grid(row=0, column=0, sticky="nsew")
        candidate_tree_y.grid(row=0, column=1, sticky="ns")
        candidate_tree_x.grid(row=1, column=0, sticky="ew")
        match_table_frame.rowconfigure(0, weight=1)
        match_table_frame.columnconfigure(0, weight=1)
        ttk.Label(
            candidate_area,
            textvariable=self.candidate_match_status,
            foreground=_TEXT_SECONDARY,
        ).pack(fill="x", anchor="w", pady=(8, 0))

        preview_area = ttk.LabelFrame(
            tab, text="文件筛选", padding=12, style="Section.TLabelframe"
        )
        preview_area.pack(fill="both", expand=True)
        filters = ttk.Frame(preview_area)
        filters.pack(fill="x")
        filters.columnconfigure(1, weight=1)
        ttk.Label(filters, text="搜索").grid(row=0, column=0, sticky="w")
        search_entry = ttk.Entry(filters, textvariable=self.structure_tool_search, width=28)
        search_entry.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        search_entry.bind("<KeyRelease>", lambda _event: self._render_structure_file_preview())
        ttk.Label(filters, text="格式").grid(row=1, column=0, sticky="w", pady=(8, 0))
        format_box = ttk.Combobox(
            filters,
            textvariable=self.structure_tool_format,
            values=STRUCTURE_FORMAT_LABELS,
            state="readonly",
            width=7,
        )
        format_box.grid(row=1, column=1, sticky="w", padx=(6, 0), pady=(8, 0))
        format_box.bind(
            "<<ComboboxSelected>>", lambda _event: self._render_structure_file_preview()
        )
        ttk.Label(filters, text="角色").grid(
            row=1, column=2, sticky="w", padx=(14, 0), pady=(8, 0)
        )
        role_box = ttk.Combobox(
            filters,
            textvariable=self.structure_tool_role,
            values=STRUCTURE_ROLE_LABELS,
            state="readonly",
            width=10,
        )
        role_box.grid(row=1, column=3, sticky="w", padx=(6, 0), pady=(8, 0))
        role_box.bind("<<ComboboxSelected>>", lambda _event: self._render_structure_file_preview())
        selection_actions = ttk.Frame(preview_area)
        selection_actions.pack(fill="x", pady=(8, 0))
        ttk.Button(
            selection_actions,
            text="全选结果",
            command=lambda: self._select_visible_structures("all"),
        ).pack(side="left")
        ttk.Button(
            selection_actions,
            text="取消选择",
            command=lambda: self._select_visible_structures("none"),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            selection_actions,
            text="反选结果",
            command=lambda: self._select_visible_structures("invert"),
        ).pack(side="left", padx=(8, 0))

        seed_filters = ttk.Frame(preview_area)
        seed_filters.pack(fill="x", pady=(8, 0))
        ttk.Label(seed_filters, text="模型 / Seed").pack(side="left")
        for seed in range(5):
            ttk.Checkbutton(
                seed_filters,
                text=str(seed),
                variable=self.structure_tool_seed_vars[seed],
                command=self._render_structure_file_preview,
            ).pack(side="left", padx=(8 if seed == 0 else 2, 0))
        ttk.Checkbutton(
            seed_filters,
            text="其他/未识别",
            variable=self.structure_tool_other_seed,
            command=self._render_structure_file_preview,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(seed_filters, text="只看0号", command=self._select_seed_zero_only).pack(
            side="left", padx=(12, 0)
        )
        table_frame = ttk.Frame(preview_area)
        table_frame.pack(fill="both", expand=True, pady=(10, 0))
        columns = ("selected", "name", "format", "seed", "role", "folder", "size")
        self.structure_tool_tree = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            height=12,
            selectmode="extended",
            style="ServerJobs.Treeview",
        )
        for column, heading, width, stretch in (
            ("selected", "选择", 58, False),
            ("name", "文件名", 250, True),
            ("format", "格式", 58, False),
            ("seed", "种子", 58, False),
            ("role", "角色", 74, False),
            ("folder", "相对文件夹", 280, True),
            ("size", "大小", 82, False),
        ):
            self.structure_tool_tree.heading(column, text=heading)
            self.structure_tool_tree.column(
                column,
                width=width,
                minwidth=50,
                stretch=stretch,
                anchor="w" if stretch else "center",
            )
        tree_y = ttk.Scrollbar(
            table_frame, orient="vertical", command=self.structure_tool_tree.yview
        )
        tree_x = ttk.Scrollbar(
            table_frame, orient="horizontal", command=self.structure_tool_tree.xview
        )
        self.structure_tool_tree.configure(yscrollcommand=tree_y.set, xscrollcommand=tree_x.set)
        self.structure_tool_tree.grid(row=0, column=0, sticky="nsew")
        tree_y.grid(row=0, column=1, sticky="ns")
        tree_x.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.structure_tool_tree.bind("<Double-1>", self._toggle_selected_structure_files)
        self.structure_tool_tree.bind("<space>", self._toggle_selected_structure_files)
        ttk.Label(
            preview_area,
            textvariable=self.structure_tool_selection_status,
            foreground=_TEXT_SECONDARY,
        ).pack(fill="x", anchor="w", pady=(8, 0))

        ttk.Label(tab, textvariable=self.af3_tool_status, wraplength=620).pack(
            fill="x", anchor="w", pady=(10, 0)
        )
        self.af3_tool_progress = ttk.Progressbar(
            tab, mode="indeterminate", style="Horizontal.TProgressbar"
        )
        self.af3_tool_progress.pack(fill="x", pady=(8, 0))

    def _choose_af3_tool_source(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择结构文件来源目录")
        if chosen:
            source = Path(chosen)
            self.af3_tool_source.set(chosen)
            if not self.af3_tool_output.get().strip():
                self.af3_tool_output.set(str(source.parent / f"{source.name}_提取结果"))

    def _choose_af3_tool_output(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="选择提取输出文件夹")
        if chosen:
            self.af3_tool_output.set(chosen)

    def _choose_candidate_match_list(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="读取候选编号名单",
            filetypes=[
                ("文本或 CSV", "*.txt *.csv *.tsv"),
                ("所有文件", "*.*"),
            ],
        )
        if not selected:
            return
        path = Path(selected)
        try:
            text = read_candidate_list_text(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法读取候选名单", str(exc), parent=self)
            return
        self.candidate_match_text.delete("1.0", "end")
        self.candidate_match_text.insert("1.0", text)
        self.candidate_match_status.set(
            f"已读取 {path.name}；请选择提取模式后点击“预览精准匹配”。"
        )

    def _candidate_match_ids(self) -> tuple[str, ...]:
        return parse_candidate_identifiers(
            self.candidate_match_text.get("1.0", "end-1c")
        )

    def _candidate_match_mode_changed(self) -> None:
        if self.candidate_match_mode.get() == "model_zero":
            self.candidate_match_extensions.set(".cif,.pdb")
        elif self.candidate_match_extensions.get().strip().casefold() == ".cif,.pdb":
            self.candidate_match_extensions.set("")

    def _candidate_match_extension_filter(self) -> set[str] | None:
        raw_extensions = self.candidate_match_extensions.get().strip()
        if not raw_extensions:
            return None
        extensions: set[str] = set()
        for item in re.split(r"[,;\s]+", raw_extensions):
            suffix = item.strip().casefold()
            if not suffix:
                continue
            extensions.add(suffix if suffix.startswith(".") else f".{suffix}")
        return extensions or None

    def _candidate_match_output_path(self, source: Path) -> Path:
        text = self.af3_tool_output.get().strip()
        if text:
            return Path(text).expanduser()
        suffix = "按名单_model_0" if self.candidate_match_mode.get() == "model_zero" else "按名单匹配文件"
        output = source.parent / f"{source.name}_{suffix}"
        self.af3_tool_output.set(str(output))
        return output

    def _render_candidate_model_zero_matches(self) -> None:
        tree = self.candidate_match_tree
        tree.delete(*tree.get_children())
        status_labels = {
            "matched": "已精确匹配",
            "not_found": "未找到",
            "ambiguous": "多个同等匹配",
        }
        method_labels = {
            "filename_exact": "文件名完整匹配",
            "folder_exact": "文件夹完整匹配",
            "field_exact": "字段精确匹配",
            "multiple_exact_matches": "多个同等匹配",
            "not_found": "未找到",
        }
        for index, match in enumerate(self.candidate_model_zero_matches):
            if match.status == "ambiguous":
                file_text = "；".join(path.as_posix() for path in match.alternative_paths)
            else:
                file_text = match.relative_path or "—"
            tree.insert(
                "",
                "end",
                iid=f"candidate_model_zero_{index}",
                values=(
                    match.candidate_id,
                    status_labels.get(match.status, match.status),
                    file_text,
                    method_labels.get(match.match_method, match.match_method),
                ),
            )

    def _preview_candidate_model_zero_matches(self) -> None:
        source = Path(self.af3_tool_source.get().strip()).expanduser()
        if not source.is_dir():
            messagebox.showerror(
                "目录无效", "请先选择需要检索的来源目录。", parent=self
            )
            return
        candidate_ids = self._candidate_match_ids()
        if not candidate_ids:
            messagebox.showwarning(
                "名单为空",
                "请粘贴候选编号：每行一个编号，或读取 TXT/CSV 名单。",
                parent=self,
            )
            return
        output = self._candidate_match_output_path(source)
        mode = self.candidate_match_mode.get()
        extension_filter = self._candidate_match_extension_filter()
        self._set_af3_tool_busy(True)
        self.candidate_match_status.set(
            f"正在在来源目录中查找 {len(candidate_ids)} 个名单字段…"
        )

        def worker() -> None:
            try:
                if mode == "model_zero":
                    matches = match_candidate_model_zero_files(
                        source,
                        list(candidate_ids),
                        excluded_directory=output,
                    )
                else:
                    matches = match_candidate_files(
                        source,
                        list(candidate_ids),
                        allowed_extensions=extension_filter,
                        excluded_directory=output,
                    )
            except Exception as exc:
                self.events.put(("ui_callback", partial(self._finish_candidate_model_zero_error, exc)))
            else:
                self.events.put(("ui_callback", partial(self._finish_candidate_model_zero_preview, matches)))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_candidate_model_zero_preview(
        self, matches: tuple[CandidateModelZeroMatch, ...]
    ) -> None:
        self._set_af3_tool_busy(False)
        self.candidate_model_zero_matches = matches
        self._render_candidate_model_zero_matches()
        matched_count = sum(match.status == "matched" for match in matches)
        not_found_count = sum(match.status == "not_found" for match in matches)
        ambiguous_count = sum(match.status == "ambiguous" for match in matches)
        self.candidate_match_export_button.configure(
            state="normal" if matched_count else "disabled"
        )
        self.candidate_match_status.set(
            f"预览完成：请求 {len(matches)} 个；精确匹配 {matched_count} 个，"
            f"未找到 {not_found_count} 个，多个同等匹配 {ambiguous_count} 个。"
        )

    def _export_candidate_model_zero_matches(self) -> None:
        matches = self.candidate_model_zero_matches
        if not matches or not any(match.status == "matched" for match in matches):
            messagebox.showwarning(
                "没有可导出的文件",
                "请先预览，并确认至少有一个名单字段精确匹配到文件。",
                parent=self,
            )
            return
        source = Path(self.af3_tool_source.get().strip()).expanduser()
        output = self._candidate_match_output_path(source)
        self._set_af3_tool_busy(True)
        self.candidate_match_status.set("正在导出已精确匹配的文件…")

        create_manifest = self.structure_tool_create_manifest.get()

        def worker() -> None:
            try:
                result = export_candidate_model_zero_matches(
                    matches,
                    output,
                    create_manifest=create_manifest,
                )
            except Exception as exc:
                self.events.put(("ui_callback", partial(self._finish_candidate_model_zero_error, exc)))
            else:
                self.events.put(("ui_callback", partial(self._finish_candidate_model_zero_export, result, output)))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_candidate_model_zero_export(
        self, result: dict[str, object], output: Path
    ) -> None:
        self._set_af3_tool_busy(False)
        self.af3_tool_last_output = output
        self.af3_tool_open_button.configure(state="normal")
        manifest = result.get("manifest")
        manifest_text = f"；清单：{manifest}" if manifest is not None else ""
        message = (
            f"导出完成：已匹配 {result['matched_count']} 个，"
            f"本次复制 {result['copied_count']} 个{manifest_text}"
        )
        self.candidate_match_status.set(message)
        messagebox.showinfo("按名单提取", message, parent=self)

    def _finish_candidate_model_zero_error(self, exc: Exception) -> None:
        self._set_af3_tool_busy(False)
        self.candidate_match_status.set(f"按名单提取失败：{type(exc).__name__}: {exc}")
        messagebox.showerror("按名单提取失败", str(exc), parent=self)

    def _set_af3_tool_busy(self, busy: bool) -> None:
        self._af3_tool_operation_busy = busy
        state = "disabled" if busy else "normal"
        self.af3_tool_preview_button.configure(state=state)
        self.af3_tool_compat_button.configure(state=state)
        if hasattr(self, "candidate_match_preview_button"):
            self.candidate_match_preview_button.configure(state=state)
        if hasattr(self, "candidate_match_export_button"):
            has_matches = bool(
                getattr(self, "candidate_model_zero_matches", ())
                and any(
                    match.status == "matched"
                    for match in self.candidate_model_zero_matches
                )
            )
            self.candidate_match_export_button.configure(
                state=("normal" if not busy and has_matches else "disabled")
            )
        self.af3_tool_extract_button.configure(
            state=("normal" if not busy and self.structure_tool_preview is not None else "disabled")
        )
        if busy:
            self.af3_tool_progress.start(12)
        else:
            self.af3_tool_progress.stop()

    def _append_af3_tool_log(self, message: str) -> None:
        self.af3_tool_status.set(message.strip().splitlines()[-1] if message.strip() else "")

    def _filtered_structure_files(self) -> list[StructureFileRecord]:
        preview = self.structure_tool_preview
        if preview is None:
            return []
        query = self.structure_tool_search.get().strip().casefold()
        format_filter = self.structure_tool_format.get()
        role_filter = self.structure_tool_role.get()
        allowed_seeds = {
            seed for seed, variable in self.structure_tool_seed_vars.items() if variable.get()
        }
        include_other = self.structure_tool_other_seed.get()
        visible: list[StructureFileRecord] = []
        for record in preview.files:
            if query and query not in record.relative_path.casefold():
                continue
            if format_filter != STRUCTURE_FORMAT_ALL_LABEL and record.file_format != format_filter:
                continue
            if role_filter == STRUCTURE_ROLE_MODEL_LABEL and record.role != "model":
                continue
            if role_filter == STRUCTURE_ROLE_TEMPLATE_LABEL and record.role != "template":
                continue
            if record.seed_index in range(5):
                if record.seed_index not in allowed_seeds:
                    continue
            elif not include_other:
                continue
            visible.append(record)
        return visible

    def _render_structure_file_preview(self) -> None:
        if not hasattr(self, "structure_tool_tree"):
            return
        visible = self._filtered_structure_files()
        self.structure_tool_visible = visible
        self.structure_tool_tree_records = {}
        tree = self.structure_tool_tree
        tree.delete(*tree.get_children())
        for index, record in enumerate(visible):
            item_id = f"structure_{index}"
            self.structure_tool_tree_records[item_id] = record
            folder = str(Path(record.relative_path).parent)
            tree.insert(
                "",
                "end",
                iid=item_id,
                values=(
                    "☑" if record.path in self.structure_tool_selected else "☐",
                    record.path.name,
                    record.file_format,
                    record.seed_index if record.seed_index is not None else "—",
                    "模板" if record.role == "template" else "模型",
                    "—" if folder == "." else folder,
                    format_storage_size(record.size_bytes),
                ),
            )
        selected_visible = sum(record.path in self.structure_tool_selected for record in visible)
        selected_total = len(self.structure_tool_selected)
        total = len(self.structure_tool_preview.files) if self.structure_tool_preview else 0
        self.structure_tool_selection_status.set(
            f"当前显示 {len(visible)}/{total} 个；当前筛选已选 {selected_visible} 个；"
            f"全部已选 {selected_total} 个。"
        )

    def _toggle_selected_structure_files(self, _event: tk.Event[tk.Misc] | None = None) -> str:
        item_ids = self.structure_tool_tree.selection()
        for item_id in item_ids:
            record = self.structure_tool_tree_records.get(item_id)
            if record is None:
                continue
            if record.path in self.structure_tool_selected:
                self.structure_tool_selected.remove(record.path)
            else:
                self.structure_tool_selected.add(record.path)
        self._render_structure_file_preview()
        return "break"

    def _select_visible_structures(self, mode: str) -> None:
        for record in self._filtered_structure_files():
            if mode == "all":
                self.structure_tool_selected.add(record.path)
            elif mode == "none":
                self.structure_tool_selected.discard(record.path)
            else:
                if record.path in self.structure_tool_selected:
                    self.structure_tool_selected.remove(record.path)
                else:
                    self.structure_tool_selected.add(record.path)
        self._render_structure_file_preview()

    def _select_seed_zero_only(self) -> None:
        for seed, variable in self.structure_tool_seed_vars.items():
            variable.set(seed == 0)
        self.structure_tool_other_seed.set(False)
        self._render_structure_file_preview()

    def _run_af3_file_tool(self, *, preview: bool) -> None:
        source = Path(self.af3_tool_source.get().strip()).expanduser()
        output_text = self.af3_tool_output.get().strip()
        if not source.is_dir():
            messagebox.showerror("目录无效", "请选择包含 CIF/PDB 的来源目录。", parent=self)
            return
        output = (
            Path(output_text).expanduser()
            if output_text
            else source.parent / f"{source.name}_提取结果"
        )
        self.af3_tool_output.set(str(output))
        self._set_af3_tool_busy(True)
        action = "预览" if preview else "提取"
        self.af3_tool_status.set(f"正在递归{action} CIF/PDB……")

        def worker() -> None:
            try:
                if preview:
                    result: StructureFolderPreview | dict[str, object] = scan_structure_files(
                        source,
                        excluded_directory=output,
                    )
                else:
                    result = extract_af3_model_cifs(source, output)
            except Exception as exc:
                self.events.put(("ui_callback", partial(self._finish_af3_tool_error, exc)))
            else:
                self.events.put(("ui_callback", partial(self._finish_af3_tool, result, preview, output)))

        threading.Thread(target=worker, daemon=True).start()

    def _run_compatible_structure_extract(self) -> None:
        self._run_af3_file_tool(preview=False)

    def _export_selected_structure_files(self) -> None:
        preview = self.structure_tool_preview
        if preview is None:
            messagebox.showwarning("尚未预览", "请先点击“预览识别”。", parent=self)
            return
        visible_paths = {record.path for record in self._filtered_structure_files()}
        records = [
            record
            for record in preview.files
            if record.path in self.structure_tool_selected and record.path in visible_paths
        ]
        if not records:
            messagebox.showwarning(
                "没有可导出的选择",
                "请勾选文件，并确认对应的格式、角色和种子筛选仍然开启。",
                parent=self,
            )
            return
        output_text = self.af3_tool_output.get().strip()
        if output_text:
            output = Path(output_text).expanduser()
        else:
            source = Path(self.af3_tool_source.get().strip()).expanduser()
            output = source.parent / f"{source.name}_提取结果"
            self.af3_tool_output.set(str(output))
        self._set_af3_tool_busy(True)
        self.af3_tool_status.set(f"正在导出所选的 {len(records)} 个结构文件……")

        create_manifest = self.structure_tool_create_manifest.get()

        def worker() -> None:
            try:
                result = export_selected_structure_files(
                    records,
                    output,
                    create_manifest=create_manifest,
                )
            except Exception as exc:
                self.events.put(("ui_callback", partial(self._finish_af3_tool_error, exc)))
            else:
                self.events.put(("ui_callback", partial(self._finish_af3_tool, result, False, output)))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_af3_tool(
        self,
        result: StructureFolderPreview | dict[str, object],
        preview: bool,
        output: Path,
    ) -> None:
        self._set_af3_tool_busy(False)
        if preview:
            assert isinstance(result, StructureFolderPreview)
            self.structure_tool_preview = result
            self.structure_tool_selected = {
                record.path for record in result.files if record.role == "model"
            }
            self._render_structure_file_preview()
            self.af3_tool_extract_button.configure(state="normal")
            message = (
                f"预览完成：共识别 {len(result.files)} 个结构文件；"
                f"CIF {result.cif_count} 个，PDB {result.pdb_count} 个，"
                f"其中模板 {result.template_count} 个。"
            )
        else:
            assert isinstance(result, dict)
            self.af3_tool_last_output = output
            self.af3_tool_open_button.configure(state="normal")
            if "selected_count" in result:
                manifest_text = (
                    f"；清单：{result['manifest']}"
                    if result.get("manifest") is not None
                    else "；未创建导出清单文档"
                )
                message = f"选择导出完成：{result['selected_count']} 个文件{manifest_text}"
            else:
                message = (
                    f"快速整理完成：全部正式CIF {result['model_count']} 个，"
                    f"每任务首个模型 {result['primary_model_count']} 个。"
                )
        self.af3_tool_status.set(message)
        messagebox.showinfo("结构文件提取", message, parent=self)

    def _finish_af3_tool_error(self, exc: Exception) -> None:
        self._set_af3_tool_busy(False)
        self.af3_tool_status.set(f"处理失败：{type(exc).__name__}: {exc}")
        messagebox.showerror("结构文件提取失败", str(exc), parent=self)

    def _open_af3_tool_output(self) -> None:
        if self.af3_tool_last_output and self.af3_tool_last_output.exists():
            _open_path(self.af3_tool_last_output)

    def _build_text_table_tab(self, tab: ttk.Frame) -> None:
        content, canvas = _make_scrollable_workspace(tab)
        self._workspace_scroll_canvases["text_table"] = canvas
        tab = content
        self.text_tool_source = tk.StringVar()
        self.text_tool_delimiter = tk.StringVar(value=next(iter(TEXT_DELIMITER_LABELS)))
        self.text_tool_has_header = tk.BooleanVar(value=False)
        self.text_tool_headers = tk.StringVar()
        self.text_tool_target_name = tk.StringVar()
        self.text_tool_status = tk.StringVar()
        self.text_tool_table: ParsedTextTable | None = None

        file_row = ttk.Frame(tab)
        file_row.pack(fill="x")
        ttk.Label(file_row, text="文本文件", width=10).pack(side="left")
        self.text_tool_source_entry = ttk.Entry(file_row, textvariable=self.text_tool_source)
        self.text_tool_source_entry.pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(file_row, text="选择…", command=self._choose_text_tool_file).pack(
            side="left", padx=(8, 0)
        )

        target_frame = ttk.LabelFrame(
            tab,
            text="固定靶蛋白",
            padding=(10, 8),
        )
        target_frame.pack(fill="x", pady=(10, 0))
        ttk.Label(target_frame, text="名称", width=10).grid(row=0, column=0, sticky="w")
        ttk.Entry(
            target_frame,
            textvariable=self.text_tool_target_name,
            width=24,
        ).grid(row=0, column=1, sticky="w")
        ttk.Label(target_frame, text="序列", width=10).grid(
            row=1, column=0, sticky="nw", pady=(8, 0)
        )
        self.text_tool_target_sequence = tk.Text(
            target_frame,
            height=3,
            wrap="char",
            undo=True,
            font=("Consolas", 9),
        )
        self.text_tool_target_sequence.grid(
            row=1,
            column=1,
            columnspan=2,
            sticky="ew",
            pady=(8, 0),
        )
        self.text_tool_target_sequence.insert("1.0", "")
        target_frame.columnconfigure(2, weight=1)

        controls = ttk.Frame(tab)
        controls.pack(fill="x", pady=(10, 8))
        controls.columnconfigure(1, weight=1)
        ttk.Label(controls, text="分隔符").grid(row=0, column=0, sticky="w")
        ttk.Combobox(
            controls,
            textvariable=self.text_tool_delimiter,
            values=tuple(TEXT_DELIMITER_LABELS),
            state="readonly",
            width=10,
        ).grid(row=0, column=1, sticky="w", padx=(6, 18))
        ttk.Checkbutton(controls, text="首行为表头", variable=self.text_tool_has_header).grid(
            row=0, column=2, sticky="w"
        )
        ttk.Label(controls, text="列名").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(controls, textvariable=self.text_tool_headers, width=36).grid(
            row=1, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=(8, 0)
        )

        text_split = ttk.Panedwindow(tab, orient="vertical")
        text_split.pack(fill="both", expand=True)
        source_frame = ttk.LabelFrame(text_split, text="原始文本", padding=6)
        preview_frame = ttk.LabelFrame(text_split, text="表格预览", padding=6)
        text_split.add(source_frame, weight=2)
        text_split.add(preview_frame, weight=3)

        self.text_tool_input = tk.Text(
            source_frame, height=7, wrap="none", undo=True, font=("Consolas", 9)
        )
        source_y = ttk.Scrollbar(
            source_frame, orient="vertical", command=self.text_tool_input.yview
        )
        source_x = ttk.Scrollbar(
            source_frame, orient="horizontal", command=self.text_tool_input.xview
        )
        self.text_tool_input.configure(yscrollcommand=source_y.set, xscrollcommand=source_x.set)
        self.text_tool_input.grid(row=0, column=0, sticky="nsew")
        source_y.grid(row=0, column=1, sticky="ns")
        source_x.grid(row=1, column=0, sticky="ew")
        source_frame.rowconfigure(0, weight=1)
        source_frame.columnconfigure(0, weight=1)

        self.text_tool_tree = ttk.Treeview(preview_frame, show="headings", height=8)
        preview_y = ttk.Scrollbar(
            preview_frame, orient="vertical", command=self.text_tool_tree.yview
        )
        preview_x = ttk.Scrollbar(
            preview_frame, orient="horizontal", command=self.text_tool_tree.xview
        )
        self.text_tool_tree.configure(yscrollcommand=preview_y.set, xscrollcommand=preview_x.set)
        self.text_tool_tree.grid(row=0, column=0, sticky="nsew")
        preview_y.grid(row=0, column=1, sticky="ns")
        preview_x.grid(row=1, column=0, sticky="ew")
        preview_frame.rowconfigure(0, weight=1)
        preview_frame.columnconfigure(0, weight=1)

        actions = ttk.Frame(tab)
        actions.pack(fill="x", pady=(10, 6))
        ttk.Button(actions, text="预览", command=self._parse_text_tool).grid(
            row=0, column=0, sticky="w"
        )
        self.text_tool_deduplicate_button = ttk.Button(
            actions,
            text="查重…",
            command=self._open_sequence_deduplication_tool,
            state="disabled",
        )
        self.text_tool_deduplicate_button.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.text_tool_xlsx_button = ttk.Button(
            actions, text="导出 Excel", command=self._export_text_tool_xlsx, state="disabled"
        )
        self.text_tool_xlsx_button.grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.text_tool_csv_button = ttk.Button(
            actions, text="导出 CSV", command=self._export_text_tool_csv, state="disabled"
        )
        self.text_tool_csv_button.grid(row=0, column=3, sticky="w", padx=(8, 0))
        self.text_tool_af3_json_button = ttk.Button(
            actions,
            text="导出 JSON（分片）",
            command=self._export_text_tool_af3_json,
            state="disabled",
        )
        self.text_tool_af3_json_button.grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.text_tool_af3_json_all_button = ttk.Button(
            actions,
            text="导出 JSON（全部）",
            command=self._export_text_tool_af3_json_all,
            state="disabled",
        )
        self.text_tool_af3_json_all_button.grid(row=1, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
        self.text_tool_boltz_yaml_button = ttk.Button(
            actions,
            text="导出 YAML",
            command=self._export_text_tool_boltz_yaml,
            state="disabled",
        )
        self.text_tool_boltz_yaml_button.grid(
            row=1,
            column=2,
            sticky="w",
            padx=(8, 0),
            pady=(8, 0),
        )
        ttk.Button(
            actions,
            text="YAML 转 JSON",
            command=self._convert_boltz_yaml_batch_to_json,
        ).grid(row=1, column=3, sticky="w", padx=(8, 0), pady=(8, 0))
        contact_table_button = ttk.Button(
            actions,
            text="接触表转 Excel",
            command=self._open_contact_table_tool,
        )
        contact_table_button.grid(
            row=2,
            column=0,
            columnspan=4,
            sticky="w",
            pady=(8, 0),
        )
        ttk.Label(tab, textvariable=self.text_tool_status, wraplength=620).pack(
            fill="x", anchor="w"
        )

    def _choose_text_tool_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择长文本文件",
            filetypes=[("文本文件", "*.txt *.csv *.tsv *.dat"), ("所有文件", "*.*")],
        )
        if not chosen:
            return
        self._load_text_tool_file(Path(chosen))

    def _accept_dropped_text_tool_file(self, paths: list[str | bytes]) -> None:
        try:
            source = select_dropped_path(
                paths,
                expected_kind="file",
                allowed_suffixes={".txt", ".csv", ".tsv", ".dat"},
            )
        except Exception as exc:
            messagebox.showerror("文本无法读取", str(exc), parent=self)
            return
        self._load_text_tool_file(source)

    def _load_text_tool_file(self, source: Path) -> None:
        try:
            text = read_text_file(source)
        except Exception as exc:
            messagebox.showerror("文本无法读取", str(exc), parent=self)
            return
        self.text_tool_source.set(str(source))
        self.text_tool_headers.set("")
        self.text_tool_table = None
        self.text_tool_deduplicate_button.configure(state="disabled")
        self.text_tool_xlsx_button.configure(state="disabled")
        self.text_tool_csv_button.configure(state="disabled")
        self.text_tool_af3_json_button.configure(state="disabled")
        self.text_tool_af3_json_all_button.configure(state="disabled")
        self.text_tool_boltz_yaml_button.configure(state="disabled")
        self.text_tool_input.delete("1.0", "end")
        self.text_tool_input.insert("1.0", text)
        self.text_tool_status.set(f"已载入 {source.name}")

    def _parse_text_tool(self) -> None:
        delimiter = TEXT_DELIMITER_LABELS[self.text_tool_delimiter.get()]
        custom_headers = [
            value.strip() for value in self.text_tool_headers.get().split(",") if value.strip()
        ]
        try:
            table = parse_text_table(
                self.text_tool_input.get("1.0", "end-1c"),
                delimiter=delimiter,
                has_header=self.text_tool_has_header.get(),
                custom_headers=custom_headers or None,
            )
        except Exception as exc:
            messagebox.showerror("无法生成表格", str(exc), parent=self)
            return
        self.text_tool_table = table
        if not self.text_tool_headers.get().strip():
            self.text_tool_headers.set(", ".join(table.headers))
        self._render_text_tool_preview(table)
        delimiter_label = TEXT_DELIMITER_RESULT_LABELS[table.delimiter]
        self.text_tool_status.set(
            f"解析完成：{len(table.rows)} 行、{len(table.headers)} 列；识别分隔符为{delimiter_label}。"
        )
        self.text_tool_deduplicate_button.configure(state="normal")
        self.text_tool_xlsx_button.configure(state="normal")
        self.text_tool_csv_button.configure(state="normal")
        self.text_tool_af3_json_button.configure(state="normal")
        self.text_tool_af3_json_all_button.configure(state="normal")
        self.text_tool_boltz_yaml_button.configure(state="normal")

    def _render_text_tool_preview(self, table: ParsedTextTable) -> None:
        tree = self.text_tool_tree
        tree.delete(*tree.get_children())
        columns = [f"column_{index}" for index in range(len(table.headers))]
        tree["columns"] = columns
        for column, header in zip(columns, table.headers, strict=True):
            tree.heading(column, text=header)
            tree.column(column, width=420 if "序列" in header else 120, minwidth=80)
        for row in table.rows[:200]:
            tree.insert("", "end", values=row)

    def _open_sequence_deduplication_tool(self) -> None:
        if self.text_tool_table is None:
            messagebox.showwarning("尚未解析", "请先点击“预览”。", parent=self)
            return
        try:
            raw_text = self.text_tool_input.get("1.0", "end-1c")
            source_table = (
                parse_fasta_for_deduplication(raw_text)
                if raw_text.lstrip().startswith(">")
                else self.text_tool_table
            )
            result = deduplicate_protein_table(source_table)
        except Exception as exc:
            messagebox.showerror("无法检查重复序列", str(exc), parent=self)
            return

        dialog = tk.Toplevel(self)
        dialog.title("氨基酸序列查重与去重")
        dialog.transient(self)
        fit_window_to_screen(
            dialog,
            desired_width=1040,
            desired_height=650,
            minimum_width=760,
            minimum_height=500,
        )

        container = ttk.Frame(dialog, padding=16)
        container.pack(fill="both", expand=True)
        ttk.Label(
            container,
            text=(
                f"总行数 {result.total_count}｜去重后保留 {result.unique_count}｜"
                f"重复组 {result.duplicate_group_count}｜可剔除 {result.removed_count}"
            ),
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(fill="x", anchor="w")
        ttk.Label(
            container,
            text="仅完整序列完全相同时判定为重复。",
            foreground=_TEXT_SECONDARY,
            wraplength=700,
        ).pack(fill="x", anchor="w", pady=(6, 12))

        table_frame = ttk.Frame(container)
        table_frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(table_frame, show="headings")
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        columns = [
            "原始行",
            "名称/首列",
            "长度",
            "状态",
            "重复组",
            "重复次数",
            "首次出现行",
            "SHA256短指纹",
        ]
        tree["columns"] = [f"dedup_{index}" for index in range(len(columns))]
        for column, label in zip(tree["columns"], columns, strict=True):
            tree.heading(column, text=label)
            tree.column(
                column,
                width=180 if label == "名称/首列" else 115,
                minwidth=80,
                anchor="w",
            )
        metadata_start = len(source_table.headers)
        for row_index, row in enumerate(
            result.annotated_table.rows[:1000],
            start=1,
        ):
            tree.insert(
                "",
                "end",
                values=[
                    row_index,
                    row[0] if row else "",
                    row[metadata_start],
                    row[metadata_start + 1],
                    row[metadata_start + 2],
                    row[metadata_start + 3],
                    row[metadata_start + 4],
                    row[metadata_start + 5],
                ],
            )

        controls = ttk.Frame(container)
        controls.pack(fill="x", pady=(12, 0))

        def export_table(table: ParsedTextTable, *, marked: bool) -> None:
            suffix = "重复检测结果" if marked else "已去重"
            chosen = filedialog.asksaveasfilename(
                parent=dialog,
                title=f"保存{suffix}",
                initialfile=f"{self._text_tool_default_stem()}_{suffix}.xlsx",
                defaultextension=".xlsx",
                filetypes=[("Excel 工作簿", "*.xlsx"), ("CSV 表格", "*.csv")],
            )
            if not chosen:
                return
            try:
                path = Path(chosen)
                if path.suffix.casefold() == ".csv":
                    write_table_csv(path, table)
                else:
                    if path.suffix.casefold() != ".xlsx":
                        path = path.with_suffix(".xlsx")
                    write_table_xlsx(path, table)
            except Exception as exc:
                messagebox.showerror("导出失败", str(exc), parent=dialog)
                return
            messagebox.showinfo("导出完成", f"结果已保存：\n{path}", parent=dialog)

        def apply_unique_table() -> None:
            self.text_tool_table = result.unique_table
            self.text_tool_headers.set(", ".join(result.unique_table.headers))
            self._render_text_tool_preview(result.unique_table)
            self.text_tool_status.set(
                f"已在当前预览中剔除 {result.removed_count} 条完全重复序列；"
                f"保留 {result.unique_count} 行。原始文本未修改。"
            )
            dialog.destroy()

        ttk.Button(
            controls,
            text="导出带重复标记的表格",
            command=lambda: export_table(result.annotated_table, marked=True),
        ).pack(side="left")
        ttk.Button(
            controls,
            text="导出去重后的表格",
            command=lambda: export_table(result.unique_table, marked=False),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            controls,
            text="应用去重结果到当前预览",
            command=apply_unique_table,
            style="Accent.TButton",
        ).pack(side="right")
        ttk.Button(controls, text="关闭", command=dialog.destroy).pack(side="right", padx=(0, 8))

    def _text_tool_default_stem(self) -> str:
        source = self.text_tool_source.get().strip()
        return f"{Path(source).stem}_表格" if source else "长文本表格"

    def _export_text_tool_xlsx(self) -> None:
        if self.text_tool_table is None:
            messagebox.showwarning("尚未解析", "请先点击“预览”。", parent=self)
            return
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="保存标准 Excel 表格",
            initialfile=f"{self._text_tool_default_stem()}.xlsx",
            defaultextension=".xlsx",
            filetypes=[("Excel 工作簿", "*.xlsx")],
        )
        if chosen:
            try:
                path = write_table_xlsx(Path(chosen), self.text_tool_table)
            except Exception as exc:
                messagebox.showerror("Excel 导出失败", str(exc), parent=self)
                return
            self.text_tool_status.set(f"Excel 已保存：{path}")
            messagebox.showinfo("导出完成", f"Excel 已保存：\n{path}", parent=self)

    def _export_text_tool_csv(self) -> None:
        if self.text_tool_table is None:
            messagebox.showwarning("尚未解析", "请先点击“预览”。", parent=self)
            return
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="保存标准 CSV 表格",
            initialfile=f"{self._text_tool_default_stem()}.csv",
            defaultextension=".csv",
            filetypes=[("CSV 表格", "*.csv")],
        )
        if chosen:
            try:
                path = write_table_csv(Path(chosen), self.text_tool_table)
            except Exception as exc:
                messagebox.showerror("CSV 导出失败", str(exc), parent=self)
                return
            self.text_tool_status.set(f"CSV 已保存：{path}")
            messagebox.showinfo("导出完成", f"CSV 已保存：\n{path}", parent=self)

    def _export_text_tool_af3_json(self) -> None:
        self._export_text_tool_af3_json_with_batch_size(batch_size=AF3_SERVER_BATCH_LIMIT)

    def _export_text_tool_af3_json_all(self) -> None:
        self._export_text_tool_af3_json_with_batch_size(batch_size=None)

    def _export_text_tool_af3_json_with_batch_size(self, *, batch_size: int | None) -> None:
        if self.text_tool_table is None:
            messagebox.showwarning("尚未解析", "请先点击“预览”。", parent=self)
            return
        chosen = filedialog.askdirectory(parent=self, title="选择 AF3 JSON 输出文件夹")
        if not chosen:
            return
        try:
            target_name = self.text_tool_target_name.get().strip()
            if not target_name:
                raise ValueError("请填写靶蛋白名称，例如 IL13")
            target_sequence = self.text_tool_target_sequence.get("1.0", "end-1c")
            source = self.text_tool_source.get().strip()
            name_prefix = Path(source).stem if source else "candidate"
            if batch_size is None:
                name_prefix = f"{name_prefix}_all"
            paths = write_af3_server_json_batches(
                Path(chosen),
                self.text_tool_table,
                target_sequence,
                target_name=target_name,
                name_prefix=name_prefix,
                batch_size=batch_size,
            )
        except Exception as exc:
            messagebox.showerror("AF3 JSON 导出失败", str(exc), parent=self)
            return
        job_count = len(self.text_tool_table.rows)
        names = "\n".join(path.name for path in paths)
        if batch_size is None:
            export_summary = f"全部 {job_count} 个任务已写入 1 个 JSON"
        else:
            export_summary = f"按每份最多{batch_size}条生成 {len(paths)} 个分片"
        self.text_tool_status.set(
            f"JSON 已导出：靶蛋白 {target_name}，{export_summary}。"
        )
        messagebox.showinfo(
            "JSON 导出完成",
            f"靶蛋白：{target_name}\n{export_summary}：\n\n{names}",
            parent=self,
        )

    def _export_text_tool_boltz_yaml(self) -> None:
        if self.text_tool_table is None:
            messagebox.showwarning("尚未解析", "请先点击“预览”。", parent=self)
            return
        chosen = filedialog.askdirectory(parent=self, title="选择 Boltz YAML 输出文件夹")
        if not chosen:
            return
        try:
            target_name = self.text_tool_target_name.get().strip() or "target"
            target_sequence = self.text_tool_target_sequence.get("1.0", "end-1c")
            source = self.text_tool_source.get().strip()
            name_prefix = Path(source).stem if source else "candidate"
            name_column = next(
                (
                    index
                    for index, header in enumerate(self.text_tool_table.headers)
                    if header.strip().casefold() in {"名称", "名字", "id", "name", "candidate_id"}
                ),
                None,
            )
            paths = write_boltz_protein_yaml_batch(
                Path(chosen),
                self.text_tool_table,
                target_sequence,
                target_name=target_name,
                name_column=name_column,
                name_prefix=name_prefix,
                msa_mode="empty",
            )
        except Exception as exc:
            messagebox.showerror("Boltz YAML 导出失败", str(exc), parent=self)
            return
        self.boltz_input.set(chosen)
        self.text_tool_status.set(
            f"已生成 {len(paths)} 个 Boltz YAML。"
        )
        messagebox.showinfo(
            "Boltz YAML 导出完成",
            f"已生成 {len(paths)} 个输入文件。\n"
            "可在左侧“Boltz-2”中直接运行。",
            parent=self,
        )

    def _convert_boltz_yaml_batch_to_json(self) -> None:
        """Merge up to 1,000 portable Boltz YAML jobs into an AF3 Server JSON."""

        source = filedialog.askdirectory(
            parent=self,
            title="选择需要合并的 YAML 文件夹（可含子文件夹）",
        )
        if not source:
            return
        destination = filedialog.asksaveasfilename(
            parent=self,
            title="保存合并后的 AF3 JSON",
            initialfile=f"{Path(source).name}_AF3.json",
            defaultextension=".json",
            filetypes=[("AF3 JSON", "*.json")],
        )
        if not destination:
            return
        try:
            path = write_af3_json_from_boltz_yaml_batch(
                Path(source),
                Path(destination),
                max_jobs=AF3_YAML_BATCH_LIMIT,
            )
            job_count = len(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:
            messagebox.showerror("YAML 转 JSON 失败", str(exc), parent=self)
            return
        self.text_tool_status.set(
            f"YAML 批量转换完成：{job_count} 个任务已写入 {path.name}。"
        )
        messagebox.showinfo(
            "YAML 转 JSON 完成",
            f"已将 {job_count} 个 YAML 任务合并为标准 AF3 JSON：\n{path}",
            parent=self,
        )

    def _drain_events(self) -> None:
        if self.__dict__.get("_destroyed", False):
            return
        try:
            for kind, payload in pending_ui_events(self.events):
                if self.__dict__.get("_destroyed", False):
                    break
                if kind == "ui_callback":
                    payload()
                elif kind == "personal_update_progress":
                    received_bytes, total_bytes, elapsed_seconds = payload
                    percent = (
                        min(max(0, received_bytes), total_bytes) * 100.0 / total_bytes
                        if total_bytes > 0
                        else 0.0
                    )
                    self.personal_update_progress.set(percent)
                    self.personal_update_status.set(
                        _format_personal_update_progress(
                            received_bytes=received_bytes,
                            total_bytes=total_bytes,
                            elapsed_seconds=elapsed_seconds,
                        )
                    )
                elif kind == "personal_update_checked":
                    manual, release = payload
                    self._set_personal_update_busy(False)
                    if release is None:
                        self.personal_update_status.set(f"当前已是最新版本 v{__version__}")
                        if manual:
                            messagebox.showinfo(
                                "KYNO 更新",
                                f"当前 v{__version__} 已是最新版本。",
                                parent=self,
                            )
                        continue
                    self.personal_update_status.set(f"发现新版本 v{release.version}")
                    blocking_reason = self._personal_update_blocking_reason()
                    if blocking_reason is not None:
                        self.personal_update_status.set(
                            f"发现新版本 v{release.version}；当前任务结束后可检查更新"
                        )
                        continue
                    if messagebox.askyesno(
                        "发现 KYNO 新版本",
                        f"发现 v{release.version}。是否现在下载并校验更新？\n\n"
                        "校验通过后，KYNO 会再次询问是否升级。",
                        parent=self,
                    ):
                        self._download_personal_update(release)
                elif kind == "personal_update_downloaded":
                    self._set_personal_update_busy(False)
                    self.personal_update_progress.set(100.0)
                    installer_path, installer_asset = payload
                    installer_path = Path(installer_path)
                    self.personal_update_status.set("更新下载完成且 SHA-256 校验通过")
                    blocking_reason = self._personal_update_blocking_reason()
                    if blocking_reason is not None:
                        messagebox.showwarning(
                            "暂不安装更新",
                            f"{blocking_reason}。请等待任务结束，再重新检查更新。",
                            parent=self,
                        )
                        continue
                    if not messagebox.askyesno(
                        "升级 KYNO",
                        "更新已完成完整性校验。是否退出当前 KYNO 并自动完成升级？\n\n"
                        "升级成功后软件会自动重新打开；服务器上的科研任务不会停止。",
                        parent=self,
                    ):
                        continue
                    try:
                        launch_personal_installer(installer_path, installer_asset)
                    except Exception as exc:
                        self.personal_update_status.set("安装程序未能启动")
                        messagebox.showerror("无法启动更新", str(exc), parent=self)
                        continue
                    self.personal_update_status.set("正在退出并自动升级……")
                    self.destroy()
                    return
                elif kind == "personal_update_error":
                    manual, error = payload
                    self._set_personal_update_busy(False)
                    self._reset_personal_update_progress()
                    self.personal_update_status.set("暂时无法检查或下载更新")
                    if manual:
                        messagebox.showerror("KYNO 更新未完成", str(error), parent=self)
                elif kind == "prediction_structure_downloaded":
                    engine, job_id, candidate_name, receipt = payload
                    if engine == "af3":
                        self._af3_detail_download_busy = False
                        download_status_var = self.af3_server_status
                        details_active = self._af3_server_details_active
                    else:
                        self._boltz_detail_download_busy = False
                        download_status_var = self.boltz_server_status
                        details_active = self._boltz_server_details_active
                    if details_active:
                        self._refresh_prediction_structure_download_button(engine)
                    reused = "；已复用本机相同文件" if receipt.reused_existing else ""
                    download_status_var.set(
                        f"{job_id} / {candidate_name} 的原始预测结构已下载并校验{reused}。"
                    )
                    messagebox.showinfo(
                        "预测结构下载完成",
                        f"文件：{receipt.path}\n"
                        f"大小：{_format_server_storage_size(receipt.size_bytes)}\n"
                        f"SHA-256：{receipt.sha256}\n\n"
                        "这是任务原始预测结构；单体或复合体由该任务输入决定。",
                        parent=self,
                    )
                elif kind == "prediction_structure_download_error":
                    engine, job_id, error = payload
                    if engine == "af3":
                        self._af3_detail_download_busy = False
                        download_status_var = self.af3_server_status
                        details_active = self._af3_server_details_active
                    else:
                        self._boltz_detail_download_busy = False
                        download_status_var = self.boltz_server_status
                        details_active = self._boltz_server_details_active
                    if details_active:
                        self._refresh_prediction_structure_download_button(engine)
                    download_status_var.set(
                        f"{job_id} 的所选预测结构未能下载；未覆盖任何本机文件。"
                    )
                    messagebox.showerror(
                        "预测结构下载失败",
                        str(error) or "服务器没有返回详细错误。",
                        parent=self,
                    )
                elif kind == "server_project_details_exported":
                    engine, format_label, path = payload
                    self._set_server_detail_export_busy(engine, False)
                    detail_status = (
                        self.af3_server_status if engine == "af3" else self.boltz_server_status
                    )
                    detail_status.set(f"任务详情 {format_label} 已导出：{path}")
                elif kind == "server_project_details_export_error":
                    engine, error = payload
                    self._set_server_detail_export_busy(engine, False)
                    detail_status = (
                        self.af3_server_status if engine == "af3" else self.boltz_server_status
                    )
                    detail_status.set("任务详情导出失败；未覆盖原文件。")
                    messagebox.showerror(
                        "任务详情导出失败",
                        str(error) or "没有返回详细错误。",
                        parent=self,
                    )
                elif kind == "af3_server_connected":
                    self.af3_server_session = payload
                    self.af3_server_service = Af3RemoteService(
                        payload,
                        state_dir=self._server_record_dir("af3"),
                    )
                    self._set_af3_server_busy(False)
                    self.af3_server_status.set(
                        "已登录；点击“同步”读取服务器任务。"
                    )
                elif kind == "af3_server_synced":
                    jobs, automatic = payload
                    self._af3_server_sync_in_progress = False
                    self.af3_server_projects = list(jobs)
                    if not automatic:
                        self._set_af3_server_busy(False)
                    self._render_af3_server_projects()
                    if not automatic:
                        self.af3_server_status.set(
                            f"服务器任务同步完成：共 {len(self.af3_server_projects)} 个任务，"
                            f"占用 {format_storage_size(sum(job.size_bytes for job in self.af3_server_projects))}。"
                        )
                elif kind == "af3_server_submitted":
                    submitted = list(payload)
                    if submitted:
                        self.af3_server_current_job = submitted[-1]
                    self._refresh_af3_server_download_destination()
                    self._set_af3_server_busy(False)
                    self.af3_job_status.set(
                        f"已提交 {len(submitted)} 份 AF3 JSON；服务器正在按顺序处理任务。"
                    )
                    self.af3_server_status.set(
                        f"AF3 任务提交完成：{len(submitted)} 个服务器任务已创建。"
                    )
                    self.after(0, lambda: self._sync_af3_server_projects(automatic=True))
                elif kind == "af3_server_deleted":
                    job_ids, jobs = payload
                    deleted_ids = set(job_ids)
                    self.af3_server_projects = list(jobs)
                    self.af3_server_checked_job_ids.difference_update(deleted_ids)
                    if (
                        self.af3_server_current_job is not None
                        and self.af3_server_current_job.job_id in deleted_ids
                    ):
                        self.af3_server_current_job = None
                    self._set_af3_server_busy(False)
                    self._render_af3_server_projects()
                    self.af3_server_status.set(
                        f"已永久删除 {len(deleted_ids)} 个 AlphaFold 服务器任务；"
                        "本机下载副本未删除。"
                    )
                elif kind == "af3_server_cancelled":
                    cancelled = list(payload)
                    if cancelled:
                        self.af3_server_current_job = cancelled[-1]
                    self._set_af3_server_busy(False)
                    self.af3_server_status.set(
                        f"已请求停止 {len(cancelled)} 个任务；已有文件保留。"
                    )
                    self.after(0, self._sync_af3_server_projects)
                elif kind == "af3_server_retried":
                    retried = list(payload)
                    if retried:
                        self.af3_server_current_job = retried[-1]
                    self._set_af3_server_busy(False)
                    self.af3_server_status.set(
                        f"已重新排队 {len(retried)} 个任务的失败分片；已完成分片不会重算。"
                    )
                    self.after(0, self._sync_af3_server_projects)
                elif kind == "af3_server_downloaded":
                    self._set_af3_server_busy(False)
                    path_values, compacted = payload
                    paths = [Path(path_value) for path_value in path_values]
                    suffix = "；服务器已按所选模式瘦身" if compacted else ""
                    self.af3_server_status.set(
                        f"{len(paths)} 个任务的结果已下载并校验{suffix}。"
                    )
                    if paths:
                        open_path = paths[0] if len(paths) == 1 else paths[0].parent
                        os.startfile(open_path)  # type: ignore[attr-defined]
                    if compacted:
                        self.after(0, lambda: self._sync_af3_server_projects(automatic=True))
                elif kind == "af3_server_summary":
                    if len(payload) == 4:
                        job, summary, prepared_review, request_generation = payload
                    else:
                        job, summary, request_generation = payload
                        prepared_review = None
                    if not self._af3_server_summary_gate.is_current(
                        job.job_id,
                        request_generation,
                    ):
                        continue
                    self._set_af3_server_summary_loading(False)
                    self.af3_server_status.set(
                        f"{job.job_id} 的候选评分已汇总；未下载 CIF 或其他大文件。"
                    )
                    if prepared_review is None:
                        self._show_af3_server_summary(job, summary)
                    else:
                        self._show_af3_server_summary(
                            job,
                            summary,
                            prepared_review=prepared_review,
                        )
                elif kind == "af3_server_summary_error":
                    job, error, request_generation = payload
                    if not self._af3_server_summary_gate.is_current(
                        job.job_id,
                        request_generation,
                    ):
                        continue
                    self._set_af3_server_summary_loading(False)
                    self.af3_server_status.set(f"{job.job_id} 的任务详情读取失败。")
                    messagebox.showerror(
                        "任务详情读取失败",
                        str(error) or "服务器没有返回详细错误。",
                        parent=self,
                    )
                elif kind == "af3_server_batch_progress":
                    index, total, job_id = payload
                    self.af3_server_status.set(
                        f"正在下载第 {index}/{total} 个 AlphaFold 任务：{job_id}"
                    )
                elif kind == "af3_server_transfer_progress":
                    phase, done, total = payload
                    self._show_af3_server_transfer_progress(str(phase), int(done), int(total))
                elif kind == "af3_server_background_sync_error":
                    self._af3_server_sync_in_progress = False
                    if is_ssh_connection_failure(payload):
                        self._invalidate_af3_server_connection()
                        self.af3_server_status.set("AlphaFold SSH 连接已断开，请重新登录。")
                    else:
                        self.af3_server_status.set(
                            "后台同步失败；可点击“同步”重新读取任务。"
                        )
                elif kind == "af3_server_error":
                    self._af3_server_sync_in_progress = False
                    self._set_af3_server_busy(False)
                    message = str(payload) or "服务器没有返回详细错误。"
                    if is_ssh_connection_failure(payload):
                        self._invalidate_af3_server_connection()
                        self.af3_server_status.set("AlphaFold SSH 连接已断开，请重新登录。")
                        messagebox.showwarning(
                            "AlphaFold 连接已断开",
                            "已释放失效连接，请点击“登录”建立新的 SSH 会话。\n\n" + message,
                            parent=self,
                        )
                    else:
                        self.af3_server_status.set("AlphaFold 服务器操作失败，请查看原因。")
                        messagebox.showerror("AlphaFold 服务器操作失败", message, parent=self)
                elif kind == "boltz_server_connected":
                    self.boltz_server_session = payload
                    self.boltz_server_service = BoltzRemoteService(
                        payload,
                        state_dir=self._server_record_dir("b2"),
                    )
                    self._set_boltz_server_busy(False)
                    self.boltz_server_status.set(
                        "已登录；点击“同步”读取服务器任务。"
                    )
                    self._append_boltz_server_log("SSH 登录成功。")
                elif kind == "boltz_server_synced":
                    jobs, automatic = payload
                    self._boltz_server_sync_in_progress = False
                    self.boltz_server_projects = list(jobs)
                    if not automatic:
                        self._set_boltz_server_busy(False)
                    self._render_boltz_server_projects()
                    if not automatic:
                        self.boltz_server_status.set(
                            f"服务器任务同步完成：共 {len(self.boltz_server_projects)} 个任务，"
                            f"占用 {format_storage_size(sum(job.size_bytes for job in self.boltz_server_projects))}。"
                        )
                        self._append_boltz_server_log(
                            f"已从服务器同步 {len(self.boltz_server_projects)} 个任务。"
                        )
                elif kind == "boltz_server_environment":
                    self._set_boltz_server_busy(False)
                    if not isinstance(payload, BoltzRemoteEnvironmentStatus):
                        raise TypeError("Boltz-2 服务器环境检查返回了无效结果")
                    message = payload.summary()
                    if not payload.cuda.available:
                        self.boltz_server_status.set(
                            "服务器兼容模式可用；CUDA 加速组件缺失，可点击“修复 CUDA 加速”。"
                        )
                    else:
                        self.boltz_server_status.set("服务器环境可用，可以提交任务。")
                    self._append_boltz_server_log(message)
                    messagebox.showinfo("Boltz-2 服务器检查", message, parent=self)
                elif kind == "boltz_server_cuda_repaired":
                    self._set_boltz_server_busy(False)
                    message = payload.summary()
                    self.boltz_server_status.set(
                        "cuEquivariance CUDA 加速组件已安装并通过导入验证。"
                    )
                    self._append_boltz_server_log(message)
                    messagebox.showinfo("CUDA 加速修复完成", message, parent=self)
                elif kind == "boltz_server_submitted":
                    jobs = tuple(payload) if isinstance(payload, (list, tuple)) else (payload,)
                    if not jobs:
                        raise ValueError("Boltz-2 服务器没有返回已提交任务")
                    self.boltz_server_current_job = jobs[-1]
                    self._refresh_boltz_server_download_destination()
                    self.boltz_server_history.set(jobs[-1].job_id)
                    self._set_boltz_server_busy(False)
                    self.boltz_server_status.set(
                        f"已提交 {len(jobs)} 个独立种子任务。"
                    )
                    self._append_boltz_server_log(
                        "任务编号：" + ", ".join(job.job_id for job in jobs)
                    )
                    self.after(0, self._sync_boltz_server_projects)
                elif kind == "boltz_server_summary":
                    if len(payload) == 4:
                        job, summary, prepared_review, request_generation = payload
                    else:
                        job, summary, request_generation = payload
                        prepared_review = None
                    if not self._boltz_server_summary_gate.is_current(
                        job.job_id,
                        request_generation,
                    ):
                        continue
                    self._set_boltz_server_summary_loading(False)
                    self.boltz_server_status.set(
                        f"{job.job_id} 的候选评分已汇总并按界面分数排列。"
                    )
                    if prepared_review is None:
                        self._show_boltz_server_summary(job, summary)
                    else:
                        self._show_boltz_server_summary(
                            job,
                            summary,
                            prepared_review=prepared_review,
                        )
                elif kind == "boltz_server_summary_error":
                    job, error, request_generation = payload
                    if not self._boltz_server_summary_gate.is_current(
                        job.job_id,
                        request_generation,
                    ):
                        continue
                    self._set_boltz_server_summary_loading(False)
                    self.boltz_server_status.set(
                        f"{job.job_id} 的任务详情读取失败。"
                    )
                    messagebox.showerror(
                        "任务详情读取失败",
                        str(error) or "服务器没有返回详细错误。",
                        parent=self,
                    )
                elif kind == "boltz_server_refreshed":
                    job, log = payload
                    self.boltz_server_current_job = job
                    self._set_boltz_server_busy(False)
                    labels = {
                        "queued": "排队中",
                        "pending": "等待中",
                        "running": "运行中",
                        "completed": "已完成",
                        "failed": "失败",
                        "cancelled": "已停止",
                        "unknown": "暂时无法确认",
                    }
                    self.boltz_server_status.set(
                        f"任务 {job.job_id}：{labels.get(job.status, job.status)}。"
                    )
                    self.boltz_server_projects = [
                        job if item.job_id == job.job_id else item
                        for item in self.boltz_server_projects
                    ]
                    self._render_boltz_server_projects()
                    if log:
                        self._append_boltz_server_log(log)
                elif kind == "boltz_server_cancelled":
                    cancelled = list(payload)
                    if cancelled:
                        self.boltz_server_current_job = cancelled[-1]
                    self._set_boltz_server_busy(False)
                    self.boltz_server_status.set(
                        f"已请求停止 {len(cancelled)} 个任务；已有文件保留。"
                    )
                    self.after(0, self._sync_boltz_server_projects)
                elif kind == "boltz_server_deleted":
                    job_ids, jobs = payload
                    deleted_ids = set(job_ids)
                    self.boltz_server_projects = list(jobs)
                    self.boltz_server_checked_job_ids.difference_update(deleted_ids)
                    if (
                        self.boltz_server_current_job is not None
                        and self.boltz_server_current_job.job_id in deleted_ids
                    ):
                        self.boltz_server_current_job = None
                    self._set_boltz_server_busy(False)
                    self._render_boltz_server_projects()
                    self.boltz_server_status.set(
                        f"已永久删除 {len(deleted_ids)} 个 Boltz-2 服务器任务；"
                        "本机下载副本未删除。"
                    )
                    self._append_boltz_server_log(
                        f"已删除 {len(deleted_ids)} 个服务器任务；任务列表已重新同步。"
                    )
                elif kind == "boltz_server_downloaded":
                    self._set_boltz_server_busy(False)
                    paths = [Path(path_value) for path_value in payload]
                    self.boltz_server_status.set(
                        f"{len(paths)} 个任务的结果已完整下载。"
                    )
                    self._append_boltz_server_log(
                        f"批量下载完成：{len(paths)} 个任务。"
                    )
                    if paths:
                        open_path = paths[0] if len(paths) == 1 else paths[0].parent
                        os.startfile(open_path)  # type: ignore[attr-defined]
                elif kind == "boltz_server_batch_progress":
                    index, total, job_id = payload
                    self.boltz_server_status.set(
                        f"正在下载第 {index}/{total} 个 Boltz-2 任务：{job_id}"
                    )
                elif kind == "boltz_server_transfer_progress":
                    phase, done, total = payload
                    self._show_boltz_server_transfer_progress(str(phase), int(done), int(total))
                elif kind == "boltz_server_background_sync_error":
                    self._boltz_server_sync_in_progress = False
                    message = str(payload) or "服务器没有返回详细错误。"
                    if is_ssh_connection_failure(payload):
                        self._invalidate_boltz_server_connection()
                        self.boltz_server_status.set("Boltz-2 SSH 连接已断开，请重新登录。")
                        self._append_boltz_server_log("后台同步检测到失效 SSH 连接，已安全断开。")
                    else:
                        self._append_boltz_server_log(
                            f"后台同步暂时失败：{type(payload).__name__}: {message}"
                        )
                        self.boltz_server_status.set(
                            "后台同步失败；可点击“同步”重新读取任务。"
                        )
                elif kind == "boltz_server_error":
                    self._boltz_server_sync_in_progress = False
                    self._set_boltz_server_busy(False)
                    message = str(payload) or "服务器没有返回详细错误。"
                    timed_out = isinstance(payload, TimeoutError)
                    self._append_boltz_server_log(f"错误：{type(payload).__name__}: {message}")
                    if is_ssh_connection_failure(payload):
                        self._invalidate_boltz_server_connection()
                        self.boltz_server_status.set("Boltz-2 SSH 连接已断开，请重新登录。")
                        messagebox.showwarning(
                            "Boltz-2 连接已断开",
                            "已释放失效连接，请点击“登录”建立新的 SSH 会话。\n\n" + message,
                            parent=self,
                        )
                    elif timed_out:
                        self.boltz_server_status.set(
                            "服务器响应超时；任务可能仍在运行，请重新同步任务。"
                        )
                        messagebox.showwarning(
                            "服务器响应超时",
                            message,
                            parent=self,
                        )
                    else:
                        self.boltz_server_status.set("服务器操作失败，请查看原因。")
                        messagebox.showerror("Boltz-2 服务器操作失败", message, parent=self)
                elif kind == "boltz_log":
                    message = str(payload)
                    self.boltz_status.set(message or "Boltz-2 正在运行……")
                    progress_percent = parse_boltz_progress_percent(message)
                    if progress_percent is not None:
                        self.boltz_progress.stop()
                        self.boltz_progress.configure(
                            mode="determinate",
                            maximum=100,
                            value=progress_percent,
                        )
                    self._append_boltz_log(message)
                elif kind == "boltz_environment":
                    self._set_boltz_busy(False)
                    status: BoltzEnvironmentStatus = payload
                    if status.available:
                        self.boltz_provider.set(status.provider)
                        self.boltz_executable.set(status.executable)
                        self.boltz_cache.set(status.cache_dir)
                        gpu = (
                            f"{status.gpu_name}，{status.gpu_memory_gb:g} GB"
                            if status.gpu_available and status.gpu_memory_gb is not None
                            else "未检测到 CUDA GPU"
                        )
                        weights = "模型完整" if status.model_ready else "模型尚未完整下载"
                        message = (
                            f"环境可用：Boltz {status.version or '版本未知'}；{gpu}；{weights}。"
                        )
                        if status.version == "2.2.1":
                            message += (
                                " 当前2.2.1版的样本分块实现会让并行上限1、2、4"
                                "出现相同或接近的GPU表现，这不是显卡故障。"
                            )
                        self.boltz_status.set(message)
                        self._append_boltz_log(
                            message + f"\n程序：{status.executable}\n缓存：{status.cache_dir}"
                        )
                        messagebox.showinfo("Boltz-2 环境检查", message, parent=self)
                    else:
                        self.boltz_status.set(status.message)
                        self._append_boltz_log("环境不可用：" + status.message)
                        messagebox.showwarning("Boltz-2 环境不可用", status.message, parent=self)
                elif kind == "boltz_complete":
                    self._finish_boltz_runtime_tracking()
                    self._set_boltz_busy(False)
                    self.boltz_process = None
                    if (
                        isinstance(payload, tuple)
                        and len(payload) == 2
                        and isinstance(payload[0], Path)
                    ):
                        output_root, boltz_results = payload
                    else:
                        output_root, boltz_results = Path(payload.output_dir), (payload,)
                    boltz_cancelled = not boltz_results or any(
                        result.cancelled for result in boltz_results
                    )
                    if boltz_cancelled:
                        message = "Boltz-2 已停止；已完成的文件仍保留在输出目录。"
                    else:
                        message = f"Boltz-2 预测完成：{len(boltz_results)} 个独立种子。"
                        self.boltz_last_output = output_root
                        self.boltz_open_button.configure(state="normal")
                    self.boltz_status.set(message)
                    self._append_boltz_log(message)
                    messagebox.showinfo("Boltz-2", message, parent=self)
                elif kind == "boltz_error":
                    self._finish_boltz_runtime_tracking()
                    self._set_boltz_busy(False)
                    self.boltz_process = None
                    message = str(payload)
                    self.boltz_status.set("Boltz-2 任务失败，请查看日志。")
                    self._append_boltz_log(f"错误：{type(payload).__name__}: {message}")
                    messagebox.showerror("Boltz-2 任务失败", message, parent=self)
        finally:
            if not self.__dict__.get("_destroyed", False):
                self.after(1 if not self.events.empty() else 100, self._drain_events)

    def _tick_runtime(self) -> None:
        self._refresh_boltz_runtime_status()
        self._refresh_af3_server_runtime_display()
        self._refresh_boltz_server_runtime_display()
        self.after(1000, self._tick_runtime)

    def _open_contact_table_tool(self) -> None:
        """打开独立文档工具；不改变当前批次的科学分析参数或运行状态。"""
        tool = tk.Toplevel(self)
        tool.title("接触结果表格（文档工具）")
        fit_window_to_screen(
            tool,
            desired_width=760,
            desired_height=500,
            minimum_width=680,
            minimum_height=430,
        )
        tool.transient(self)

        input_var = tk.StringVar()
        output_var = tk.StringVar()
        state = {"closed": False, "running": False}

        container = ttk.Frame(tool, padding=20)
        container.pack(fill="both", expand=True)
        ttk.Label(
            container,
            text="接触结果表格",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            container,
            text="将接触结果 CSV 转为 PyMOL 编号和全长编号两份 Excel。",
            wraplength=700,
            justify="left",
        ).pack(fill="x", anchor="w", pady=(8, 14))

        def field_row(label: str, variable: tk.StringVar, browse_command: Any) -> None:
            row = ttk.Frame(container)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=14).pack(side="left")
            ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="选择…", command=browse_command).pack(side="left", padx=(8, 0))

        def choose_input() -> None:
            chosen = filedialog.askopenfilename(
                parent=tool,
                title="选择接触结果 CSV",
                filetypes=[
                    ("接触结果 CSV", "*.csv"),
                    ("文本表格", "*.txt *.tsv"),
                    ("所有文件", "*.*"),
                ],
            )
            if chosen:
                input_var.set(chosen)
                if not output_var.get().strip():
                    output_var.set(str(Path(chosen).parent))
                log.configure(state="normal")
                log.insert("end", f"已选择：{Path(chosen).name}\n")
                log.configure(state="disabled")

        def choose_output() -> None:
            chosen = filedialog.askdirectory(parent=tool, title="选择 Excel 输出目录")
            if chosen:
                output_var.set(chosen)

        field_row("接触结果 CSV", input_var, choose_input)
        field_row("输出目录", output_var, choose_output)
        ttk.Label(
            container,
            text="留空时输出到 CSV 所在目录；会按 CSV 中实际存在的 3.0Å、3.5Å 等距离生成工作表。",
            foreground="#52606d",
        ).pack(anchor="w", pady=(2, 10))

        log = tk.Text(container, height=10, wrap="word", font=("Consolas", 10))
        log.pack(fill="both", expand=True, pady=(0, 12))
        log.insert("end", "等待选择接触结果 CSV。\n")
        log.configure(state="disabled")

        actions = ttk.Frame(container)
        actions.pack(fill="x")
        export_button = ttk.Button(actions, text="生成两份 Excel")
        export_button.pack(side="right")

        def write_log(message: str) -> None:
            if state["closed"] or not tool.winfo_exists():
                return
            log.configure(state="normal")
            log.insert("end", message)
            log.see("end")
            log.configure(state="disabled")

        def finish_success(paths: dict[str, Path]) -> None:
            if state["closed"]:
                return
            state["running"] = False
            export_button.configure(state="normal", text="生成两份 Excel")
            write_log(
                "\n✅ 完成\n"
                f"PyMOL结构编号：{paths['structure_numbering']}\n"
                f"原始全长编号：{paths['full_length_numbering']}\n"
            )
            messagebox.showinfo(
                "文档已生成",
                f"已生成两份横向 Excel：\n\n{paths['structure_numbering']}\n{paths['full_length_numbering']}",
                parent=tool,
            )

        def finish_error(exc: Exception) -> None:
            if state["closed"]:
                return
            state["running"] = False
            export_button.configure(state="normal", text="生成两份 Excel")
            write_log(f"\n❌ 处理失败：{exc}\n")
            messagebox.showerror("文档导出失败", str(exc), parent=tool)

        def run_export() -> None:
            if state["running"]:
                return
            input_path = Path(input_var.get().strip()).expanduser()
            if not input_path.is_file():
                messagebox.showerror(
                    "文件不存在", f"请先选择有效的接触结果 CSV：\n{input_path}", parent=tool
                )
                return
            output_path = (
                Path(output_var.get().strip()).expanduser()
                if output_var.get().strip()
                else input_path.parent
            )
            state["running"] = True
            export_button.configure(state="disabled", text="正在生成…")
            write_log(f"\n读取：{input_path}\n输出：{output_path}\n")

            def worker() -> None:
                try:
                    paths = export_contact_csv(input_path, output_path)
                except Exception as exc:
                    self.events.put(("ui_callback", partial(finish_error, exc)))
                else:
                    self.events.put(("ui_callback", partial(finish_success, paths)))

            threading.Thread(target=worker, daemon=True).start()

        export_button.configure(command=run_export)

        def on_close() -> None:
            state["closed"] = True
            tool.destroy()

        tool.protocol("WM_DELETE_WINDOW", on_close)
        tool.grab_set()
        tool.focus_set()

def main() -> int:
    try:
        instance = acquire_single_instance()
    except OSError as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("无法启动 KYNO", str(exc))
        root.destroy()
        return 2
    if instance.already_running:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("KYNO 已在运行", "请使用已经打开的 KYNO 窗口。")
        root.destroy()
        return 0
    try:
        try:
            project_root = find_project_root()
        except Exception as exc:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("无法启动 KYNO", str(exc))
            root.destroy()
            return 2
        app = BatchApp(project_root)
        app.mainloop()
        return 0
    finally:
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
