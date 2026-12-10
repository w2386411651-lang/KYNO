"""Skip explicitly named automatic pDockQ2 batches and retain their queue history."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time


def skip_events(db, plan):
    """Apply a verified queue snapshot in one transaction. Call under the watcher lock."""
    now = time.time()
    changed = 0
    if not plan or len({row["event"] for row in plan}) != len(plan):
        raise ValueError("empty or duplicate queue event")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS excluded_batches (
            root TEXT NOT NULL, engine TEXT NOT NULL, task_id TEXT NOT NULL, group_id TEXT NOT NULL,
            identity_sha256 TEXT NOT NULL, event TEXT PRIMARY KEY, created REAL NOT NULL)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS skip_excluded_automatic_batch
            BEFORE INSERT ON queue WHEN NEW.state = 'pending' AND EXISTS (
                SELECT 1 FROM excluded_batches AS b
                WHERE b.engine = json_extract(NEW.source, '$.engine')
                  AND b.task_id = json_extract(NEW.source, '$.task_id')
                  AND b.group_id = json_extract(NEW.source, '$.group_id')
                  AND (b.root = NEW.root OR b.identity_sha256 = json_extract(NEW.source, '$.identity_sha256'))
            ) BEGIN SELECT RAISE(IGNORE); END""")
        for item in plan:
            event = item["event"]
            row = db.execute("SELECT root,source,expected,state,operation FROM queue WHERE event=?",
                             (event,)).fetchone()
            if not row or row[:3] != (item["root"], item["source"], item["expected"]) or row[4]:
                raise ValueError("queue item changed or was submitted: " + event)
            source = json.loads(row[1])
            if not all(source.get(k) for k in ("engine", "task_id", "identity_sha256")):
                raise ValueError("missing batch identity: " + event)
            if row[3] == "skipped" and db.execute(
                    "SELECT 1 FROM excluded_batches WHERE event=?", (event,)).fetchone():
                continue
            if row[3] != "pending":
                raise ValueError("queue item is no longer pending: " + event)
            db.execute("INSERT INTO excluded_batches VALUES (?,?,?,?,?,?,?)",
                       (row[0], source["engine"], source["task_id"], source["group_id"],
                        source["identity_sha256"], event, now))
            db.execute("UPDATE queue SET state='skipped',reason='not_requested_by_user',updated=? WHERE event=?",
                       (now, event))
            changed += 1
    return changed


def main(database, manifest):
    import fcntl
    path = Path(database).resolve(strict=True)
    plan = json.loads(Path(manifest).read_bytes())["rows"]
    # Use the same lock as the scheduler so an already selected event cannot be dispatched.
    with (path.parent / "watch.lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            changed = skip_events(db, plan)
    print(json.dumps({"matched": len(plan), "models": sum(r["expected"] for r in plan), "changed": changed}))


if __name__ == "__main__":
    import sys
    main(*sys.argv[1:])
