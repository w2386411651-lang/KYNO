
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

import base64, gzip
from interface_metrics import score_store

raw = sys.stdin.buffer.read(8193)
if len(raw) > 8192:
    raise Invalid("invalid_score_cursor")
req = json.loads(raw)
root = root_path(req["root"])
with score_store.read(root) as con:
    head_only = req.get("head_only") is True
    limit = req.get("limit", 4096)
    if type(limit) is not int or not 1 <= limit <= 4096:
        raise Invalid("invalid_score_cursor")
    pages = {
        channel: score_feed_page(
            con,
            channel,
            opts["base"],
            opts.get("after", 0),
            opts.get("stop"),
            limit=1 if head_only else limit,
        )
        for channel, opts in req["channels"].items()
    }
    if head_only:
        for page in pages.values():
            if page is not None:
                page.update(paths=[], next=0)
out = dict(request=__import__("hashlib").sha256(raw).hexdigest(), pages=pages, job=overview(root))
print(
    base64.b64encode(gzip.compress(json.dumps(out, separators=(",", ":")).encode(), 1)).decode(
        "ascii"
    )
)
