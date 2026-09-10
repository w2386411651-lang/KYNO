from __future__ import annotations

import csv
import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

from .models import Candidate

AA_ALPHABET = frozenset("ACDEFGHIKLMNPQRSTVWY")


@dataclass(frozen=True)
class CandidatePreparation:
    source_rows: int
    accepted: int
    rejected: int
    warnings: int
    output_dir: Path


def _candidate_id(source_row: int) -> str:
    return f"VHH_{source_row:04d}"


def _sequence_hash(sequence: str) -> str:
    return hashlib.sha256(sequence.encode("ascii")).hexdigest()


def _terminal_fragment(sequence: str, *, start: bool) -> str:
    if not sequence:
        return ""
    width = min(4, len(sequence))
    return sequence[:width] if start else sequence[-width:]


def prepare_candidates(
    input_path: Path,
    output_dir: Path,
    *,
    minimum_length: int = 90,
    maximum_length: int = 150,
) -> CandidatePreparation:
    """Parse a strict four-column TSV without exposing sequences in public outputs."""
    if not input_path.exists():
        raise FileNotFoundError(f"Candidate input not found: {input_path}")
    if minimum_length <= 0 or maximum_length < minimum_length:
        raise ValueError("Invalid candidate length bounds")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "candidates_manifest.csv"
    private_path = output_dir / "candidates_private.csv"
    fasta_path = output_dir / "candidates.fasta"
    qc_path = output_dir / "qc_report.csv"

    public_fields = [
        "candidate_id",
        "source_row",
        "input_score_1",
        "input_score_2",
        "source_label",
        "sequence_length",
        "sequence_sha256",
        "sequence_start",
        "sequence_end",
        "qc_status",
        "qc_messages",
    ]
    private_fields = public_fields + ["sequence"]
    qc_fields = public_fields + ["duplicate_of"]

    accepted = 0
    rejected = 0
    warnings = 0
    seen_hashes: dict[str, str] = {}
    source_rows = 0

    with (
        input_path.open("r", encoding="utf-8-sig", newline="") as source,
        manifest_path.open("w", encoding="utf-8", newline="") as manifest_handle,
        private_path.open("w", encoding="utf-8", newline="") as private_handle,
        fasta_path.open("w", encoding="utf-8", newline="\n") as fasta_handle,
        qc_path.open("w", encoding="utf-8", newline="") as qc_handle,
    ):
        manifest_writer = csv.DictWriter(manifest_handle, fieldnames=public_fields)
        private_writer = csv.DictWriter(private_handle, fieldnames=private_fields)
        qc_writer = csv.DictWriter(qc_handle, fieldnames=qc_fields)
        manifest_writer.writeheader()
        private_writer.writeheader()
        qc_writer.writeheader()

        for source_row, raw_line in enumerate(source, 1):
            source_rows = source_row
            candidate_id = _candidate_id(source_row)
            line = raw_line.rstrip("\r\n")
            columns = line.split("\t")
            values = columns if len(columns) == 4 else ["", "", "", ""]
            score_1, score_2, sequence_raw, source_label = values
            sequence = sequence_raw.strip().upper()
            messages: list[str] = []
            fatal = False
            duplicate_of = ""

            if len(columns) != 4:
                messages.append(f"expected_4_tab_columns_got_{len(columns)}")
                fatal = True
            else:
                try:
                    parsed_score_1 = float(score_1)
                    if not math.isfinite(parsed_score_1):
                        raise ValueError
                except ValueError:
                    messages.append("input_score_1_not_finite_float")
                    fatal = True
                try:
                    int(score_2)
                except ValueError:
                    messages.append("input_score_2_not_integer")
                    fatal = True
                if not source_label.strip():
                    messages.append("source_label_empty")
                    fatal = True
                if sequence_raw != sequence_raw.strip() or sequence_raw != sequence_raw.upper():
                    messages.append("sequence_normalized_trimmed_or_uppercased")
                illegal = sorted(set(sequence) - AA_ALPHABET)
                if illegal:
                    messages.append("sequence_contains_noncanonical_residue")
                    fatal = True
                if not sequence:
                    messages.append("sequence_empty")
                    fatal = True

            sequence_sha256 = _sequence_hash(sequence) if sequence else ""
            if sequence_sha256 and sequence_sha256 in seen_hashes:
                duplicate_of = seen_hashes[sequence_sha256]
                messages.append(f"exact_duplicate_of_{duplicate_of}")
                fatal = True
            if sequence and not fatal:
                seen_hashes[sequence_sha256] = candidate_id

            if sequence and len(sequence) < minimum_length:
                messages.append(f"length_below_warning_threshold_{minimum_length}")
            if sequence and len(sequence) > maximum_length:
                messages.append(f"length_above_warning_threshold_{maximum_length}")

            status = "rejected" if fatal else ("warning" if messages else "accepted")
            row = {
                "candidate_id": candidate_id,
                "source_row": source_row,
                "input_score_1": score_1,
                "input_score_2": score_2,
                "source_label": source_label.strip(),
                "sequence_length": len(sequence),
                "sequence_sha256": sequence_sha256,
                "sequence_start": _terminal_fragment(sequence, start=True),
                "sequence_end": _terminal_fragment(sequence, start=False),
                "qc_status": status,
                "qc_messages": ";".join(messages),
            }
            qc_writer.writerow({**row, "duplicate_of": duplicate_of})
            if fatal:
                rejected += 1
                continue
            manifest_writer.writerow(row)
            private_writer.writerow({**row, "sequence": sequence})
            fasta_handle.write(f">{candidate_id}\n{sequence}\n")
            accepted += 1
            warnings += int(status == "warning")

    return CandidatePreparation(source_rows, accepted, rejected, warnings, output_dir)


def load_private_candidates(path: Path) -> list[Candidate]:
    """Load the private manifest while keeping sequences out of logs and exceptions."""
    if not path.exists():
        raise FileNotFoundError(f"Private candidate manifest not found: {path}")
    candidates: list[Candidate] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"candidate_id", "source_row", "sequence", "sequence_sha256"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError("Private manifest missing fields: " + ", ".join(sorted(missing)))
        for row_number, row in enumerate(reader, 2):
            sequence = row["sequence"].strip().upper()
            digest = _sequence_hash(sequence)
            if digest != row["sequence_sha256"]:
                raise ValueError(f"Private manifest hash mismatch at CSV row {row_number}")
            candidates.append(
                Candidate(
                    candidate_id=row["candidate_id"],
                    sequence=sequence,
                    sequence_hash=digest,
                    source_index=int(row["source_row"]),
                )
            )
    return candidates
