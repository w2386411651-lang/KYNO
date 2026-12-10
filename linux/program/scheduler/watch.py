"""Durable post-completion pDockQ2 admission. Scoring and source verification belong to the scorer."""
import argparse
from contextlib import closing
from datetime import datetime
import fcntl
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from catalog import ENGINES, IDENTITIES, ROOT, digest, directories, observations, scheduler_settings

METHOD = "elofsson_ca_contact_pairs_v1"
STATE = Path(os.environ.get("KYNO_WATCH_STATE",
             Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "kyno/auto-pdockq2"))
CONFIG = scheduler_settings()
_tracked_databases = {}


def enable_existing_table(root):
    """Enable change tracking once per database, including results written by standalone scorers."""
    from interface_metrics import score_store
    from published_table import enable_score_versions
    path = root / score_store.DATABASE
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    identity = (info.st_dev, info.st_ino)
    if _tracked_databases.get(path) == identity:
        return
    with score_store.read(root) as con:
        ready = con is not None and con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_table_origins'").fetchone()
    if not ready:
        with score_store.write(root) as con:
            enable_score_versions(con)
    _tracked_databases[path] = identity


def state_database(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS roots (path TEXT PRIMARY KEY, state TEXT NOT NULL, stamp TEXT NOT NULL,
                                         next_check REAL NOT NULL, observed_active INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS queue (event TEXT PRIMARY KEY, root TEXT NOT NULL, source TEXT NOT NULL,
             expected INTEGER NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
             operation TEXT, retry REAL NOT NULL DEFAULT 0, reason TEXT, updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS queue_state ON queue(state,retry);
    """)
    db.execute("INSERT OR IGNORE INTO settings VALUES ('activated',?)", (time.time(),))
    db.commit()
    return db


def signals(root):
    names = [root / f for f in (*IDENTITIES, "state.json", "status.json", "queue_status.json", "DONE", "COMPLETED",
                                "FAILED", "CANCELLED", "task-plan/index.public.json")]
    audit = root / "audit"
    if audit.is_dir() and not audit.is_symlink():
        controls = [audit, *(p for p in audit.iterdir() if p.is_dir() and not p.is_symlink()
                              and p.name.startswith(("run", "phase", "resume", "campaign", "batch")))]
        names.extend(p / f for p in controls for f in ("completed.public.json", "finished.public.json",
                     "state.public.json", "paused.public.json", "failed.public.json", "start_claim.public.json"))
    stamps = []
    for path in sorted(names):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        stamps.append((str(path.relative_to(root)), info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return digest(stamps), max((s[-1] for s in stamps), default=0) / 1e9


def unix_time(value):
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return when.timestamp() if when.tzinfo else 0
    except (AttributeError, ValueError):
        return 0


def inspect_root(db, root, activated, now, probe=observations):
    path = str(root)
    prior = db.execute("SELECT * FROM roots WHERE path=?", (path,)).fetchone()
    stamp, changed = signals(root)
    if prior and stamp == prior["stamp"] and prior["next_check"] > now:
        return
    # Historical roots are registered once without traversing their models.
    if not prior and changed < activated:
        db.execute("INSERT INTO roots VALUES(?,?,?,?,?)", (path, "baseline", stamp, now + 3600, 0))
        return
    try:
        state, candidates, completed = probe(root)
    except (ValueError, OSError, LookupError, TypeError, RuntimeError) as exc:
        state, candidates, completed = "unverified", [], None
        if not prior or prior["state"] != state:
            print("unverified", root.name, type(exc).__name__, flush=True)
    activated_after_observation = bool(prior and prior["observed_active"])
    observed_active = activated_after_observation or state in {"running", "queued", "held", "paused", "incomplete"}
    completion_time = unix_time(completed)
    recent = (completion_time >= activated if completion_time else changed >= activated)
    # A stale completed receipt must not enqueue every historical task on the first scan.
    if state == "completed" and (recent or activated_after_observation):
        for source, total, generation in candidates:
            event = digest([METHOD, path, source, total, generation])
            db.execute("INSERT OR IGNORE INTO queue(event,root,source,expected,state,updated) VALUES(?,?,?,?,?,?)",
                       (event, path, json.dumps(source, separators=(",", ":")), total, "pending", now))
    delay = 60 if observed_active or changed >= activated and state == "unknown" else 900
    if state in {"completed", "archived", "failed", "cancelled"}:
        delay = 3600
        observed_active = False
    db.execute("INSERT OR REPLACE INTO roots VALUES(?,?,?,?,?)",
               (path, state, stamp, now + delay, int(observed_active)))


def set_status(db, row, state, now, reason=None, delay=0, advance=False):
    attempt = row["attempt"] + int(advance)
    db.execute("UPDATE queue SET state=?,attempt=?,retry=?,reason=?,updated=? WHERE event=?",
               (state, attempt, now + delay, reason, now, row["event"]))
    db.commit()


def retry(db, row, now, reason):
    # Retried runs reuse all committed scores. Limit the frequency of persistent source or disk errors.
    set_status(db, row, "pending", now, reason, min(3600, 60 * 2**min(row["attempt"], 6)), advance=True)


def score_status(root, operation):
    from interface_metrics.score_operations import operation_state
    return operation_state(root, operation)


def busy(root):
    from interface_metrics.score_operations import status, waiting_scores
    return status(root)["state"] in {"running", "cancelling"} or bool(waiting_scores(root))


def submit(root, source, operation):
    kind = "collection" if source["group_id"] else "task"
    payload = dict(action="start", root=str(root), engine=ENGINES[source["engine"]], discovery=source,
                   workers=CONFIG["workers"], metric="pdockq2", operation=operation, enqueue=True)
    result = subprocess.run([CONFIG["python"], "-B", str(ROOT / ("submit_" + kind + ".py"))],
                            input=gzip.compress(json.dumps(payload).encode(), compresslevel=1),
                            env=dict(os.environ, PYTHONPATH=CONFIG["scorer"]),
                            capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError("score_admission_failed")


def still_complete(root, event):
    state, sources, _ = observations(root)
    return state == "completed" and any(
        digest([METHOD, str(root), source, total, generation]) == event for source, total, generation in sources)


def advance(db, now, lookup=score_status, occupied=busy, admit=submit, confirm=still_complete):
    outstanding = db.execute("SELECT * FROM queue WHERE state='submitted' ORDER BY updated LIMIT 1").fetchone()
    row = outstanding or db.execute("SELECT * FROM queue WHERE state='pending' AND retry<=? "
                                    "ORDER BY updated,event LIMIT 1", (now,)).fetchone()
    if not row or row["retry"] > now:
        return
    root, source = Path(row["root"]), json.loads(row["source"])
    operation = digest([row["event"], row["attempt"]])[:32]
    receipt = lookup(root, operation)
    if receipt:
        status = receipt["state"]
        if status in {"running", "queued", "cancelling"}:
            set_status(db, row, "submitted", now)
        elif status == "cancelled":
            set_status(db, row, "cancelled", now, "cancelled_by_user")
        elif status == "completed" and receipt.get("total") == row["expected"] and receipt.get("done") == row["expected"] and not receipt.get("later"):
            set_status(db, row, "completed" if not receipt.get("unavailable") else "missing_inputs",
                       now, f"calculated={receipt.get('calculated')},reused={receipt.get('reused')},missing={receipt.get('unavailable')}")
        else:
            retry(db, row, now, receipt.get("reason", "scope_changed_or_interrupted"))
        return
    if occupied(root):
        set_status(db, row, "pending", now, "waiting_for_existing_job", 60)
        return
    if not confirm(root, row["event"]):
        set_status(db, row, "superseded", now, "prediction_scope_changed")
        return
    # Persist the ID before dispatch. A crash or lost acknowledgement rechecks this exact ID.
    db.execute("UPDATE queue SET state='submitted',operation=?,updated=? WHERE event=?",
               (operation, now, row["event"]))
    db.commit()
    try:
        admit(root, source, operation)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        set_status(db, row, "pending", now, "awaiting_acknowledgement", 120)


def sweep(db):
    start = time.time()
    activated = db.execute("SELECT value FROM settings WHERE name='activated'").fetchone()[0]
    for root in directories(CONFIG["locations"]):
        try:
            enable_existing_table(root)
        except (OSError, sqlite3.Error, ValueError):
            # Archived and read-only roots still participate in the normal task status checks.
            pass
        try:
            with db:
                inspect_root(db, root, activated, start)
        except (OSError, sqlite3.Error, ValueError):
            continue
    try:
        advance(db, time.time())
    except (PermissionError, FileNotFoundError, ValueError, LookupError, TypeError, sqlite3.Error) as exc:
        row = db.execute("SELECT * FROM queue WHERE state IN ('submitted','pending') AND retry<=? "
                         "ORDER BY (state='submitted') DESC,updated LIMIT 1", (time.time(),)).fetchone()
        if row:
            set_status(db, row, "pending", time.time(), type(exc).__name__, 300)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, CONFIG["scorer"])
    if args.probe:
        state, groups, _ = observations(args.probe)
        print(json.dumps({"state":state,"groups":[[s["engine"],total] for s,total,_ in groups]}))
        return
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(state_database(STATE / "watch.sqlite")) as db:
        if args.status:
            print(json.dumps(dict(activated=db.execute("SELECT value FROM settings WHERE name='activated'").fetchone()[0],
                roots=db.execute("SELECT count(*) FROM roots").fetchone()[0],
                queue=dict(db.execute("SELECT state,count(*) FROM queue GROUP BY state")))))
            return
        with (STATE / "watch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            while True:
                sweep(db)
                if args.once:
                    return
                time.sleep(CONFIG["interval_seconds"])


if __name__ == "__main__":
    main()
