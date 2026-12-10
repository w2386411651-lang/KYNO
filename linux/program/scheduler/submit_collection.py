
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

def enable_score_versions(con):
    # The caller holds the scorer's BEGIN IMMEDIATE transaction. No existing score is rewritten.
    if con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_table_origins'"
    ).fetchone():
        return
    con.execute(
        "CREATE TABLE score_table_origins(channel TEXT PRIMARY KEY,"
        "origin TEXT NOT NULL,baseline INTEGER NOT NULL)"
    )
    con.execute(
        "CREATE TABLE score_table_changes(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        "channel TEXT NOT NULL,"
        "path TEXT NOT NULL,token TEXT NOT NULL DEFAULT(lower(hex(randomblob(16)))))"
    )
    con.execute("CREATE INDEX score_table_changes_channel ON score_table_changes(channel,seq)")
    for channel, condition in (("pdockq2", "metric='pdockq2'"), ("optional", "metric<>'pdockq2'")):
        con.execute(
            "INSERT INTO score_table_origins VALUES(?,lower(hex(randomblob(16))),"
            "EXISTS(SELECT 1 FROM scores WHERE " + condition + "))",
            (channel,),
        )
    for name, event, refs, when in (
        ("insert", "INSERT", ("NEW",), ""),
        ("delete", "DELETE", ("OLD",), ""),
        (
            "update",
            "UPDATE",
            ("NEW",),
            "WHEN OLD.path=NEW.path AND OLD.metric=NEW.metric "
            "AND (OLD.record<>NEW.record OR OLD.stamps<>NEW.stamps)",
        ),
        ("rename", "UPDATE", ("OLD", "NEW"), "WHEN OLD.path<>NEW.path OR OLD.metric<>NEW.metric"),
    ):
        body = " ".join(
            "INSERT INTO score_table_changes(channel,path) VALUES("
            f"CASE {ref}.metric WHEN 'pdockq2' THEN 'pdockq2' ELSE 'optional' END,{ref}.path);"
            for ref in refs
        )
        con.execute(
            f"CREATE TRIGGER score_table_{name} AFTER {event} ON scores {when} BEGIN {body} END"
        )


def score_feed_page(con, channel, base, after=0, stop=None, limit=4096):
    if channel not in ("pdockq2", "optional") or type(after) is not int or after < 0:
        raise ValueError("invalid_score_cursor")
    zero = ["0" * 32, 0, ""]
    if con is None:
        return dict(
            mode="same" if base == zero else "reset", head=zero, present=False, paths=[], next=0
        )
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_table_origins'"
    ).fetchone():
        return None
    origin, baseline = con.execute(
        "SELECT origin,baseline FROM score_table_origins WHERE channel=?", (channel,)
    ).fetchone()
    last = con.execute(
        "SELECT seq,token FROM score_table_changes WHERE channel=? ORDER BY seq DESC LIMIT 1",
        (channel,),
    ).fetchone()
    head = [origin, *(last or (0, ""))]

    def valid(cursor):
        if (
            not isinstance(cursor, list)
            or len(cursor) != 3
            or cursor[0] != origin
            or type(cursor[1]) is not int
        ):
            return False
        if cursor[1] == 0:
            return cursor[2] == ""
        row = con.execute(
            "SELECT token FROM score_table_changes WHERE seq=? AND channel=?", (cursor[1], channel)
        ).fetchone()
        return bool(row and row[0] == cursor[2])

    if stop is not None:
        if not valid(stop):
            raise ValueError("score_cursor_replaced")
        head = stop
    present = bool(baseline or head[1])
    result = dict(mode="same", head=head, present=present, paths=[], next=0)
    if base == head:
        return result
    if not valid(base):
        if (base is None or base == zero) and not baseline:
            base = [origin, 0, ""]
        else:
            return dict(result, mode="reset")
    if base[1] > head[1] or after > head[1]:
        return dict(result, mode="reset")
    rows = con.execute(
        "SELECT seq,path FROM score_table_changes WHERE channel=? AND seq>? AND seq<=? "
        "ORDER BY seq LIMIT ?",
        (channel, max(after, base[1]), head[1], limit + 1),
    ).fetchall()
    return dict(
        result,
        mode="delta",
        from_empty=not baseline and base[1] == 0,
        paths=list(dict.fromkeys(r[1] for r in rows[:limit])),
        next=rows[limit - 1][0] if len(rows) > limit else 0,
    )

WORKER = '\nimport json\nimport os\nfrom pathlib import Path\nimport runpy\nimport sys\nimport time\n\nrequest_time = time.time_ns()\nimport interface_metrics\napp = Path(interface_metrics.__file__).resolve().parents[1]\nfrom interface_metrics.desktop import RUNTIME, process_identity, root_path\nfrom interface_metrics.io import Invalid, checked_path, read_json, task_lock\nfrom interface_metrics.score_index import METHOD\n\nfrom interface_metrics.metric_registry import METRICS\nfrom interface_metrics.score_operations import (admit, cancel_requested, link_operation, operation_state,\n    progress as save_progress, request_cancel, status, take_request, waiting_scores)\n\ndef overview(root):\n    items = waiting_scores(root)\n    current = status(root)\n    waiting = [{"operation": q["operation"], "metric": q["metric"], "scope": q.get("scope")}\n               for q in items if q["operation"] != current.get("operation")]\n    if waiting:\n        current["queue"] = waiting\n    return current\n\nfrom contextlib import ExitStack, contextmanager\n\ndef start_reply(root, record, requested):\n    current = overview(root)\n    if current.get("operation") != record["operation"] or requested != record["operation"]:\n        current["requested"] = record\n    return current\n\n@contextmanager\ndef submission_lock(root):\n    deadline = time.monotonic() + 30\n    with ExitStack() as stack:\n        while True:\n            try:\n                stack.enter_context(task_lock(RUNTIME, root / "analysis/interface_metrics/score-admission"))\n                break\n            except Invalid as exc:\n                if str(exc) != "task_already_running" or time.monotonic() >= deadline:\n                    raise\n                time.sleep(.1)\n        yield\n\nrunpy.run_path(str(app / "run.py"), run_name="score_page_environment")\n\ndef saved_file_proofs(root, structures):\n    import sqlite3\n    from contextlib import closing\n    from interface_metrics.score_store import APPLICATION_ID, SCHEMA_VERSION, database_path\n    path = database_path(root)\n    proofs = {}\n    if not path.exists():\n        return proofs\n    # This is only a shortcut for reading the sealed summary. Do not wait on a\n    # writer or chase cold index pages longer than reading the originals takes.\n    deadline = time.monotonic() + .04 + .0001 * len(structures)\n    try:\n        with closing(sqlite3.connect(path.as_uri() + \'?mode=ro\', uri=True, timeout=.025)) as con:\n            if (con.execute(\'PRAGMA application_id\').fetchone()[0] != APPLICATION_ID or\n                    con.execute(\'PRAGMA user_version\').fetchone()[0] != SCHEMA_VERSION):\n                return proofs\n            for start in range(0, len(structures), 64):\n                if time.monotonic() >= deadline:\n                    break\n                batch = structures[start:start+64]\n                marks = \',\'.join(\'?\' for _ in batch)\n                for raw, stamps in con.execute(\'SELECT record,stamps FROM scores WHERE path IN (\'+marks+\')\', batch):\n                    row = json.loads(raw)\n                    if row.get(\'value\') is None:\n                        continue\n                    stamps = json.loads(stamps)\n                    hashes = dict(row.get(\'sealed\', {}))\n                    if row.get(\'score_path\') and row.get(\'score_sha256\'):\n                        hashes[row[\'score_path\']] = row[\'score_sha256\']\n                    for name, digest in hashes.items():\n                        stamp = stamps.get(name)\n                        if stamp and (name not in proofs or stamp[2] > proofs[name][1][2]):\n                            proofs[name] = (digest, stamp)\n    except sqlite3.OperationalError as exc:\n        if getattr(exc, \'sqlite_errorcode\', None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):\n            raise\n    return proofs\n\ndef existed_at_cutoff(root, engine, model, cutoff, *, structure_only):\n    from interface_metrics.manual_scoring import inputs\n    try:\n        structure = checked_path(root, model[\'path\'])\n        if structure_only:\n            return structure.stat().st_ctime_ns <= cutoff\n        # These adapters resolve all possible confidence inputs beside the structure.\n        # If every file in a small native output directory predates the click, its\n        # selected subset does too. Unusual layouts go through the exact resolver.\n        if engine in (\'boltz2\', \'af3\', \'openfold3\') and structure.is_file():\n            with os.scandir(structure.parent) as entries:\n                for n, entry in enumerate(entries):\n                    if (n >= 32 or not entry.is_file(follow_symlinks=False)\n                            or entry.stat(follow_symlinks=False).st_ctime_ns > cutoff):\n                        break\n                else:\n                    return True\n        paths = inputs(root, engine, model)[0].values()\n        return all(checked_path(root, path).stat().st_ctime_ns <= cutoff for path in paths)\n    except (Invalid, OSError):\n        # The evaluator records the specific unavailable source.\n        return True\n\nfrom interface_metrics.manual_scoring import CancelRequested, calculate\n\ndef worker(body=None, *, from_request=False):\n    import gzip\n    root, operation = root_path(sys.argv[1]), sys.argv[2]\n    if body is None and not from_request:\n        body = sys.stdin.buffer.read()\n    with submission_lock(root):\n        state, payload = take_request(root, operation, os.getpid())\n    next_check = 0\n    def checkpoint(force=False):\n        nonlocal next_check\n        now = time.monotonic()\n        if force or now >= next_check:\n            next_check = now + .2\n            if cancel_requested(root, operation):\n                raise CancelRequested()\n    def report(progress):\n        save_progress(root, progress)\n        checkpoint()\n    try:\n        checkpoint(True)\n        if body is not None:\n            payload = json.loads(gzip.decompress(body))\n        if "discovery" in payload:\n            source = dict(payload["discovery"])\n            if "resolved_revision" in payload:\n                source["revision"] = payload["resolved_revision"]\n            library = dict(INVENTORY_LIBRARY=True, INVENTORY_ROOT=str(root), INVENTORY_ENGINE=source["engine"],\n                           INVENTORY_SCORE_PROOFS=lambda paths: saved_file_proofs(root, paths))\n            exec(INVENTORY_READER, library)\n            next_report = 0\n            def inventory_progress(key, count):\n                nonlocal next_report\n                now = time.monotonic()\n                if now >= next_report:\n                    next_report = now + 2\n                    state[key] = count\n                    report(state)\n            models = library["discover"](source, checkpoint, lambda n: inventory_progress("discovered", n))\n            # Freeze membership before optional scores form candidate/configuration groups.\n            # A renamed or replaced file also has a newer ctime on the Linux server.\n            from interface_metrics.io import digest\n            ready = []\n            structure_only = not METRICS[payload["metric"]].uses_confidence\n            state.update(discovered=len(models), examined=0)\n            next_report = 0\n            for n, model in enumerate(models, 1):\n                checkpoint()\n                if existed_at_cutoff(root, payload["engine"], model, payload["cutoff"], structure_only=structure_only):\n                    ready.append(model)\n                inventory_progress("examined", n)\n            payload["models"] = ready\n            state.update(phase="scoring", examined=len(models), total=len(ready), model_set_sha256=digest(\n                sorted((m["path"], m.get("sha", "")) for m in ready)))\n            report(state)\n        payload.setdefault("metric", "pdockq2")\n        calculate(root, payload, state, report, checkpoint)\n        state["state"] = "completed"\n    except CancelRequested:\n        state["state"] = "cancelled"\n        state["done"] = sum(state[k] for k in ("calculated", "reused", "unavailable", "later"))\n    except Exception as exc:\n        state["state"] = "failed"\n        import re\n        reason = str(exc)\n        state["reason"] = reason if re.fullmatch(r"[a-z_]{1,80}", reason) else type(exc).__name__\n    save_progress(root, state)\n\nINVENTORY_READER = (app.parents[1] / \'scheduler\' / \'inventory_collection.py\').read_text(encoding=\'utf-8\')\n'
WAITER = '\nimport json\nimport os\nfrom pathlib import Path\nimport runpy\nimport sys\nimport time\n\nrequest_time = time.time_ns()\nimport interface_metrics\napp = Path(interface_metrics.__file__).resolve().parents[1]\nfrom interface_metrics.desktop import RUNTIME, process_identity, root_path\nfrom interface_metrics.io import Invalid, checked_path, read_json, task_lock\nfrom interface_metrics.score_index import METHOD\n\nfrom interface_metrics.metric_registry import METRICS\nfrom interface_metrics.score_operations import (admit, cancel_requested, link_operation, operation_state,\n    progress as save_progress, request_cancel, status, take_request, waiting_scores)\n\ndef overview(root):\n    items = waiting_scores(root)\n    current = status(root)\n    waiting = [{"operation": q["operation"], "metric": q["metric"], "scope": q.get("scope")}\n               for q in items if q["operation"] != current.get("operation")]\n    if waiting:\n        current["queue"] = waiting\n    return current\n\nfrom contextlib import ExitStack, contextmanager\n\ndef start_reply(root, record, requested):\n    current = overview(root)\n    if current.get("operation") != record["operation"] or requested != record["operation"]:\n        current["requested"] = record\n    return current\n\n@contextmanager\ndef submission_lock(root):\n    deadline = time.monotonic() + 30\n    with ExitStack() as stack:\n        while True:\n            try:\n                stack.enter_context(task_lock(RUNTIME, root / "analysis/interface_metrics/score-admission"))\n                break\n            except Invalid as exc:\n                if str(exc) != "task_already_running" or time.monotonic() >= deadline:\n                    raise\n                time.sleep(.1)\n        yield\n\ndef wait_for_turn(root, operation):\n    while True:\n        items = waiting_scores(root)\n        if not any(q["operation"] == operation for q in items):\n            return False\n        if items[0]["operation"] == operation and status(root)["state"] not in ("running", "cancelling"):\n            with submission_lock(root):\n                items = waiting_scores(root)\n                if (items and items[0]["operation"] == operation and items[0]["pid"] == os.getpid()\n                        and status(root)["state"] not in ("running", "cancelling")):\n                    active = dict(items[0], state="running")\n                    save_progress(root, active)\n                    return True\n        time.sleep(.5)\n\nroot, operation = root_path(sys.argv[1]), sys.argv[2]\nfrom_request = len(sys.argv) > 4 and sys.argv[4] == "request"\nbody = None if from_request else sys.stdin.buffer.read()\nif from_request:\n    with submission_lock(root):\n        pass  # The launcher must commit our PID before the waiter checks the FIFO.\nif wait_for_turn(root, operation):\n    library = {}\n    exec(sys.argv[3], library)\n    library["worker"](body, from_request=from_request)\n'
import re
def status_reply(root, operations):
    current = overview(root)
    if not isinstance(operations, list) or len(operations) > 16:
        raise Invalid("invalid_manual_request")
    if operations:
        confirmed, receipts = {}, {}
        for op in operations:
            if not isinstance(op, str) or not re.fullmatch("[a-f0-9]{32}", op):
                raise Invalid("invalid_manual_request")
            found = operation_state(root, op)
            confirmed[op] = found.get("state") if found else None
            if found:
                receipts[op] = {k:v for k,v in found.items() if k != "queue"}
        current["queried"] = confirmed
        current["receipts"] = receipts
    return current

import gzip
import subprocess

def control(body):
    payload = json.loads(gzip.decompress(body))
    root = root_path(payload["root"])
    if payload["action"] == "snapshot":
        return dict(overview(root), cutoff=request_time)
    if payload["action"] == "status":
        return status_reply(root, payload.get("operations", []))
    if payload["action"] == "cancel":
        operation = payload.get("operation")
        if not isinstance(operation, str) or not re.fullmatch("[a-f0-9]{32}", operation):
            raise Invalid("invalid_manual_request")
        with submission_lock(root):
            previous = operation_state(root, operation)
            if previous:
                operation = previous["operation"]
            current = status(root)
            if current.get("operation") != operation:
                waiting = waiting_scores(root)
                queued = next((q for q in waiting if q["operation"] == operation), None)
                if queued:
                    cancelled = dict(queued, state="cancelled")
                    save_progress(root, cancelled)
                    return start_reply(root, cancelled, operation)
                if previous:
                    return start_reply(root, previous, operation)
                raise Invalid("score_operation_changed")
            if current["state"] == "running":
                if not current.get("cancel_supported"):
                    raise Invalid("score_cancel_unsupported")
                request_cancel(root, operation)
            return overview(root)
    if payload["action"] != "start":
        raise Invalid("invalid_action")
    metric = payload.get("metric", "pdockq2")
    discovering = "discovery" in payload
    models, workers = payload.get("models"), payload["workers"]
    cutoff = request_time if discovering else payload.get("cutoff")
    operation = payload["operation"]
    if (not isinstance(operation, str) or not re.fullmatch("[a-f0-9]{32}", operation)
            or type(workers) is not int or not 1 <= workers <= 48
            or type(cutoff) is not int or not 0 < cutoff <= time.time_ns()
            or payload["engine"] not in {"af3", "boltz2", "esmfull", "openfold3"}):
        raise Invalid("invalid_manual_request")
    if discovering:
        source = payload["discovery"]
        if (not isinstance(source, dict) or models is not None or "cutoff" in payload
                or source.get("engine") != ({"esmfull":"esmfold2"}.get(payload["engine"],payload["engine"]))
                or not re.fullmatch("[a-f0-9]{64}", str(source.get("identity_sha256", "")))):
            raise Invalid("invalid_manual_request")
        if source.get("archive_sha256"):
            raise Invalid("archive_read_only")
    elif not isinstance(models, list) or not models or len({m["path"] for m in models}) != len(models):
        raise Invalid("invalid_manual_request")
    from interface_metrics.io import digest
    intent = digest([payload["engine"], metric, payload["discovery"]]) if discovering else None
    def check_intent(record):
        if intent and record.get("intent") and record["intent"] != intent:
            raise Invalid("invalid_manual_request")
    with submission_lock(root):
        received = operation_state(root, operation)
        if received:
            check_intent(received)
            return start_reply(root, received, operation)
    if metric not in METRICS:
        raise Invalid("unknown_score_metric")
    if METRICS[metric].kind == "external":
        runpy.run_path(str(app / "run.py"), run_name="score_control_environment")
        from interface_metrics.optional_tools import require_runtime
        require_runtime(metric)
    with submission_lock(root):
        old = status(root)
        waiting = waiting_scores(root)
        received = operation_state(root, operation)
        if received:
            check_intent(received)
            return start_reply(root, received, operation)
        active = old["state"] in ("running", "cancelling")
        busy = active or bool(waiting)
        scope = payload.get("scope")
        if scope is not None and (not isinstance(scope, str) or not re.fullmatch("[a-f0-9]{64}", scope)):
            raise Invalid("invalid_manual_request")
        occupied = ([old] if active else []) + waiting
        def same_request(item):
            if intent and item.get("intent"):
                return intent == item["intent"]
            return (item.get("metric", "pdockq2") == metric
                    and (not item.get("scope") or not scope or scope == item["scope"]))
        matched = next((item for item in occupied if same_request(item)), None)
        if matched:
            link_operation(root, operation, matched["operation"])
            return start_reply(root, matched, operation)
        if busy and not payload.get("enqueue"):
            return overview(root)
        if discovering:
            from interface_metrics.io import sha
            if sha(checked_path(root, source["identity_path"])) != source["identity_sha256"]:
                raise Invalid("task_source_changed")
            payload["cutoff"] = cutoff
            index = checked_path(root, "task-plan/index.public.json")
            if source.get("revision") is None and not source.get("group_id") and index.is_file():
                if index.stat().st_ctime_ns > cutoff:
                    raise Invalid("task_source_changed")
                plan = read_json(index, 32 * 1024**2)
                if plan.get("task_identity_sha256") != source["identity_sha256"] or not plan.get("current_revision"):
                    raise Invalid("task_source_changed")
                payload["resolved_revision"] = plan["current_revision"]
        from interface_metrics.score_store import write
        with write(root) as database:
            enable_score_versions(database)
        invoke = "\nworker(from_request=True)\n" if discovering else "\nworker()\n"
        argv = [WAITER, str(root), operation, WORKER] if busy else [WORKER + invoke, str(root), operation]
        if discovering and busy:
            argv.append("request")
        proc = subprocess.Popen([sys.executable, "-B", "-c", *argv],
            stdin=subprocess.DEVNULL if discovering else subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        with ExitStack() as stack:
            if proc.stdin:
                stack.enter_context(proc.stdin)
            identity = process_identity(proc.pid)
            if not identity:
                raise Invalid("worker_start_failed")
            state = dict(state="queued" if busy else "running", cancel_supported=True, pid=proc.pid, identity=identity, operation=operation, metric=metric,
                         workers=workers, done=0, total=len(models or ()), calculated=0, reused=0,
                         unavailable=0, later=0)
            if discovering:
                state.update(cutoff=cutoff, phase="discovering", intent=intent)
            if scope:
                state["scope"] = scope
            admit(root, state, payload if discovering else None)
            if proc.stdin:
                proc.stdin.write(body)
        return overview(root) if busy else state

try:
    print(json.dumps(control(sys.stdin.buffer.read()), allow_nan=False))
except Invalid as exc:
    print(json.dumps({"reason": str(exc)}))
    sys.exit(1)
