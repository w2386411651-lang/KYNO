"""Reusable Tk widgets shared by the three model prediction workspaces."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Sequence
from functools import partial
from tkinter import ttk
from typing import Any

from .prediction_inputs import PredictionEntity, PredictionEntityType

ENTITY_TYPE_LABELS: dict[str, PredictionEntityType] = {
    "Protein": "protein",
    "DNA": "dna",
    "RNA": "rna",
    "Ligand": "ligand",
    "Ion": "ion",
}


class PredictionEntityList(ttk.Frame):
    """Ordered add/remove entity editor with model-specific allowed types."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        allowed_types: Sequence[str] = ("Protein",),
        minimum_entities: int = 1,
    ) -> None:
        super().__init__(parent)
        if not allowed_types or any(label not in ENTITY_TYPE_LABELS for label in allowed_types):
            raise ValueError("实体编辑器包含不受支持的类型")
        self.allowed_types = tuple(allowed_types)
        self.minimum_entities = max(1, int(minimum_entities))
        self.editors: list[dict[str, Any]] = []
        self.columnconfigure(0, weight=1)
        for _index in range(self.minimum_entities):
            self.add_entity()

    def add_entity(self, entity_type: str = "Protein") -> None:
        if entity_type not in self.allowed_types:
            entity_type = self.allowed_types[0]
        frame = ttk.LabelFrame(self, text="实体", padding=10)
        frame.columnconfigure(3, weight=1)
        kind = tk.StringVar(value=entity_type)
        copies = tk.StringVar(value="1")
        ttk.Label(frame, text="类型").grid(row=0, column=0, sticky="w")
        ttk.Combobox(
            frame,
            textvariable=kind,
            values=self.allowed_types,
            state="readonly",
            width=12,
        ).grid(row=0, column=1, sticky="w", padx=(8, 18))
        ttk.Label(frame, text="拷贝数").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(frame, from_=1, to=999, textvariable=copies, width=6).grid(
            row=0,
            column=3,
            sticky="w",
            padx=(8, 0),
        )
        value = tk.Text(frame, height=3, wrap="char", font=("Consolas", 10))
        value.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        editor: dict[str, Any] = {
            "frame": frame,
            "kind": kind,
            "count": copies,
            "value": value,
        }
        ttk.Button(
            frame,
            text="移除",
            command=partial(self.remove_entity, editor),
        ).grid(row=2, column=3, sticky="e", pady=(5, 0))
        self.editors.append(editor)
        self._relayout()

    def remove_entity(self, editor: dict[str, Any]) -> None:
        if len(self.editors) <= self.minimum_entities or editor not in self.editors:
            return
        self.editors.remove(editor)
        editor["frame"].destroy()
        self._relayout()

    def _relayout(self) -> None:
        for index, editor in enumerate(self.editors, start=1):
            editor["frame"].configure(text=f"实体 {index}")
            editor["frame"].grid(row=index - 1, column=0, sticky="ew", pady=(0, 8))

    def entities(self, *, use_template: bool = True) -> tuple[PredictionEntity, ...]:
        resolved: list[PredictionEntity] = []
        for index, editor in enumerate(self.editors, start=1):
            try:
                copies = int(editor["count"].get().strip())
            except ValueError as exc:
                raise ValueError(f"实体 {index} 的拷贝数必须是正整数") from exc
            if not 1 <= copies <= 999:
                raise ValueError(f"实体 {index} 的拷贝数必须在 1–999 之间")
            value = editor["value"].get("1.0", "end-1c")
            if not value.strip():
                raise ValueError(f"实体 {index} 不能为空")
            resolved.append(
                PredictionEntity(
                    entity_type=ENTITY_TYPE_LABELS[editor["kind"].get()],
                    value=value,
                    copies=copies,
                    use_template=use_template,
                )
            )
        return tuple(resolved)


__all__ = ["ENTITY_TYPE_LABELS", "PredictionEntityList"]
