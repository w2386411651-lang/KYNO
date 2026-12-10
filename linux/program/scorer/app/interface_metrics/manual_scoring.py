"""Run a registered scoring method or read a page from the shared result store."""
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from contextlib import ExitStack
from itertools import islice
import os
from pathlib import Path
from time import monotonic

from . import score_store
from .cli import parameters
from .io import Invalid, checked_path
from .metric_registry import METRICS
from .native_projection import evaluate, find_companions
from .optional_scores import lookup_optional, run as run_optional
from .score_index import METHOD, chain_record, lookup, source_stamps

SAVE_BATCH_SIZE = 128
SAVE_INTERVAL = 1.0

def inputs(root, engine, model):
    path = model["path"]
    files = find_companions(root, engine, path)
    generic = {"summary_confidences.json", "confidences.json", "score.json", "confidence.pt"}
    if any(Path(p).name in generic and p not in model["scores"] for p in files.values()):
        folder = checked_path(root, path).parent
        if any(p.name != Path(path).name and p.suffix.lower() in {".cif", ".mmcif", ".pdb"}
               for p in folder.iterdir()):
            raise Invalid("ambiguous_native_companion")
    expected = {"model": model["sha"]} if model.get("sha") else {}
    for role in ("score", "pae", "plddt", "token_map"):
        if files.get(role) in model["scores"]:
            expected[role] = model["scores"][files[role]]
    return files, expected

def reusable(old, engine, model, files, expected):
    if old.get("method") != METHOD or old.get("engine") != engine:
        return None
    original = set(old.get("inputs", ()))
    current = set(files.values())
    # A previous analysis can explicitly bind a nonstandard confidence filename.
    explicit = (not old.get("reason") and model.get("sha") == old.get("structure_sha256")
                and old.get("score_path") in model["scores"]
                and model["scores"][old["score_path"]] == old.get("score_sha256")
                and current <= original)
    if current == original and any(old.get("input_hashes", {}).get(k) != v for k, v in expected.items()):
        return {"reason": "sealed_source_changed"}
    if ((current == original or explicit)
            and all(old.get("input_hashes", {}).get(k) == v for k, v in expected.items())):
        return {k: v for k, v in old.items() if k not in {"inputs", "input_hashes"}}
    if old.get("by_chain") and "pae" not in files:
        return {"reason": "score_source_unconfirmed"}
    return None

def classify(root, engine, models, cutoff=None, *, records=None):
    cached = lookup(root, [m["path"] for m in models], internal=True, records=records)["scores"]
    facts, pending = {}, []
    for model in models:
        path = model["path"]
        old = cached.get(path, {})
        try:
            if not old and cutoff is None:
                facts[path] = {"reason": "not_calculated"}
                continue
            files, expected = inputs(root, engine, model)
            if cutoff is not None:
                # ctime also catches a newly renamed/replaced file with a preserved mtime.
                if any(checked_path(root, f).stat().st_ctime_ns > cutoff for f in files.values()):
                    facts[path] = {"reason": "after_click"}
                    continue
            fact = reusable(old, engine, model, files, expected)
            if cutoff is not None and old.get("reason") and fact and fact.get("reason") == old.get("reason"):
                fact = None
            if fact is not None:
                facts[path] = fact
            elif cutoff is not None:
                pending.append((model, files, expected))
            else:
                facts[path] = {"reason": "source_changed"}
        except Invalid as exc:
            facts[path] = {"reason": str(exc)}
        except (OSError, ValueError, KeyError, TypeError):
            facts[path] = {"reason": "native_files_unavailable"}
    return facts, pending


class CancelRequested(Exception):
    pass


def _save_results(root, results, cutoff):
    counts = dict(calculated=0, unavailable=0, later=0)
    rows = []
    for path, record, stamps in results:
        try:
            if any(stamp[2] > cutoff for stamp in stamps.values()):
                counts["later"] += 1
            elif source_stamps(root, stamps) != stamps:
                counts["unavailable"] += 1
            else:
                rows.append((path, chain_record(record), stamps))
        except (OSError, ValueError, KeyError, TypeError):
            counts["unavailable"] += 1

    if rows:
        # Check the source files before acquiring the database writer lock.
        with score_store.write(root) as con:
            for path, record, stamps in rows:
                con.execute("SAVEPOINT model_score")
                try:
                    score_store.publish_scores(con, [(path, "pdockq2", record)], stamps)
                except (ValueError, KeyError, TypeError):
                    con.execute("ROLLBACK TO model_score")
                    counts["unavailable"] += 1
                else:
                    counts["unavailable" if record.get("reason") else "calculated"] += 1
                con.execute("RELEASE model_score")
    return counts


def run_models(root, payload, state, report, checkpoint=lambda: None):
    models, engine, cutoff = payload["models"], payload["engine"], payload["cutoff"]
    params = parameters(Path(__file__).resolve().parents[2] / "config/defaults.json")
    limit = min(payload["workers"], len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1)
    pool = None
    pool_size = 0

    def report_progress():
        state["done"] = sum(state[key] for key in ("calculated", "unavailable", "later", "reused"))
        report(state)

    def calculate(pending):
        items, active = iter(pending), {}
        ready = []
        deadline = None
        stopping = False

        def flush():
            nonlocal ready, deadline
            if ready:
                group, ready, deadline = ready, [], None
                for key, count in _save_results(root, group, cutoff).items():
                    state[key] += count

        try:
            while True:
                if not stopping:
                    try:
                        checkpoint()
                    except CancelRequested:
                        stopping = True
                if not stopping:
                    for model, files, expected in islice(items, pool_size - len(active)):
                        future = pool.submit(evaluate, root, engine, files, params,
                                             expected=expected, role_profiles=model.get("roles"))
                        active[future] = model["path"]
                if not active:
                    break
                timeout = SAVE_INTERVAL if deadline is None else max(0, deadline - monotonic())
                finished, _ = wait(active, timeout=timeout, return_when=FIRST_COMPLETED)
                for future in finished:
                    path = active.pop(future)
                    try:
                        record, stamps = future.result()
                    except (OSError, ValueError, KeyError, TypeError):
                        state["unavailable"] += 1
                        continue
                    if not ready:
                        deadline = monotonic() + SAVE_INTERVAL
                    ready.append((path, record, stamps))
                    if len(ready) >= SAVE_BATCH_SIZE:
                        flush()
                if deadline is not None and monotonic() >= deadline:
                    flush()
                    if not stopping:
                        try:
                            report_progress()
                        except CancelRequested:
                            stopping = True
        finally:
            flush()
        if stopping:
            raise CancelRequested()

    with ExitStack() as stack:
        for offset in range(0, len(models), 128):
            checkpoint()
            batch = models[offset:offset + 128]
            facts, pending = classify(root, engine, batch, cutoff)
            for fact in facts.values():
                if fact.get("reason") == "after_click":
                    state["later"] += 1
                else:
                    state["unavailable" if fact.get("reason") else "reused"] += 1
            if pending:
                required = min(limit, len(pending))
                if required > pool_size:
                    if pool is not None:
                        pool.shutdown()
                    pool_size = required
                    # A slow single model must not block the writer's one-second deadline.
                    executor = ThreadPoolExecutor if pool_size == 1 else ProcessPoolExecutor
                    pool = stack.enter_context(executor(max_workers=pool_size))
                calculate(pending)
            report_progress()
    return state

def read_models(root, engine, models):
    records = score_store.records(root, [m["path"] for m in models])
    scores, _ = classify(root, engine, models, records=records)
    for path, extras in lookup_optional(root, engine, [m for m in models if "candidate" in m], records=records).items():
        scores[path]["optional"] = extras
    return scores


def run_assigned(root, payload, state, report, checkpoint):
    def checked_inputs(*args):
        checkpoint()
        return inputs(*args)
    params = parameters(Path(__file__).resolve().parents[2] / "config/defaults.json")
    run_optional(root, payload, state, report, params, checked_inputs)


_RUNNERS = {"chain": run_models, "pair": run_assigned, "external": run_assigned}


def calculate(root, payload, state, report, checkpoint):
    handler = _RUNNERS[METRICS[payload["metric"]].kind]
    return handler(root, payload, state, report, checkpoint)
