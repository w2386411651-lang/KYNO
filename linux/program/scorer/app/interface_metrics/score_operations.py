"""Persistent FIFO, cancellation and receipts in the task's score database."""
import json

from .desktop import process_identity
from .io import Invalid
from .score_store import pack, read, write


def _state(row):
    if row is None:
        return None
    record, cancelling = row
    record = json.loads(record)
    if record["state"] in {"queued", "running"}:
        if process_identity(record["pid"]) != record["identity"]:
            record["state"] = "interrupted"
        elif cancelling:
            record["state"] = "cancelling"
    return record


def status(root):
    with read(root) as con:
        row = con.execute("SELECT record,cancel FROM operations WHERE started=1 ORDER BY seq DESC LIMIT 1"
                          ).fetchone() if con else None
    return _state(row) or {"state": "idle"}


def waiting_scores(root):
    with read(root) as con:
        if con is None:
            return []
        rows = con.execute("SELECT record,cancel FROM operations WHERE state='queued' ORDER BY seq").fetchall()
    return [item for row in rows if (item := _state(row))["state"] == "queued"]


def operation_state(root, operation):
    with read(root) as con:
        if con is None:
            return None
        row = con.execute("SELECT state,record,cancel FROM operations WHERE operation=?", (operation,)).fetchone()
        if not row:
            return None
        if row[0] == "linked":
            target = json.loads(row[1])["linked_operation"]
            row = con.execute("SELECT state,record,cancel FROM operations WHERE operation=?", (target,)).fetchone()
            if not row or row[0] == "linked":
                raise Invalid("invalid_score_operation_link")
        return _state(row[1:])


def admit(root, record, request):
    op, state = record["operation"], record["state"]
    with write(root) as con:
        con.execute("INSERT INTO operations(operation,state,started,record,request) VALUES(?,?,?,?,?)",
                    (op, state, int(state == "running"), pack(record), pack(request) if request else None))


def link_operation(root, operation, target):
    with write(root) as con:
        con.execute("INSERT INTO operations(operation,state,started,record) VALUES(?,'linked',0,?)",
                    (operation, pack({"linked_operation": target})))


def progress(root, record):
    state = record["state"]
    with write(root) as con:
        # started only changes when a waiting worker takes its turn.
        changed = con.execute("UPDATE operations SET state=?,record=?,started=MAX(started,?),"
                              " request=CASE WHEN ? THEN NULL ELSE request END WHERE operation=?",
                              (state, pack(record), int(state == "running"),
                               state not in {"running", "queued"}, record["operation"])).rowcount
        if not changed:
            raise Invalid("unknown_score_operation")


def take_request(root, operation, pid):
    with write(root) as con:
        row = con.execute("SELECT state,record,request FROM operations WHERE operation=?", (operation,)).fetchone()
        if not row or row[0] != "running" or json.loads(row[1])["pid"] != pid:
            raise Invalid("score_operation_changed")
        if row[2] is not None:
            con.execute("UPDATE operations SET request=NULL WHERE operation=?", (operation,))
        return json.loads(row[1]), json.loads(row[2]) if row[2] else None


def request_cancel(root, operation):
    with write(root) as con:
        con.execute("UPDATE operations SET cancel=1 WHERE operation=? AND state='running'", (operation,))


def cancel_requested(root, operation):
    with read(root) as con:
        return bool(con and con.execute("SELECT 1 FROM operations WHERE operation=? AND cancel=1", (operation,)).fetchone())
