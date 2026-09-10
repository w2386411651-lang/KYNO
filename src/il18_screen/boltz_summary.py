"""Compact, protein-complex-focused summaries for Boltz-2 batches."""

from __future__ import annotations

import csv
import json
import math
import re
import statistics
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

_CONFIDENCE_PATTERN = re.compile(r"^confidence_(?P<stem>.+)_model_(?P<model>\d+)\.json$", re.I)


@dataclass(frozen=True)
class BoltzCandidateSummary:
    rank: int
    candidate_name: str
    status: str
    model_count: int
    confidence_score: float | None
    ptm: float | None
    iptm: float | None
    pair_iptm_min: float | None
    complex_iplddt: float | None
    complex_ipde: float | None
    iptm_mean: float | None
    iptm_std: float | None
    top_model_path: str


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _pair_iptm_min(value: Any) -> float | None:
    if not isinstance(value, (dict, list)):
        return None
    pair_values: list[float] = []
    rows = value.items() if isinstance(value, dict) else enumerate(value)
    for left_key, row in rows:
        if not isinstance(row, (dict, list)):
            continue
        columns = row.items() if isinstance(row, dict) else enumerate(row)
        for right_key, raw in columns:
            if str(left_key) == str(right_key):
                continue
            parsed = _number(raw)
            if parsed is not None:
                pair_values.append(parsed)
    return min(pair_values) if pair_values else None


def _model_path(confidence_path: Path, stem: str) -> Path | None:
    for suffix in (".cif", ".pdb"):
        candidate = confidence_path.with_name(stem + suffix)
        if candidate.is_file():
            return candidate
    return None


def summarize_boltz_results(root: Path) -> list[BoltzCandidateSummary]:
    """Return one ranked row per candidate using model 0 as the displayed pose."""

    resolved_root = root.resolve()
    samples: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(resolved_root.rglob("confidence_*_model_*.json")):
        match = _CONFIDENCE_PATTERN.match(path.name)
        if match is None:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        stem = f"{match.group('stem')}_model_{match.group('model')}"
        structure = _model_path(path, stem)
        candidate_name = path.parent.name or match.group("stem")
        samples.setdefault(candidate_name, []).append(
            {
                "model": int(match.group("model")),
                "confidence_score": _number(payload.get("confidence_score")),
                "ptm": _number(payload.get("ptm")),
                "iptm": _number(payload.get("iptm")),
                "pair_iptm_min": _pair_iptm_min(payload.get("pair_chains_iptm")),
                "complex_iplddt": _number(payload.get("complex_iplddt")),
                "complex_ipde": _number(payload.get("complex_ipde")),
                "model_path": (
                    structure.relative_to(resolved_root).as_posix() if structure else ""
                ),
            }
        )

    unranked: list[BoltzCandidateSummary] = []
    for candidate_name, candidate_samples in samples.items():
        ordered = sorted(
            candidate_samples,
            key=lambda item: (
                item["model"] != 0,
                -(
                    item["confidence_score"]
                    if item["confidence_score"] is not None
                    else float("-inf")
                ),
            ),
        )
        top = ordered[0]
        iptm_values = [
            float(item["iptm"]) for item in candidate_samples if item["iptm"] is not None
        ]
        unranked.append(
            BoltzCandidateSummary(
                rank=0,
                candidate_name=candidate_name,
                status="success",
                model_count=len(candidate_samples),
                confidence_score=top["confidence_score"],
                ptm=top["ptm"],
                iptm=top["iptm"],
                pair_iptm_min=top["pair_iptm_min"],
                complex_iplddt=top["complex_iplddt"],
                complex_ipde=top["complex_ipde"],
                iptm_mean=(
                    round(statistics.fmean(iptm_values), 6) if iptm_values else None
                ),
                iptm_std=(
                    round(statistics.pstdev(iptm_values), 6)
                    if len(iptm_values) > 1
                    else 0.0
                    if iptm_values
                    else None
                ),
                top_model_path=top["model_path"],
            )
        )

    ordered_rows = sorted(
        unranked,
        key=lambda row: (
            row.pair_iptm_min is None,
            -(row.pair_iptm_min if row.pair_iptm_min is not None else float("-inf")),
            -(row.iptm if row.iptm is not None else float("-inf")),
            row.candidate_name.casefold(),
        ),
    )
    return [replace(row, rank=index) for index, row in enumerate(ordered_rows, start=1)]


def write_boltz_batch_summary(root: Path, output_dir: Path) -> tuple[Path, Path]:
    """Write an Excel-friendly CSV and a machine-readable JSON summary."""

    rows = summarize_boltz_results(root)
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "boltz_batch_summary.csv"
    json_path = output_dir / "boltz_batch_summary.json"
    fieldnames = list(BoltzCandidateSummary.__dataclass_fields__)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)
    json_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "ranking_metric": "pair_iptm_min",
                "candidate_count": len(rows),
                "candidates": [asdict(row) for row in rows],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return csv_path, json_path


def render_remote_boltz_summary_python() -> str:
    """Return a dependency-free server script that writes the same compact summary."""

    return r'''
import csv
import json
import math
import pathlib
import re
import statistics
import sys

root = pathlib.Path(sys.argv[1]).resolve()
destination = pathlib.Path(sys.argv[2]).resolve()
pattern = re.compile(r"^confidence_(?P<stem>.+)_model_(?P<model>\d+)\.json$", re.I)

def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None

def pair_min(value):
    if not isinstance(value, (dict, list)):
        return None
    values = []
    rows = value.items() if isinstance(value, dict) else enumerate(value)
    for left, row in rows:
        if not isinstance(row, (dict, list)):
            continue
        columns = row.items() if isinstance(row, dict) else enumerate(row)
        for right, raw in columns:
            parsed = number(raw)
            if str(left) != str(right) and parsed is not None:
                values.append(parsed)
    return min(values) if values else None

samples = {}
for path in sorted(root.rglob("confidence_*_model_*.json")):
    match = pattern.match(path.name)
    if match is None:
        continue
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        continue
    if not isinstance(payload, dict):
        continue
    stem = f"{match.group('stem')}_model_{match.group('model')}"
    structure = None
    for suffix in (".cif", ".pdb"):
        candidate = path.with_name(stem + suffix)
        if candidate.is_file():
            structure = candidate
            break
    samples.setdefault(path.parent.name or match.group("stem"), []).append({
        "model": int(match.group("model")),
        "confidence_score": number(payload.get("confidence_score")),
        "ptm": number(payload.get("ptm")),
        "iptm": number(payload.get("iptm")),
        "pair_iptm_min": pair_min(payload.get("pair_chains_iptm")),
        "complex_iplddt": number(payload.get("complex_iplddt")),
        "complex_ipde": number(payload.get("complex_ipde")),
        "model_path": structure.relative_to(root).as_posix() if structure else "",
    })

rows = []
for name, candidate_samples in samples.items():
    ordered = sorted(
        candidate_samples,
        key=lambda item: (
            item["model"] != 0,
            -(item["confidence_score"] if item["confidence_score"] is not None else float("-inf")),
        ),
    )
    top = ordered[0]
    iptms = [float(item["iptm"]) for item in candidate_samples if item["iptm"] is not None]
    rows.append({
        "rank": 0,
        "candidate_name": name,
        "status": "success",
        "model_count": len(candidate_samples),
        "confidence_score": top["confidence_score"],
        "ptm": top["ptm"],
        "iptm": top["iptm"],
        "pair_iptm_min": top["pair_iptm_min"],
        "complex_iplddt": top["complex_iplddt"],
        "complex_ipde": top["complex_ipde"],
        "iptm_mean": round(statistics.fmean(iptms), 6) if iptms else None,
        "iptm_std": (
            round(statistics.pstdev(iptms), 6)
            if len(iptms) > 1
            else 0.0
            if iptms
            else None
        ),
        "top_model_path": top["model_path"],
    })

rows.sort(key=lambda row: (
    row["pair_iptm_min"] is None,
    -(row["pair_iptm_min"] if row["pair_iptm_min"] is not None else float("-inf")),
    -(row["iptm"] if row["iptm"] is not None else float("-inf")),
    row["candidate_name"].casefold(),
))
for index, row in enumerate(rows, start=1):
    row["rank"] = index

destination.mkdir(parents=True, exist_ok=True)
fieldnames = [
    "rank", "candidate_name", "status", "model_count", "confidence_score",
    "ptm", "iptm", "pair_iptm_min", "complex_iplddt", "complex_ipde",
    "iptm_mean", "iptm_std", "top_model_path",
]
with (destination / "boltz_batch_summary.csv").open(
    "w", encoding="utf-8-sig", newline=""
) as handle:
    writer = csv.DictWriter(handle, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
(destination / "boltz_batch_summary.json").write_text(
    json.dumps({
        "schema_version": 1,
        "ranking_metric": "pair_iptm_min",
        "candidate_count": len(rows),
        "candidates": rows,
    }, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
print(json.dumps({"candidate_count": len(rows), "candidates": rows}, ensure_ascii=False))
'''.strip()
