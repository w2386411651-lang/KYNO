from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from .af3_importer import AF3PoseRecord
from .backends.gemmi_backend import GemmiBackend

MODEL_PATTERN = re.compile(
    r"^(?P<prefix>.+)_model_(?P<sample>\d+)"
    r"(?: \((?P<copy>\d+)\))?(?:__[0-9a-f]{8})?\.(?:pdb|cif)$",
    re.I,
)


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _nearest(start: Path, root: Path, name: str) -> Path | None:
    current = start
    while current == root or root in current.parents:
        candidate = current / name
        if candidate.is_file():
            return candidate
        if current == root:
            break
        current = current.parent
    return None


def _candidate_hashes(manifest: Path) -> dict[str, set[str]]:
    by_hash: dict[str, set[str]] = {}
    with manifest.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            candidate_id = row.get("candidate_id", "").strip()
            sequence_hash = row.get("sequence_sha256", "").strip().lower()
            if candidate_id and sequence_hash:
                by_hash.setdefault(sequence_hash, set()).add(candidate_id)
    return by_hash


def _safe_job_name(model: Path, root: Path, prefix: str) -> str:
    relative = model.parent.relative_to(root).as_posix()
    raw = f"{relative}__{prefix}" if relative not in {"", "."} else prefix
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", raw).strip("_.-") or "boltz_job"


def _settings_seed(settings: dict[str, Any]) -> str:
    value = settings.get("seed")
    return str(value) if value is not None and str(value).strip() else "unknown"


def _settings_chain_ids(settings: dict[str, Any]) -> tuple[str, ...]:
    ids: list[str] = []
    molecules = settings.get("molecules")
    if isinstance(molecules, list):
        for molecule in molecules:
            if isinstance(molecule, dict) and isinstance(molecule.get("chainId"), str):
                ids.append(str(molecule["chainId"]))
    return tuple(dict.fromkeys(ids))


def _pair_value(value: Any, left_index: int, right_index: int) -> float | None:
    if not isinstance(value, dict):
        return None
    row = value.get(str(left_index), value.get(left_index))
    if not isinstance(row, dict):
        return None
    return _number(row.get(str(right_index), row.get(right_index)))


def _pae_minimum(
    path: Path | None,
    chain_lengths: list[int],
    left_index: int,
    right_index: int,
) -> float | None:
    if path is None or not path.is_file():
        return None
    try:
        with np.load(path) as archive:
            if "pae" not in archive.files:
                return None
            pae = np.asarray(archive["pae"], dtype=float)
    except (OSError, ValueError):
        return None
    offsets = np.cumsum([0, *chain_lengths])
    if pae.ndim != 2 or pae.shape[0] < offsets[-1] or pae.shape[1] < offsets[-1]:
        return None
    left = slice(int(offsets[left_index]), int(offsets[left_index + 1]))
    right = slice(int(offsets[right_index]), int(offsets[right_index + 1]))
    blocks = (pae[left, right], pae[right, left])
    values = [float(block.min()) for block in blocks if block.size]
    return min(values) if values else None


def _metrics_by_sample(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None or not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return {
                str(row.get("model", "")).strip(): row
                for row in csv.DictReader(handle)
                if str(row.get("model", "")).strip()
            }
    except OSError:
        return {}


def discover_boltz_poses(
    results_dir: Path,
    candidate_manifest: Path,
    target_sequence: str,
    *,
    target_chain: str = "A",
    partner_chain: str = "B",
) -> list[AF3PoseRecord]:
    root = results_dir.resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Boltz results directory does not exist: {root}")
    candidates_by_hash = _candidate_hashes(candidate_manifest)
    target_hash = hashlib.sha256(target_sequence.encode("ascii")).hexdigest()
    records: list[AF3PoseRecord] = []
    for model in sorted(path for path in root.rglob("*") if path.is_file()):
        match = MODEL_PATTERN.match(model.name)
        if not match:
            continue
        prefix = match.group("prefix")
        sample = match.group("sample")
        copy_number = match.group("copy")
        copy_suffix = f" ({copy_number})" if copy_number else ""
        confidence_path = model.with_name(f"confidence_{model.stem}.json")
        if not confidence_path.is_file():
            continue
        pae_path = model.with_name(f"pae_{model.stem}.npz")
        settings_path = _nearest(model.parent, root, f"settings{copy_suffix}.json")
        metrics_path = _nearest(model.parent, root, f"metrics{copy_suffix}.csv")
        confidence = _read_json(confidence_path)
        settings = _read_json(settings_path)
        structure = GemmiBackend.read(model)
        chains = GemmiBackend.chain_records(structure)
        chain_ids = tuple(item.auth_chain for item in chains)
        configured_ids = _settings_chain_ids(settings)
        if configured_ids and len(configured_ids) == len(chains):
            chain_ids = configured_ids
        chain_index = {chain_id: index for index, chain_id in enumerate(chain_ids)}
        left_index = chain_index.get(target_chain)
        right_index = chain_index.get(partner_chain)

        matches: set[str] = set()
        for chain in chains:
            digest = hashlib.sha256(chain.sequence.encode("ascii")).hexdigest()
            if digest != target_hash:
                matches.update(candidates_by_hash.get(digest, set()))
        candidate_id = next(iter(matches)) if len(matches) == 1 else ""
        import_message = "" if candidate_id else "candidate_sequence_hash_not_found_or_ambiguous"

        pair_ab = (
            _pair_value(confidence.get("pair_chains_iptm"), left_index, right_index)
            if left_index is not None and right_index is not None
            else None
        )
        pair_ba = (
            _pair_value(confidence.get("pair_chains_iptm"), right_index, left_index)
            if left_index is not None and right_index is not None
            else None
        )
        pair_values = [value for value in (pair_ab, pair_ba) if value is not None]
        conservative_pair_iptm = min(pair_values) if pair_values else None
        pae_min = (
            _pae_minimum(
                pae_path if pae_path.is_file() else None,
                [len(item.sequence) for item in chains],
                left_index,
                right_index,
            )
            if left_index is not None and right_index is not None
            else None
        )
        metrics = _metrics_by_sample(metrics_path).get(sample, {})
        confidence_score = _number(confidence.get("confidence_score"))
        records.append(
            AF3PoseRecord(
                candidate_id=candidate_id,
                job_name=_safe_job_name(
                    model,
                    root,
                    prefix + (f"_copy-{copy_number}" if copy_number else ""),
                ),
                seed=_settings_seed(settings),
                sample=sample,
                model_path=str(model.resolve()),
                summary_path=str(confidence_path.resolve()),
                confidences_path=str(pae_path.resolve()) if pae_path.is_file() else "",
                data_path=str(settings_path.resolve()) if settings_path else "",
                ranking_score=confidence_score,
                iptm=_number(confidence.get("iptm")),
                ptm=_number(confidence.get("ptm")),
                chain_pair_iptm=conservative_pair_iptm,
                chain_pair_pae_min=pae_min,
                has_clash=None,
                chain_ids=chain_ids,
                source_backend="Boltz-2",
                source_version=str(settings.get("version", "not_declared")),
                confidence_score=confidence_score,
                protein_iptm=_number(confidence.get("protein_iptm")),
                complex_plddt=_number(confidence.get("complex_plddt")),
                complex_iplddt=_number(confidence.get("complex_iplddt")),
                complex_pde=_number(confidence.get("complex_pde")),
                complex_ipde=_number(confidence.get("complex_ipde")),
                pair_chain_iptm_ab=pair_ab,
                pair_chain_iptm_ba=pair_ba,
                ipsae=_number(metrics.get("ipSAE_AB_max")),
                pdockq=_number(metrics.get("pDockQ_AB_max")),
                pdockq2=_number(metrics.get("pDockQ2_AB_max")),
                import_status="imported" if candidate_id else "failed",
                import_message=import_message,
            )
        )
    return records
