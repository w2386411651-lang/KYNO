"""KYNO desktop panel for offline VHH pre-complex admission."""

from __future__ import annotations

import json
import os
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .vhh_precomplex import (
    AdmissionPolicy,
    iter_deidentified_records,
    load_candidates_tsv,
    run_admission,
    write_admission_outputs,
    write_storage_inventory,
)


def _format_bytes(value: int) -> str:
    amount = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"


def _default_task_root(research_root: Path) -> Path:
    target_root = research_root / "il13"
    existing = sorted(
        target_root.glob("4i77_*_af3_novel-prefilter"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if existing:
        return existing[0]
    return target_root / "4i77_20260823_md1-100000_af3_novel-prefilter"


class AdmissionFunnel(tk.Canvas):
    """Small responsive funnel; values are counts, not scientific scores."""

    _STAGES = (
        ("输入", "input", "#0f6cbd"),
        ("完全重复", "exact_duplicate", "#d13438"),
        ("近重复", "near_duplicate", "#ca5010"),
        ("风险淘汰", "risk_rejected", "#8e562e"),
        ("准入", "admitted", "#107c10"),
    )

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, height=180, background="#ffffff", highlightthickness=0)
        self._counts: dict[str, int] = {}
        self.bind("<Configure>", lambda _event: self._draw(), add="+")

    def set_counts(self, counts: dict[str, int]) -> None:
        self._counts = {str(key): int(value) for key, value in counts.items()}
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = max(320, self.winfo_width())
        row_height = 29
        label_width = 92
        value_width = 74
        plot_width = max(100, width - label_width - value_width - 26)
        maximum = max(1, self._counts.get("input", 0))
        for index, (label, key, color) in enumerate(self._STAGES):
            y = 10 + index * (row_height + 4)
            value = self._counts.get(key, 0)
            bar_width = max(2, round(plot_width * value / maximum)) if value else 0
            self.create_text(8, y + row_height / 2, text=label, anchor="w", fill="#333333")
            self.create_rectangle(
                label_width,
                y,
                label_width + plot_width,
                y + row_height,
                fill="#edf1f5",
                outline="",
            )
            if bar_width:
                self.create_rectangle(
                    label_width,
                    y,
                    label_width + bar_width,
                    y + row_height,
                    fill=color,
                    outline="",
                )
            self.create_text(
                label_width + plot_width + 10,
                y + row_height / 2,
                text=f"{value:,}",
                anchor="w",
                fill="#222222",
                font=("Microsoft YaHei UI", 10, "bold"),
            )


class VhhPrecomplexPanel(ttk.Frame):
    """Visual control surface for local admission and server expansion receipts."""

    def __init__(self, master: tk.Misc, *, research_root: Path) -> None:
        super().__init__(master)
        self.research_root = research_root.expanduser().resolve()
        default_task = _default_task_root(self.research_root)
        self.task_root = tk.StringVar(value=str(default_task))
        self.candidate_file = tk.StringVar(
            value=str(default_task / "private" / "candidate_batch_424.tsv")
        )
        self.seen_file = tk.StringVar(
            value=str(default_task / "private" / "seen_blacklist_20040.tsv")
        )
        self.minimum_distance = tk.StringVar(value="4")
        self.admission_limit = tk.StringVar(value="500")
        self.status = tk.StringVar(value="本地离线")
        self.input_value = tk.StringVar(value="—")
        self.exact_value = tk.StringVar(value="—")
        self.near_value = tk.StringVar(value="—")
        self.admitted_value = tk.StringVar(value="—")
        self.expanded_value = tk.StringVar(value="—")
        self.storage_value = tk.StringVar(value="—")
        self.route_status = tk.StringVar(value="自然性/目标代理待接入")
        self._build()
        self._load_existing_summary()

    def _build(self) -> None:
        source = ttk.LabelFrame(self, text="任务输入", padding=12)
        source.pack(fill="x", pady=(8, 10))
        source.columnconfigure(1, weight=1)
        ttk.Label(source, text="任务目录").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(source, textvariable=self.task_root).grid(
            row=0, column=1, sticky="ew", padx=8, pady=4
        )
        ttk.Button(source, text="打开", command=self._open_task_root).grid(row=0, column=2, pady=4)
        ttk.Label(source, text="候选 TSV").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(source, textvariable=self.candidate_file).grid(
            row=1, column=1, sticky="ew", padx=8, pady=4
        )
        ttk.Button(source, text="选择", command=self._choose_candidates).grid(
            row=1, column=2, pady=4
        )
        ttk.Label(source, text="排除名单 TSV").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(source, textvariable=self.seen_file).grid(
            row=2, column=1, sticky="ew", padx=8, pady=4
        )
        ttk.Button(source, text="选择", command=self._choose_seen).grid(row=2, column=2, pady=4)

        controls = ttk.Frame(source)
        controls.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        controls.columnconfigure(4, weight=1)
        ttk.Label(controls, text="CDR3 差异").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(
            controls,
            from_=1,
            to=10,
            width=5,
            textvariable=self.minimum_distance,
        ).grid(row=0, column=1, sticky="w", padx=(6, 18))
        ttk.Label(controls, text="准入上限").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(
            controls,
            from_=1,
            to=100000,
            width=8,
            textvariable=self.admission_limit,
        ).grid(row=0, column=3, sticky="w", padx=(6, 0))
        self.run_button = ttk.Button(
            controls, text="运行准入", command=self._start_run, style="Accent.TButton"
        )
        self.run_button.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(controls, text="刷新结果", command=self._load_existing_summary).grid(
            row=1,
            column=2,
            columnspan=2,
            sticky="w",
            padx=(8, 0),
            pady=(8, 0),
        )
        ttk.Label(
            source,
            textvariable=self.route_status,
            foreground="#8a5a00",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))

        stats = ttk.Frame(self)
        stats.pack(fill="x", pady=(0, 8))
        stats.columnconfigure((0, 1, 2), weight=1, uniform="stats")
        for column, (title, variable) in enumerate(
            (
                ("输入候选", self.input_value),
                ("完全重复", self.exact_value),
                ("近重复", self.near_value),
                ("准入", self.admitted_value),
                ("服务器探索池", self.expanded_value),
            )
        ):
            box = ttk.LabelFrame(stats, text=title, padding=(12, 8))
            row, grid_column = divmod(column, 3)
            box.grid(
                row=row,
                column=grid_column,
                sticky="nsew",
                padx=(0 if grid_column == 0 else 4, 0),
                pady=(0 if row == 0 else 4, 0),
            )
            ttk.Label(box, textvariable=variable, font=("Segoe UI", 18, "bold")).pack(anchor="w")

        body = ttk.PanedWindow(self, orient="vertical")
        body.pack(fill="both", expand=True)
        funnel_frame = ttk.LabelFrame(body, text="准入漏斗", padding=10)
        table_frame = ttk.LabelFrame(body, text="候选判定", padding=8)
        body.add(funnel_frame, weight=2)
        body.add(table_frame, weight=3)
        self.funnel = AdmissionFunnel(funnel_frame)
        self.funnel.pack(fill="x")
        ttk.Label(funnel_frame, textvariable=self.storage_value, foreground="#5d5d5d").pack(
            anchor="w", pady=(8, 0)
        )
        columns = ("candidate", "decision", "reason", "risk", "distance", "iptm")
        self.table = ttk.Treeview(table_frame, columns=columns, show="headings", height=12)
        headings = {
            "candidate": "候选ID",
            "decision": "判定",
            "reason": "原因",
            "risk": "风险点",
            "distance": "最近CDR3差异",
            "iptm": "来源ipTM",
        }
        widths = {
            "candidate": 150,
            "decision": 62,
            "reason": 165,
            "risk": 65,
            "distance": 112,
            "iptm": 82,
        }
        for key in columns:
            self.table.heading(key, text=headings[key])
            self.table.column(key, width=widths[key], anchor="center" if key != "reason" else "w")
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=self.table.xview)
        self.table.configure(
            yscrollcommand=vertical.set,
            xscrollcommand=horizontal.set,
        )
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        ttk.Label(self, textvariable=self.status, foreground="#3b3b3b").pack(fill="x", pady=(8, 4))

    def _task_path(self) -> Path:
        task = Path(self.task_root.get().strip()).expanduser().resolve()
        if task != self.research_root and self.research_root not in task.parents:
            raise ValueError("任务目录必须位于规范 nanobody 科研根目录内")
        return task

    def _choose_candidates(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="选择新候选 TSV",
            filetypes=(("TSV", "*.tsv"), ("所有文件", "*.*")),
        )
        if selected:
            self.candidate_file.set(selected)

    def _choose_seen(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="选择已见黑名单 TSV",
            filetypes=(("TSV", "*.tsv"), ("所有文件", "*.*")),
        )
        if selected:
            self.seen_file.set(selected)

    def _open_task_root(self) -> None:
        try:
            task = self._task_path()
            task.mkdir(parents=True, exist_ok=True)
            os.startfile(task)  # type: ignore[attr-defined]
        except (OSError, ValueError) as exc:
            messagebox.showerror("VHH 准入", str(exc), parent=self)

    def _start_run(self) -> None:
        try:
            task = self._task_path()
            candidates = Path(self.candidate_file.get().strip()).expanduser().resolve()
            seen = Path(self.seen_file.get().strip()).expanduser().resolve()
            minimum_distance = int(self.minimum_distance.get())
            limit = int(self.admission_limit.get())
            if not candidates.is_file() or not seen.is_file():
                raise ValueError("请选择存在的新候选 TSV 和已见黑名单 TSV")
            policy = AdmissionPolicy(
                minimum_signature_distance=minimum_distance,
                admission_limit=limit,
            )
            policy.validate()
        except (OSError, ValueError) as exc:
            messagebox.showerror("VHH 准入", str(exc), parent=self)
            return
        self.run_button.configure(state="disabled")
        self.status.set("正在本地执行重复、风险和多样性门控……")

        def worker() -> None:
            try:
                work = task / "work"
                work.mkdir(parents=True, exist_ok=True)
                registry = work / "admission_registry.sqlite"
                for suffix in ("", "-wal", "-shm"):
                    candidate_path = Path(f"{registry}{suffix}")
                    if candidate_path.exists():
                        candidate_path.unlink()
                result = run_admission(
                    load_candidates_tsv(candidates),
                    seen_blacklist_path=seen,
                    registry_path=registry,
                    policy=policy,
                )
                write_admission_outputs(result, task)
                write_storage_inventory(task)
            except Exception as exc:  # keep private sequence out of error rendering
                kind = type(exc).__name__
                detail = str(exc)

                def report_failure() -> None:
                    self._run_failed(kind, detail)

                self.after(0, report_failure)
                return
            self.after(0, self._run_finished)

        threading.Thread(target=worker, daemon=True, name="vhh-precomplex-admission").start()

    def _run_failed(self, kind: str, detail: str) -> None:
        self.run_button.configure(state="normal")
        self.status.set("本地准入失败；没有启动复合体预测。")
        safe_detail = detail if len(detail) < 180 else f"{detail[:177]}..."
        messagebox.showerror("VHH 准入", f"{kind}: {safe_detail}", parent=self)

    def _run_finished(self) -> None:
        self.run_button.configure(state="normal")
        self.status.set("本地准入完成；私有准入清单已写入规范任务目录。")
        self._load_existing_summary()

    def _load_existing_summary(self) -> None:
        try:
            task = self._task_path()
            summary_path = task / "analysis" / "admission_summary.json"
            expansion_path = task / "analysis" / "remote_production_100000_summary.json"
            verification_path = task / "analysis" / "remote_production_verification.json"
            records_path = task / "analysis" / "admission_records.tsv"
            inventory_path = task / "storage_inventory.json"
            self.expanded_value.set("—")
            if expansion_path.is_file():
                expansion = json.loads(expansion_path.read_text(encoding="utf-8"))
                generated = int(expansion.get("generated_count", 0))
                self.expanded_value.set(f"{generated:,}")
                if verification_path.is_file():
                    verification = json.loads(verification_path.read_text(encoding="utf-8"))
                    if verification.get("verified") is True:
                        self.route_status.set(
                            f"服务器探索池 {generated:,} 条，独立完整性/距离复核通过；"
                            "自然性与目标代理待接入"
                        )
                    else:
                        self.route_status.set("服务器探索池复核未通过；禁止进入下一阶段")
                else:
                    self.route_status.set(
                        f"服务器探索池 {generated:,} 条已生成，等待独立复核"
                    )
            if not summary_path.is_file():
                self.status.set("尚无本地准入结果；服务器回执会单独显示。")
                return
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            counts = {str(key): int(value) for key, value in summary.get("counts", {}).items()}
            self.input_value.set(f"{counts.get('input', 0):,}")
            self.exact_value.set(f"{counts.get('exact_duplicate', 0):,}")
            self.near_value.set(f"{counts.get('near_duplicate', 0):,}")
            self.admitted_value.set(f"{counts.get('admitted', 0):,}")
            self.funnel.set_counts(counts)
            self.table.delete(*self.table.get_children(""))
            if records_path.is_file():
                for index, row in enumerate(iter_deidentified_records(records_path)):
                    if index >= 1000:
                        break
                    distance = (
                        row.get("nearest_signature_distance")
                        or f"≥{row.get('minimum_required_distance', '—')}"
                    )
                    iptm = row.get("iptm") or "—"
                    self.table.insert(
                        "",
                        "end",
                        values=(
                            row.get("candidate_id", ""),
                            row.get("decision", ""),
                            row.get("reason", ""),
                            row.get("risk_points", ""),
                            distance,
                            f"{float(iptm):.3f}" if iptm != "—" else "—",
                        ),
                    )
            if inventory_path.is_file():
                inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
                total_size = _format_bytes(int(inventory.get("total_bytes", 0)))
                self.storage_value.set(
                    f"本任务实际占用：{total_size}；可重建目录：work、logs"
                )
            self.status.set("已载入最近一次脱敏结果；完整序列只在 private 目录。")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.status.set(f"结果读取失败：{type(exc).__name__}")


__all__ = ["AdmissionFunnel", "VhhPrecomplexPanel"]
