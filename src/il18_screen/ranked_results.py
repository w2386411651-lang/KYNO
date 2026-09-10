"""Reusable review-table model and exports for ranked prediction results."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import xlsxwriter  # type: ignore[import-untyped]


@dataclass(frozen=True)
class RankedResultColumn:
    key: str
    heading: str
    width: int
    numeric: bool = False


@dataclass(frozen=True)
class RankedResultPage:
    """A bounded page of ranked rows for responsive desktop rendering."""

    rows: list[dict[str, Any]]
    page_number: int
    page_size: int
    total_rows: int
    total_pages: int
    first_row_number: int
    last_row_number: int


class LatestRequestGate:
    """Accept results only from the most recently started keyed request."""

    def __init__(self) -> None:
        self._generation = 0
        self._key: str | None = None

    def start(self, key: str) -> int:
        self._generation += 1
        self._key = str(key)
        return self._generation

    def is_current(self, key: str, generation: int) -> bool:
        return self._key == str(key) and self._generation == int(generation)

    def invalidate(self) -> None:
        self._generation += 1
        self._key = None


RANKED_RESULT_COLUMNS: tuple[RankedResultColumn, ...] = (
    RankedResultColumn("rank", "排名", 58, numeric=True),
    RankedResultColumn("marked", "标记", 58),
    RankedResultColumn("candidate_name", "候选名称", 220),
    RankedResultColumn("model_count", "模型数", 68, numeric=True),
    RankedResultColumn("ptm", "pTM", 70, numeric=True),
    RankedResultColumn("iptm", "ipTM", 70, numeric=True),
    RankedResultColumn("pair_iptm_min", "pair ipTM（保守）", 118, numeric=True),
    RankedResultColumn("iptm_mean", "ipTM 均值", 88, numeric=True),
    RankedResultColumn("iptm_std", "ipTM 波动", 88, numeric=True),
    RankedResultColumn("status", "分析状态", 90),
)

AF3_FIXED75_RESULT_COLUMNS: tuple[RankedResultColumn, ...] = (
    RankedResultColumn("rank", "排名", 58, numeric=True),
    RankedResultColumn("marked", "标记", 58),
    RankedResultColumn("candidate_name", "候选名称", 220),
    RankedResultColumn("local_interface_score", "局部界面分", 100, numeric=True),
    RankedResultColumn("confidence_tier", "单模型分级", 135),
    RankedResultColumn("review_tier", "复核分级", 150),
    RankedResultColumn("vhh_chain_ptm", "VHH链pTM", 90, numeric=True),
    RankedResultColumn("pair_iptm_local", "VHH-底座pair ipTM", 130, numeric=True),
    RankedResultColumn("best_target_copy", "最佳75aa重复", 100, numeric=True),
    RankedResultColumn("best_target_pae_p10", "目标区PAE P10", 110, numeric=True),
    RankedResultColumn(
        "best_target_contact_top10_mean",
        "目标区接触概率Top10",
        135,
        numeric=True,
    ),
    RankedResultColumn("target_contact_specificity", "目标区接触特异性", 120, numeric=True),
    RankedResultColumn(
        "best_target_contact_target_residue_count",
        "目标区独立接触残基",
        126,
        numeric=True,
    ),
    RankedResultColumn(
        "best_target_contact_vhh_residue_count",
        "VHH独立接触残基",
        118,
        numeric=True,
    ),
    RankedResultColumn("linker_contact_top10_mean", "连接肽接触概率", 115, numeric=True),
    RankedResultColumn("scaffold_geometry_status", "底座几何状态", 105),
    RankedResultColumn(
        "scaffold_overall_ca_rmsd_angstrom",
        "底座Cα RMSD(Å)",
        112,
        numeric=True,
    ),
    RankedResultColumn(
        "scaffold_max_centroid_distance_error_angstrom",
        "底座最大质心距离误差(Å)",
        155,
        numeric=True,
    ),
    RankedResultColumn("scaffold_chain_ptm", "底座链pTM", 90, numeric=True),
    RankedResultColumn("vhh_mean_plddt", "VHH平均pLDDT", 100, numeric=True),
    RankedResultColumn("model_count", "模型数", 68, numeric=True),
    RankedResultColumn("independent_seed_count", "独立seed数", 86, numeric=True),
    RankedResultColumn("supporting_seed_count", "支持seed数", 86, numeric=True),
    RankedResultColumn("ptm", "全局pTM（次要）", 105, numeric=True),
    RankedResultColumn("iptm", "全局ipTM", 82, numeric=True),
    RankedResultColumn("scoring_status", "局部评分状态", 100),
    RankedResultColumn("scoring_message", "局部评分说明", 220),
)

_INTEGER_RESULT_COLUMNS = {
    "rank",
    "model_count",
    "analysed_model_count",
    "supporting_model_count",
    "representative_model",
    "best_target_copy",
    "best_target_contact_pairs_ge_0_2",
    "best_target_contact_target_residue_count",
    "best_target_contact_vhh_residue_count",
    "independent_seed_count",
    "supporting_seed_count",
}


class RankedResultMarkStore:
    """Persist a user's review marks locally without changing the server project."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, job_id: str) -> set[str]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        values = payload.get(job_id, []) if isinstance(payload, dict) else []
        return {str(value) for value in values if str(value).strip()}

    def save(self, job_id: str, names: set[str]) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload[job_id] = sorted(names, key=str.casefold)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


class RankedResultsReview:
    """Present, search, mark, sort and export a server ranking without UI coupling."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        marked_names: set[str] | None = None,
        columns: tuple[RankedResultColumn, ...] = RANKED_RESULT_COLUMNS,
        default_sort_column: str = "pair_iptm_min",
        input_sequences_by_candidate: Mapping[str, tuple[tuple[str, str], ...]]
        | None = None,
    ) -> None:
        if default_sort_column not in {column.key for column in columns}:
            raise ValueError(f"不支持的默认排序字段：{default_sort_column}")
        self._rows = [dict(row) for row in rows]
        self._marked_names = set(marked_names or set())
        self._columns = tuple(columns)
        self._query = ""
        self._sort_column = default_sort_column
        self._descending = True
        self._visible_rows_cache: list[dict[str, Any]] | None = None
        self._input_sequences_by_candidate = {
            str(name).casefold(): tuple(chains)
            for name, chains in (input_sequences_by_candidate or {}).items()
        }
        self._normalize_default_ranks()

    @property
    def column_keys(self) -> tuple[str, ...]:
        return tuple(column.key for column in self._columns)

    @property
    def columns(self) -> tuple[RankedResultColumn, ...]:
        return self._columns

    @property
    def export_columns(self) -> tuple[RankedResultColumn, ...]:
        return self._columns + tuple(
            RankedResultColumn(
                f"input_sequence:{chain_id}",
                f"链{chain_id}原始输入序列",
                420,
            )
            for chain_id in self._input_chain_ids()
        )

    @property
    def marked_names(self) -> set[str]:
        return set(self._marked_names)

    @property
    def sort_column(self) -> str:
        return self._sort_column

    @property
    def descending(self) -> bool:
        return self._descending

    @property
    def visible_rows(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._visible_rows()]

    def prepare(self, *, page_size: int = 100) -> RankedResultPage:
        """Build the searchable ranking once before handing it to a UI thread."""

        return self.page(1, page_size=page_size)

    def with_input_sequences(
        self,
        input_sequences_by_candidate: Mapping[str, tuple[tuple[str, str], ...]],
    ) -> RankedResultsReview:
        """Return an export snapshot without changing the interactive review."""

        visible_rows = self.visible_rows
        snapshot = RankedResultsReview(
            visible_rows,
            marked_names=self._marked_names,
            columns=self._columns,
            default_sort_column=self._sort_column,
            input_sequences_by_candidate=input_sequences_by_candidate,
        )
        snapshot._descending = self._descending
        snapshot._visible_rows_cache = [dict(row) for row in visible_rows]
        return snapshot

    def _visible_rows(self) -> list[dict[str, Any]]:
        cached = self._visible_rows_cache
        if cached is not None:
            return cached
        query = self._query.casefold()
        rows = [
            dict(row, marked=self.is_marked(str(row.get("candidate_name", ""))))
            for row in self._rows
            if not query or query in str(row.get("candidate_name", "")).casefold()
        ]
        present = [row for row in rows if self._has_value(row.get(self._sort_column))]
        missing = [row for row in rows if not self._has_value(row.get(self._sort_column))]
        present.sort(key=self._sort_key, reverse=self._descending)
        self._visible_rows_cache = present + missing
        return self._visible_rows_cache

    def page(self, page_number: int, *, page_size: int = 100) -> RankedResultPage:
        """Return one clamped page without exposing thousands of UI rows at once."""

        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        rows = self._visible_rows()
        total_rows = len(rows)
        total_pages = max(1, (total_rows + page_size - 1) // page_size)
        resolved_page = min(max(1, int(page_number)), total_pages)
        start = (resolved_page - 1) * page_size
        page_rows = [dict(row) for row in rows[start : start + page_size]]
        first_row_number = start + 1 if page_rows else 0
        last_row_number = start + len(page_rows) if page_rows else 0
        return RankedResultPage(
            rows=page_rows,
            page_number=resolved_page,
            page_size=page_size,
            total_rows=total_rows,
            total_pages=total_pages,
            first_row_number=first_row_number,
            last_row_number=last_row_number,
        )

    def set_query(self, value: str) -> None:
        query = value.strip()
        if query == self._query:
            return
        self._query = query
        self._visible_rows_cache = None

    def sort_by(self, column: str, *, descending: bool | None = None) -> None:
        if column not in self.column_keys:
            raise ValueError(f"不支持的排序字段：{column}")
        is_same_column = column == self._sort_column
        self._sort_column = column
        self._descending = (
            (not self._descending if is_same_column else True)
            if descending is None
            else bool(descending)
        )
        self._visible_rows_cache = None

    def toggle_mark(self, candidate_name: str) -> bool:
        if candidate_name in self._marked_names:
            self._marked_names.remove(candidate_name)
            self._visible_rows_cache = None
            return False
        self._marked_names.add(candidate_name)
        self._visible_rows_cache = None
        return True

    def is_marked(self, candidate_name: str) -> bool:
        return candidate_name in self._marked_names

    def export_csv(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        columns = self.export_columns
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=[column.heading for column in columns])
            writer.writeheader()
            for row in self.visible_rows:
                writer.writerow(
                    {
                        column.heading: self.display_value(
                            column.key, self._export_value(row, column.key)
                        )
                        for column in columns
                    }
                )
        return path

    def export_xlsx(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        workbook = xlsxwriter.Workbook(path)
        try:
            sheet = workbook.add_worksheet("任务详情")
            columns = self.export_columns
            header = workbook.add_format(
                {
                    "bold": True,
                    "font_color": "#FFFFFF",
                    "bg_color": "#0F4C5C",
                    "align": "center",
                    "valign": "vcenter",
                    "border": 1,
                }
            )
            regular = workbook.add_format({"border": 1, "valign": "vcenter"})
            marked = workbook.add_format(
                {"border": 1, "bg_color": "#FFF2CC", "valign": "vcenter"}
            )
            numeric = workbook.add_format({"border": 1, "num_format": "0.00000"})
            numeric_marked = workbook.add_format(
                {"border": 1, "bg_color": "#FFF2CC", "num_format": "0.00000"}
            )
            integer = workbook.add_format({"border": 1, "num_format": "0"})
            integer_marked = workbook.add_format(
                {"border": 1, "bg_color": "#FFF2CC", "num_format": "0"}
            )
            for column_index, column in enumerate(columns):
                sheet.write(0, column_index, column.heading, header)
                sheet.set_column(column_index, column_index, min(48, max(9, column.width // 10)))
            for row_index, row in enumerate(self.visible_rows, start=1):
                for column_index, column in enumerate(columns):
                    value = self._export_value(row, column.key)
                    row_marked = bool(row.get("marked"))
                    cell_format = marked if row_marked else regular
                    if column.key == "marked":
                        sheet.write(
                            row_index,
                            column_index,
                            "已标记" if row_marked else "",
                            cell_format,
                        )
                    elif value is None or value == "":
                        sheet.write(row_index, column_index, "—", cell_format)
                    elif column.numeric and isinstance(value, (int, float)):
                        number_format = (
                            integer_marked
                            if row_marked and column.key in _INTEGER_RESULT_COLUMNS
                            else integer
                            if column.key in _INTEGER_RESULT_COLUMNS
                            else numeric_marked
                            if row_marked
                            else numeric
                        )
                        sheet.write_number(
                            row_index,
                            column_index,
                            float(value),
                            number_format,
                        )
                    else:
                        sheet.write(row_index, column_index, str(value), cell_format)
            sheet.freeze_panes(1, 3)
            sheet.autofilter(0, 0, max(1, len(self.visible_rows)), len(columns) - 1)
        finally:
            workbook.close()
        return path

    def display_value(self, column: str, value: Any) -> str:
        if column == "marked":
            return "已标记" if value else ""
        if value is None or value == "":
            return "—"
        if column in _INTEGER_RESULT_COLUMNS:
            try:
                return str(int(float(value)))
            except (TypeError, ValueError):
                return str(value)
        if column in {item.key for item in self.columns if item.numeric}:
            try:
                return f"{float(value):.5f}"
            except (TypeError, ValueError):
                return str(value)
        return str(value)

    def _input_chain_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    chain_id
                    for chains in self._input_sequences_by_candidate.values()
                    for chain_id, _sequence in chains
                    if chain_id
                },
                key=str.casefold,
            )
        )

    def _export_value(self, row: dict[str, Any], column: str) -> Any:
        if not column.startswith("input_sequence:"):
            return row.get(column)
        chain_id = column.partition(":")[2]
        candidate_name = str(row.get("candidate_name", "")).casefold()
        return dict(self._input_sequences_by_candidate.get(candidate_name, ())).get(
            chain_id,
            "not_available",
        )

    def _normalize_default_ranks(self) -> None:
        secondary_column = "iptm" if self._sort_column == "pair_iptm_min" else ""
        ranked = sorted(
            self._rows,
            key=lambda row: (
                not self._has_value(row.get(self._sort_column)),
                -self._number(row.get(self._sort_column)),
                -self._number(row.get(secondary_column)) if secondary_column else 0.0,
                str(row.get("candidate_name", "")).casefold(),
            ),
        )
        for index, row in enumerate(ranked, start=1):
            row["rank"] = index

    def _sort_key(self, row: dict[str, Any]) -> tuple[Any, ...]:
        value = row.get(self._sort_column)
        if self._sort_column == "marked":
            return (bool(value), str(row.get("candidate_name", "")).casefold())
        numeric_column = next(
            (item.numeric for item in self.columns if item.key == self._sort_column),
            False,
        )
        if numeric_column:
            return (self._number(value), str(row.get("candidate_name", "")).casefold())
        return (str(value).casefold(),)

    @staticmethod
    def _number(value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return float("-inf")

    @staticmethod
    def _has_value(value: Any) -> bool:
        return value is not None and value != ""
