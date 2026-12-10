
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

from interface_metrics.manual_scoring import read_models

def page(payload):
    root = root_path(payload["root"])
    engine, models = payload["engine"], payload["models"]
    if (payload.get("calculate") or engine not in {"af3", "boltz2", "esmfull", "openfold3"}
            or not 0 < len(models) <= 128):
        raise Invalid("invalid_score_page")
    result = {"method": METHOD, "scores": read_models(root, engine, models)}
    if payload.get("include_state"):
        result["job"] = overview(root)
    return result

try:
    print(json.dumps(page(json.load(sys.stdin)), allow_nan=False, separators=(",", ":")))
except Invalid as exc:
    print(json.dumps({"reason": str(exc)}))
    sys.exit(1)
