import csv
import hashlib
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from il18_screen.vhh_precomplex import (
    AdmissionCandidate,
    AdmissionPolicy,
    SQLiteNoveltyRegistry,
    extract_signature,
    load_candidates_tsv,
    run_admission,
    sequence_sha256,
    write_admission_outputs,
)
from il18_screen.vhh_precomplex_panel import VhhPrecomplexPanel


def _widget_texts(widget: tk.Misc) -> set[str]:
    texts: set[str] = set()
    for child in widget.winfo_children():
        if isinstance(child, (tk.Label, ttk.Label, ttk.LabelFrame)):
            text = str(child.cget("text")).strip()
            if text:
                texts.add(text)
        texts.update(_widget_texts(child))
    return texts


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk layout contract")
def test_precomplex_panel_is_concise_and_stacks_content_for_narrow_windows(
    tmp_path: Path,
) -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        panel = VhhPrecomplexPanel(root, research_root=tmp_path)
        panel.pack(fill="both", expand=True)
        root.geometry("760x700")
        root.update_idletasks()

        texts = _widget_texts(panel)
        assert "任务输入" in texts
        assert "任务目录" in texts
        assert "候选 TSV" in texts
        assert "排除名单 TSV" in texts
        assert "CDR3 差异" in texts
        assert "准入上限" in texts
        assert "候选判定" in texts
        assert "VHH 复合体预测前置准入" not in texts
        assert "规范任务目录" not in texts
        assert "已见黑名单 TSV" not in texts
        assert "候选判定（不显示完整序列）" not in texts
        assert "主路线 · 大规模便宜准入" not in texts
        assert "补充路线 · ESMFold2 精细设计" not in texts
        assert "完全唯一 ≠ 结构多样；近重复按 CDR3 汉明距离单独拦截。" not in texts
        paned_windows = [
            child
            for child in panel.winfo_children()
            if isinstance(child, ttk.PanedWindow)
        ]
        assert len(paned_windows) == 1
        assert str(paned_windows[0].cget("orient")) == "vertical"
        controls = panel.run_button.master
        assert int(panel.run_button.grid_info()["row"]) > 0
        assert all(child.winfo_manager() == "grid" for child in controls.winfo_children())
        table_parent = panel.table.master
        horizontal_scrollbars = [
            child
            for child in table_parent.winfo_children()
            if isinstance(child, ttk.Scrollbar) and str(child.cget("orient")) == "horizontal"
        ]
        assert len(horizontal_scrollbars) == 1
        assert str(panel.table.cget("xscrollcommand"))
    finally:
        root.destroy()


def _vhh() -> str:
    sequence = list(("ADEFGHIKLNPQRSTVWY" * 7)[:121])
    sequence[21] = "C"
    sequence[94] = "C"
    return "".join(sequence)


def _mutate(sequence: str, positions: tuple[int, ...]) -> str:
    residues = list(sequence)
    for position in positions:
        replacement = "G" if residues[position - 1] != "G" else "S"
        residues[position - 1] = replacement
    return "".join(residues)


def _write_seen(path: Path, rows: list[tuple[str, str]]) -> None:
    policy = AdmissionPolicy()
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "candidate_id",
                "library",
                "source",
                "sha256",
                "length",
                "signature_97_110",
            ),
            delimiter="\t",
        )
        writer.writeheader()
        for candidate_id, sequence in rows:
            writer.writerow(
                {
                    "candidate_id": candidate_id,
                    "library": "synthetic",
                    "source": "test",
                    "sha256": sequence_sha256(sequence),
                    "length": len(sequence),
                    "signature_97_110": extract_signature(sequence, policy),
                }
            )


def test_registry_blocks_exact_and_near_duplicates_but_accepts_distance_four(
    tmp_path: Path,
) -> None:
    seen = _vhh()
    distance_four = _mutate(seen, (97, 98, 99, 100))
    distance_one_from_admitted = _mutate(distance_four, (101,))
    seen_path = tmp_path / "seen.tsv"
    _write_seen(seen_path, [("seen-1", seen)])

    result = run_admission(
        [
            AdmissionCandidate("A-new", distance_four),
            AdmissionCandidate("B-near", distance_one_from_admitted),
            AdmissionCandidate("C-exact", seen),
        ],
        seen_blacklist_path=seen_path,
        registry_path=tmp_path / "registry.sqlite",
    )

    by_id = {record.candidate_id: record for record in result.records}
    assert by_id["A-new"].decision == "准入"
    assert by_id["B-near"].reason == "CDR3近重复"
    assert by_id["B-near"].nearest_candidate_id == "A-new"
    assert by_id["B-near"].nearest_signature_distance == 1
    assert by_id["C-exact"].reason == "完全重复"
    assert result.counts["admitted"] == 1


def test_risky_candidate_is_rejected_before_it_can_crowd_the_near_index(
    tmp_path: Path,
) -> None:
    seen = _vhh()
    risky = list(_mutate(seen, (97, 98, 99, 100)))
    for start in (5, 15, 25, 35):
        risky[start : start + 3] = list("NAT")
    risky_sequence = "".join(risky)
    safe_neighbor = _mutate(risky_sequence, (101,))
    seen_path = tmp_path / "seen.tsv"
    _write_seen(seen_path, [("seen-1", seen)])

    result = run_admission(
        [
            AdmissionCandidate("A-risky", risky_sequence),
            AdmissionCandidate("B-safe-neighbor", safe_neighbor),
        ],
        seen_blacklist_path=seen_path,
        registry_path=tmp_path / "registry.sqlite",
        policy=AdmissionPolicy(maximum_risk_points=3),
    )

    by_id = {record.candidate_id: record for record in result.records}
    assert by_id["A-risky"].reason == "可开发性启发式风险超阈值"
    assert by_id["B-safe-neighbor"].reason != "CDR3近重复"


def test_reports_are_deidentified_while_private_admission_keeps_sequences(
    tmp_path: Path,
) -> None:
    seen = _vhh()
    candidate_sequence = _mutate(seen, (97, 98, 99, 100))
    seen_path = tmp_path / "seen.tsv"
    _write_seen(seen_path, [("seen-1", seen)])
    result = run_admission(
        [AdmissionCandidate("novel-1", candidate_sequence)],
        seen_blacklist_path=seen_path,
        registry_path=tmp_path / "registry.sqlite",
    )

    outputs = write_admission_outputs(result, tmp_path)

    assert candidate_sequence not in outputs["records"].read_text(encoding="utf-8-sig")
    assert candidate_sequence not in outputs["report"].read_text(encoding="utf-8")
    assert candidate_sequence in outputs["admitted"].read_text(encoding="utf-8-sig")
    assert candidate_sequence.encode("ascii") not in (tmp_path / "registry.sqlite").read_bytes()


def test_candidate_loader_preserves_scores_without_logging_or_transforming_sequence(
    tmp_path: Path,
) -> None:
    sequence = _vhh()
    path = tmp_path / "candidates.tsv"
    path.write_text(
        "candidate_id\tsequence\tsource\tiptm\tcdr_distogram_proxy\tfinal_loss\n"
        f"vhh-1\t{sequence}\tlocal\t0.42\t0.55\t6.1\n",
        encoding="utf-8",
    )

    candidates = load_candidates_tsv(path)

    assert candidates == [
        AdmissionCandidate(
            candidate_id="vhh-1",
            sequence=sequence,
            source="local",
            iptm=0.42,
            cdr_distogram_proxy=0.55,
            final_loss=6.1,
        )
    ]
    assert hashlib.sha256(candidates[0].sequence.encode("ascii")).hexdigest() == sequence_sha256(
        sequence
    )


def test_registry_rejects_policy_drift(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    with SQLiteNoveltyRegistry(path, AdmissionPolicy()):
        pass
    try:
        SQLiteNoveltyRegistry(path, AdmissionPolicy(minimum_signature_distance=3))
    except ValueError as exc:
        assert str(exc) == "registry_policy_mismatch"
    else:
        raise AssertionError("policy drift must not silently reuse an incompatible registry")


def test_registry_hot_indexes_work_before_batch_commit_and_survive_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "hot-index.sqlite"
    policy = AdmissionPolicy(minimum_signature_distance=4)
    signature = "ADEFGHIKLMNPQR"
    digest = "a" * 64
    with SQLiteNoveltyRegistry(path, policy) as registry:
        assert registry.register(
            sequence_hash=digest,
            candidate_id="candidate-1",
            source="test",
            signature=signature,
            cohort="test",
            near_reference=True,
            decision="admitted",
        )
        assert registry.exact_match(digest) == ("candidate-1", "test")
        assert registry.nearest_within_radius("ADEFGHIKLMNPQS") == ("candidate-1", 1)
        registry.commit()

    with SQLiteNoveltyRegistry(path, policy) as registry:
        assert registry.exact_match(digest) == ("candidate-1", "test")
        assert registry.nearest_within_radius("ADEFGHIKLMNPQS") == ("candidate-1", 1)
