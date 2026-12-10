"""Incremental manifest-driven execution. Source outputs remain read-only."""
from collections import defaultdict
from pathlib import Path
import csv
import io
import json
import os
import statistics
import time
from . import __version__, SCHEMA_VERSION
from .io import Invalid, atomic_bytes, atomic_json, checked_path, digest, encoded, read_json, sha, task_lock, verified_file
from .adapters import ENGINES, metric, native_arrays, native_scores, structure
from .metrics import calculate
from .score_index import projection, source_stamps, store

IDENTITY_KEYS = ("model_id", "candidate_id", "config_id", "engine", "seed", "sample")


def validate_request(request, params):
    if not isinstance(request, dict) or set(request) != {"schema_version", "models"} or request["schema_version"] != SCHEMA_VERSION:
        raise Invalid("unsupported_request_schema")
    models = request["models"]
    if not isinstance(models, list) or not 0 < len(models) <= params["max_models"]:
        raise Invalid("invalid_model_count")
    ids, sample_keys = set(), set()
    for m in models:
        required = set(IDENTITY_KEYS) | {"sealed", "files", "chain_sequences_sha256", "candidate_chains", "target_chains"}
        if not isinstance(m, dict) or not required <= set(m) <= required | {"antibody_chains"}:
            raise Invalid("invalid_model_schema")
        if any(not isinstance(m[k], str) or not m[k] or len(m[k]) > 200 or any(ord(c) < 32 for c in m[k]) for k in IDENTITY_KEYS[:4]):
            raise Invalid("invalid_model_identity")
        if m["engine"] not in ENGINES:
            raise Invalid("unsupported_engine")
        if m["sealed"] is not True:
            raise Invalid("model_not_sealed")
        if any(type(m[k]) is not int or m[k] < 0 for k in ("seed", "sample")):
            raise Invalid("invalid_seed_sample")
        key = tuple(m[k] for k in ("candidate_id", "config_id", "engine", "seed", "sample"))
        if m["model_id"] in ids or key in sample_keys:
            raise Invalid("duplicate_model_identity")
        ids.add(m["model_id"])
        sample_keys.add(key)
        files = m["files"]
        if not isinstance(files, dict) or "model" not in files or set(files) - {"model", "score", "pae", "plddt", "token_map"}:
            raise Invalid("invalid_source_file_roles")
        for spec in files.values():
            if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
                raise Invalid("invalid_source_specification")
            if spec["path"].lower().startswith("analysis/interface_metrics/"):
                raise Invalid("source_overlaps_analysis_output")
        chainmap = m["chain_sequences_sha256"]
        if not isinstance(chainmap, dict) or len(chainmap) < 2:
            raise Invalid("protein_chain_hashes_required")
        if any(not isinstance(k, str) or not k or not isinstance(v, str) or len(v) != 64 or
               any(c not in "0123456789abcdef" for c in v) for k, v in chainmap.items()):
            raise Invalid("invalid_chain_sequence_hash")
        for k in ("candidate_chains", "target_chains"):
            if not isinstance(m[k], list) or any(c not in chainmap for c in m[k]) or len(set(m[k])) != len(m[k]):
                raise Invalid("invalid_chain_roles")
        if set(m["candidate_chains"]) & set(m["target_chains"]):
            raise Invalid("overlapping_chain_roles")
        antibodies = m.get("antibody_chains", [])
        if (not isinstance(antibodies, list) or any(not isinstance(c, str) for c in antibodies)
                or not set(antibodies) <= set(m["candidate_chains"])):
            raise Invalid("invalid_antibody_chain_assignment")


def software_signature(app_root):
    import importlib.metadata
    deps = {}
    for name in ("numpy", "biopython", "torch"):
        try:
            deps[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            deps[name] = "absent"
    return {"version": __version__, "schema_version": SCHEMA_VERSION,
            "files": {p.relative_to(app_root).as_posix(): sha(p) for p in sorted(app_root.rglob("*.py"))},
            "dependencies": deps,
            "ipsae_commit": "6174cf9e71cb1bd660cc805856a18c4871a6dec3"}


def checkpoint_cache(path):
    cache = {}
    if not path.exists():
        return cache
    with path.open("rb") as stream:
        for line in stream:
            try:
                record = json.loads(line)
                signature = record.pop("record_sha256")
                if signature == digest(record) and record.get("status") in {"complete", "partial"}:
                    cache[record["cache_key"]] = {**record, "record_sha256": signature}
            except (ValueError, TypeError, KeyError):
                continue  # An interrupted append is not accepted as a successful cache hit.
    return cache


def analyze_model(root, m, params, paths, errors):
    result = {k: m[k] for k in IDENTITY_KEYS}
    issues = [{"source_role": k, "reason": v} for k, v in errors.items()]
    try:
        result["native"] = native_scores(m["engine"], paths.get("score"), errors.get("score"))
    except (Invalid, ValueError, TypeError):
        result["native"] = native_scores(m["engine"], None, "native_score_parse_failed")
        issues.append({"source_role": "score", "reason": "native_score_parse_failed"})
    try:
        for role in ("model", "pae", "token_map"):
            if role in errors:
                raise Invalid(role + ":" + errors[role])
        if "model" not in paths:
            raise Invalid("model_file_not_provided")
        records, natoms = structure(paths["model"], m["chain_sequences_sha256"])
        pae, ca, cb, reason = native_arrays(m["engine"], paths, records, natoms, m["files"], params)
        from .pdockq2 import chain_scores
        try:
            result["pdockq2_chains"] = chain_scores(pae, records, ca, engine=m["engine"])
            result["pdockq2_reason"] = reason
        except (ValueError, TypeError, KeyError, ArithmeticError):
            result["pdockq2_reason"] = "pdockq2_calculation_failed"
            issues.append({"source_role": "pdockq2", "reason": result["pdockq2_reason"]})
        result["derived"] = calculate(pae, records, ca, cb, m["candidate_chains"], m["target_chains"], params, reason)
        if reason:
            issues.append({"source_role": "plddt", "reason": reason})
    except MemoryError:
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Invalid) else "native_adapter_" + type(exc).__name__
        issues.append({"source_role": "derived", "reason": reason})
        result["derived"] = {"pairs": [], "unavailable": metric(reason=reason)}
    for value in result["native"].values():
        if value["reason"] and value["reason"] != "engine_does_not_output_field":
            issues.append({"source_role": value["source"], "reason": value["reason"]})
    result["issues"] = issues
    # Legitimately absent optional native fields do not invalidate existing derived metrics,
    # but partial results retry after dependencies or files are supplied.
    result["status"] = "complete" if not issues else "partial"
    return result


def summaries(records):
    groups = defaultdict(list)
    for r in records:
        groups[tuple(r[k] for k in ("candidate_id", "config_id", "engine"))].append(r)
    rows = []
    for identity, models in sorted(groups.items()):
        ips = [m for m in models if m["native"]["iptm"]["value"] is not None]
        best = min(ips, key=lambda m: (-m["native"]["iptm"]["value"], m["seed"], m["sample"], m["model_id"])) if ips else None
        pairs = sorted({(p["chain_1"], p["chain_2"]) for m in models for p in m["derived"]["pairs"] if p["candidate_target_pair"]}) or [(None, None)]
        for pair_id in pairs:
            row = dict(zip(("candidate_id", "config_id", "engine"), identity))
            row.update(chain_1=pair_id[0], chain_2=pair_id[1], models_requested=len(models),
                       models_complete=sum(m["status"] == "complete" for m in models),
                       best_iptm_model=best["model_id"] if best else None)
            for name, values in (("iptm", [m["native"]["iptm"]["value"] for m in ips]),
                                 ("ipsae_10A", [p["metrics"]["ipsae_10A"]["value"] for m in models for p in m["derived"]["pairs"]
                                                 if (p["chain_1"], p["chain_2"]) == pair_id])):
                row[name + "_n"] = len(values)
                for stat, fun in (("max", max), ("mean", statistics.mean), ("median", statistics.median),
                                  ("min", min), ("sd_ddof0", statistics.pstdev)):
                    row[name + "_" + stat] = fun(values) if values else None
                row[name + "_missing_reason"] = "" if values else "no_valid_values_see_model_issues"
            selected = next((p for p in best["derived"]["pairs"] if (p["chain_1"], p["chain_2"]) == pair_id), None) if best else None
            row["best_iptm_model_ipsae_10A"] = selected["metrics"]["ipsae_10A"]["value"] if selected else None
            rows.append(row)
    return rows


def csv_bytes(rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
    writer.writeheader()
    for row in rows:
        # Excel-safe untrusted IDs, without changing identity in metrics.jsonl.
        writer.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in row.items()})
    return buf.getvalue().encode("utf-8-sig")


def run(root, request, runtime, params, *, interrupt_after=None):
    root, runtime = Path(root).absolute(), Path(runtime).absolute()
    if not root.is_dir() or not runtime.is_dir():
        raise Invalid("task_or_runtime_directory_missing")
    validate_request(request, params)
    output = checked_path(root, "analysis/interface_metrics")
    software = software_signature(Path(__file__).parent)
    context = {"software": software, "parameters": params}
    with task_lock(runtime, root):
        output.mkdir(parents=True, exist_ok=True)
        def dest(name):
            return checked_path(root, "analysis/interface_metrics/" + name)
        exports = [dest(name) for name in ("metrics.jsonl", "summary.csv", "manifest.json", "status.json")]
        for p in exports:
            if p.exists() and p.stat().st_nlink != 1:
                raise Invalid("linked_output_rejected")
        if any(p.exists() for p in exports):
            if not dest("status.json").is_file() or read_json(dest("status.json")).get("component") != "interface-metrics":
                raise Invalid("existing_analysis_directory_requires_review")
        cache = checkpoint_cache(dest("metrics.jsonl"))
        rows, hits, partial_count = [], 0, 0
        started = time.time()
        state = {"component": "interface-metrics", "schema_version": SCHEMA_VERSION, "state": "running", "total": len(request["models"]),
                 "processed": 0, "cache_hits": 0, "partial": 0, "request_sha256": digest(request)}
        atomic_json(dest("status.json"), state)
        try:
            # Repair an incomplete trailing line before the next append; valid cache remains.
            atomic_bytes(dest("metrics.jsonl"), b"".join(encoded(r) for r in cache.values()))
            for m in request["models"]:
                paths, errors, stamps = {}, {}, {}
                for role, spec in m["files"].items():
                    try:
                        before = source_stamps(root, (spec["path"],))
                        paths[role] = verified_file(root, spec, params["max_file_bytes"])
                        stamps.update(before)
                    except (Invalid, OSError) as exc:
                        errors[role] = str(exc) if isinstance(exc, Invalid) else "source_unreadable"
                key = digest({"model": m, **context})
                cached = cache.get(key) if not errors else None
                if cached:
                    record = cached
                    hits += 1
                else:
                    record = analyze_model(root, m, params, paths, errors)
                    # Verify again after calculation; changed inputs never create a usable cache.
                    for role, path in paths.items():
                        if sha(path) != m["files"][role]["sha256"]:
                            raise Invalid("source_changed_during_calculation")
                    record["cache_key"] = key
                    record["record_sha256"] = digest(record)
                    with dest("metrics.jsonl").open("ab") as stream:
                        stream.write(encoded(record))
                        stream.flush()
                        os.fsync(stream.fileno())
                rows.append(record)
                roles = m.get("antibody_chains", [])
                side = roles[0] if len(roles) == 1 and set(m["target_chains"]) == set(
                    m["chain_sequences_sha256"]) - set(roles) else None
                reasons = [i["reason"] for i in record["issues"] if i["source_role"] in {"derived", "plddt"}]
                item = projection(m["engine"], m["files"]["model"]["sha256"], m["chain_sequences_sha256"],
                                  record.get("pdockq2_chains", {}), record.get("pdockq2_reason", next(iter(reasons), None)), side,
                                  m["files"].get("score", {}).get("sha256"), m["files"].get("score", {}).get("path"))
                if source_stamps(root, stamps) != stamps:
                    raise Invalid("source_changed_during_calculation")
                item["inputs"] = sorted(stamps)
                item["input_hashes"] = {k: m["files"][k]["sha256"] for k in paths}
                store(root, m["files"]["model"]["path"], stamps, item)
                partial_count += int(record["status"] != "complete")
                state.update(processed=len(rows), cache_hits=hits, partial=partial_count,
                             elapsed_seconds=round(time.time() - started, 3))
                atomic_json(dest("status.json"), state)
                if interrupt_after and len(rows) == interrupt_after:
                    raise KeyboardInterrupt
            atomic_bytes(dest("metrics.jsonl"), b"".join(encoded(r) for r in rows))
            atomic_bytes(dest("summary.csv"), csv_bytes(summaries(rows)))
            manifest = {"schema_version": SCHEMA_VERSION, "request": request, **context,
                        "metrics_sha256": sha(dest("metrics.jsonl")), "summary_sha256": sha(dest("summary.csv")),
                        "mapping_policy": "label_chain_ids_and_sequence_sha256; explicit_native_or_SHA_bound_tokens",
                        "pae_direction": "row_aligned_column_scored", "outputs_contain_pae_or_coordinates": False}
            atomic_json(dest("manifest.json"), manifest)
            state.update(state="complete" if not state["partial"] else "partial", exit_code=0 if not state["partial"] else 2,
                         manifest_sha256=sha(dest("manifest.json")), summary_sha256=manifest["summary_sha256"])
            atomic_json(dest("status.json"), state)
            return state
        except BaseException as exc:
            state.update(state="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                         reason=str(exc) if isinstance(exc, Invalid) else type(exc).__name__, exit_code=130 if isinstance(exc, KeyboardInterrupt) else 1)
            atomic_json(dest("status.json"), state)
            raise


def verify_results(output):
    """Read-back check for the four small downloaded files; no PAE needed."""
    output = Path(output).absolute()
    status_path = checked_path(output, "status.json")
    status = read_json(status_path)
    if status.get("state") not in {"complete", "partial"}:
        raise Invalid("results_not_terminal")
    manifest_path = checked_path(output, "manifest.json")
    if sha(manifest_path) != status.get("manifest_sha256"):
        raise Invalid("result_manifest_sha256_mismatch")
    manifest = read_json(manifest_path, 128 * 1024 * 1024)
    validate_request(manifest["request"], manifest["parameters"])
    if digest(manifest["request"]) != status.get("request_sha256"):
        raise Invalid("result_request_sha256_mismatch")
    for filename, field in (("metrics.jsonl", "metrics_sha256"), ("summary.csv", "summary_sha256")):
        if sha(checked_path(output, filename)) != manifest.get(field):
            raise Invalid("result_file_sha256_mismatch")
    records = []
    with (output / "metrics.jsonl").open("rb") as f:
        for line in f:
            row = json.loads(line)
            signature = row.pop("record_sha256")
            if signature != digest(row):
                raise Invalid("result_record_sha256_mismatch")
            records.append({**row, "record_sha256": signature})
    requested = manifest["request"]["models"]
    if len(records) != len(requested) or status.get("processed") != len(records):
        raise Invalid("result_model_count_mismatch")
    context = {"software": manifest["software"], "parameters": manifest["parameters"]}
    for m, row in zip(requested, records):
        if any(row.get(k) != m[k] for k in IDENTITY_KEYS) or row.get("cache_key") != digest({"model": m, **context}):
            raise Invalid("result_model_identity_mismatch")
    if csv_bytes(summaries(records)) != (output / "summary.csv").read_bytes():
        raise Invalid("summary_recalculation_mismatch")
    if status.get("partial") != sum(r["status"] == "partial" for r in records):
        raise Invalid("result_partial_count_mismatch")
    return {"verified": True, "models": len(records), "partial": status["partial"], "pae_download_required": False}
