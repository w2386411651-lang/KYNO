
import json
import os
from pathlib import Path
import runpy
import sys
import time

request_time = time.time_ns()
import interface_metrics
app = Path(interface_metrics.__file__).resolve().parents[1]
from interface_metrics.desktop import RUNTIME, process_identity, root_path
from interface_metrics.io import Invalid, checked_path, read_json, task_lock
from interface_metrics.score_index import METHOD

from interface_metrics.metric_registry import METRICS
from interface_metrics.score_operations import (admit, cancel_requested, link_operation, operation_state,
    progress as save_progress, request_cancel, status, take_request, waiting_scores)

def overview(root):
    items = waiting_scores(root)
    current = status(root)
    waiting = [{"operation": q["operation"], "metric": q["metric"], "scope": q.get("scope")}
               for q in items if q["operation"] != current.get("operation")]
    if waiting:
        current["queue"] = waiting
    return current

from contextlib import ExitStack, contextmanager

def start_reply(root, record, requested):
    current = overview(root)
    if current.get("operation") != record["operation"] or requested != record["operation"]:
        current["requested"] = record
    return current

@contextmanager
def submission_lock(root):
    deadline = time.monotonic() + 30
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(task_lock(RUNTIME, root / "analysis/interface_metrics/score-admission"))
                break
            except Invalid as exc:
                if str(exc) != "task_already_running" or time.monotonic() >= deadline:
                    raise
                time.sleep(.1)
        yield

runpy.run_path(str(app / "run.py"), run_name="score_page_environment")

import base64
import gzip
import hashlib
import stat
from contextlib import contextmanager
from pathlib import PurePosixPath
from interface_metrics import score_store
from interface_metrics.manual_scoring import classify, reusable
from interface_metrics.native_projection import companions
from interface_metrics.optional_scores import lookup_optional

LIMIT = 32 * 1024**2

@contextmanager
def model_folder(root_fd, folder):
    # Walk from the task root without following symlinks, including intermediate directories.
    fd = os.dup(root_fd)
    try:
        for part in folder.parts:
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)

def sealed_fact(root_fd, engine, model, record, stamps):
    # For a fully sealed sibling layout, validate all companions through one open directory.
    # Other layouts, missing proofs and changed files take the scorer's ordinary read path.
    path = model["path"]
    if (root_fd is None or not model.get("sha") or record.get("reason")
            or record.get("method") != METHOD or record.get("engine") != engine
            or model["sha"] != record.get("structure_sha256") or not record.get("value")
            or not record.get("score_sha256")
            or model["scores"].get(record.get("score_path")) != record["score_sha256"]):
        return None
    if (not path or len(path) > 4096 or "\\" in path or ":" in path
            or any(p in ("", ".", "..") for p in path.split("/"))):
        return None
    parent = PurePosixPath(path).parent
    options = companions(engine, path)
    if engine == "esmfull" and any(p.endswith(".npz") for p in options.get("pae", [])):
        return None  # The scorer also checks for a task-level ESM token map.
    files = {"model": path}
    observed = {}
    try:
        with model_folder(root_fd, parent) as fd:
            for role, names in {"model": [path], **options}.items():
                for name in names:
                    if PurePosixPath(name).parent != parent:
                        return None
                    try:
                        info = os.stat(PurePosixPath(name).name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(info.st_mode) or role in files and files[role] != name:
                        return None
                    files[role] = name
                    observed[name] = [info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except OSError:
        return None
    if observed != stamps or set(observed) != set(record.get("inputs", ())):
        return None
    expected = {"model": model["sha"]}
    expected.update({role: model["scores"][name] for role, name in files.items()
                     if role != "model" and name in model["scores"]})
    published = dict(record, by_chain=record["value"])
    return reusable(published, engine, model, files, expected)

def compact(fact):
    if fact.get("reason"):
        return {"reason": fact["reason"]}
    if fact.get("method") != METHOD:
        return {"reason": "source_changed"}
    item = {k: fact.get(k) for k in ("engine", "structure_sha256", "score_path", "score_sha256",
                                      "chain_sha256", "antibody_chain")}
    item["by_chain"] = {k: ({"value": v["value"], "contacts": 0} if v.get("contacts") == 0
                            else {"value": v.get("value")}) for k, v in fact.get("by_chain", {}).items()}
    return item

def read_chunk(root, root_fd, engine, models, scope):
    paths = [m["path"] for m in models]
    metrics = (("pdockq2",) if scope == "pdockq2" else
               tuple(m for m in METRICS if m != "pdockq2") if scope == "optional" else None)
    records = score_store.records(root, paths, metrics=metrics)
    if scope == "optional":
        extra = lookup_optional(root, engine, models, records=records)
        return [{"optional": extra.get(path, {})} for path in paths]
    published = {p: (r, s) for p, metric, r, s in records if metric == "pdockq2"}
    facts, fallback = {}, []
    for model in models:
        path = model["path"]
        if path not in published:
            facts[path] = {"reason": "not_calculated"}
            continue
        fact = sealed_fact(root_fd, engine, model, *published[path])
        if fact is None:
            fallback.append(model)
        else:
            facts[path] = compact(fact)
    if fallback:
        pending = {m["path"] for m in fallback}
        checked, _ = classify(root, engine, fallback, records=[r for r in records if r[0] in pending])
        facts.update({p: compact(fact) for p, fact in checked.items()})
    if scope != "pdockq2" and any(r[1] != "pdockq2" for r in records):
        for p, scores in lookup_optional(root, engine, models, records=records).items():
            if scores:
                facts[p]["optional"] = {metric: {k: v for k, v in s.items()
                                        if k in ("method", "sha", "value", "reason", "ensemble_size")}
                                        for metric, s in scores.items()}
    return [facts[p] for p in paths]

def read_bulk(body):
    payload = json.loads(body)
    root, engine, models = root_path(payload["root"]), payload["engine"], payload["models"]
    if (payload["scope"] not in {"pdockq2", "all", "optional"} or engine not in {"af3","boltz2","openfold3","esmfull"}
            or not 0 < len(models) <= 4096 or len({m["path"] for m in models}) != len(models)):
        raise Invalid("invalid_score_page")
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW) if hasattr(os, "O_NOFOLLOW") and os.stat in os.supports_dir_fd else None
    rows = []
    try:
        for start in range(0, len(models), 128):
            rows.extend(read_chunk(root, fd, engine, models[start:start+128], payload["scope"]))
    finally:
        if fd is not None:
            os.close(fd)
    answer = {"request": hashlib.sha256(body).hexdigest(), "method": METHOD, "rows": rows}
    if payload.get("include_state"):
        answer["job"] = overview(root)
    return answer

def main():
    with gzip.GzipFile(fileobj=sys.stdin.buffer, mode="rb") as stream:
        body = stream.read(LIMIT+1)
    if len(body) > LIMIT:
        raise Invalid("score_page_too_large")
    reply = json.dumps(read_bulk(body), separators=(",", ":"), allow_nan=False).encode()
    if len(reply) > LIMIT:
        raise Invalid("score_page_too_large")
    print(base64.b64encode(gzip.compress(reply, compresslevel=1, mtime=0)).decode("ascii"))

if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, ValueError, KeyError, TypeError) as exc:
        print("score_page_too_large" if str(exc) == "score_page_too_large" else "score_read_failed")
        sys.exit(1)
