"""Transactional task-local storage for every scoring method and its requests."""
from contextlib import closing, contextmanager
import json
import sqlite3

from .io import Invalid, checked_path, digest


DATABASE = "analysis/interface_metrics/scores.sqlite"
APPLICATION_ID = 0x4B594E4F
SCHEMA_VERSION = 1
_TABLES = (
    "CREATE TABLE scores(path TEXT NOT NULL,metric TEXT NOT NULL,record TEXT NOT NULL,stamps TEXT NOT NULL,"
    " PRIMARY KEY(path,metric))",
    "CREATE TABLE score_history(path TEXT NOT NULL,metric TEXT NOT NULL,record TEXT NOT NULL,"
    " PRIMARY KEY(path,metric,record))",
    "CREATE TABLE operations(seq INTEGER PRIMARY KEY, operation TEXT NOT NULL UNIQUE, state TEXT NOT NULL,"
    " started INTEGER NOT NULL, record TEXT NOT NULL, request TEXT, cancel INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX operations_queue ON operations(state,seq)",
    "CREATE INDEX operations_current ON operations(started,seq)",
)


def pack(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)


def database_path(root):
    path = checked_path(root, DATABASE)
    for suffix in ("", "-journal", "-wal", "-shm"):
        part = checked_path(root, DATABASE + suffix) if suffix else path
        if part.exists() and (not part.is_file() or part.stat().st_nlink != 1):
            raise Invalid("linked_score_index_rejected")
    return path


def _schema(con, *, create):
    app = con.execute("PRAGMA application_id").fetchone()[0]
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if (app, version) == (APPLICATION_ID, SCHEMA_VERSION):
        return True
    if app or version or con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        raise Invalid("unsupported_score_database")
    if create:
        for ddl in _TABLES:
            con.execute(ddl)
        con.execute(f"PRAGMA application_id={APPLICATION_ID}")
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return create


@contextmanager
def write(root=None):
    path = database_path(root) if root is not None else ":memory:"
    if root is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=30)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        _schema(con, create=True)
        yield con


@contextmanager
def read(root):
    path = database_path(root)
    if not path.exists():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as con:
        con.execute("BEGIN")
        yield con if _schema(con, create=False) else None


def source_stamps(root, paths):
    result = {}
    for relative in paths:
        st = checked_path(root, relative).stat()
        result[relative] = [st.st_size, st.st_mtime_ns, st.st_ctime_ns]
    return result


def records(root, paths, *, metrics=None):
    if not paths:
        return []
    paths = tuple(dict.fromkeys(paths))
    marks = ",".join("?" for _ in paths)
    sql = f"SELECT path,metric,record,stamps FROM scores WHERE path IN ({marks})"
    args = paths
    if metrics is not None:
        if not metrics:
            return []
        sql += " AND metric IN (" + ",".join("?" for _ in metrics) + ")"
        args += tuple(metrics)
    with read(root) as con:
        return [] if con is None else [(p, m, json.loads(r), json.loads(s))
                                        for p, m, r, s in con.execute(sql, args)]


def _source_key(record):
    return digest([record["method"], record["sha"], record["binding"], record.get("sealed", {}),
                   record.get("group")])


def publish_scores(con, rows, stamps):
    """Store numeric or structured values. All plugins share conflict and provenance rules."""
    saved = pack(stamps)
    counts = dict(written=0, reused=0, conflicts=0)
    for path, metric, record in rows:
        prev = con.execute("SELECT record,stamps FROM scores WHERE path=? AND metric=?", (path, metric)).fetchone()
        if prev:
            old = json.loads(prev[0])
            valid = old.get("value") is not None
            if (valid and record.get("reason") in {"chain_roles_unknown", "chain_binding_mismatch"}
                    and all(old.get(k) == record.get(k) for k in ("method", "sha", "sealed"))):
                counts["reused"] += 1
                continue
            if _source_key(record) == _source_key(old):
                if old.get("reason") == "conflicting_score_values" or (
                        valid and record.get("value") is not None and old["value"] != record["value"]):
                    for variant in (old, record):
                        if variant.get("value") is not None:
                            con.execute("INSERT OR IGNORE INTO score_history VALUES(?,?,?)", (path, metric, pack(variant)))
                    counts["conflicts"] += 1
                    if old.get("reason") == "conflicting_score_values":
                        counts["reused"] += 1
                        continue
                    record = dict(record, value=None, reason="conflicting_score_values")
                elif valid or old == record:
                    if json.loads(prev[1]) != stamps:
                        con.execute("UPDATE scores SET stamps=? WHERE path=? AND metric=?", (saved, path, metric))
                    counts["reused"] += 1
                    continue
            if old.get("reason") != "conflicting_score_values":
                con.execute("INSERT OR IGNORE INTO score_history VALUES(?,?,?)", (path, metric, pack(old)))
        con.execute("INSERT OR REPLACE INTO scores VALUES(?,?,?,?)", (path, metric, pack(record), saved))
        counts["written"] += 1
    return counts


def save(root, rows, stamps):
    with write(root) as con:
        return publish_scores(con, rows, stamps)
