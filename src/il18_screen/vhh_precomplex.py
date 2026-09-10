"""Offline VHH novelty and pre-complex admission engine.

The engine deliberately stores no full sequence in its SQLite novelty registry or
de-identified reports. Full sequences are written only to the task's private
admission file.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")
HYDROPHOBIC = frozenset("AILMFWVY")
POSITIVE = frozenset("KRH")
NEGATIVE = frozenset("DE")
N_GLYCOSYLATION = re.compile(r"N[^P][ST]")
DEAMIDATION = re.compile(r"N[GST]")
ISOMERIZATION = re.compile(r"D[GST]")


def normalize_vhh_sequence(raw: str) -> str:
    """Return one canonical sequence or raise without echoing private content."""

    lines = [line.strip() for line in str(raw).splitlines() if line.strip()]
    sequence = "".join(line for line in lines if not line.startswith(">"))
    sequence = "".join(sequence.split()).upper().rstrip("*")
    if not sequence:
        raise ValueError("empty_sequence")
    if set(sequence) - STANDARD_AMINO_ACIDS:
        raise ValueError("non_canonical_amino_acid")
    return sequence


def sequence_sha256(sequence: str) -> str:
    return hashlib.sha256(sequence.encode("ascii")).hexdigest()


def _longest_run(sequence: str, alphabet: frozenset[str] | None = None) -> int:
    longest = current = 0
    previous = ""
    for residue in sequence:
        if alphabet is None:
            current = current + 1 if residue == previous else 1
        else:
            current = current + 1 if residue in alphabet else 0
        longest = max(longest, current)
        previous = residue
    return longest


def _float_or_none(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


@dataclass(frozen=True)
class AdmissionCandidate:
    candidate_id: str
    sequence: str
    source: str = ""
    iptm: float | None = None
    cdr_distogram_proxy: float | None = None
    final_loss: float | None = None

    @property
    def priority_key(self) -> tuple[float, float, float, str]:
        """Use source model evidence only as a tie-breaker after hard gates."""

        return (
            -(self.cdr_distogram_proxy if self.cdr_distogram_proxy is not None else -1.0),
            -(self.iptm if self.iptm is not None else -1.0),
            self.final_loss if self.final_loss is not None else float("inf"),
            self.candidate_id,
        )


@dataclass(frozen=True)
class AdmissionPolicy:
    signature_start_one_based: int = 97
    signature_end_one_based: int = 110
    minimum_signature_distance: int = 4
    minimum_length: int = 90
    maximum_length: int = 160
    maximum_risk_points: int = 6
    admission_limit: int = 500

    @property
    def signature_length(self) -> int:
        return self.signature_end_one_based - self.signature_start_one_based + 1

    def validate(self) -> None:
        if not 1 <= self.signature_start_one_based <= self.signature_end_one_based:
            raise ValueError("invalid_signature_positions")
        if not 1 <= self.minimum_signature_distance <= self.signature_length:
            raise ValueError("invalid_minimum_signature_distance")
        if not 1 <= self.minimum_length <= self.maximum_length:
            raise ValueError("invalid_length_range")
        if self.maximum_risk_points < 0 or self.admission_limit < 1:
            raise ValueError("invalid_admission_policy")


@dataclass(frozen=True)
class SequenceFeatures:
    length: int
    cysteine_count: int
    glycosylation_motifs: int
    deamidation_motifs: int
    isomerization_motifs: int
    oxidation_sites_in_signature: int
    longest_hydrophobic_run: int
    longest_homopolymer: int
    approximate_net_charge: int
    signature_hydrophobic_fraction: float
    risk_points: int
    risk_flags: tuple[str, ...]


@dataclass(frozen=True)
class AdmissionRecord:
    candidate_id: str
    source: str
    sha256_short: str
    decision: str
    reason: str
    length: int
    risk_points: int
    risk_flags: str
    nearest_candidate_id: str
    nearest_signature_distance: int | None
    minimum_required_distance: int
    iptm: float | None
    cdr_distogram_proxy: float | None
    final_loss: float | None


@dataclass(frozen=True)
class AdmissionRunResult:
    policy: AdmissionPolicy
    records: tuple[AdmissionRecord, ...]
    admitted_candidates: tuple[AdmissionCandidate, ...]
    counts: dict[str, int]
    seen_reference_count: int
    registry_path: Path


def extract_signature(sequence: str, policy: AdmissionPolicy) -> str:
    if len(sequence) < policy.signature_end_one_based:
        return ""
    return sequence[policy.signature_start_one_based - 1 : policy.signature_end_one_based]


def sequence_features(sequence: str, policy: AdmissionPolicy) -> SequenceFeatures:
    signature = extract_signature(sequence, policy)
    cysteine_count = sequence.count("C")
    glycosylation_motifs = len(N_GLYCOSYLATION.findall(sequence))
    deamidation_motifs = len(DEAMIDATION.findall(signature))
    isomerization_motifs = len(ISOMERIZATION.findall(signature))
    oxidation_sites = sum(signature.count(residue) for residue in "MW")
    hydrophobic_run = _longest_run(sequence, HYDROPHOBIC)
    homopolymer = _longest_run(sequence)
    approximate_charge = sum(sequence.count(residue) for residue in POSITIVE) - sum(
        sequence.count(residue) for residue in NEGATIVE
    )
    signature_hydrophobic_fraction = (
        sum(residue in HYDROPHOBIC for residue in signature) / len(signature) if signature else 0.0
    )
    risk_points = 0
    flags: list[str] = []
    if cysteine_count not in {2, 4}:
        risk_points += 3
        flags.append("非成对半胱氨酸风险")
    if glycosylation_motifs:
        risk_points += min(4, glycosylation_motifs * 2)
        flags.append(f"N糖基化基序×{glycosylation_motifs}")
    if deamidation_motifs:
        risk_points += min(2, deamidation_motifs)
        flags.append(f"CDR3脱酰胺基序×{deamidation_motifs}")
    if isomerization_motifs:
        risk_points += min(2, isomerization_motifs)
        flags.append(f"CDR3异构化基序×{isomerization_motifs}")
    if oxidation_sites >= 2:
        risk_points += 1
        flags.append(f"CDR3氧化位点×{oxidation_sites}")
    if hydrophobic_run >= 5:
        risk_points += 3
        flags.append(f"连续疏水残基{hydrophobic_run}")
    if homopolymer >= 4:
        risk_points += 2
        flags.append(f"同聚残基连续{homopolymer}")
    if abs(approximate_charge) >= 15:
        risk_points += 2
        flags.append(f"绝对净电荷偏高{approximate_charge:+d}")
    if signature_hydrophobic_fraction > 0.50:
        risk_points += 2
        flags.append("CDR3疏水比例偏高")
    return SequenceFeatures(
        length=len(sequence),
        cysteine_count=cysteine_count,
        glycosylation_motifs=glycosylation_motifs,
        deamidation_motifs=deamidation_motifs,
        isomerization_motifs=isomerization_motifs,
        oxidation_sites_in_signature=oxidation_sites,
        longest_hydrophobic_run=hydrophobic_run,
        longest_homopolymer=homopolymer,
        approximate_net_charge=approximate_charge,
        signature_hydrophobic_fraction=signature_hydrophobic_fraction,
        risk_points=risk_points,
        risk_flags=tuple(flags),
    )


def _split_bands(signature: str, band_count: int) -> tuple[str, ...]:
    if not signature or band_count < 1 or band_count > len(signature):
        raise ValueError("invalid_signature_banding")
    quotient, remainder = divmod(len(signature), band_count)
    bands: list[str] = []
    cursor = 0
    for index in range(band_count):
        width = quotient + (1 if index < remainder else 0)
        bands.append(signature[cursor : cursor + width])
        cursor += width
    return tuple(bands)


def hamming_distance(left: str, right: str) -> int:
    if len(left) != len(right):
        raise ValueError("signature_length_mismatch")
    return sum(a != b for a, b in zip(left, right, strict=True))


class SQLiteNoveltyRegistry:
    """Persistent registry with in-memory exact and Hamming-radius hot indexes."""

    def __init__(self, path: Path, policy: AdmissionPolicy) -> None:
        policy.validate()
        self.path = path
        self.policy = policy
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self._exact_index: dict[str, tuple[str, str]] = {}
        self._near_signatures: dict[str, tuple[str, str]] = {}
        self._band_index: defaultdict[tuple[int, str], set[str]] = defaultdict(set)
        self._pending_sequences: list[tuple[str, str, str, str, str, int, str]] = []
        self._pending_bands: list[tuple[str, int, str]] = []
        self._initialise()
        self._load_hot_indexes()

    def _initialise(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sequences (
                sequence_hash TEXT PRIMARY KEY,
                candidate_id TEXT NOT NULL,
                source TEXT NOT NULL,
                signature TEXT NOT NULL,
                cohort TEXT NOT NULL,
                near_reference INTEGER NOT NULL CHECK (near_reference IN (0, 1)),
                decision TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bands (
                sequence_hash TEXT NOT NULL,
                band_index INTEGER NOT NULL,
                band_value TEXT NOT NULL,
                PRIMARY KEY (sequence_hash, band_index),
                FOREIGN KEY (sequence_hash) REFERENCES sequences(sequence_hash)
            );
            CREATE INDEX IF NOT EXISTS bands_lookup
                ON bands(band_index, band_value);
            """
        )
        expected = {
            "signature_start": str(self.policy.signature_start_one_based),
            "signature_end": str(self.policy.signature_end_one_based),
            "minimum_distance": str(self.policy.minimum_signature_distance),
        }
        existing = dict(self.connection.execute("SELECT key, value FROM metadata"))
        if existing and any(existing.get(key) != value for key, value in expected.items()):
            raise ValueError("registry_policy_mismatch")
        self.connection.executemany(
            "INSERT OR IGNORE INTO metadata(key, value) VALUES (?, ?)",
            expected.items(),
        )
        self.connection.commit()

    def _load_hot_indexes(self) -> None:
        rows = self.connection.execute(
            """
            SELECT sequence_hash, candidate_id, signature, cohort, near_reference
            FROM sequences
            """
        )
        for sequence_hash, candidate_id, signature, cohort, near_reference in rows:
            digest = str(sequence_hash)
            candidate = str(candidate_id)
            resolved_signature = str(signature)
            self._exact_index[digest] = (candidate, str(cohort))
            if int(near_reference):
                self._add_near_reference(digest, candidate, resolved_signature)

    def _add_near_reference(
        self,
        sequence_hash: str,
        candidate_id: str,
        signature: str,
    ) -> None:
        self._near_signatures[sequence_hash] = (candidate_id, signature)
        for index, value in enumerate(
            _split_bands(signature, self.policy.minimum_signature_distance)
        ):
            self._band_index[(index, value)].add(sequence_hash)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> SQLiteNoveltyRegistry:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def count(self) -> int:
        return len(self._exact_index)

    def exact_match(self, sequence_hash: str) -> tuple[str, str] | None:
        return self._exact_index.get(sequence_hash)

    def nearest_within_radius(self, signature: str) -> tuple[str, int] | None:
        band_count = self.policy.minimum_signature_distance
        bands = _split_bands(signature, band_count)
        candidates: set[str] = set()
        for index, value in enumerate(bands):
            candidates.update(self._band_index.get((index, value), ()))
        best: tuple[str, int] | None = None
        for sequence_hash in candidates:
            candidate_id, existing_signature = self._near_signatures[sequence_hash]
            distance = hamming_distance(signature, existing_signature)
            if distance < self.policy.minimum_signature_distance and (
                best is None or (distance, candidate_id) < (best[1], best[0])
            ):
                best = (candidate_id, distance)
        return best

    def remember_exact(
        self,
        *,
        sequence_hash: str,
        candidate_id: str,
        cohort: str,
    ) -> bool:
        """Remember a rejected hash for this run without persisting a database row."""
        if sequence_hash in self._exact_index:
            return False
        self._exact_index[sequence_hash] = (candidate_id, cohort)
        return True

    def register(
        self,
        *,
        sequence_hash: str,
        candidate_id: str,
        source: str,
        signature: str,
        cohort: str,
        near_reference: bool,
        decision: str,
    ) -> bool:
        if sequence_hash in self._exact_index:
            return False
        self._exact_index[sequence_hash] = (candidate_id, cohort)
        self._pending_sequences.append(
            (
                sequence_hash,
                candidate_id,
                source,
                signature,
                cohort,
                int(near_reference),
                decision,
            )
        )
        if near_reference:
            bands = _split_bands(signature, self.policy.minimum_signature_distance)
            self._pending_bands.extend(
                (sequence_hash, index, value) for index, value in enumerate(bands)
            )
            self._add_near_reference(sequence_hash, candidate_id, signature)
        return True

    def commit(self) -> None:
        if self._pending_sequences:
            self.connection.executemany(
                """
                INSERT INTO sequences(
                    sequence_hash, candidate_id, source, signature, cohort,
                    near_reference, decision
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                self._pending_sequences,
            )
        if self._pending_bands:
            self.connection.executemany(
                "INSERT INTO bands(sequence_hash, band_index, band_value) VALUES (?, ?, ?)",
                self._pending_bands,
            )
        self.connection.commit()
        self._pending_sequences.clear()
        self._pending_bands.clear()


def load_candidates_tsv(path: Path) -> list[AdmissionCandidate]:
    candidates: list[AdmissionCandidate] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if (
            not reader.fieldnames
            or "candidate_id" not in reader.fieldnames
            or "sequence" not in reader.fieldnames
        ):
            raise ValueError("candidate_tsv_missing_required_columns")
        for row_number, row in enumerate(reader, start=2):
            candidate_id = (
                str(row.get("candidate_id") or "").strip() or f"candidate_{row_number:06d}"
            )
            candidates.append(
                AdmissionCandidate(
                    candidate_id=candidate_id,
                    sequence=str(row.get("sequence") or ""),
                    source=str(row.get("source") or "").strip(),
                    iptm=_float_or_none(row.get("iptm")),
                    cdr_distogram_proxy=_float_or_none(row.get("cdr_distogram_proxy")),
                    final_loss=_float_or_none(row.get("final_loss")),
                )
            )
    return candidates


def import_seen_blacklist(
    registry: SQLiteNoveltyRegistry,
    path: Path,
) -> int:
    imported = 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        required = {"candidate_id", "sha256", "signature_97_110"}
        if not reader.fieldnames or required - set(reader.fieldnames):
            raise ValueError("seen_tsv_missing_required_columns")
        for row in reader:
            signature = str(row.get("signature_97_110") or "").strip().upper()
            if len(signature) != registry.policy.signature_length:
                continue
            if registry.register(
                sequence_hash=str(row.get("sha256") or "").strip().lower(),
                candidate_id=str(row.get("candidate_id") or "").strip(),
                source=str(row.get("library") or row.get("source") or "seen"),
                signature=signature,
                cohort="seen_blacklist",
                near_reference=True,
                decision="seen_blacklist",
            ):
                imported += 1
        registry.commit()
    return imported


def run_admission(
    candidates: Iterable[AdmissionCandidate],
    *,
    seen_blacklist_path: Path,
    registry_path: Path,
    policy: AdmissionPolicy | None = None,
) -> AdmissionRunResult:
    resolved_policy = policy or AdmissionPolicy()
    resolved_policy.validate()
    records: list[AdmissionRecord] = []
    admitted: list[AdmissionCandidate] = []
    counts: Counter[str] = Counter()
    with SQLiteNoveltyRegistry(registry_path, resolved_policy) as registry:
        if registry.count():
            raise ValueError("registry_must_be_new_for_each_run")
        seen_count = import_seen_blacklist(registry, seen_blacklist_path)
        ordered = sorted(candidates, key=lambda item: item.priority_key)
        for candidate in ordered:
            try:
                sequence = normalize_vhh_sequence(candidate.sequence)
            except ValueError as exc:
                reason = str(exc)
                counts["invalid_sequence"] += 1
                records.append(
                    AdmissionRecord(
                        candidate_id=candidate.candidate_id,
                        source=candidate.source,
                        sha256_short="",
                        decision="淘汰",
                        reason=reason,
                        length=0,
                        risk_points=0,
                        risk_flags="",
                        nearest_candidate_id="",
                        nearest_signature_distance=None,
                        minimum_required_distance=resolved_policy.minimum_signature_distance,
                        iptm=candidate.iptm,
                        cdr_distogram_proxy=candidate.cdr_distogram_proxy,
                        final_loss=candidate.final_loss,
                    )
                )
                continue
            digest = sequence_sha256(sequence)
            signature = extract_signature(sequence, resolved_policy)
            features = sequence_features(sequence, resolved_policy)
            exact = registry.exact_match(digest)
            nearest: tuple[str, int] | None = None
            decision = "准入"
            reason = "通过"
            near_reference = True
            category = "admitted"
            if (
                not resolved_policy.minimum_length
                <= len(sequence)
                <= resolved_policy.maximum_length
            ):
                decision, reason, near_reference = "淘汰", "长度超出VHH允许范围", False
                category = "length_rejected"
            elif len(signature) != resolved_policy.signature_length:
                decision, reason, near_reference = "淘汰", "CDR3签名位置不完整", False
                category = "signature_rejected"
            elif exact is not None:
                decision, reason, near_reference = "淘汰", "完全重复", False
                category = "exact_duplicate"
            elif features.risk_points > resolved_policy.maximum_risk_points:
                decision, reason, near_reference = "淘汰", "可开发性启发式风险超阈值", False
                category = "risk_rejected"
            else:
                nearest = registry.nearest_within_radius(signature)
                if nearest is not None:
                    decision, reason, near_reference = "淘汰", "CDR3近重复", False
                    category = "near_duplicate"
                elif len(admitted) >= resolved_policy.admission_limit:
                    decision, reason, near_reference = "候补", "超过本轮准入数量上限", False
                    category = "quota_hold"
            if exact is None:
                registry.register(
                    sequence_hash=digest,
                    candidate_id=candidate.candidate_id,
                    source=candidate.source,
                    signature=signature,
                    cohort="current_batch",
                    near_reference=near_reference,
                    decision=category,
                )
            if near_reference:
                admitted.append(
                    AdmissionCandidate(
                        candidate_id=candidate.candidate_id,
                        sequence=sequence,
                        source=candidate.source,
                        iptm=candidate.iptm,
                        cdr_distogram_proxy=candidate.cdr_distogram_proxy,
                        final_loss=candidate.final_loss,
                    )
                )
            counts[category] += 1
            nearest_id = exact[0] if exact is not None else (nearest[0] if nearest else "")
            nearest_distance = 0 if exact is not None else (nearest[1] if nearest else None)
            records.append(
                AdmissionRecord(
                    candidate_id=candidate.candidate_id,
                    source=candidate.source,
                    sha256_short=digest[:12],
                    decision=decision,
                    reason=reason,
                    length=len(sequence),
                    risk_points=features.risk_points,
                    risk_flags="；".join(features.risk_flags),
                    nearest_candidate_id=nearest_id,
                    nearest_signature_distance=nearest_distance,
                    minimum_required_distance=resolved_policy.minimum_signature_distance,
                    iptm=candidate.iptm,
                    cdr_distogram_proxy=candidate.cdr_distogram_proxy,
                    final_loss=candidate.final_loss,
                )
            )
        registry.commit()
    counts["input"] = len(records)
    counts["admitted"] = len(admitted)
    return AdmissionRunResult(
        policy=resolved_policy,
        records=tuple(records),
        admitted_candidates=tuple(admitted),
        counts=dict(counts),
        seen_reference_count=seen_count,
        registry_path=registry_path,
    )


def write_admission_outputs(result: AdmissionRunResult, task_root: Path) -> dict[str, Path]:
    analysis_dir = task_root / "analysis"
    private_dir = task_root / "private"
    reports_dir = task_root / "reports"
    for directory in (analysis_dir, private_dir, reports_dir):
        directory.mkdir(parents=True, exist_ok=True)
    records_path = analysis_dir / "admission_records.tsv"
    admitted_path = private_dir / "af3_admission_private.tsv"
    summary_path = analysis_dir / "admission_summary.json"
    report_path = reports_dir / "admission_summary.md"
    record_fields = list(AdmissionRecord.__dataclass_fields__)
    with records_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=record_fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(asdict(record) for record in result.records)
    with admitted_path.open("w", encoding="utf-8-sig", newline="") as handle:
        fields = ["candidate_id", "sequence", "source", "iptm", "cdr_distogram_proxy", "final_loss"]
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        for item in result.admitted_candidates:
            writer.writerow(asdict(item))
    summary = {
        "schema_version": 1,
        "created_local": datetime.now().astimezone().isoformat(timespec="seconds"),
        "evidence_scope": "offline pre-complex engineering admission; not binding or affinity",
        "seen_reference_count": result.seen_reference_count,
        "policy": asdict(result.policy),
        "counts": result.counts,
        "registry_path": str(result.registry_path),
        "outputs": {
            "records_deidentified": str(records_path),
            "admitted_private": str(admitted_path),
        },
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    report_path.write_text(
        "\n".join(
            [
                "# VHH 复合体预测前置准入摘要",
                "",
                f"- 输入候选：{result.counts.get('input', 0)}",
                f"- 已见参考：{result.seen_reference_count}",
                f"- 完全重复淘汰：{result.counts.get('exact_duplicate', 0)}",
                f"- CDR3 近重复淘汰：{result.counts.get('near_duplicate', 0)}",
                f"- 可开发性启发式风险淘汰：{result.counts.get('risk_rejected', 0)}",
                f"- 本轮准入：{result.counts.get('admitted', 0)}",
                "",
                "本阶段只表示工程准入优先级，不证明与靶蛋白结合、亲和力或 Kd。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "records": records_path,
        "admitted": admitted_path,
        "summary": summary_path,
        "report": report_path,
    }


def task_storage_inventory(task_root: Path) -> dict[str, object]:
    categories: dict[str, int] = {}
    files: list[dict[str, object]] = []
    for path in sorted(task_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        size = path.stat().st_size
        relative = path.relative_to(task_root)
        top = relative.parts[0] if len(relative.parts) > 1 else "root"
        categories[top] = categories.get(top, 0) + size
        files.append({"path": str(relative), "bytes": size})
    total = sum(categories.values())
    return {
        "schema_version": 1,
        "task_root": str(task_root),
        "total_bytes": total,
        "categories": categories,
        "files": files,
        "cleanup_candidates": ["work", "logs"],
    }


def write_storage_inventory(task_root: Path) -> Path:
    output = task_root / "storage_inventory.json"
    inventory = task_storage_inventory(task_root)
    output.write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def iter_deidentified_records(path: Path) -> Iterator[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle, delimiter="\t")


__all__ = [
    "AdmissionCandidate",
    "AdmissionPolicy",
    "AdmissionRecord",
    "AdmissionRunResult",
    "SQLiteNoveltyRegistry",
    "extract_signature",
    "hamming_distance",
    "import_seen_blacklist",
    "iter_deidentified_records",
    "load_candidates_tsv",
    "normalize_vhh_sequence",
    "run_admission",
    "sequence_features",
    "sequence_sha256",
    "task_storage_inventory",
    "write_admission_outputs",
    "write_storage_inventory",
]
