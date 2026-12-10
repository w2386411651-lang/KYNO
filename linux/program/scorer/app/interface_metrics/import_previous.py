"""Explicit, checksum-bound import of previously calculated results. Never used by readers."""
from collections import defaultdict
from contextlib import ExitStack, closing
import json
from pathlib import Path
import sqlite3

from .io import Invalid, checked_path, sha
from .score_index import chain_record
from .score_store import pack, write


CHAIN_DB = "analysis/pdockq2/models.sqlite"
EXTRA_DB = "analysis/interface_metrics/optional.sqlite"


def _check_file(root, item):
    path = checked_path(root, item["path"])
    if (item["path"] not in (CHAIN_DB, EXTRA_DB) or not path.is_file() or path.stat().st_nlink != 1
            or path.stat().st_size != item["bytes"] or sha(path) != item["sha256"]):
        raise Invalid("previous_score_source_changed")
    if any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-shm", "-wal")):
        raise Invalid("previous_score_database_busy")
    return path


def _entries(source, item):
    if item["path"] == CHAIN_DB:
        for path, raw, stamps in source.execute("SELECT path,record,stamps FROM model_score"):
            yield path, "pdockq2", chain_record(json.loads(raw)), json.loads(stamps)
    else:
        for path, metric, raw, stamps in source.execute("SELECT path,metric,record,stamps FROM scores"):
            yield path, metric, json.loads(raw), json.loads(stamps)


def _import_one(dest, source, item):
    rows = added = history = added_history = 0
    for path, metric, record, stamps in _entries(source, item):
        rows += 1
        if dest is None:
            continue
        encoded, evidence = pack(record), pack(stamps)
        inserted = dest.execute("INSERT OR IGNORE INTO scores VALUES(?,?,?,?)",
                                (path, metric, encoded, evidence)).rowcount
        actual = dest.execute("SELECT record,stamps FROM scores WHERE path=? AND metric=?", (path, metric)).fetchone()
        if actual != (encoded, evidence):
            raise Invalid("previous_score_conflicts_with_destination")
        added += inserted
    if item["path"] == EXTRA_DB:
        for path, metric, raw in source.execute("SELECT path,metric,record FROM score_history"):
            history += 1
            if dest is not None:
                added_history += dest.execute("INSERT OR IGNORE INTO score_history VALUES(?,?,?)",
                                              (path, metric, pack(json.loads(raw)))).rowcount
    if (rows, history) != (item["rows"], item["history"]):
        raise Invalid("previous_score_counts_changed")
    return dict(rows=rows, history=history, added=added, added_history=added_history)


def import_plan(plan, *, apply=False):
    if plan.get("schema") != 1 or not plan.get("files"):
        raise Invalid("invalid_previous_score_plan")
    grouped = defaultdict(dict)
    for item in plan["files"]:
        root = Path(item["root"])
        if not root.is_absolute() or item["path"] in grouped[root]:
            raise Invalid("invalid_previous_score_plan")
        grouped[root][item["path"]] = item
    result = {}
    for root, entries in grouped.items():
        summary = dict(rows=0, history=0, added=0, added_history=0)
        with ExitStack() as stack:
            sources = []
            for item in entries.values():
                path = _check_file(root, item)
                source = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
                source.execute("PRAGMA trusted_schema=OFF")
                source.execute("BEGIN")
                if source.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise Invalid("invalid_previous_score_database")
                sources.append((item, source))
            dest = stack.enter_context(write(root)) if apply else None
            for item, source in sources:
                for key, count in _import_one(dest, source, item).items():
                    summary[key] += count
            for item, _ in sources:
                _check_file(root, item)
        result[str(root)] = summary
    return {"applied": apply, "tasks": result}
