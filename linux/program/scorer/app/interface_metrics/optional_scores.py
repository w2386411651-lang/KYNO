"""Manual scores. The read path only checks the saved source stamps."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import math
import os

from . import score_store
from .io import Invalid, digest
from .metric_registry import METRICS, STRUCTURE_ONLY
from .native_projection import native_input, verified_sources
from .optional_formulas import METHODS, pair_score
from .score_store import source_stamps


def _binding(engine, model, metric):
    return digest([engine, model.get("candidate"), model.get("configuration"),
                   model.get("assignment") if METRICS[metric].uses_assignment else None])


def normalized_assignment(chains):
    aliases = {"antibody_heavy_variable": "heavy", "antibody_light_variable": "light",
               "antibody_heavy": "heavy", "antibody_light": "light",
               "heavy_chain": "heavy", "light_chain": "light"}
    return {chain: dict(item, role=aliases.get(item.get("role"), item.get("role")))
            for chain, item in (chains or {}).items()}


def compatible_binding(row, engine, model, metric):
    if row["binding"] == _binding(engine, model, metric):
        return True
    normalized = dict(model, assignment=normalized_assignment(model.get("assignment")))
    if row["binding"] == _binding(engine, normalized, metric):
        return True
    verified = row.get("verified_assignment")
    if not verified or not model.get("sha") or row["sha"] != model["sha"]:
        return False
    for chain, item in normalized["assignment"].items():
        target = verified.get(chain)
        if not target or item.get("sha") != target["sha"]:
            return False
        if item.get("role") not in (None, "", "unknown", target["role"]):
            return False
    return row["binding"] == _binding(engine, dict(model, assignment=verified), metric)


def lookup_optional(root, engine, models, *, internal=False, records=None):
    by_path = {m["path"]: m for m in models}
    result, observed = defaultdict(dict), {}
    if records is None:
        records = score_store.records(root, by_path, metrics=METHODS)
    for path, metric, row, stamps in records:
        if path not in by_path or metric not in METHODS:
            continue
        model = by_path[path]
        if row.get("method") != METHODS.get(metric) or not compatible_binding(row, engine, model, metric):
            continue
        if model.get("sha") and row.get("sha") != model["sha"]:
            continue
        if any(p in model.get("scores", {}) and model["scores"][p] != h
               for p, h in row.get("sealed", {}).items()):
            continue
        try:
            for p in stamps:
                if p not in observed:
                    observed[p] = source_stamps(root, [p])[p]
            if any(observed[p] != s for p, s in stamps.items()):
                continue
        except (Invalid, OSError):
            continue
        result[path][metric] = row if internal else {
            k: v for k, v in row.items() if k not in {
                "binding", "group", "sealed", "verified_assignment", "publication_sha256"}}
    return result


def _save(root, rows, stamps):
    return score_store.save(root, rows, stamps)


def _calculate(arg):
    root, engine, metric, group, key, params, cutoff = arg
    stamps, computed, inputs = {}, [], []
    try:
        for model, files, expected in group:
            specs, before = verified_sources(root, files, params, expected)
            stamps.update(before)
            if any(stamp[2] > cutoff for stamp in before.values()):
                return "later", [], {}
            sealed = {s["path"]: s["sha256"] for s in specs.values() if s["path"] != model["path"]}
            row = dict(method=METHODS[metric], sha=specs["model"]["sha256"], sealed=sealed,
                       binding=_binding(engine, model, metric), group=key)
            computed.append((model["path"], metric, row))
            records, arrays = native_input(root, engine, files, params, specs, confidence=metric not in STRUCTURE_ONLY)
            if len({r["chain_id"] for r in records}) < 2:
                raise Invalid("single_protein_chain")
            inputs.append((model, files, records, arrays[0] if arrays is not None else None))
        if METRICS[metric].kind == "pair":
            model, _, records, pae = inputs[0]
            scores = [pair_score(metric, pae, records, model.get("assignment"))]
        else:
            from .optional_tools import external_scores
            scores = external_scores(root, engine, metric, inputs)
        if len(scores) != len(computed) or any(not math.isfinite(s["value"]) for s in scores):
            raise Invalid("invalid_external_result")
        for (_, _, row), score in zip(computed, scores):
            row.update(score)
        state = "calculated"
    except (Invalid, OSError, ValueError, ImportError, KeyError, RuntimeError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, Invalid) else "score_" + type(exc).__name__
        for _, _, row in computed:
            row.update(reason=reason, value=None)
        state = "unavailable"
    return state, computed, stamps


def run(root, payload, state, report, params, resolve_inputs):
    metric, engine, cutoff = payload["metric"], payload["engine"], payload["cutoff"]
    groups = defaultdict(list)
    cached = {}
    models = payload["models"]
    for start in range(0, len(models), 128):
        cached.update(lookup_optional(root, engine, models[start:start + 128], internal=True))
    broken = set()
    for model in models:
        group = (digest([model.get("candidate"), model.get("configuration")])
                 if METRICS[metric].grouped else model["path"])
        try:
            if METRICS[metric].grouped and not model.get("candidate"):
                raise Invalid("candidate_group_missing")
            if metric in STRUCTURE_ONLY:
                files = {"model": model["path"]}
                expected = {"model": model["sha"]} if model.get("sha") else {}
            else:
                files, expected = resolve_inputs(root, engine, model)
            stamps = source_stamps(root, files.values())
            if any(s[2] > cutoff for s in stamps.values()):
                state["later"] += 1
            else:
                groups[group].append((model, files, expected))
        except (Invalid, OSError, KeyError, TypeError):
            broken.add(group)
            state["unavailable"] += 1
    pending = []
    for group, items in groups.items():
        if group in broken:
            state["unavailable"] += len(items)
            continue
        items.sort(key=lambda item: item[0]["path"])
        key = digest([[m["path"], _binding(engine, m, metric), files, sealed] for m, files, sealed in items])
        if all((old := cached.get(m["path"], {}).get(metric)) and old.get("group") == key
               and old.get("value") is not None for m, _, _ in items):
            state["reused"] += len(items)
        else:
            pending.append((root, engine, metric, items, key, params, cutoff))
    state["done"] = state["later"] + state["reused"] + state["unavailable"]
    report(state)
    if not pending:
        return
    workers = min(payload["workers"], len(pending),
                  len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1)
    if METRICS[metric].kind == "external":
        workers = 1
    state["effective_workers"] = workers
    def accept(arg, outcome):
        category, rows, stamps = outcome
        try:
            unchanged = bool(rows) and source_stamps(root, stamps) == stamps
        except (Invalid, OSError):
            unchanged = False
        if unchanged:
            _save(root, rows, stamps)
        elif category != "later":
            category = "unavailable"
        state[category] += len(arg[3])
        state["done"] += len(arg[3])
    if workers == 1:
        for arg in pending:
            accept(arg, _calculate(arg))
            report(state)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for start in range(0, len(pending), workers * 2):
                batch = pending[start:start + workers * 2]
                for arg, outcome in zip(batch, pool.map(_calculate, batch)):
                    accept(arg, outcome)
                report(state)
