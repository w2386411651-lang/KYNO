"""Compact desktop window for ESMFold2 VHH sequence design."""

from __future__ import annotations

import hashlib
import os
import queue
import re
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from .esm_vhh_design import EsmVhhDesignCampaign, create_vhh_design_request
from .esm_vhh_design_remote import (
    EsmVhhDesignRemoteJob,
    EsmVhhDesignRemoteService,
)
from .esmfold2_remote import EsmFold2ServerProfile
from .models import Candidate
from .numbering import AnarciiBackend
from .ui_layout import fit_window_to_screen

_STATUS = {
    "queued": "已提交",
    "running": "设计中",
    "completed": "已完成",
    "failed": "失败",
}
_STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")


def _validated_scaffold_sha256(sequence: str) -> str:
    """Hash one validated protein sequence without dropping Unicode characters."""

    invalid = sorted(set(sequence) - _STANDARD_AMINO_ACIDS)
    if not sequence or invalid:
        detail = "".join(invalid)
        raise ValueError(f"VHH 骨架含无效氨基酸字符：{detail or '空序列'}")
    return hashlib.sha256(sequence.encode("ascii")).hexdigest()


class EsmVhhDesignWindow(tk.Toplevel):
    def __init__(
        self,
        parent: tk.Misc,
        *,
        session: Any,
        profile: EsmFold2ServerProfile,
        research_root: Path,
    ) -> None:
        super().__init__(parent)
        self.title("ESMFold2 · VHH 序列设计（实验）")
        fit_window_to_screen(
            self,
            desired_width=1060,
            desired_height=820,
            minimum_width=900,
            minimum_height=680,
        )
        self.profile = profile
        local_root = research_root / "_kyno_workspace"
        self.download_dir = local_root / "downloads" / "esmfold2_vhh_design"
        self.service = EsmVhhDesignRemoteService(
            session,
            prepared_dir=local_root / "prepared" / "esmfold2_vhh_design",
            download_dir=self.download_dir,
        )
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.jobs: list[EsmVhhDesignRemoteJob] = []
        self.job_name = tk.StringVar(value="vhh_design")
        self.target_name = tk.StringVar()
        self.scaffold_name = tk.StringVar(value="vhh_scaffold")
        self.scope = tk.StringVar(value="仅设计 CDR3")
        self.hotspots = tk.StringVar()
        self.seed_start = tk.StringVar(value="0")
        self.seed_count = tk.StringVar(value="1")
        self.batch_size = tk.StringVar(value="1")
        self.top_k = tk.StringVar(value="1")
        self.status = tk.StringVar(value="已连接")
        self._destroyed = False
        self._build()
        self._event_poll_after_id: str | None = self.after(150, self._drain)

    def _cancel_event_poll(self) -> None:
        after_id = self.__dict__.get("_event_poll_after_id")
        self._event_poll_after_id = None
        if after_id is not None:
            try:
                self.after_cancel(after_id)
            except tk.TclError:
                pass

    def destroy(self) -> None:
        if self.__dict__.get("_destroyed", False):
            return
        self._destroyed = True
        self._cancel_event_poll()
        super().destroy()

    def _build(self) -> None:
        form = ttk.LabelFrame(self, text="设计输入", padding=12)
        form.pack(fill="x", padx=12, pady=(12, 8))
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        self._entry(form, "任务名", self.job_name, 0, 0)
        self._entry(form, "靶蛋白名称", self.target_name, 0, 2)
        ttk.Label(form, text="靶蛋白序列").grid(row=1, column=0, sticky="nw", pady=5)
        self.target_sequence = tk.Text(form, height=4, wrap="word")
        self.target_sequence.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=5)
        self._entry(form, "VHH 框架名称", self.scaffold_name, 2, 0)
        ttk.Label(form, text="设计范围").grid(row=2, column=2, sticky="w", padx=(16, 6))
        ttk.Combobox(
            form,
            textvariable=self.scope,
            values=("仅设计 CDR3", "设计全部 CDR"),
            state="readonly",
        ).grid(row=2, column=3, sticky="ew")
        ttk.Label(form, text="VHH 框架序列").grid(row=3, column=0, sticky="nw", pady=5)
        self.scaffold_sequence = tk.Text(form, height=4, wrap="word")
        self.scaffold_sequence.grid(
            row=3, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=5
        )
        self._entry(form, "靶点位点（可选）", self.hotspots, 4, 0)
        campaign = ttk.Frame(form)
        campaign.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(7, 0))
        for index, (label, variable) in enumerate(
            (
                ("起始 seed", self.seed_start),
                ("seed 数", self.seed_count),
                ("每 seed 候选", self.batch_size),
                ("保留数量", self.top_k),
            )
        ):
            row, slot = divmod(index, 2)
            column = slot * 2
            ttk.Label(campaign, text=label).grid(
                row=row,
                column=column,
                padx=(0, 5),
                pady=3,
            )
            ttk.Entry(campaign, textvariable=variable, width=7).grid(
                row=row,
                column=column + 1,
                padx=(0, 14),
                pady=3,
            )
        self.submit_button = ttk.Button(campaign, text="开始设计", command=self._submit)
        self.submit_button.grid(row=2, column=2, columnspan=2, sticky="e", pady=(5, 0))
        campaign.columnconfigure(2, weight=1)

        jobs_frame = ttk.LabelFrame(self, text="设计任务", padding=12)
        jobs_frame.pack(fill="both", expand=True, padx=12, pady=8)
        toolbar = ttk.Frame(jobs_frame)
        toolbar.pack(fill="x", pady=(0, 8))
        self.refresh_button = ttk.Button(toolbar, text="刷新", command=self._refresh)
        self.refresh_button.pack(side="left")
        self.download_button = ttk.Button(
            toolbar, text="下载所选", command=self._download, state="disabled"
        )
        self.download_button.pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="打开目录", command=self._open_results).pack(side="right")
        columns = ("status", "job", "target", "scope", "campaign", "candidates", "time")
        table_frame = ttk.Frame(jobs_frame)
        table_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=10)
        labels = {
            "status": "状态",
            "job": "任务",
            "target": "靶点",
            "scope": "范围",
            "campaign": "seed × 候选",
            "candidates": "结果数",
            "time": "提交时间",
        }
        for column_name in columns:
            self.tree.heading(column_name, text=labels[column_name])
            self.tree.column(
                column_name,
                width=115,
                stretch=column_name in {"job", "target"},
            )
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)
        ttk.Label(self, textvariable=self.status, wraplength=980).pack(
            fill="x", padx=14, pady=(0, 12)
        )

    @staticmethod
    def _entry(
        parent: tk.Misc,
        label: str,
        variable: tk.StringVar,
        row: int,
        column: int,
    ) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w", pady=5)
        ttk.Entry(parent, textvariable=variable).grid(
            row=row, column=column + 1, sticky="ew", padx=(6, 0), pady=5
        )

    def _request(self) -> dict[str, object]:
        scaffold = "".join(self.scaffold_sequence.get("1.0", "end").split()).upper()
        candidate = Candidate(
            "vhh_scaffold",
            scaffold,
            _validated_scaffold_sha256(scaffold),
            1,
        )
        numbering = AnarciiBackend().number(candidate, "imgt")
        hotspots = tuple(
            token for token in re.split(r"[\s,;]+", self.hotspots.get().strip()) if token
        )
        campaign = EsmVhhDesignCampaign(
            int(self.seed_start.get()),
            int(self.seed_count.get()),
            int(self.batch_size.get()),
            int(self.top_k.get()),
            False,
        )
        return create_vhh_design_request(
            job_name=self.job_name.get(),
            target_name=self.target_name.get(),
            target_sequence=self.target_sequence.get("1.0", "end"),
            scaffold_name=self.scaffold_name.get(),
            scaffold_sequence=scaffold,
            numbering=numbering,
            design_scope="cdr3" if self.scope.get() == "仅设计 CDR3" else "all_cdrs",
            target_hotspots=hotspots,
            campaign=campaign,
        )

    def _background(self, event: str, work: Any) -> None:
        self._set_busy(True)

        def run() -> None:
            try:
                self.events.put((event, work()))
            except Exception as exc:  # noqa: BLE001 - UI thread boundary
                self.events.put(("error", exc))

        threading.Thread(target=run, daemon=True).start()

    def _submit(self) -> None:
        self.status.set("正在用 ANARCII 识别 CDR，并提交设计任务……")
        self._background("submitted", lambda: self.service.submit(self.profile, self._request()))

    def _refresh(self) -> None:
        self.status.set("正在刷新设计任务……")
        self._background("jobs", lambda: self.service.sync_jobs(self.profile))

    def _download(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        self.status.set("正在下载序列、评分表和复合物结构……")
        self._background("downloaded", lambda: self.service.download_results(selected))

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        self.submit_button.configure(state=state)
        self.refresh_button.configure(state=state)
        self._selection_changed()

    def _selected(self) -> EsmVhhDesignRemoteJob | None:
        selection = self.tree.selection()
        if not selection:
            return None
        index = int(selection[0])
        return self.jobs[index] if 0 <= index < len(self.jobs) else None

    def _selection_changed(self, _event: object | None = None) -> None:
        selected = self._selected()
        enabled = selected is not None and selected.status == "completed"
        self.download_button.configure(
            state="normal" if enabled else "disabled"
        )

    def _show_jobs(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for index, job in enumerate(self.jobs):
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    _STATUS.get(job.status, job.status),
                    job.job_name,
                    job.target_name,
                    "CDR3" if job.design_scope == "cdr3" else "全部 CDR",
                    f"{job.seed_count} × {job.batch_size}",
                    job.candidate_count,
                    job.submitted_at,
                ),
            )
        self._selection_changed()

    def _drain(self) -> None:
        if self._destroyed:
            return
        self._cancel_event_poll()
        try:
            while not self._destroyed:
                event, payload = self.events.get_nowait()
                self._set_busy(False)
                if event == "error":
                    self.status.set(f"操作失败：{payload}")
                    messagebox.showerror("VHH 序列设计", str(payload), parent=self)
                elif event == "submitted":
                    existing = [job for job in self.jobs if job.job_id != payload.job_id]
                    self.jobs = [payload, *existing]
                    self._show_jobs()
                    self.status.set(f"已提交：{payload.job_id}")
                elif event == "jobs":
                    self.jobs = payload
                    self._show_jobs()
                    self.status.set(f"已同步 {len(self.jobs)} 个设计任务。")
                elif event == "downloaded":
                    self.status.set(f"结果已下载：{payload}")
        except queue.Empty:
            pass
        if not self._destroyed:
            self._event_poll_after_id = self.after(150, self._drain)

    def _open_results(self) -> None:
        self.download_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(self.download_dir)  # noqa: S606
