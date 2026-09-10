"""Fast, exact protein-sequence duplicate detection for text tables."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from .text_table_tool import ParsedTextTable, detect_protein_sequence_column

_STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")


@dataclass
class _SequenceGroup:
    sequence: str
    fingerprint: str
    row_indexes: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class SequenceDeduplicationResult:
    annotated_table: ParsedTextTable
    unique_table: ParsedTextTable
    sequence_column: int
    total_count: int
    unique_count: int
    duplicate_group_count: int
    removed_count: int


def _normalise_sequence(value: str) -> str:
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    sequence = "".join(line for line in lines if not line.startswith(">"))
    sequence = "".join(sequence.split()).upper().rstrip("*")
    invalid = sorted(set(sequence) - _STANDARD_AMINO_ACIDS)
    if not sequence:
        raise ValueError("空序列")
    if invalid:
        raise ValueError(f"无效序列（含字符：{''.join(invalid)}）")
    return sequence


def parse_fasta_for_deduplication(text: str) -> ParsedTextTable:
    """Convert FASTA to a two-column table without requiring unique headers."""

    if not text.lstrip().startswith(">"):
        raise ValueError("FASTA文本必须以 >名称 开头")
    rows: list[list[str]] = []
    current_name: str | None = None
    current_sequence: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            if current_name is not None:
                rows.append([current_name, "".join(current_sequence)])
            current_name = stripped[1:].strip() or f"sequence_{len(rows) + 1:04d}"
            current_sequence = []
        elif current_name is None:
            raise ValueError("FASTA序列正文前缺少 >名称 行")
        else:
            current_sequence.append(stripped)
    if current_name is not None:
        rows.append([current_name, "".join(current_sequence)])
    if not rows:
        raise ValueError("FASTA文本中没有可检查的氨基酸序列")
    return ParsedTextTable(
        headers=["名称", "氨基酸序列"],
        rows=rows,
        delimiter="fasta",
    )


def deduplicate_protein_table(
    table: ParsedTextTable,
    *,
    sequence_column: int | None = None,
) -> SequenceDeduplicationResult:
    """Group exact sequences in one pass and retain the first row of each group."""

    resolved_column = (
        detect_protein_sequence_column(table) if sequence_column is None else sequence_column
    )
    if not 0 <= resolved_column < len(table.headers):
        raise ValueError("氨基酸序列列超出表格范围")

    buckets: dict[str, list[_SequenceGroup]] = {}
    row_groups: list[_SequenceGroup | None] = []
    row_errors: list[str | None] = []
    groups_in_first_seen_order: list[_SequenceGroup] = []
    for row_index, row in enumerate(table.rows, start=1):
        try:
            sequence = _normalise_sequence(row[resolved_column])
        except ValueError as exc:
            row_groups.append(None)
            row_errors.append(str(exc))
            continue
        fingerprint = hashlib.sha256(sequence.encode("ascii")).hexdigest()
        group = next(
            (
                existing
                for existing in buckets.get(fingerprint, [])
                if existing.sequence == sequence
            ),
            None,
        )
        if group is None:
            group = _SequenceGroup(sequence=sequence, fingerprint=fingerprint)
            buckets.setdefault(fingerprint, []).append(group)
            groups_in_first_seen_order.append(group)
        group.row_indexes.append(row_index)
        row_groups.append(group)
        row_errors.append(None)

    duplicate_groups = [group for group in groups_in_first_seen_order if len(group.row_indexes) > 1]
    group_ids = {
        id(group): f"DUP{index:04d}" for index, group in enumerate(duplicate_groups, start=1)
    }
    metadata_headers = [
        "标准化长度",
        "重复状态",
        "重复组",
        "重复次数",
        "首次出现行",
        "SHA256短指纹",
    ]
    annotated_rows: list[list[str]] = []
    unique_rows: list[list[str]] = []
    for row_index, (row, group, error) in enumerate(
        zip(table.rows, row_groups, row_errors, strict=True),
        start=1,
    ):
        if group is None:
            annotated_rows.append(
                [*row, "0", error or "invalid_sequence", "", "0", str(row_index), ""]
            )
            unique_rows.append(list(row))
            continue
        duplicate_count = len(group.row_indexes)
        status = "完全重复" if duplicate_count > 1 else "唯一"
        annotated_rows.append(
            [
                *row,
                str(len(group.sequence)),
                status,
                group_ids.get(id(group), ""),
                str(duplicate_count),
                str(group.row_indexes[0]),
                group.fingerprint[:12],
            ]
        )
        if row_index == group.row_indexes[0]:
            unique_rows.append(list(row))

    return SequenceDeduplicationResult(
        annotated_table=ParsedTextTable(
            headers=[*table.headers, *metadata_headers],
            rows=annotated_rows,
            delimiter=table.delimiter,
        ),
        unique_table=ParsedTextTable(
            headers=list(table.headers),
            rows=unique_rows,
            delimiter=table.delimiter,
        ),
        sequence_column=resolved_column,
        total_count=len(table.rows),
        unique_count=len(unique_rows),
        duplicate_group_count=len(duplicate_groups),
        removed_count=len(table.rows) - len(unique_rows),
    )
