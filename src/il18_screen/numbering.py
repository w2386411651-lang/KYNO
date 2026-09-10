from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .models import Candidate


@dataclass
class NumberingResult:
    candidate_id: str
    status: str
    scheme: str
    regions: dict[str, tuple[int, int]]
    message: str = ""
    backend: str = "heuristic"
    chain_type: str = ""
    score: float | None = None
    query_start: int | None = None
    query_end: int | None = None
    mapping: list[dict[str, int | str]] | None = None
    cdr_hashes: dict[str, str] | None = None

    @property
    def cdr_positions(self) -> set[int]:
        positions: set[int] = set()
        for name in ("CDR1", "CDR2", "CDR3"):
            if name in self.regions:
                start, end = self.regions[name]
                positions.update(range(start, end + 1))
        return positions


class NumberingBackend(Protocol):
    def number(self, candidate: Candidate, scheme: str) -> NumberingResult: ...


class HeuristicNumberingBackend:
    """Explicit low-confidence fallback used when ANARCI/ANARCII is unavailable."""

    def number(self, candidate: Candidate, scheme: str) -> NumberingResult:
        n = len(candidate.sequence)
        if n < 90 or n > 150:
            return NumberingResult(
                candidate.candidate_id, "skipped", scheme, {}, "length_outside_VH_range"
            )
        # Approximate IMGT-like sequence offsets, not authoritative antibody numbering.
        bounds = {
            "FR1": (1, min(25, n)),
            "CDR1": (26, min(38, n)),
            "FR2": (39, min(55, n)),
            "CDR2": (56, min(65, n)),
            "FR3": (66, min(104, n)),
            "CDR3": (105, max(105, n - 11)),
            "FR4": (max(1, n - 10), n),
        }
        return NumberingResult(
            candidate.candidate_id,
            "approximate",
            scheme,
            bounds,
            "ANARCI/ANARCII unavailable; regions are heuristic and unsuitable for final docking",
        )


class AnarciiBackend:
    """ANARCII adapter producing original-sequence region offsets from IMGT numbering."""

    def __init__(self) -> None:
        from anarcii import Anarcii  # type: ignore[import-untyped]

        self._runner = Anarcii()

    @staticmethod
    def _imgt_region(number: int) -> str:
        if number <= 26:
            return "FR1"
        if number <= 38:
            return "CDR1"
        if number <= 55:
            return "FR2"
        if number <= 65:
            return "CDR2"
        if number <= 104:
            return "FR3"
        if number <= 117:
            return "CDR3"
        return "FR4"

    def _result_from_record(
        self, candidate: Candidate, scheme: str, record: dict[str, object] | None
    ) -> NumberingResult:
        if scheme.lower() != "imgt":
            return NumberingResult(
                candidate.candidate_id,
                "skipped",
                scheme,
                {},
                "ANARCII adapter currently requires IMGT output scheme",
                "ANARCII",
            )
        if not record or record.get("error") or not record.get("numbering"):
            message = str(record.get("error")) if record else "no_numbering_returned"
            return NumberingResult(
                candidate.candidate_id, "skipped", scheme, {}, message, "ANARCII"
            )
        positions: dict[str, list[int]] = {}
        mapping: list[dict[str, int | str]] = []
        query_start = int(str(record.get("query_start", 0)))
        sequence_position = query_start
        numbering = record["numbering"]
        assert isinstance(numbering, list)
        for (number, insertion), amino_acid in numbering:
            if amino_acid == "-":
                continue
            sequence_position += 1
            region = self._imgt_region(int(number))
            positions.setdefault(region, []).append(sequence_position)
            mapping.append(
                {
                    "original_position": sequence_position,
                    "imgt_number": int(number),
                    "insertion_code": str(insertion).strip(),
                    "region": region,
                }
            )
        regions = {name: (min(values), max(values)) for name, values in positions.items()}
        cdr_hashes = {
            name: hashlib.sha256(candidate.sequence[start - 1 : end].encode("ascii")).hexdigest()
            for name, (start, end) in regions.items()
            if name.startswith("CDR")
        }
        return NumberingResult(
            candidate.candidate_id,
            "numbered",
            scheme,
            regions,
            f"chain_type={record.get('chain_type', 'unknown')}",
            "ANARCII",
            str(record.get("chain_type", "")),
            float(str(record["score"])) if record.get("score") is not None else None,
            query_start,
            int(str(record["query_end"])) if record.get("query_end") is not None else None,
            mapping,
            cdr_hashes,
        )

    def number(self, candidate: Candidate, scheme: str) -> NumberingResult:
        raw = self._runner.number({candidate.candidate_id: candidate.sequence})
        return self._result_from_record(candidate, scheme, raw.get(candidate.candidate_id))

    def number_many(self, candidates: list[Candidate], scheme: str) -> dict[str, NumberingResult]:
        raw = self._runner.number(
            {candidate.candidate_id: candidate.sequence for candidate in candidates}
        )
        return {
            candidate.candidate_id: self._result_from_record(
                candidate, scheme, raw.get(candidate.candidate_id)
            )
            for candidate in candidates
        }


def choose_backend() -> NumberingBackend:
    if importlib.util.find_spec("anarcii"):
        return AnarciiBackend()
    return HeuristicNumberingBackend()


def number_candidates(
    candidates: list[Candidate], scheme: str, output_dir: Path
) -> dict[str, NumberingResult]:
    backend = choose_backend()
    if isinstance(backend, AnarciiBackend):
        results = backend.number_many(candidates, scheme)
    else:
        results = {
            candidate.candidate_id: backend.number(candidate, scheme) for candidate in candidates
        }
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / "numbering_results.jsonl").open("w", encoding="utf-8") as handle:
        for result in results.values():
            handle.write(json.dumps(result.__dict__, sort_keys=True) + "\n")
    with (output_dir / "cdr_regions.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["candidate_id", "region", "start", "end", "status", "backend"]
        )
        writer.writeheader()
        for result in results.values():
            for region, (start, end) in result.regions.items():
                writer.writerow(
                    {
                        "candidate_id": result.candidate_id,
                        "region": region,
                        "start": start,
                        "end": end,
                        "status": result.status,
                        "backend": result.backend,
                    }
                )
    return results


def number_candidates_strict(
    candidates: list[Candidate],
    scheme: str,
    output_dir: Path,
    *,
    allowed_chain_types: set[str] | None = None,
) -> dict[str, NumberingResult]:
    """Run real ANARCII only; never substitute heuristic CDRs in production."""
    if not importlib.util.find_spec("anarcii"):
        raise RuntimeError(
            "ANARCII is required for production numbering; install it before docking"
        )
    backend = AnarciiBackend()
    try:
        results = backend.number_many(candidates, scheme)
    except Exception as gpu_error:
        try:
            from anarcii import Anarcii  # type: ignore[import-untyped]

            backend._runner = Anarcii(cpu=True)  # noqa: SLF001
            results = backend.number_many(candidates, scheme)
            for result in results.values():
                result.message = (result.message + "; cpu_fallback_after_gpu_error").strip("; ")
        except Exception as cpu_error:
            raise RuntimeError(
                "ANARCII failed on both GPU and CPU; production CDR docking is blocked: "
                f"GPU={type(gpu_error).__name__}, CPU={type(cpu_error).__name__}"
            ) from cpu_error

    allowed = allowed_chain_types or {"H"}
    required_regions = {"CDR1", "CDR2", "CDR3"}
    for result in results.values():
        reasons: list[str] = []
        if result.status != "numbered":
            reasons.append(result.message or "numbering_failed")
        if result.chain_type and result.chain_type not in allowed:
            reasons.append(f"chain_type_{result.chain_type}_not_allowed")
        missing_regions = required_regions - set(result.regions)
        if missing_regions:
            reasons.append("missing_" + "_".join(sorted(missing_regions)))
        if reasons:
            result.status = "failed"
            result.message = "; ".join(dict.fromkeys(reasons))

    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / "numbering_results.jsonl").open("w", encoding="utf-8") as handle:
        for result in results.values():
            payload = {
                "candidate_id": result.candidate_id,
                "status": result.status,
                "backend": result.backend,
                "scheme": result.scheme,
                "chain_type": result.chain_type,
                "score": result.score,
                "query_start": result.query_start,
                "query_end": result.query_end,
                "regions": result.regions,
                "cdr_hashes": result.cdr_hashes or {},
                "framework_positions": sorted(
                    position
                    for name, bounds in result.regions.items()
                    if name.startswith("FR")
                    for position in range(bounds[0], bounds[1] + 1)
                ),
                "original_to_numbered_mapping": result.mapping or [],
                "message": result.message,
            }
            handle.write(json.dumps(payload, sort_keys=True) + "\n")
    with (output_dir / "cdr_regions.csv").open("w", encoding="utf-8", newline="") as handle:
        fields = [
            "candidate_id",
            "chain_type",
            "scheme",
            "status",
            "region",
            "start",
            "end",
            "region_sha256",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for result in results.values():
            for region in ("CDR1", "CDR2", "CDR3"):
                start, end = result.regions.get(region, (0, 0))
                writer.writerow(
                    {
                        "candidate_id": result.candidate_id,
                        "chain_type": result.chain_type,
                        "scheme": result.scheme,
                        "status": result.status,
                        "region": region,
                        "start": start or "",
                        "end": end or "",
                        "region_sha256": (result.cdr_hashes or {}).get(region, ""),
                    }
                )
    with (output_dir / "numbering_failures.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["candidate_id", "status", "chain_type", "message"]
        )
        writer.writeheader()
        for result in results.values():
            if result.status != "numbered":
                writer.writerow(
                    {
                        "candidate_id": result.candidate_id,
                        "status": result.status,
                        "chain_type": result.chain_type,
                        "message": result.message,
                    }
                )
    return results
