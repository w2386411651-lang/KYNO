from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from .af3_importer import AF3PoseRecord
from .boltz_importer import discover_boltz_poses


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy(source: Path, destination: Path, *, overwrite: bool, dry_run: bool) -> str:
    if destination.exists() and _sha256(source) == _sha256(destination):
        return "identical_existing"
    if destination.exists() and not overwrite:
        raise FileExistsError(
            f"Destination exists with different content: {destination}. Use --overwrite only "
            "after checking the clean-copy destination."
        )
    if dry_run:
        return "would_copy"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return "copied"


def _job_signature(records: list[AF3PoseRecord]) -> str:
    hashes = sorted(_sha256(Path(record.model_path)) for record in records)
    return hashlib.sha256("".join(hashes).encode("ascii")).hexdigest()


def _preserved_model_name(path: Path) -> str:
    return f"b2_{path.stem}{path.suffix.lower()}"


def _safe_visible_name(value: str, fallback: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_.-") or fallback


def extract_boltz_files(
    source: Path,
    destination: Path,
    candidate_manifest: Path,
    target_sequence: str,
    *,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"Boltz source folder does not exist: {source}")
    if source == destination or source in destination.parents:
        raise ValueError("Clean-copy destination must be outside the original Boltz source")
    records = discover_boltz_poses(source, candidate_manifest.resolve(), target_sequence)
    jobs: dict[str, list[AF3PoseRecord]] = {}
    for record in records:
        jobs.setdefault(record.job_name, []).append(record)

    kept_jobs: list[tuple[str, list[AF3PoseRecord], str]] = []
    duplicate_jobs: list[dict[str, str]] = []
    first_by_signature: dict[str, str] = {}
    for job_name, job_records in sorted(jobs.items()):
        signature = _job_signature(job_records)
        kept_job = first_by_signature.get(signature)
        if kept_job is not None:
            duplicate_jobs.append(
                {
                    "candidate_id": job_records[0].candidate_id,
                    "duplicate_job": job_name,
                    "kept_job": kept_job,
                    "model_count": str(len(job_records)),
                    "model_set_sha256": signature,
                }
            )
            continue
        first_by_signature[signature] = job_name
        kept_jobs.append((job_name, job_records, signature))

    selected_source_files: set[Path] = set()
    copied_statuses: Counter[str] = Counter()
    output_models = 0
    for job_name, job_records, _signature in kept_jobs:
        first = job_records[0]
        candidate_id = first.candidate_id or "UNMAPPED"
        job_tag = _safe_visible_name(job_name, f"{candidate_id}_seed-{first.seed}")
        output_dir = destination / candidate_id / job_tag
        metric_rows: list[dict[str, Any]] = []
        for record in sorted(job_records, key=lambda item: int(item.sample)):
            model_source = Path(record.model_path)
            confidence_source = Path(record.summary_path)
            pae_source = Path(record.confidences_path)
            for path in (model_source, confidence_source, pae_source):
                if path.is_file():
                    selected_source_files.add(path.resolve())
            model_name = _preserved_model_name(model_source)
            model_destination = output_dir / model_name
            prefix = model_destination.stem
            copied_statuses[
                _copy(
                    model_source,
                    model_destination,
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            ] += 1
            copied_statuses[
                _copy(
                    confidence_source,
                    output_dir / f"confidence_{prefix}.json",
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            ] += 1
            copied_statuses[
                _copy(
                    pae_source,
                    output_dir / f"pae_{prefix}.npz",
                    overwrite=overwrite,
                    dry_run=dry_run,
                )
            ] += 1
            output_models += 1
            metric_rows.append(
                {
                    "model": record.sample,
                    "ipSAE_AB_max": record.ipsae,
                    "pDockQ_AB_max": record.pdockq,
                    "pDockQ2_AB_max": record.pdockq2,
                }
            )
        if not dry_run:
            settings = {
                "source_backend": first.source_backend,
                "version": first.source_version,
                "seed": int(first.seed) if first.seed.isdigit() else first.seed,
                "molecules": [
                    {"type": "protein", "chainId": chain_id} for chain_id in first.chain_ids
                ],
                "sanitized_clean_copy": True,
            }
            (output_dir / "settings.json").write_text(
                json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            with (output_dir / "metrics.csv").open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=[
                        "model",
                        "ipSAE_AB_max",
                        "pDockQ_AB_max",
                        "pDockQ2_AB_max",
                    ],
                )
                writer.writeheader()
                writer.writerows(metric_rows)

    all_source_files = [path.resolve() for path in source.rglob("*") if path.is_file()]
    excluded_files = [path for path in all_source_files if path not in selected_source_files]
    excluded_by_extension = dict(
        sorted(Counter(path.suffix.lower() or "[no_extension]" for path in excluded_files).items())
    )
    result: dict[str, Any] = {
        "source": str(source),
        "destination": str(destination),
        "source_file_count": len(all_source_files),
        "discovered_job_count": len(jobs),
        "kept_unique_job_count": len(kept_jobs),
        "duplicate_job_count": len(duplicate_jobs),
        "discovered_model_count": len(records),
        "kept_unique_model_count": output_models,
        "duplicate_model_count": len(records) - output_models,
        "selected_binary_source_file_count": len(selected_source_files),
        "source_files_not_copied_count": len(excluded_files),
        "excluded_by_extension": excluded_by_extension,
        "normalized_metadata_file_count": 2 * len(kept_jobs),
        "copy_statuses": dict(copied_statuses),
        "dry_run": dry_run,
        "original_source_modified": False,
    }
    if not dry_run:
        destination.mkdir(parents=True, exist_ok=True)
        with (destination / "duplicate_jobs.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "candidate_id",
                    "duplicate_job",
                    "kept_job",
                    "model_count",
                    "model_set_sha256",
                ],
            )
            writer.writeheader()
            writer.writerows(duplicate_jobs)
        (destination / "extraction_manifest.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result
