from il18_screen.sequence_deduplication import (
    deduplicate_protein_table,
    parse_fasta_for_deduplication,
)
from il18_screen.text_table_tool import ParsedTextTable


def test_exact_duplicates_are_grouped_and_only_the_first_row_is_retained() -> None:
    sequence_a = "ACDEFGHIKLMNPQRSTVWY" * 4
    sequence_b = "YWVTSRQPNMLKIHGFEDCA" * 4
    table = ParsedTextTable(
        headers=["名称", "氨基酸序列"],
        rows=[
            ["VHH-001", sequence_a],
            ["VHH-002", sequence_b],
            ["VHH-003", sequence_a.lower() + "*"],
            ["VHH-004", sequence_b],
        ],
        delimiter=",",
    )

    result = deduplicate_protein_table(table)

    assert result.total_count == 4
    assert result.unique_count == 2
    assert result.duplicate_group_count == 2
    assert result.removed_count == 2
    assert result.unique_table.rows == [
        ["VHH-001", sequence_a],
        ["VHH-002", sequence_b],
    ]
    status_index = result.annotated_table.headers.index("重复状态")
    group_index = result.annotated_table.headers.index("重复组")
    assert [row[status_index] for row in result.annotated_table.rows] == [
        "完全重复",
        "完全重复",
        "完全重复",
        "完全重复",
    ]
    assert [row[group_index] for row in result.annotated_table.rows] == [
        "DUP0001",
        "DUP0002",
        "DUP0001",
        "DUP0002",
    ]


def test_invalid_rows_are_reported_and_never_silently_deleted() -> None:
    sequence = "ACDEFGHIKLMNPQRSTVWY" * 3
    table = ParsedTextTable(
        headers=["名称", "氨基酸序列"],
        rows=[
            ["valid-1", sequence],
            ["invalid", sequence + "-"],
            ["valid-duplicate", sequence],
        ],
        delimiter=",",
    )

    result = deduplicate_protein_table(table, sequence_column=1)

    status_index = result.annotated_table.headers.index("重复状态")
    assert result.annotated_table.rows[1][status_index].startswith("无效序列")
    assert result.unique_table.rows == [
        ["valid-1", sequence],
        ["invalid", sequence + "-"],
    ]
    assert result.removed_count == 1


def test_fasta_headers_are_preserved_while_sequences_are_deduplicated() -> None:
    fasta = """>VHH-001 first candidate
ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY
>VHH-002
YWVTSRQPNMLKIHGFEDCAYWVTSRQPNMLKIHGFEDCA
>VHH-003 duplicate of first
acdefghiklmnpqrstvwyacdefghiklmnpqrstvwy
"""

    table = parse_fasta_for_deduplication(fasta)
    result = deduplicate_protein_table(table, sequence_column=1)

    assert table.rows[0][0] == "VHH-001 first candidate"
    assert result.unique_table.rows == table.rows[:2]
    assert result.removed_count == 1
