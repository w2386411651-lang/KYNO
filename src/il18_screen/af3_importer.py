from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SEED_PATTERN = re.compile(r"seed[-_](\d+)", re.IGNORECASE)
SAMPLE_PATTERN = re.compile(r"sample[-_](\d+)", re.IGNORECASE)
PRESERVED_INDEXED_SAMPLE_PATTERN = re.compile(
    r"_model_(\d+)(?: \(\d+\))?__[0-9a-f]{8}_model$", re.IGNORECASE
)
JOB_SUFFIX_PATTERN = re.compile(
    r"(?:[_-]seed[-_](?:\d+|unknown))?"
    r"(?:[_-]sample[-_](?:\d+|unknown))?[_-]model$",
    re.I,
)


@dataclass
class AF3PoseRecord:
    candidate_id: str
    job_name: str
    seed: str
    sample: str
    model_path: str
    candidate_name: str = ""
    summary_path: str = ""
    confidences_path: str = ""
    data_path: str = ""
    ranking_score: float | None = None
    iptm: float | None = None
    ptm: float | None = None
    chain_pair_iptm: float | None = None
    chain_pair_pae_min: float | None = None
    has_clash: bool | None = None
    chain_ids: tuple[str, ...] = ()
    source_backend: str = "AlphaFold3"
    source_version: str = ""
    confidence_score: float | None = None
    protein_iptm: float | None = None
    complex_plddt: float | None = None
    complex_iplddt: float | None = None
    complex_pde: float | None = None
    complex_ipde: float | None = None
    pair_chain_iptm_ab: float | None = None
    pair_chain_iptm_ba: float | None = None
    ipsae: float | None = None
    pdockq: float | None = None
    pdockq2: float | None = None
    mean_plddt: float | None = None
    mean_contact_probability: float | None = None
    import_status: str = "imported"
    import_message: str = ""

    def safe_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["chain_ids"] = ";".join(self.chain_ids)
        return payload


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_json_value(path: Path | None) -> Any:
    if path is None or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _numeric_mean(value: Any) -> float | None:
    values: list[float] = []

    def collect(item: Any) -> None:
        if isinstance(item, bool):
            return
        if isinstance(item, (int, float)):
            number = float(item)
            if math.isfinite(number):
                values.append(number)
        elif isinstance(item, list):
            for child in item:
                collect(child)

    collect(value)
    return sum(values) / len(values) if values else None


def _boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return None


def _job_name(model: Path) -> str:
    stem = model.stem
    stripped = JOB_SUFFIX_PATTERN.sub("", stem)
    if stripped and stripped != stem:
        return stripped.rstrip("_-")
    parent = model.parent.name
    return parent or stem


def _token(pattern: re.Pattern[str], path: Path) -> str:
    match = pattern.search(str(path))
    return match.group(1) if match else "unknown"


def _sample_token(path: Path) -> str:
    sample = _token(SAMPLE_PATTERN, path)
    if sample != "unknown":
        return sample
    preserved = PRESERVED_INDEXED_SAMPLE_PATTERN.search(path.stem)
    if preserved:
        return preserved.group(1)
    indexed = re.search(r"_model_(\d+)$", path.stem, re.I)
    return indexed.group(1) if indexed else "unknown"


def _companion(model: Path, suffix: str) -> Path | None:
    indexed = re.match(r"^(?P<base>.+)_model_(?P<index>\d+)$", model.stem, re.I)
    if indexed:
        base, index = indexed.group("base"), indexed.group("index")
        label = suffix.removeprefix("_").removesuffix(".json")
        candidates = [
            model.with_name(f"{base}_{label}_{index}.json"),
            model.with_name(f"{base}_{label}.json"),
        ]
        if suffix == "_confidences.json":
            candidates.append(model.with_name(f"{base}_full_data_{index}.json"))
        if suffix == "_data.json":
            candidates.append(model.with_name(f"{base}_job_request.json"))
        for candidate in candidates:
            if candidate.exists():
                return candidate
    direct = model.with_name(model.name.removesuffix("_model.cif") + suffix)
    if direct.exists():
        return direct
    matches = sorted(model.parent.glob(f"*{suffix}"))
    if len(matches) == 1:
        return matches[0]
    prefix = model.stem.removesuffix("_model")
    prefixed = [path for path in matches if path.stem.startswith(prefix)]
    return prefixed[0] if len(prefixed) == 1 else None


def _chain_ids(summary: dict[str, Any], data: dict[str, Any]) -> tuple[str, ...]:
    raw = summary.get("chain_ids")
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return tuple(raw)
    ids: list[str] = []
    sequences = data.get("sequences")
    if isinstance(sequences, list):
        for entry in sequences:
            if not isinstance(entry, dict):
                continue
            for entity in entry.values():
                if not isinstance(entity, dict):
                    continue
                entity_ids = entity.get("id")
                if isinstance(entity_ids, str):
                    ids.append(entity_ids)
                elif isinstance(entity_ids, list):
                    ids.extend(str(item) for item in entity_ids)
    return tuple(dict.fromkeys(ids))


def _protein_chain_count(value: Any) -> int | None:
    if isinstance(value, dict):
        sequences = value.get("sequences")
        if isinstance(sequences, list):
            return sum(
                1
                for entry in sequences
                if isinstance(entry, dict)
                and any(key in entry for key in ("protein", "proteinChain", "protein_chain"))
            )
        for child in value.values():
            count = _protein_chain_count(child)
            if count is not None:
                return count
    elif isinstance(value, list):
        for child in value:
            count = _protein_chain_count(child)
            if count is not None:
                return count
    return None


def _single_metadata_seed(value: Any) -> str | None:
    seeds: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"modelSeeds", "model_seeds"} and isinstance(child, list):
                seeds.update(str(item) for item in child if str(item).strip())
            else:
                nested = _single_metadata_seed(child)
                if nested is not None:
                    seeds.add(nested)
    elif isinstance(value, list):
        for child in value:
            nested = _single_metadata_seed(child)
            if nested is not None:
                seeds.add(nested)
    return next(iter(seeds)) if len(seeds) == 1 else None


def matrix_value(value: Any, chain_ids: tuple[str, ...], left: str, right: str) -> float | None:
    if isinstance(value, dict):
        row = value.get(left)
        if isinstance(row, dict):
            return _number(row.get(right))
        return _number(value.get(f"{left}_{right}") or value.get(f"{left}:{right}"))
    if isinstance(value, list) and left in chain_ids and right in chain_ids:
        left_index, right_index = chain_ids.index(left), chain_ids.index(right)
        try:
            row = value[left_index]
            return _number(row[right_index]) if isinstance(row, list) else None
        except IndexError:
            return None
    return _number(value)


def _matrix_value(value: Any, chain_ids: tuple[str, ...], left: str, right: str) -> float | None:
    return matrix_value(value, chain_ids, left, right)


def discover_af3_model_paths(results_dir: Path) -> list[Path]:
    excluded = {"templates", "template", "msa", "msas", "alignments", "data_pipeline"}
    models: list[Path] = []
    for path in results_dir.rglob("*.cif"):
        if any(part.lower() in excluded for part in path.parts):
            continue
        if "template" in path.stem.lower():
            continue
        if re.search(r"_model(?:_\d+)?$", path.stem, re.I):
            models.append(path)
    return sorted(models)


def _candidate_aliases(manifest: Path) -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = {}

    def add(candidate_id: str, value: str) -> None:
        normalized = value.strip().lower()
        if normalized:
            aliases.setdefault(normalized, set()).add(candidate_id)

    if not manifest.exists():
        raise FileNotFoundError(f"Candidate manifest not found: {manifest}")
    with manifest.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            candidate_id = row.get("candidate_id", "").strip()
            if not candidate_id:
                continue
            for field in ("candidate_id", "af3_job_name", "job_name", "source_label"):
                value = row.get(field, "")
                add(candidate_id, value)
                if field in {"af3_job_name", "source_label"}:
                    for component in value.split("__"):
                        add(candidate_id, component)
            for field in ("source_job_metadata", "extracted_model_parent"):
                normalized_path = row.get(field, "").replace("\\", "/")
                parts = [part for part in normalized_path.split("/") if part and part != "."]
                for directory in parts[:-1] if field == "source_job_metadata" else parts:
                    add(candidate_id, directory)
                if field == "source_job_metadata" and parts:
                    metadata_stem = Path(parts[-1]).stem
                    add(candidate_id, re.sub(r"_job_request$", "", metadata_stem))
    return aliases


def _source_job_name(row: dict[str, str]) -> str:
    metadata = row.get("source_job_metadata", "").replace("\\", "/")
    parts = [part for part in metadata.split("/") if part and part != "."]
    if len(parts) > 1:
        return parts[0]
    for field in ("af3_job_name", "source_label", "job_name"):
        value = row.get(field, "").strip()
        if value:
            return value.split("__", 1)[0]
    if parts:
        return re.sub(r"_job_request$", "", Path(parts[-1]).stem)
    return row.get("candidate_id", "").strip()


def candidate_display_names(manifest: Path) -> dict[str, str]:
    names: dict[str, set[str]] = {}
    with manifest.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            candidate_id = row.get("candidate_id", "").strip()
            if not candidate_id:
                continue
            display = candidate_id
            if candidate_id.startswith("UNLISTED_"):
                display = _source_job_name(row) or candidate_id
            names.setdefault(candidate_id, set()).add(display)
    return {
        candidate_id: min(values, key=lambda value: (len(value), value.lower()))
        for candidate_id, values in names.items()
    }


def _source_jobs_by_alias(manifest: Path) -> dict[tuple[str, str], set[str]]:
    jobs: dict[tuple[str, str], set[str]] = {}

    def add(candidate_id: str, alias: str, source_job: str) -> None:
        normalized = alias.strip().lower()
        if normalized:
            jobs.setdefault((candidate_id, normalized), set()).add(source_job)

    with manifest.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            candidate_id = row.get("candidate_id", "").strip()
            if not candidate_id:
                continue
            source_job = _source_job_name(row)
            add(candidate_id, source_job, source_job)
            for field in ("af3_job_name", "source_label", "job_name"):
                value = row.get(field, "")
                add(candidate_id, value, source_job)
                for component in value.split("__"):
                    add(candidate_id, component, source_job)
            for field in ("source_job_metadata", "extracted_model_parent"):
                value = row.get(field, "").replace("\\", "/")
                parts = [part for part in value.split("/") if part and part != "."]
                for component in parts[:-1] if field == "source_job_metadata" else parts:
                    add(candidate_id, component, source_job)
    return jobs


def _mapped_source_job_name(
    model: Path,
    candidate_id: str,
    jobs_by_alias: dict[tuple[str, str], set[str]],
    fallback: str,
) -> str:
    matches = {
        job
        for component in (part.lower() for part in model.parts)
        for job in jobs_by_alias.get((candidate_id, component), set())
    }
    return next(iter(matches)) if len(matches) == 1 else fallback


def _ranking_row(model: Path, results_root: Path, seed: str, sample: str) -> dict[str, str]:
    current = model.parent
    candidates: list[Path] = []
    while current == results_root or results_root in current.parents:
        ranking = current / "ranking_scores.csv"
        if ranking.exists():
            candidates.append(ranking)
        if current == results_root:
            break
        current = current.parent
    for ranking in candidates:
        try:
            with ranking.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        except OSError:
            continue
        for row in rows:
            names = {
                row.get(key, "").strip()
                for key in ("model", "model_name", "model_path", "name", "job_name")
            }
            if model.name in names or model.stem in names:
                return row
            if row.get("seed", "").strip() == seed and row.get("sample", "").strip() == sample:
                return row
    return {}


def _candidate_for_job(job_name: str, model: Path, aliases: dict[str, set[str]]) -> tuple[str, str]:
    normalized_job = job_name.lower()
    exact = aliases.get(normalized_job, set())
    if len(exact) == 1:
        return next(iter(exact)), ""
    path_components = {part.lower() for part in model.parts}
    component_matches = {
        candidate for component in path_components for candidate in aliases.get(component, set())
    }
    if len(component_matches) == 1:
        return next(iter(component_matches)), "mapped_by_extracted_model_parent"
    path_text = str(model).lower()
    matches = {
        candidate
        for alias, candidates in aliases.items()
        if alias and (alias == normalized_job or alias in path_text)
        for candidate in candidates
    }
    if len(matches) == 1:
        return next(iter(matches)), ""
    all_candidates = {item for values in aliases.values() for item in values}
    if not matches and len(all_candidates) == 1:
        return next(iter(all_candidates)), "single_manifest_candidate_fallback"
    return "", "candidate_id_mapping_missing_or_ambiguous"


def discover_af3_poses(
    results_dir: Path,
    candidate_manifest: Path,
    *,
    target_chain: str = "A",
    partner_chain: str = "B",
) -> list[AF3PoseRecord]:
    if not results_dir.exists():
        raise FileNotFoundError(f"AF3 results directory not found: {results_dir}")
    aliases = _candidate_aliases(candidate_manifest)
    display_names = candidate_display_names(candidate_manifest)
    jobs_by_alias = _source_jobs_by_alias(candidate_manifest)
    records: list[AF3PoseRecord] = []
    for model in discover_af3_model_paths(results_dir):
        summary_path = _companion(model, "_summary_confidences.json")
        confidences_path = _companion(model, "_confidences.json")
        data_path = _companion(model, "_data.json")
        summary = _read_json(summary_path)
        confidences = _read_json(confidences_path)
        data_value = _read_json_value(data_path)
        data = data_value if isinstance(data_value, dict) else {}
        chain_ids = _chain_ids(summary, data)
        matrix_chain_ids = chain_ids
        if not matrix_chain_ids and _protein_chain_count(data_value) == 2:
            matrix_chain_ids = (target_chain, partner_chain)
        detected_job_name = _job_name(model)
        candidate_id, message = _candidate_for_job(detected_job_name, model, aliases)
        job_name = _mapped_source_job_name(model, candidate_id, jobs_by_alias, detected_job_name)
        seed = _token(SEED_PATTERN, model)
        if seed == "unknown":
            seed = _single_metadata_seed(data_value) or seed
        sample = _sample_token(model)
        ranking = _ranking_row(model, results_dir, seed, sample)
        chain_pair_iptm = matrix_value(
            summary.get("chain_pair_iptm"), matrix_chain_ids, target_chain, partner_chain
        )
        chain_pair_pae_min = matrix_value(
            summary.get("chain_pair_pae_min"), matrix_chain_ids, target_chain, partner_chain
        )
        status = "imported" if candidate_id else "failed"
        records.append(
            AF3PoseRecord(
                candidate_id=candidate_id,
                job_name=job_name,
                seed=seed,
                sample=sample,
                model_path=str(model.resolve()),
                candidate_name=display_names.get(candidate_id, candidate_id),
                summary_path=str(summary_path.resolve()) if summary_path else "",
                confidences_path=str(confidences_path.resolve()) if confidences_path else "",
                data_path=str(data_path.resolve()) if data_path else "",
                ranking_score=_number(summary.get("ranking_score", ranking.get("ranking_score"))),
                iptm=_number(summary.get("iptm", summary.get("ipTM", ranking.get("iptm")))),
                ptm=_number(summary.get("ptm", summary.get("pTM", ranking.get("ptm")))),
                chain_pair_iptm=chain_pair_iptm,
                chain_pair_pae_min=chain_pair_pae_min,
                has_clash=_boolean(summary.get("has_clash")),
                chain_ids=chain_ids,
                mean_plddt=_numeric_mean(confidences.get("atom_plddts", confidences.get("plddt"))),
                mean_contact_probability=_numeric_mean(
                    confidences.get("contact_probs", confidences.get("contact_probabilities"))
                ),
                import_status=status,
                import_message=message,
            )
        )
    return records
