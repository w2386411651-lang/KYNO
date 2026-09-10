from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from .backends.biopython_backend import BiopythonValidationBackend

INDEXED_MODEL = re.compile(
    r"^(?P<prefix>.+)_model_(?P<sample>\d+)(?: \((?P<copy>\d+)\))?\.cif$",
    re.IGNORECASE,
)
SEED_TOKEN = re.compile(r"seed[-_](\d+)", re.IGNORECASE)
SAMPLE_TOKEN = re.compile(r"sample[-_](\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class ExtractedFile:
    kind: str
    source: str
    destination: str
    status: Literal["copied", "identical_existing", "would_copy"]


@dataclass(frozen=True)
class ModelBundle:
    model: Path
    output_parent: Path
    job_name: str
    output_stem: str
    summary: Path | None = None
    confidences: Path | None = None
    data: Path | None = None
    ranking: Path | None = None


def _is_template(path: Path) -> bool:
    return any("template" in part.lower() for part in path.parts)


def _first_existing(*paths: Path) -> Path | None:
    return next((path for path in paths if path.is_file()), None)


def _nearest_file(start: Path, root: Path, *names: str) -> Path | None:
    current = start
    while current == root or root in current.parents:
        found = _first_existing(*(current / name for name in names))
        if found:
            return found
        if current == root:
            break
        current = current.parent
    return None


def _path_token(pattern: re.Pattern[str], path: Path) -> str | None:
    match = pattern.search(str(path))
    return match.group(1) if match else None


def _safe_job_name(path: Path, source_root: Path) -> str:
    for parent in path.parents:
        if parent == source_root.parent:
            break
        if not SEED_TOKEN.search(parent.name) and not SAMPLE_TOKEN.search(parent.name):
            value = re.sub(r"[^A-Za-z0-9_.-]+", "_", parent.name).strip("_.-")
            if value:
                return value
        if parent == source_root:
            break
    return "af3_job"


def _folder_tag(relative_parent: Path) -> str:
    if str(relative_parent) in {"", "."}:
        return ""
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", relative_parent.as_posix()).strip("_.-")


def _job_from_stem(stem: str) -> str:
    return re.sub(
        r"(?:[_-]seed[-_](?:\d+|unknown))?(?:[_-]sample[-_](?:\d+|unknown))$",
        "",
        stem,
        flags=re.IGNORECASE,
    ).rstrip("_-")


def _bundle_for_model(model: Path, source_root: Path) -> ModelBundle | None:
    relative_parent = model.parent.relative_to(source_root)
    lower_name = model.name.lower()
    indexed = INDEXED_MODEL.match(model.name)

    if indexed:
        prefix = indexed.group("prefix")
        sample = indexed.group("sample")
        copy_number = indexed.group("copy")
        copy_suffix = f" ({copy_number})" if copy_number else ""
        seed = _path_token(SEED_TOKEN, model) or "unknown"
        tag = _folder_tag(relative_parent)
        unique_prefix = f"{tag}__{prefix}" if tag else prefix
        job_name = unique_prefix + (f"_copy-{copy_number}" if copy_number else "")
        output_stem = f"{job_name}_seed-{seed}_sample-{sample}"
        summary = _first_existing(
            model.with_name(f"{prefix}_summary_confidences_{sample}{copy_suffix}.json"),
            model.with_name(f"{prefix}_summary_confidences.json"),
        )
        confidences = _first_existing(
            model.with_name(f"{prefix}_confidences_{sample}{copy_suffix}.json"),
            model.with_name(f"{prefix}_full_data_{sample}{copy_suffix}.json"),
        )
        data = _first_existing(
            model.with_name(f"{prefix}_data{copy_suffix}.json"),
            model.with_name(f"{prefix}_job_request{copy_suffix}.json"),
        )
    elif lower_name.endswith("_model.cif"):
        output_stem = model.name[: -len("_model.cif")]
        job_name = _job_from_stem(output_stem)
        summary = _first_existing(model.with_name(output_stem + "_summary_confidences.json"))
        confidences = _first_existing(model.with_name(output_stem + "_confidences.json"))
        data = _first_existing(model.with_name(output_stem + "_data.json"))
    elif lower_name == "model.cif" and (
        _path_token(SEED_TOKEN, model) is not None
        or _path_token(SAMPLE_TOKEN, model) is not None
        or (model.parent / "summary_confidences.json").is_file()
    ):
        job = _safe_job_name(model, source_root)
        seed = _path_token(SEED_TOKEN, model) or "unknown"
        sample = _path_token(SAMPLE_TOKEN, model) or "unknown"
        tag = _folder_tag(relative_parent.parent)
        job_name = f"{tag}__{job}" if tag and tag != job else job
        output_stem = f"{job_name}_seed-{seed}_sample-{sample}"
        summary = _first_existing(model.parent / "summary_confidences.json")
        confidences = _first_existing(
            model.parent / "confidences.json", model.parent / "full_data.json"
        )
        data = _nearest_file(model.parent, source_root, "data.json", "job_request.json")
    else:
        return None

    ranking = _nearest_file(model.parent, source_root, "ranking_scores.csv")
    return ModelBundle(
        model=model,
        output_parent=relative_parent,
        job_name=job_name,
        output_stem=output_stem,
        summary=summary,
        confidences=confidences,
        data=data,
        ranking=ranking,
    )


def discover_model_bundles(source: Path, destination: Path) -> list[ModelBundle]:
    source = source.resolve()
    destination = destination.resolve()
    bundles: list[ModelBundle] = []
    for model in sorted(source.rglob("*.cif")):
        resolved = model.resolve()
        if resolved == destination or destination in resolved.parents or _is_template(model):
            continue
        bundle = _bundle_for_model(model, source)
        if bundle:
            bundles.append(bundle)
    return bundles


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _preserved_model_stem(path: Path) -> str:
    """Keep the original model name visible; directory layout guards collisions."""
    return f"af3_{path.stem}"


def _copy_one(
    source: Path,
    destination: Path,
    kind: str,
    *,
    overwrite: bool,
    dry_run: bool,
) -> ExtractedFile:
    if destination.exists() and _sha256(source) == _sha256(destination):
        status: Literal["copied", "identical_existing", "would_copy"] = "identical_existing"
    elif destination.exists() and not overwrite:
        raise FileExistsError(
            f"Destination already exists with different content: {destination}. "
            "Use --overwrite only after checking the source folder."
        )
    elif dry_run:
        status = "would_copy"
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        status = "copied"
    return ExtractedFile(kind, str(source), str(destination), status)


def _sequence_hashes(value: object) -> set[str]:
    hashes: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "sequence" and isinstance(child, str):
                normalized = "".join(child.split()).upper()
                hashes.add(hashlib.sha256(normalized.encode("utf-8")).hexdigest())
            else:
                hashes.update(_sequence_hashes(child))
    elif isinstance(value, list):
        for child in value:
            hashes.update(_sequence_hashes(child))
    return hashes


def _normalized_sequences(value: object) -> list[str]:
    sequences: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "sequence" and isinstance(child, str):
                sequences.append("".join(child.split()).upper())
            else:
                sequences.extend(_normalized_sequences(child))
    elif isinstance(value, list):
        for child in value:
            sequences.extend(_normalized_sequences(child))
    return sequences


def _sequence_matches_target(observed: str, target_sequence: str) -> bool:
    target = "".join(target_sequence.split()).upper()
    if not target:
        return False
    if target in observed:
        return True
    alignment = BiopythonValidationBackend.align_sequences(target, observed)
    return alignment.identity >= 0.90 and alignment.coverage >= 0.90


def _contains_target_sequence(value: object, target_sequence: str) -> bool:
    return any(
        _sequence_matches_target(observed, target_sequence)
        for observed in _normalized_sequences(value)
    )


def build_candidate_mapping(
    bundles: list[ModelBundle],
    candidate_manifest: Path,
    mapping_output: Path | None,
    source_root: Path,
    target_sequence: str | None = None,
    unlisted_partner_chain_count: int = 1,
) -> dict[str, int]:
    candidates_by_hash: dict[str, set[str]] = {}
    with candidate_manifest.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            candidate_id = row.get("candidate_id", "").strip()
            sequence_hash = row.get("sequence_sha256", "").strip().lower()
            if candidate_id and sequence_hash:
                candidates_by_hash.setdefault(sequence_hash, set()).add(candidate_id)

    data_by_job: dict[str, Path] = {}
    output_parent_by_job: dict[str, Path] = {}
    for bundle in bundles:
        existing_parent = output_parent_by_job.get(bundle.job_name)
        if existing_parent is not None and existing_parent != bundle.output_parent:
            raise ValueError(f"Conflicting AF3 output parents for job {bundle.job_name}")
        output_parent_by_job[bundle.job_name] = bundle.output_parent
        if bundle.data:
            existing = data_by_job.get(bundle.job_name)
            if existing is not None and existing != bundle.data:
                raise ValueError(f"Conflicting AF3 metadata for job {bundle.job_name}")
            data_by_job[bundle.job_name] = bundle.data

    target_sequence_job_count = 0
    rows: list[dict[str, str]] = []
    for job_name, data_path in sorted(data_by_job.items()):
        try:
            payload: object = json.loads(data_path.read_text(encoding="utf-8"))
            sequence_hashes = _sequence_hashes(payload)
            normalized_sequences = _normalized_sequences(payload)
        except (OSError, json.JSONDecodeError):
            sequence_hashes = set()
            normalized_sequences = []
            payload = {}
        target_present = bool(
            target_sequence and _contains_target_sequence(payload, target_sequence)
        )
        if target_present:
            target_sequence_job_count += 1
        matches = {
            candidate
            for sequence_hash in sequence_hashes
            for candidate in candidates_by_hash.get(sequence_hash, set())
        }
        if len(matches) == 1:
            candidate_id = next(iter(matches))
            status = "mapped_by_sequence_sha256"
        elif matches:
            candidate_id = ""
            status = "ambiguous_candidate_sequence_hash"
        elif target_present and target_sequence:
            partner_sequences = [
                sequence
                for sequence in normalized_sequences
                if not _sequence_matches_target(sequence, target_sequence)
            ]
            if len(partner_sequences) == unlisted_partner_chain_count:
                partner_hash = hashlib.sha256(
                    "|".join(sorted(partner_sequences)).encode("utf-8")
                ).hexdigest()
                if unlisted_partner_chain_count == 1:
                    candidate_id = f"UNLISTED_{partner_hash[:12]}"
                    status = "mapped_unlisted_single_partner_sequence"
                else:
                    candidate_id = f"UNLISTED_FAB_{partner_hash[:12]}"
                    status = "mapped_unlisted_two_partner_sequences"
            else:
                candidate_id = ""
                status = "candidate_sequence_hash_not_found"
        else:
            candidate_id = ""
            status = "candidate_sequence_hash_not_found"
        rows.append(
            {
                "candidate_id": candidate_id,
                "af3_job_name": job_name,
                "source_label": job_name if candidate_id.startswith("UNLISTED_") else candidate_id,
                "source_job_metadata": str(data_path.relative_to(source_root)),
                "extracted_model_parent": output_parent_by_job.get(job_name, Path()).as_posix(),
                "mapping_status": status,
            }
        )

    if mapping_output is not None:
        mapping_output.parent.mkdir(parents=True, exist_ok=True)
        with mapping_output.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "candidate_id",
                    "af3_job_name",
                    "source_label",
                    "source_job_metadata",
                    "extracted_model_parent",
                    "mapping_status",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)
    return {
        "job_count": len(rows),
        "mapped_job_count": sum(bool(row["candidate_id"]) for row in rows),
        "unmapped_job_count": sum(not row["candidate_id"] for row in rows),
        "unique_candidate_count": len({row["candidate_id"] for row in rows if row["candidate_id"]}),
        "unlisted_candidate_count": sum(
            row["candidate_id"].startswith("UNLISTED_") for row in rows
        ),
        "target_sequence_job_count": target_sequence_job_count,
    }


def extract_af3_files(
    source: Path,
    destination: Path,
    *,
    include_full_confidences: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
    candidate_manifest: Path | None = None,
    mapping_output: Path | None = None,
    target_sequence: str | None = None,
    unlisted_partner_chain_count: int = 1,
) -> dict[str, object]:
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"AF3 source folder does not exist: {source}")
    if source == destination:
        raise ValueError("Source and destination folders must be different")

    bundles = discover_model_bundles(source, destination)
    files: list[ExtractedFile] = []
    copied_rankings: set[tuple[Path, Path]] = set()
    missing_summary = 0
    for bundle in bundles:
        output_dir = destination / bundle.output_parent
        model_output_stem = _preserved_model_stem(bundle.model)
        files.append(
            _copy_one(
                bundle.model,
                output_dir / f"{model_output_stem}.cif",
                "model",
                overwrite=overwrite,
                dry_run=dry_run,
            )
        )
        if bundle.summary:
            files.append(
                _copy_one(
                    bundle.summary,
                    output_dir / f"{model_output_stem}_summary_confidences.json",
                    "summary_confidences",
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            )
        else:
            missing_summary += 1
        if include_full_confidences and bundle.confidences:
            files.append(
                _copy_one(
                    bundle.confidences,
                    output_dir / f"{model_output_stem}_confidences.json",
                    "full_confidences",
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            )
        if bundle.data:
            files.append(
                _copy_one(
                    bundle.data,
                    output_dir / f"{model_output_stem}_data.json",
                    "input_metadata",
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            )
        if bundle.ranking:
            ranking_destination = output_dir / "ranking_scores.csv"
            pair = (bundle.ranking, ranking_destination)
            if pair not in copied_rankings:
                files.append(
                    _copy_one(
                        bundle.ranking,
                        ranking_destination,
                        "ranking_scores",
                        overwrite=overwrite,
                        dry_run=dry_run,
                    )
                )
                copied_rankings.add(pair)

    result: dict[str, object] = {
        "source": str(source),
        "destination": str(destination),
        "model_count": len(bundles),
        "missing_summary_confidences_count": missing_summary,
        "full_confidences_included": include_full_confidences,
        "dry_run": dry_run,
        "files": [asdict(item) for item in files],
    }
    if candidate_manifest:
        resolved_mapping_output = (
            None
            if dry_run
            else (
                mapping_output.resolve()
                if mapping_output
                else destination / "af3_candidates_manifest.csv"
            )
        )
        result["candidate_mapping"] = build_candidate_mapping(
            bundles,
            candidate_manifest.resolve(),
            resolved_mapping_output,
            source,
            target_sequence,
            unlisted_partner_chain_count,
        )
        if resolved_mapping_output is not None:
            result["candidate_mapping_path"] = str(resolved_mapping_output)
    if not dry_run:
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "extraction_manifest.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Copy AF3 prediction models and required confidence metadata; ignore templates."
    )
    parser.add_argument("--source", required=True, help="Original AF3 output folder")
    parser.add_argument("--destination", required=True)
    parser.add_argument("--include-full-confidences", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--candidate-manifest")
    parser.add_argument("--mapping-output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = extract_af3_files(
        Path(args.source),
        Path(args.destination),
        include_full_confidences=args.include_full_confidences,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
        candidate_manifest=Path(args.candidate_manifest) if args.candidate_manifest else None,
        mapping_output=Path(args.mapping_output) if args.mapping_output else None,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
