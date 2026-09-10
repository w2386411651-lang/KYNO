"""Self-contained KYNO desktop panel for the private ESMFold2 server."""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .boltz_remote import BoltzServerProfile, ParamikoBoltzSession
from .esm_vhh_design_panel import EsmVhhDesignWindow
from .esmfold2_remote import (
    EsmFold2EnvironmentStatus,
    EsmFold2Parameters,
    EsmFold2RemoteJob,
    EsmFold2RemoteService,
    EsmFold2ServerProfile,
    ModelKind,
    format_size,
    load_esmfold2_server_profile,
    profile_readiness_message,
    save_esmfold2_server_profile,
)
from .job_naming import normalize_job_name
from .prediction_inputs import (
    PredictionTask,
    expand_seed_values,
    read_prediction_batch,
    task_to_esmfold2_sequence,
    write_prediction_batch_template,
)
from .prediction_ui import PredictionEntityList
from .ui_events import pending_ui_events

MODEL_LABELS: dict[str, ModelKind] = {
    "Full": "full",
    "Fast": "fast",
}
STATUS_LABELS = {
    "queued": "排队中",
    "running": "运行中",
    "completed": "已完成",
    "completed_with_errors": "完成（部分失败）",
    "failed": "失败",
    "cancelled": "已停止",
    "unknown": "待确认",
}
WAIT_LABELS = {
    "shared_gpu_lock": "等待共享 GPU",
    "gpu_memory_gate": "等待显存释放",
    "root_free_space_gate": "磁盘容量门禁",
    "maintenance_hold": "维护暂停",
    "gpu_probe_failed": "GPU 状态读取失败",
}

MAX_ESMFOLD2_ENTITIES = 16
MAX_ESMFOLD2_SEEDS = 20


@dataclass(frozen=True)
class EsmFold2Submission:
    """One fully planned server job; all plans are built before the first upload."""

    job_name: str
    records: tuple[dict[str, str], ...]
    parameters: EsmFold2Parameters


def _safe_remote_name(value: str, *, fallback: str, max_length: int) -> str:
    safe = normalize_job_name(value.strip() or fallback, max_length=max_length).replace(
        ".", "-"
    )
    if len(safe) < 3:
        safe = f"{safe}_job"
    return safe[:max_length].rstrip("._-")


def plan_esmfold2_submissions(
    tasks: tuple[PredictionTask, ...],
    *,
    model: ModelKind,
    parameters: EsmFold2Parameters,
    seed_count: int,
    batch_name: str | None = None,
) -> tuple[EsmFold2Submission, ...]:
    """Preflight tasks into one ESMFold2 job per seed to reuse one model load."""

    if not tasks:
        raise ValueError("至少需要 1 个预测任务")
    if model not in {"fast", "full"}:
        raise ValueError("未知 ESMFold2 模型")
    parameters.validate()
    if not 1 <= seed_count <= MAX_ESMFOLD2_SEEDS:
        raise ValueError(f"种子数必须在 1–{MAX_ESMFOLD2_SEEDS} 之间")
    seeds = expand_seed_values(parameters.seed, seed_count)
    records: list[dict[str, str]] = []
    used_record_ids: set[str] = set()
    for task in tasks:
        physical_entities = sum(entity.copies for entity in task.entities)
        if not 1 <= physical_entities <= MAX_ESMFOLD2_ENTITIES:
            raise ValueError(
                f"任务 {task.name or '未命名'} 必须包含 1–{MAX_ESMFOLD2_ENTITIES} 个蛋白实体"
            )
        sequence = task_to_esmfold2_sequence(task)
        record_id = _safe_remote_name(
            task.name,
            fallback="esmfold2_record",
            max_length=64,
        )
        folded_id = record_id.casefold()
        if folded_id in used_record_ids:
            raise ValueError("任务名称安全化后重复，请修改任务名称")
        used_record_ids.add(folded_id)
        records.append({"id": record_id, "sequence": sequence})
    base_name = tasks[0].name if len(tasks) == 1 else (batch_name or "esmfold2_batch")
    planned: list[EsmFold2Submission] = []
    for seed in seeds:
        seed_suffix = f"_seed{seed}" if seed_count > 1 else ""
        job_name = _safe_remote_name(
            f"{base_name}{seed_suffix}",
            fallback=f"esmfold2{seed_suffix}",
            max_length=80,
        )
        planned.append(
            EsmFold2Submission(
                job_name=job_name,
                records=tuple(records),
                parameters=EsmFold2Parameters(
                    num_loops=parameters.num_loops,
                    num_sampling_steps=parameters.num_sampling_steps,
                    num_diffusion_samples=parameters.num_diffusion_samples,
                    seed=seed,
                    lm_dropout=parameters.lm_dropout,
                ),
            )
        )
    return tuple(planned)


def collect_esmfold2_request_files(path: str | Path) -> tuple[Path, ...]:
    """Resolve one request JSON or the top-level JSON files in one directory."""

    raw_path = str(path).strip()
    if not raw_path:
        raise ValueError("请选择 KYNO ESMFold2 request JSON 文件或文件夹")
    source = Path(raw_path).expanduser().resolve()
    if source.is_file():
        if source.suffix.casefold() != ".json":
            raise ValueError("请选择 KYNO ESMFold2 request JSON 文件或文件夹")
        return (source,)
    if not source.is_dir():
        raise ValueError("找不到所选 JSON 文件或文件夹")
    requests = tuple(
        sorted(
            (
                item.resolve()
                for item in source.iterdir()
                if item.is_file() and item.suffix.casefold() == ".json"
            ),
            key=lambda item: item.name.casefold(),
        )
    )
    if not requests:
        raise ValueError("所选文件夹没有顶层 JSON 文件")
    return requests


def filter_esmfold2_jobs(
    jobs: list[EsmFold2RemoteJob],
    *,
    query: str,
    status: str,
    page: int,
    page_size: int,
) -> tuple[list[EsmFold2RemoteJob], int, int]:
    """Apply the same search/status/page semantics used by the other task centers."""

    token = query.strip().casefold()
    status_groups = {
        "all": None,
        "completed": {"completed", "completed_with_errors"},
        "active": {"queued", "running"},
        "failed": {"failed"},
        "cancelled": {"cancelled"},
    }
    accepted = status_groups.get(status)
    filtered = [
        job
        for job in jobs
        if (not token or token in f"{job.job_name} {job.job_id}".casefold())
        and (accepted is None or job.status in accepted)
    ]
    filtered.sort(
        key=lambda job: (job.submitted_at, job.job_name.casefold(), job.job_id),
        reverse=True,
    )
    safe_page_size = max(1, page_size)
    pages = max(1, (len(filtered) + safe_page_size - 1) // safe_page_size)
    safe_page = min(max(1, page), pages)
    start = (safe_page - 1) * safe_page_size
    return filtered[start : start + safe_page_size], len(filtered), pages


class EsmFold2Panel(ttk.Frame):
    """Visible local control surface; the server exposes no network API port."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        project_root: Path,
        research_root: Path,
        default_profile: EsmFold2ServerProfile,
        default_parameters: EsmFold2Parameters | None = None,
        default_model: ModelKind = "full",
        default_seed_count: int = 5,
    ) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self.research_root = research_root.expanduser()
        self.profile_path = project_root / "workspace" / "settings" / "esmfold2_server_profile.json"
        profile = default_profile
        profile_warning = ""
        if self.profile_path.is_file():
            try:
                profile = load_esmfold2_server_profile(self.profile_path)
            except (OSError, ValueError):
                profile_warning = "已忽略损坏的 ESMFold2 服务器设置。"
        navigator = self.research_root / "_kyno_workspace"
        self.state_dir = navigator / "server_records" / "esmfold2"
        self.prepared_dir = navigator / "prepared" / "esmfold2"
        self.download_dir = navigator / "downloads" / "esmfold2"
        for path in (self.state_dir, self.prepared_dir, self.download_dir):
            path.mkdir(parents=True, exist_ok=True)

        self.server_host = tk.StringVar(value=profile.host)
        self.server_port = tk.StringVar(value=str(profile.port) if profile.port else "")
        self.server_username = tk.StringVar(value=profile.username)
        self.server_authentication = tk.StringVar(value=profile.authentication)
        self.server_private_key = tk.StringVar(value=profile.private_key_path)
        self.server_password = tk.StringVar()
        self.server_workspace = tk.StringVar(value=profile.remote_workspace)
        self.server_directory_layout = tk.StringVar(value=profile.directory_layout)
        self.server_target_slug = tk.StringVar(value=profile.target_slug)
        self.server_runtime_dir = profile.runtime_dir
        self.server_service_dir = profile.service_dir
        selected_parameters = default_parameters or EsmFold2Parameters()
        selected_parameters.validate()
        self.job_name = tk.StringVar()
        self.model_label = tk.StringVar(value="Full" if default_model == "full" else "Fast")
        self.num_loops = tk.StringVar(value=str(selected_parameters.num_loops))
        self.num_sampling_steps = tk.StringVar(
            value=str(selected_parameters.num_sampling_steps)
        )
        self.num_diffusion_samples = tk.StringVar(
            value=str(selected_parameters.num_diffusion_samples)
        )
        self.seed = tk.StringVar(value=str(selected_parameters.seed))
        self.num_seeds = tk.StringVar(value=str(default_seed_count))
        self.lm_dropout = tk.StringVar(value=str(selected_parameters.lm_dropout))
        self.batch_source = tk.StringVar()
        self.existing_request_source = tk.StringVar()
        self.job_search = tk.StringVar()
        self.job_filter = tk.StringVar(value="all")
        self.job_page_size = tk.StringVar(value="10")
        self.job_page_text = tk.StringVar(value="0 个任务")
        self.job_page = 1
        self.status = tk.StringVar(
            value=profile_warning or "未登录：" + profile_readiness_message(profile)
        )
        self.transfer_status = tk.StringVar()
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.session: ParamikoBoltzSession | None = None
        self.service: EsmFold2RemoteService | None = None
        self.jobs: list[EsmFold2RemoteJob] = []
        self._busy = False
        self._destroyed = False
        self._build()
        self._event_poll_after_id: str | None = self.after(150, self._drain_events)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def apply_prediction_defaults(
        self,
        model: ModelKind,
        parameters: EsmFold2Parameters,
        seed_count: int,
    ) -> None:
        """Apply imported prediction preferences after validating the full set."""

        label = next((name for name, value in MODEL_LABELS.items() if value == model), None)
        if label is None:
            raise ValueError("未知 ESMFold2 模型")
        parameters.validate()
        if type(seed_count) is not int or not 1 <= seed_count <= MAX_ESMFOLD2_SEEDS:
            raise ValueError(f"种子数必须在 1–{MAX_ESMFOLD2_SEEDS} 之间")
        values = (
            (self.model_label, label),
            (self.num_loops, str(parameters.num_loops)),
            (self.num_sampling_steps, str(parameters.num_sampling_steps)),
            (self.num_diffusion_samples, str(parameters.num_diffusion_samples)),
            (self.seed, str(parameters.seed)),
            (self.num_seeds, str(seed_count)),
            (self.lm_dropout, str(parameters.lm_dropout)),
        )
        for variable, value in values:
            variable.set(value)

    def _build(self) -> None:
        connection = ttk.LabelFrame(self, text="服务器登录", padding=14)
        connection.pack(fill="x", pady=(12, 10))
        connection.columnconfigure(1, weight=1)
        self._entry(connection, "服务器地址", self.server_host, 0, 0)
        self._entry(connection, "SSH 端口", self.server_port, 1, 0, width=9)
        self._entry(connection, "用户名", self.server_username, 2, 0)
        ttk.Label(connection, text="认证方式").grid(
            row=3, column=0, sticky="w", pady=5
        )
        ttk.Combobox(
            connection,
            textvariable=self.server_authentication,
            values=("ssh_key", "password"),
            state="readonly",
            width=12,
        ).grid(row=3, column=1, sticky="w", pady=5)
        ttk.Label(connection, text="SSH 私钥").grid(row=4, column=0, sticky="w", pady=5)
        key_frame = ttk.Frame(connection)
        key_frame.grid(row=4, column=1, sticky="ew", pady=5)
        key_frame.columnconfigure(0, weight=1)
        ttk.Entry(key_frame, textvariable=self.server_private_key).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(key_frame, text="选择…", command=self._choose_key).grid(
            row=0, column=1, padx=(8, 0)
        )
        self._entry(connection, "密码/口令", self.server_password, 5, 0, show="●")
        ttk.Label(connection, text="目录模式").grid(
            row=6, column=0, sticky="w", pady=5
        )
        ttk.Combobox(
            connection,
            textvariable=self.server_directory_layout,
            values=("legacy", "canonical_v1"),
            state="readonly",
            width=16,
        ).grid(row=6, column=1, sticky="w", padx=(6, 0), pady=5)
        self._entry(connection, "靶点代号", self.server_target_slug, 7, 0)
        self._entry(connection, "工作目录", self.server_workspace, 8, 0)
        actions = ttk.Frame(connection)
        actions.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.login_button = ttk.Button(actions, text="登录", command=self._login)
        self.login_button.pack(side="left")
        self.logout_button = ttk.Button(
            actions, text="退出登录", command=self._logout, state="disabled"
        )
        self.logout_button.pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="保存资料", command=self._save_profile).pack(
            side="left", padx=(8, 0)
        )
        self.health_button = ttk.Button(
            actions, text="检查服务", command=self._check_environment, state="disabled"
        )
        self.health_button.pack(side="left", padx=(8, 0))
        self.design_button = ttk.Button(
            actions, text="VHH 设计", command=self._open_design, state="disabled"
        )
        self.design_button.pack(side="left", padx=(8, 0))
        ttk.Label(connection, textvariable=self.status, wraplength=620).grid(
            row=10,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(8, 0),
        )

        submission = ttk.LabelFrame(self, text="单条任务", padding=14)
        submission.pack(fill="x", pady=(0, 10))
        submission.columnconfigure(0, weight=1)
        task_row = ttk.Frame(submission)
        task_row.grid(row=0, column=0, sticky="ew")
        task_row.columnconfigure(1, weight=1)
        ttk.Label(task_row, text="任务名称").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(task_row, textvariable=self.job_name).grid(
            row=0, column=1, sticky="ew", padx=(8, 0), pady=5
        )
        entity_toolbar = ttk.Frame(submission)
        entity_toolbar.grid(row=1, column=0, sticky="ew", pady=(6, 4))
        ttk.Label(entity_toolbar, text="任务实体").pack(side="left")
        ttk.Button(
            entity_toolbar,
            text="＋ 添加实体",
            command=self._add_entity,
        ).pack(side="right")
        self.entity_list = PredictionEntityList(submission, allowed_types=("Protein",))
        self.entity_list.grid(row=2, column=0, sticky="ew")

        parameters = ttk.LabelFrame(submission, text="预测参数", padding=(10, 8))
        parameters.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        parameters.columnconfigure(1, weight=1)
        ttk.Label(parameters, text="模型").grid(
            row=0, column=0, sticky="w", pady=5
        )
        ttk.Combobox(
            parameters,
            textvariable=self.model_label,
            values=tuple(MODEL_LABELS),
            state="readonly",
            width=18,
        ).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=5)
        for index, (label, variable, width, minimum, maximum) in enumerate(
            (
                ("循环次数", self.num_loops, 5, 1, 40),
                ("采样步数", self.num_sampling_steps, 6, 10, 400),
                ("扩散样本", self.num_diffusion_samples, 5, 1, 5),
                ("起始种子", self.seed, 9, 0, 2**31 - 1),
                ("种子数", self.num_seeds, 5, 1, MAX_ESMFOLD2_SEEDS),
            )
        ):
            row = index + 1
            ttk.Label(parameters, text=label).grid(
                row=row,
                column=0,
                sticky="w",
                pady=3,
            )
            ttk.Spinbox(
                parameters,
                from_=minimum,
                to=maximum,
                textvariable=variable,
                width=width,
            ).grid(
                row=row,
                column=1,
                sticky="w",
                padx=(8, 0),
                pady=3,
            )
        self.submit_button = ttk.Button(
            submission, text="提交", command=self._submit, state="disabled"
        )
        self.submit_button.grid(row=4, column=0, sticky="w", pady=(10, 0))
        ttk.Label(
            submission,
            textvariable=self.transfer_status,
            foreground="#5b6573",
            wraplength=760,
        ).grid(row=5, column=0, sticky="w", pady=(8, 0))

        batch = ttk.LabelFrame(self, text="批量任务", padding=12)
        batch.pack(fill="x", pady=(0, 10))
        batch.columnconfigure(0, weight=1)
        ttk.Entry(batch, textvariable=self.batch_source).grid(row=0, column=0, sticky="ew")
        ttk.Button(batch, text="选择表格…", command=self._choose_batch_source).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(batch, text="下载横向模板…", command=self._save_batch_template).grid(
            row=0, column=2, padx=(8, 0)
        )
        self.batch_submit_button = ttk.Button(
            batch,
            text="生成并提交",
            command=self._submit_batch,
            state="disabled",
        )
        self.batch_submit_button.grid(row=1, column=0, sticky="w", pady=(8, 0))

        existing = ttk.LabelFrame(self, text="提交已有 JSON", padding=12)
        existing.pack(fill="x", pady=(0, 10))
        existing.columnconfigure(0, weight=1)
        ttk.Entry(existing, textvariable=self.existing_request_source).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(existing, text="选择 JSON…", command=self._choose_request_file).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(existing, text="选择文件夹…", command=self._choose_request_folder).grid(
            row=0, column=2, padx=(8, 0)
        )
        self.request_submit_button = ttk.Button(
            existing,
            text="提交已有 JSON",
            command=self._submit_existing_requests,
            state="disabled",
        )
        self.request_submit_button.grid(row=1, column=0, sticky="w", pady=(8, 0))

        projects = ttk.LabelFrame(self, text="服务器任务", padding=12)
        projects.pack(fill="both", expand=True, pady=(0, 12))
        toolbar = ttk.Frame(projects)
        toolbar.pack(fill="x", pady=(0, 8))
        self.refresh_button = ttk.Button(
            toolbar, text="同步", command=self._sync_jobs, state="disabled"
        )
        self.refresh_button.pack(side="left")
        self.download_button = ttk.Button(
            toolbar, text="下载所选", command=self._download_selected, state="disabled"
        )
        self.download_button.pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="打开下载目录", command=self._open_download_dir).pack(
            side="right"
        )
        filters = ttk.Frame(projects)
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, text="搜索任务").pack(side="left")
        ttk.Entry(filters, textvariable=self.job_search, width=22).pack(
            side="left", padx=(6, 12)
        )
        for label, value in (
            ("全部", "all"),
            ("已完成", "completed"),
            ("运行中", "active"),
            ("失败", "failed"),
            ("已停止", "cancelled"),
        ):
            ttk.Radiobutton(
                filters,
                text=label,
                value=value,
                variable=self.job_filter,
                command=self._reset_job_page,
            ).pack(side="left", padx=(0, 8))
        ttk.Label(filters, text="每页").pack(side="right", padx=(8, 4))
        page_size = ttk.Combobox(
            filters,
            textvariable=self.job_page_size,
            values=("10", "20", "50"),
            state="readonly",
            width=5,
        )
        page_size.pack(side="right")
        page_size.bind("<<ComboboxSelected>>", self._reset_job_page)
        self.job_search.trace_add("write", self._reset_job_page)
        table_frame = ttk.Frame(projects)
        table_frame.pack(fill="both", expand=True)
        columns = ("status", "job", "model", "records", "progress", "wait", "size", "submitted")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=10)
        headings = {
            "status": "状态",
            "job": "任务",
            "model": "模型",
            "records": "序列数",
            "progress": "进度",
            "wait": "等待原因",
            "size": "占用",
            "submitted": "提交时间",
        }
        widths = {
            "status": 105,
            "job": 260,
            "model": 65,
            "records": 70,
            "progress": 65,
            "wait": 120,
            "size": 80,
            "submitted": 150,
        }
        for column_name in columns:
            self.tree.heading(column_name, text=headings[column_name])
            self.tree.column(
                column_name,
                width=widths[column_name],
                minwidth=55,
                stretch=column_name == "job",
            )
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(
            yscrollcommand=vertical.set,
            xscrollcommand=horizontal.set,
        )
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)
        pages = ttk.Frame(projects)
        pages.pack(fill="x", pady=(8, 0))
        self.previous_page_button = ttk.Button(
            pages,
            text="上一页",
            command=lambda: self._change_job_page(-1),
        )
        self.previous_page_button.pack(side="left")
        self.next_page_button = ttk.Button(
            pages,
            text="下一页",
            command=lambda: self._change_job_page(1),
        )
        self.next_page_button.pack(side="left", padx=(8, 0))
        ttk.Label(pages, textvariable=self.job_page_text).pack(side="right")

    @staticmethod
    def _entry(
        parent: tk.Misc,
        label: str,
        variable: tk.StringVar,
        row: int,
        column: int,
        *,
        width: int | None = None,
        show: str = "",
    ) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w", pady=5)
        entry_width = width if width is not None else 20
        ttk.Entry(parent, textvariable=variable, width=entry_width, show=show).grid(
            row=row, column=column + 1, sticky="ew", padx=(6, 0), pady=5
        )

    def _current_profile(self) -> EsmFold2ServerProfile:
        try:
            port = int(self.server_port.get().strip())
        except ValueError:
            port = 0
        return EsmFold2ServerProfile(
            host=self.server_host.get(),
            port=port,
            username=self.server_username.get(),
            authentication=(
                "password" if self.server_authentication.get() == "password" else "ssh_key"
            ),
            private_key_path=self.server_private_key.get(),
            password=self.server_password.get(),
            remote_workspace=self.server_workspace.get(),
            directory_layout=self.server_directory_layout.get(),
            target_slug=self.server_target_slug.get(),
            runtime_dir=self.server_runtime_dir,
            service_dir=self.server_service_dir,
        )

    def _choose_key(self) -> None:
        path = filedialog.askopenfilename(title="选择 SSH 私钥", parent=self)
        if path:
            self.server_private_key.set(path)

    def _add_entity(self) -> None:
        if len(self.entity_list.editors) >= MAX_ESMFOLD2_ENTITIES:
            messagebox.showerror(
                "实体数量已达上限",
                f"ESMFold2 单个任务最多支持 {MAX_ESMFOLD2_ENTITIES} 个蛋白实体。",
                parent=self,
            )
            return
        self.entity_list.add_entity("Protein")

    def _choose_batch_source(self) -> None:
        path = filedialog.askopenfilename(
            title="选择横向批量预测表",
            filetypes=(
                ("预测表", "*.csv *.tsv *.xlsx *.xlsm"),
                ("全部文件", "*.*"),
            ),
            parent=self,
        )
        if path:
            self.batch_source.set(path)

    def _save_batch_template(self) -> None:
        path = filedialog.asksaveasfilename(
            title="保存三模型通用横向批量预测模板",
            defaultextension=".xlsx",
            initialfile="prediction_tasks_horizontal_template.xlsx",
            filetypes=(
                ("Excel 工作簿", "*.xlsx"),
                ("CSV", "*.csv"),
                ("TSV", "*.tsv"),
            ),
            parent=self,
        )
        if not path:
            return
        try:
            destination = write_prediction_batch_template(Path(path))
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("无法保存批量模板", str(exc), parent=self)
            return
        self.status.set(f"批量模板已保存：{destination}")

    def _choose_request_file(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 KYNO ESMFold2 request JSON",
            filetypes=(("JSON", "*.json"), ("全部文件", "*.*")),
            parent=self,
        )
        if path:
            self.existing_request_source.set(path)

    def _choose_request_folder(self) -> None:
        path = filedialog.askdirectory(title="选择 request JSON 文件夹", parent=self)
        if path:
            self.existing_request_source.set(path)

    def _save_profile(self) -> None:
        profile = self._current_profile()
        readiness = profile_readiness_message(profile)
        if readiness and not (profile.host.strip() and profile.username.strip()):
            messagebox.showerror("连接资料不完整", readiness, parent=self)
            return
        try:
            save_esmfold2_server_profile(self.profile_path, profile)
        except OSError as exc:
            messagebox.showerror("无法保存连接资料", str(exc), parent=self)
            return
        self.status.set(f"连接资料已保存：{self.profile_path}")

    def _set_busy(self, busy: bool, text: str | None = None) -> None:
        self._busy = busy
        connected = self.service is not None
        self.login_button.configure(state="disabled" if busy or connected else "normal")
        self.logout_button.configure(state="normal" if connected and not busy else "disabled")
        for button in (
            self.health_button,
            self.submit_button,
            self.batch_submit_button,
            self.request_submit_button,
            self.refresh_button,
            self.design_button,
        ):
            button.configure(state="normal" if connected and not busy else "disabled")
        self._selection_changed()
        if text:
            self.status.set(text)

    def _login(self) -> None:
        profile = self._current_profile()
        readiness = profile_readiness_message(profile)
        if readiness:
            messagebox.showerror("连接资料不完整", readiness, parent=self)
            return
        self._set_busy(True, "正在建立内网 SSH 连接……")

        def work() -> None:
            try:
                connection_profile = BoltzServerProfile(
                    host=profile.host,
                    port=profile.port,
                    username=profile.username,
                    authentication=profile.authentication,
                    private_key_path=profile.private_key_path,
                    password=profile.password,
                    remote_workspace=profile.remote_workspace,
                )
                session = ParamikoBoltzSession.connect(
                    connection_profile,
                    known_hosts_path=(
                        self.project_root / "workspace" / "settings" / "ssh_known_hosts"
                    ),
                )
                service = EsmFold2RemoteService(
                    session,
                    state_dir=self.state_dir,
                    prepared_dir=self.prepared_dir,
                    download_dir=self.download_dir,
                )
                self.events.put(("connected", (session, service)))
            except Exception as exc:  # noqa: BLE001 - UI thread boundary
                self.events.put(("error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _logout(self) -> None:
        session = self.session
        self.session = None
        self.service = None
        if session is not None:
            try:
                session.close()
            except OSError:
                pass
        self._set_busy(False, "已退出 ESMFold2 服务器登录。")

    def _open_design(self) -> None:
        if self.session is None:
            messagebox.showerror("VHH 序列设计", "请先登录 ESMFold2 服务器。", parent=self)
            return
        EsmVhhDesignWindow(
            self,
            session=self.session,
            profile=self._current_profile(),
            research_root=self.research_root,
        )

    def _check_environment(self) -> None:
        service = self.service
        if service is None:
            return
        profile = self._current_profile()
        self._set_busy(True, "正在检查模型、容器、磁盘和 GPU……")
        self._background("environment", lambda: service.check_environment(profile))

    def _parameters(self) -> EsmFold2Parameters:
        try:
            parameters = EsmFold2Parameters(
                num_loops=int(self.num_loops.get()),
                num_sampling_steps=int(self.num_sampling_steps.get()),
                num_diffusion_samples=int(self.num_diffusion_samples.get()),
                seed=int(self.seed.get()),
                lm_dropout=float(self.lm_dropout.get()),
            )
        except ValueError as exc:
            raise ValueError("循环、步数、样本数和种子必须为有效数字") from exc
        parameters.validate()
        return parameters

    def _seed_count(self) -> int:
        try:
            seed_count = int(self.num_seeds.get())
        except ValueError as exc:
            raise ValueError("种子数必须是整数") from exc
        if not 1 <= seed_count <= MAX_ESMFOLD2_SEEDS:
            raise ValueError(f"种子数必须在 1–{MAX_ESMFOLD2_SEEDS} 之间")
        return seed_count

    def _model(self) -> ModelKind:
        model = MODEL_LABELS.get(self.model_label.get())
        if model is None:
            raise ValueError("未知模型标签，请重新选择模型")
        return model

    def _submit_planned(
        self,
        service: EsmFold2RemoteService,
        profile: EsmFold2ServerProfile,
        planned: tuple[EsmFold2Submission, ...],
        *,
        model: ModelKind,
        local_input: Path | None = None,
    ) -> tuple[EsmFold2RemoteJob, ...]:
        jobs: list[EsmFold2RemoteJob] = []
        for submission in planned:
            jobs.append(
                service.submit_records(
                    profile,
                    records=list(submission.records),
                    job_name=submission.job_name,
                    model=model,
                    parameters=submission.parameters,
                    progress=lambda done, total: self.events.put(
                        ("transfer", (done, total))
                    ),
                    local_input=local_input,
                )
            )
        return tuple(jobs)

    def _submit(self) -> None:
        service = self.service
        if service is None:
            return
        try:
            parameters = self._parameters()
            model = self._model()
            task = PredictionTask(
                name=self.job_name.get().strip() or "esmfold2",
                entities=self.entity_list.entities(),
            )
            planned = plan_esmfold2_submissions(
                (task,),
                model=model,
                parameters=parameters,
                seed_count=self._seed_count(),
            )
        except (OSError, ValueError) as exc:
            messagebox.showerror("提交信息不完整", str(exc), parent=self)
            return
        profile = self._current_profile()
        self._set_busy(True, "正在校验任务并经内网 SSH 提交……")
        self._background(
            "submitted",
            lambda: self._submit_planned(
                service,
                profile,
                planned,
                model=model,
            ),
        )

    def _submit_batch(self) -> None:
        service = self.service
        if service is None:
            return
        try:
            source = Path(self.batch_source.get()).expanduser().resolve()
            tasks = read_prediction_batch(source, engine="esmfold2")
            parameters = self._parameters()
            model = self._model()
            planned = plan_esmfold2_submissions(
                tasks,
                model=model,
                parameters=parameters,
                seed_count=self._seed_count(),
                batch_name=source.stem,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("批量任务无效", str(exc), parent=self)
            return
        profile = self._current_profile()
        self._set_busy(True, f"正在提交 {len(planned)} 个 ESMFold2 任务……")
        self._background(
            "submitted",
            lambda: self._submit_planned(
                service,
                profile,
                planned,
                model=model,
                local_input=source,
            ),
        )

    def _submit_existing_requests(self) -> None:
        service = self.service
        if service is None:
            return
        try:
            requests = collect_esmfold2_request_files(
                self.existing_request_source.get()
            )
        except (OSError, ValueError) as exc:
            messagebox.showerror("JSON 任务无效", str(exc), parent=self)
            return
        profile = self._current_profile()
        self._set_busy(True, f"正在提交 {len(requests)} 个已有 JSON 任务……")

        def work() -> tuple[EsmFold2RemoteJob, ...]:
            return tuple(
                service.submit_request_file(
                    profile,
                    path,
                    progress=lambda done, total: self.events.put(
                        ("transfer", (done, total))
                    ),
                )
                for path in requests
            )

        self._background("submitted", work)

    def _sync_jobs(self) -> None:
        service = self.service
        if service is None:
            return
        profile = self._current_profile()
        self._set_busy(True, "正在同步 ESMFold2 任务……")
        self._background("synced", lambda: service.sync_jobs(profile))

    def _selected_job(self) -> EsmFold2RemoteJob | None:
        selected = self.tree.selection()
        if not selected:
            return None
        job_id = selected[0]
        return next((job for job in self.jobs if job.job_id == job_id), None)

    def _download_selected(self) -> None:
        service = self.service
        job = self._selected_job()
        if service is None or job is None:
            return
        self._set_busy(True, f"正在下载并校验 {job.job_id}……")
        self._background(
            "downloaded",
            lambda: service.download_results(
                job,
                progress=lambda done, total: self.events.put(("transfer", (done, total))),
            ),
        )

    def _background(self, event: str, callback: Any) -> None:
        def work() -> None:
            try:
                self.events.put((event, callback()))
            except Exception as exc:  # noqa: BLE001 - UI thread boundary
                self.events.put(("error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _reset_job_page(self, *_event: object) -> None:
        self.job_page = 1
        if hasattr(self, "tree"):
            self._render_jobs()

    def _change_job_page(self, offset: int) -> None:
        self.job_page = max(1, self.job_page + offset)
        self._render_jobs()

    def _render_jobs(self) -> None:
        selected = self.tree.selection()
        focused = self.tree.focus()
        self.tree.delete(*self.tree.get_children())
        try:
            page_size = int(self.job_page_size.get())
        except ValueError:
            page_size = 10
        visible_jobs, total, pages = filter_esmfold2_jobs(
            self.jobs,
            query=self.job_search.get(),
            status=self.job_filter.get(),
            page=self.job_page,
            page_size=page_size,
        )
        self.job_page = min(max(1, self.job_page), pages)
        for job in visible_jobs:
            wait = WAIT_LABELS.get(job.wait_reason, job.wait_reason)
            self.tree.insert(
                "",
                "end",
                iid=job.job_id,
                values=(
                    STATUS_LABELS.get(job.status, job.status),
                    job.job_name,
                    "Fast" if job.model == "fast" else "Full",
                    job.record_count,
                    f"{job.progress_percent}%",
                    wait,
                    format_size(job.size_bytes),
                    job.submitted_at.replace("T", " ").replace("Z", ""),
                ),
            )
        self.job_page_text.set(f"{total} 个任务 · 第 {self.job_page}/{pages} 页")
        self.previous_page_button.configure(
            state="normal" if self.job_page > 1 else "disabled"
        )
        self.next_page_button.configure(
            state="normal" if self.job_page < pages else "disabled"
        )
        visible_ids = set(self.tree.get_children())
        preserved = tuple(job_id for job_id in selected if job_id in visible_ids)
        if preserved:
            self.tree.selection_set(preserved)
        if focused in visible_ids:
            self.tree.focus(focused)
        self._selection_changed()

    def _selection_changed(self, _event: object | None = None) -> None:
        job = self._selected_job()
        enabled = (
            not self._busy
            and self.service is not None
            and job is not None
            and job.status in {"completed", "completed_with_errors"}
        )
        self.download_button.configure(state="normal" if enabled else "disabled")

    def _open_download_dir(self) -> None:
        self.download_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(self.download_dir)

    def _drain_events(self) -> None:
        if self._destroyed:
            return
        self._cancel_event_poll()
        try:
            for kind, payload in pending_ui_events(self.events):
                if self._destroyed:
                    break
                if kind == "connected":
                    self.session, self.service = payload
                    self._set_busy(
                        False,
                        "已登录；点击“检查服务”或“同步”继续。",
                    )
                elif kind == "environment":
                    environment: EsmFold2EnvironmentStatus = payload
                    self._set_busy(False)
                    state = "可用" if environment.ready else "尚未就绪"
                    model_state = "已校验" if environment.models_verified else "未完成"
                    self.status.set(
                        f"服务{state}；模型={model_state}；"
                        f"GPU 空闲 {environment.gpu_free_mib} MiB；"
                        f"根盘空闲 {format_size(environment.root_free_bytes)}。"
                    )
                elif kind == "submitted":
                    jobs = tuple(payload)
                    self._set_busy(False, f"已提交 {len(jobs)} 个任务；服务器将等待共享 GPU。")
                    self.after(0, self._sync_jobs)
                elif kind == "synced":
                    self.jobs = list(payload)
                    self._render_jobs()
                    self._set_busy(False, f"已同步 {len(self.jobs)} 个 ESMFold2 任务。")
                elif kind == "downloaded":
                    path = Path(payload)
                    self._set_busy(False, f"结果已下载并通过 SHA‑256 校验：{path}")
                    try:
                        os.startfile(path)
                    except OSError:
                        messagebox.showwarning(
                            "无法自动打开结果目录",
                            f"结果已下载并通过校验，可手动打开：\n{path}",
                            parent=self,
                        )
                elif kind == "transfer":
                    done, total = payload
                    percent = int(done * 100 / total) if total else 0
                    self.transfer_status.set(
                        f"内网传输：{percent}%（{format_size(done)} / {format_size(total)}）"
                    )
                elif kind == "error":
                    self._set_busy(False, "ESMFold2 操作失败，请查看提示。")
                    messagebox.showerror("ESMFold2 操作失败", str(payload), parent=self)
        finally:
            if not self.__dict__.get("_destroyed", False):
                self._event_poll_after_id = self.after(
                    1 if not self.events.empty() else 150, self._drain_events
                )

    def _cancel_event_poll(self) -> None:
        after_id = self.__dict__.get("_event_poll_after_id")
        self._event_poll_after_id = None
        if after_id is not None:
            try:
                self.after_cancel(after_id)
            except tk.TclError:
                pass

    def _on_destroy(self, event: tk.Event[tk.Misc]) -> None:
        if event.widget is not self:
            return
        self._destroyed = True
        self._cancel_event_poll()
        session = self.session
        self.session = None
        self.service = None
        if session is not None:
            try:
                session.close()
            except OSError:
                pass


__all__ = ["EsmFold2Panel"]
