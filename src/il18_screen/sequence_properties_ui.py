from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .path_drop import enable_file_drop, select_dropped_path
from .sequence_properties import (
    SequenceProperties,
    analyze_sequences,
    export_sequence_properties,
    parse_sequence_input,
    results_to_rows,
)

INPUT_MODES = {
    "自动识别": "auto",
    "单条序列": "single",
    "每行一条序列": "lines",
    "名称＋序列两列": "table",
    "FASTA": "fasta",
}


def _read_sequence_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("文件编码无法识别，请改存为 UTF-8、UTF-16 或 GB18030 文本。")


def _parse_ph_values(value: str) -> tuple[float, ...]:
    parts = [part.strip() for part in value.replace("，", ",").split(",") if part.strip()]
    if not parts:
        raise ValueError("至少填写一个 pH，例如 5.5, 7.4, 8.0。")
    try:
        ph_values = tuple(float(part) for part in parts)
    except ValueError as exc:
        raise ValueError("pH 必须是数字，并用逗号分隔。") from exc
    for ph in ph_values:
        if not 0.0 <= ph <= 14.0:
            raise ValueError(f"pH 必须在 0 到 14 之间，当前值为 {ph:g}。")
    if len(set(ph_values)) != len(ph_values):
        raise ValueError("pH 列表中存在重复值。")
    return ph_values


class SequencePropertiesPanel(ttk.Frame):
    def __init__(self, master: tk.Misc, project_root: Path) -> None:
        super().__init__(master)
        self.project_root = project_root
        self.source_path = tk.StringVar()
        self.ph_values = tk.StringVar(value="5.5, 7.4, 8.0")
        self.input_mode = tk.StringVar(value="自动识别")
        self.input_summary = tk.StringVar()
        self.show_comparison = tk.BooleanVar(value=False)
        self.status = tk.StringVar()
        self.results: list[SequenceProperties] = []
        self._preview_after_id: str | None = None
        self._build()

    def _build(self) -> None:
        source = ttk.LabelFrame(self, text="序列输入", padding=12)
        source.pack(fill="both", expand=False)

        file_row = ttk.Frame(source)
        file_row.pack(fill="x", pady=(0, 8))
        ttk.Label(file_row, text="序列文件", width=10).pack(side="left")
        self.source_entry = ttk.Entry(file_row, textvariable=self.source_path)
        self.source_entry.pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(file_row, text="选择…", command=self._choose_file).pack(
            side="left", padx=(8, 0)
        )

        mode_row = ttk.Frame(source)
        mode_row.pack(fill="x", pady=(0, 8))
        ttk.Label(mode_row, text="格式", width=10).grid(
            row=0,
            column=0,
            sticky="w",
        )
        self.input_mode_combo = ttk.Combobox(
            mode_row,
            textvariable=self.input_mode,
            values=list(INPUT_MODES),
            state="readonly",
            width=22,
        )
        self.input_mode_combo.grid(row=0, column=1, sticky="w")
        self.input_mode_combo.bind("<<ComboboxSelected>>", self._schedule_input_preview)
        ttk.Label(
            mode_row,
            textvariable=self.input_summary,
            foreground="#5d5d5d",
            wraplength=480,
            justify="left",
        ).grid(
            row=1,
            column=1,
            sticky="w",
            pady=(5, 0),
        )

        self.input_text = tk.Text(
            source,
            height=10,
            wrap="char",
            undo=True,
            font=("Consolas", 10),
        )
        input_scroll = ttk.Scrollbar(
            source,
            orient="vertical",
            command=self.input_text.yview,
        )
        self.input_text.configure(yscrollcommand=input_scroll.set)
        self.input_text.bind("<KeyRelease>", self._schedule_input_preview)
        self.input_text.pack(side="left", fill="both", expand=True)
        input_scroll.pack(side="right", fill="y")

        controls = ttk.LabelFrame(self, text="计算设置", padding=(12, 10))
        controls.pack(fill="x", pady=(12, 0))
        ttk.Label(controls, text="电荷 pH 值").grid(
            row=0,
            column=0,
            sticky="w",
        )
        ttk.Entry(controls, textvariable=self.ph_values, width=24).grid(
            row=0,
            column=1,
            sticky="w",
            padx=(8, 0),
        )
        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(12, 8))
        ttk.Button(
            actions,
            text="开始计算",
            command=self._analyze,
            style="Accent.TButton",
        ).pack(side="left")
        self.export_button = ttk.Button(
            actions,
            text="导出结果",
            command=self._export,
            state="disabled",
        )
        self.export_button.pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="清空", command=self._clear).pack(side="left", padx=(8, 0))
        result_frame = ttk.LabelFrame(self, text="分析结果", padding=6)
        result_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(result_frame, show="headings", height=12)
        y_scroll = ttk.Scrollbar(result_frame, orient="vertical", command=self.tree.yview)
        x_scroll = ttk.Scrollbar(result_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        result_frame.rowconfigure(0, weight=1)
        result_frame.columnconfigure(0, weight=1)

        ttk.Label(self, textvariable=self.status, wraplength=620).pack(
            fill="x", anchor="w", pady=(8, 0)
        )
        self.after_idle(
            lambda: enable_file_drop(self.source_entry, self._accept_dropped_file)
        )

    def _selected_input_mode(self) -> str:
        return INPUT_MODES.get(self.input_mode.get(), "auto")

    def _schedule_input_preview(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        if self._preview_after_id is not None:
            self.after_cancel(self._preview_after_id)
        self._preview_after_id = self.after(250, self._update_input_preview)

    def _update_input_preview(self) -> None:
        self._preview_after_id = None
        text = self.input_text.get("1.0", "end-1c")
        if not text.strip():
            self.input_summary.set("")
            return
        try:
            records = parse_sequence_input(
                text,
                input_mode=self._selected_input_mode(),
            )
        except ValueError as exc:
            self.input_summary.set(f"暂未识别：{exc}")
            return
        total_residues = sum(len(record.sequence) for record in records)
        self.input_summary.set(
            f"已识别 {len(records)} 条序列，共 {total_residues} aa"
        )

    def _choose_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择蛋白质序列文件",
            filetypes=[
                ("序列文件", "*.fasta *.fa *.faa *.txt"),
                ("表格文本", "*.csv *.tsv"),
                ("所有文件", "*.*"),
            ],
        )
        if not chosen:
            return
        self._load_sequence_file(Path(chosen))

    def _accept_dropped_file(self, paths: list[str | bytes]) -> None:
        try:
            source = select_dropped_path(
                paths,
                expected_kind="file",
                allowed_suffixes={".fasta", ".fa", ".faa", ".txt", ".csv", ".tsv"},
            )
        except Exception as exc:
            messagebox.showerror("无法读取序列文件", str(exc), parent=self)
            return
        self._load_sequence_file(source)

    def _load_sequence_file(self, source: Path) -> None:
        try:
            text = _read_sequence_text(source)
        except Exception as exc:
            messagebox.showerror("无法读取序列文件", str(exc), parent=self)
            return
        self.source_path.set(str(source))
        self.input_text.delete("1.0", "end")
        self.input_text.insert("1.0", text)
        self._update_input_preview()
        self.status.set(f"已载入 {source.name}")

    def _analyze(self) -> None:
        try:
            ph_values = _parse_ph_values(self.ph_values.get())
            results = analyze_sequences(
                self.input_text.get("1.0", "end-1c"),
                ph_values=ph_values,
                input_mode=self._selected_input_mode(),
            )
        except Exception as exc:
            messagebox.showerror("序列分析失败", str(exc), parent=self)
            return
        self.results = results
        rows = results_to_rows(results)
        self._show_rows(rows)
        self.export_button.configure(state="normal")
        self.status.set(f"计算完成：{len(results)} 条序列")

    def _show_rows(self, rows: list[dict[str, object]]) -> None:
        self.tree.delete(*self.tree.get_children())
        if not rows:
            self.tree["columns"] = ()
            return
        hidden_by_default = {
            "分子量_Da",
            "简化电荷",
            "等电点_IPC2_protein",
        }
        visible_headers = [
            header
            for header in rows[0]
            if header != "序列"
            and (
                self.show_comparison.get()
                or (
                    header not in hidden_by_default
                    and "IPC1_网站对照" not in header
                    and "IPC1_protein_网站对照" not in header
                )
            )
        ]
        columns = [f"column_{index}" for index in range(len(visible_headers))]
        self.tree["columns"] = columns
        for column, header in zip(columns, visible_headers, strict=True):
            display_header = self._display_header(header)
            self.tree.heading(column, text=display_header)
            width = 190 if header == "名称" else max(108, len(display_header) * 12)
            self.tree.column(column, width=width, minwidth=90, anchor="center")
        self.tree.tag_configure("even", background="#F4F8FC")
        for index, row in enumerate(rows):
            self.tree.insert(
                "",
                "end",
                values=[row[header] for header in visible_headers],
                tags=("even",) if index % 2 else (),
            )

    @staticmethod
    def _display_header(header: str) -> str:
        replacements = {
            "长度_aa": "长度 (aa)",
            "分子量_kDa": "分子量 (kDa)",
            "分子量_Da": "分子量 (Da)",
            "等电点_IPC2_SVR19": "推荐 pI",
            "等电点_IPC2_protein": "IPC2 pI 对照",
            "等电点_IPC1_protein_网站对照": "IPC1 pI 对照",
        }
        if header.startswith("净电荷_IPC2_pH"):
            return header.replace("净电荷_IPC2_pH", "净电荷 pH")
        if header.startswith("净电荷_IPC1_网站对照_pH"):
            return header.replace("净电荷_IPC1_网站对照_pH", "IPC1 电荷 pH")
        return replacements.get(header, header)

    def _refresh_results(self) -> None:
        if self.results:
            self._show_rows(results_to_rows(self.results))

    def _export(self) -> None:
        if not self.results:
            return
        chosen = filedialog.askdirectory(
            parent=self,
            title="选择序列理化性质结果文件夹",
            initialdir=str(self.project_root / "workspace" / "runs"),
        )
        if not chosen:
            return
        try:
            paths = export_sequence_properties(Path(chosen), self.results)
        except PermissionError:
            messagebox.showerror(
                "结果导出失败",
                "目标文件夹无法写入。请关闭正在占用结果文件的 Excel/WPS，"
                "或选择一个具有写入权限的文件夹。",
                parent=self,
            )
            return
        except Exception as exc:
            messagebox.showerror("结果导出失败", str(exc), parent=self)
            return
        used_numbered_name = paths["xlsx"].stem != "序列理化性质"
        if used_numbered_name:
            self.status.set(
                f"同名结果正在使用，已安全另存为：{paths['xlsx'].name}"
            )
        else:
            self.status.set(f"已导出：{paths['csv'].name} 和 {paths['xlsx'].name}")
        note = (
            "\n\n原结果文件正在 Excel/WPS 中使用，程序未覆盖它，已自动使用新编号。"
            if used_numbered_name
            else ""
        )
        messagebox.showinfo(
            "导出完成",
            f"CSV：{paths['csv']}\nExcel：{paths['xlsx']}{note}",
            parent=self,
        )

    def _clear(self) -> None:
        self.source_path.set("")
        self.input_text.delete("1.0", "end")
        self.input_mode.set("自动识别")
        self.input_summary.set("")
        self.show_comparison.set(False)
        self.results = []
        self.tree.delete(*self.tree.get_children())
        self.export_button.configure(state="disabled")
        self.status.set("已清空。")
