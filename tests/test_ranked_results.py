import zipfile
from pathlib import Path

from il18_screen.ranked_results import (
    LatestRequestGate,
    RankedResultMarkStore,
    RankedResultsReview,
)


def test_project_detail_defaults_to_conservative_interface_score_and_excludes_model_path() -> None:
    review = RankedResultsReview(
        [
            {
                "candidate_name": "VHH_low",
                "pair_iptm_min": 0.42,
                "iptm": 0.61,
                "top_model_path": "not-for-the-table.cif",
            },
            {
                "candidate_name": "VHH_high",
                "pair_iptm_min": 0.78,
                "iptm": 0.70,
                "top_model_path": "not-for-the-table.cif",
            },
        ]
    )

    assert [row["candidate_name"] for row in review.visible_rows] == ["VHH_high", "VHH_low"]
    assert "top_model_path" not in review.column_keys
    assert "classification" not in review.column_keys
    assert "best_jaccard_overlap" not in review.column_keys
    assert "best_reference_epitope_recall" not in review.column_keys
    assert "confidence_score" not in review.column_keys
    assert "complex_iplddt" not in review.column_keys
    assert "complex_ipde" not in review.column_keys
    assert [row["rank"] for row in review.visible_rows] == [1, 2]


def test_project_detail_can_search_sort_mark_and_export(tmp_path: Path) -> None:
    review = RankedResultsReview(
        [
            {"candidate_name": "VHH_010", "pair_iptm_min": 0.65, "iptm": 0.70},
            {"candidate_name": "VHH_002", "pair_iptm_min": 0.60, "iptm": 0.81},
        ]
    )

    review.set_query("002")
    assert [row["candidate_name"] for row in review.visible_rows] == ["VHH_002"]
    review.set_query("")
    review.sort_by("iptm", descending=True)
    review.toggle_mark("VHH_002")
    csv_path = review.export_csv(tmp_path / "ranked.csv")
    xlsx_path = review.export_xlsx(tmp_path / "ranked.xlsx")

    assert [row["candidate_name"] for row in review.visible_rows] == ["VHH_002", "VHH_010"]
    assert review.is_marked("VHH_002")
    assert "已标记" in csv_path.read_text(encoding="utf-8-sig")
    assert xlsx_path.is_file() and xlsx_path.stat().st_size > 0


def test_project_detail_exports_original_input_sequences_at_the_end(tmp_path: Path) -> None:
    review = RankedResultsReview(
        [{"candidate_name": "VHH_001", "pair_iptm_min": 0.71}],
        input_sequences_by_candidate={
            "VHH_001": (("A", "TARGETSEQ"), ("B", "VHHSEQ"))
        },
    )

    csv_path = review.export_csv(tmp_path / "project.csv")
    xlsx_path = review.export_xlsx(tmp_path / "project.xlsx")

    csv = csv_path.read_text(encoding="utf-8-sig")
    assert csv.rstrip().endswith("TARGETSEQ,VHHSEQ")
    assert "链A原始输入序列" in csv
    with zipfile.ZipFile(xlsx_path) as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
    assert "TARGETSEQ" in strings
    assert "VHHSEQ" in strings


def test_project_detail_returns_only_the_requested_page_for_large_projects() -> None:
    review = RankedResultsReview(
        [
            {
                "candidate_name": f"VHH_{index:05d}",
                "pair_iptm_min": index / 10_000,
            }
            for index in range(5_101)
        ]
    )

    page = review.page(2, page_size=100)

    assert len(page.rows) == 100
    assert page.page_number == 2
    assert page.total_rows == 5_101
    assert page.total_pages == 52
    assert page.first_row_number == 101
    assert page.last_row_number == 200


def test_prepared_project_detail_pages_reuse_the_ranked_index() -> None:
    conversions = 0

    class _CountedNumber:
        def __init__(self, value: float) -> None:
            self.value = value

        def __float__(self) -> float:
            nonlocal conversions
            conversions += 1
            return self.value

    review = RankedResultsReview(
        [
            {
                "candidate_name": f"VHH_{index:05d}",
                "pair_iptm_min": _CountedNumber(index / 10_000),
            }
            for index in range(5_101)
        ]
    )

    prepared = review.prepare(page_size=100)
    conversions_after_prepare = conversions
    first_page = review.page(1, page_size=100)

    assert prepared.rows == first_page.rows
    assert first_page.total_rows == 5_101
    assert conversions == conversions_after_prepare


def test_only_the_latest_project_detail_request_can_update_the_workspace() -> None:
    gate = LatestRequestGate()

    old_request = gate.start("large_project")
    current_request = gate.start("small_project")

    assert not gate.is_current("large_project", old_request)
    assert gate.is_current("small_project", current_request)


def test_project_marks_are_persisted_per_server_job(tmp_path: Path) -> None:
    store = RankedResultMarkStore(tmp_path / "marks.json")

    store.save("job_a", {"VHH_001", "VHH_002"})
    store.save("job_b", {"VHH_other"})

    assert store.load("job_a") == {"VHH_001", "VHH_002"}
    assert store.load("job_b") == {"VHH_other"}


def test_ranked_excel_uses_numeric_cells_with_five_decimal_display(tmp_path: Path) -> None:
    review = RankedResultsReview(
        [{"candidate_name": "VHH_001", "pair_iptm_min": 0.712345678}],
    )

    path = review.export_xlsx(tmp_path / "scores.xlsx")

    import zipfile

    with zipfile.ZipFile(path) as workbook:
        styles = workbook.read("xl/styles.xml").decode("utf-8")
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert 'formatCode="0.00000"' in styles
    assert "0.712345678" in sheet
