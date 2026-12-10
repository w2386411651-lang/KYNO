"""Opt-in, task-scoped CPU postprocessing registered by the normal submitter."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import json

from .desktop import process_identity
from .io import Invalid, atomic_json, checked_path, digest, read_json, task_lock
from .score_index import lookup

ENGINES = {"af3", "boltz2", "esmfull", "openfold3"}
TERMINAL = {"completed", "finished", "complete", "completed_with_errors", "failed", "cancelled", "canceled", "stopped"}


def _queue(runtime):
    directory = checked_path(runtime, "score-jobs-" + str(os.getuid()))
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def register(root, runtime, payload):
    engine, expected = payload.get("engine"), payload.get("expected")
    if engine not in ENGINES or expected is not None and (type(expected) is not int or expected < 1):
        raise Invalid("invalid_score_registration")
    profiles = payload.get("role_profiles") or {}
    if not isinstance(profiles, dict) or len(profiles) > 100000:
        raise Invalid("invalid_score_roles")
    directory = _queue(runtime)
    with closing(sqlite3.connect(checked_path(directory, "jobs.sqlite"))) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS jobs (root TEXT PRIMARY KEY, engine TEXT, expected INTEGER, "
                    "profiles TEXT, due REAL, attempts INTEGER, status TEXT)")
        con.execute("INSERT INTO jobs VALUES (?,?,?,?,0,0,'waiting') ON CONFLICT(root) DO UPDATE SET "
                    "engine=excluded.engine,profiles=excluded.profiles,expected=excluded.expected,due=0,status='waiting',attempts=0",
                    (str(root), engine, expected, json.dumps(profiles)))
    # Submission retries may arrive concurrently. Every registration is durable before launch.
    for attempt in range(60):
        try:
            with task_lock(runtime, directory / "launch"):
                marker = checked_path(directory, "worker.json")
                if marker.exists():
                    info = read_json(marker)
                    if info.get("identity") and process_identity(info["pid"]) == info["identity"]:
                        return {"state": "registered"}
                p = subprocess.Popen([sys.executable, "-B", str(Path(__file__).parents[1] / "run.py"),
                                      "score-worker", "--runtime", str(runtime)], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, close_fds=True)
                atomic_json(marker, {"pid": p.pid, "identity": process_identity(p.pid)})
                return {"state": "registered"}
        except Invalid as exc:
            if str(exc) != "task_already_running" or attempt == 59:
                raise
            time.sleep(.05)


def models(root, engine):
    """Native completion records for OF3/ESM. Other two engines close per-sample companions."""
    if engine == "openfold3":
        manifest = checked_path(root, "results/models.json")
        if manifest.exists():
            for m in read_json(manifest, 128 * 1024**2).get("models", []):
                if m.get("input_identity_verified") is True:
                    yield "results/" + m["structure_file"], {"model": m["structure_sha256"], "pae": m["scores_sha256"]}
        return
    output = checked_path(root, "output")
    if engine == "esmfull":
        for receipt in output.glob("*/result.json"):
            record = read_json(checked_path(root, receipt.relative_to(root).as_posix()))
            for sample in record.get("samples", []):
                path = (receipt.parent / sample["structure_file"]).relative_to(root).as_posix()
                yield path, {"model": sample["structure_sha256"], "pae": sample["confidence_sha256"]}
        return
    pattern = "**/seed-*_sample-*/*.cif" if engine == "af3" else "**/*_model_*.cif"
    for path in output.glob(pattern):
        yield path.relative_to(root).as_posix(), {}


def terminal(root):
    if any(checked_path(root, name).is_file() for name in ("COMPLETED", "FAILED", "CANCELLED")):
        return True
    for name in ("state.json", "status.json", "queue_status.json"):
        p = checked_path(root, name)
        if p.is_file():
            value = read_json(p)
            state = value.get("status") or value.get("state", "")
            if isinstance(state, str) and state.casefold() in TERMINAL:
                return True
    return False


def advance(root, engine, expected, profiles, params, limit=64):
    from .native_projection import calculate_one, find_companions
    from itertools import islice
    observed = completed = attempts = 0
    remaining = False
    source = iter(models(root, engine))
    while batch := list(islice(source, 128)):
        existing = lookup(root, [p for p, _ in batch], internal=True)["scores"]
        for path, expected_sha in batch:
            observed += 1
            try:
                files = find_companions(root, engine, path)
                previous = existing.get(path, {})
                requested_side = profiles.get(digest(previous.get("chain_sha256", {})))
                cached_hashes = previous.get("input_hashes", {})
                if (previous.get("inputs") == sorted(set(files.values())) and previous.get("engine") == engine
                        and all(cached_hashes.get(role) == value for role, value in expected_sha.items())
                        and (requested_side is None or requested_side == previous.get("antibody_chain"))):
                    completed += int(not previous.get("reason") or previous.get("reason") == "single_protein_chain")
                    continue
                if attempts >= limit:
                    remaining = True
                    break
                record = calculate_one(root, engine, files, params, expected=expected_sha, role_profiles=profiles)
                attempts += 1
                completed += int(not record["reason"] or record["reason"] == "single_protein_chain")
            except (Invalid, OSError, ValueError, KeyError):
                # A partial file remains eligible on the next pass. No error reaches the predictor.
                continue
        if remaining:
            break
    finished = not remaining and (expected is not None and completed == expected or terminal(root))
    all_done = observed > 0 and completed == observed and (expected is None or completed == expected)
    return ("complete" if finished and all_done else "partial" if finished else "waiting",
            1 if remaining else 30)


def worker(runtime, params):
    directory = _queue(runtime)
    for attempt in range(60):
        try:
            with task_lock(runtime, directory / "active"):
                return _run_queue(directory, runtime, params)
        except Invalid as exc:
            if str(exc) != "task_already_running" or attempt == 59:
                raise
            time.sleep(.05)


def _run_queue(directory, runtime, params):
    path = checked_path(directory, "jobs.sqlite")
    with closing(sqlite3.connect(path)) as con:
        while True:
            row = con.execute("SELECT root,engine,expected,profiles,attempts FROM jobs WHERE status='waiting' "
                              "AND due<=? ORDER BY due LIMIT 1", (time.time(),)).fetchone()
            if row:
                root, engine, expected, profiles, attempts = row
                try:
                    state, delay = advance(Path(root), engine, expected, json.loads(profiles), params)
                    attempts = 0
                except Exception:
                    attempts += 1
                    state, delay = ("error" if attempts >= 5 else "waiting"), min(600, 20 * attempts)
                with con:
                    con.execute("UPDATE jobs SET status=?,due=?,attempts=? WHERE root=? AND engine=? "
                                "AND expected IS ? AND profiles=?",
                                (state, time.time() + delay, attempts, root, engine, expected, profiles))
                continue
            if con.execute("SELECT 1 FROM jobs WHERE status='waiting' LIMIT 1").fetchone():
                time.sleep(2)
                continue
            try:
                with task_lock(runtime, directory / "launch"):
                    if con.execute("SELECT 1 FROM jobs WHERE status='waiting' LIMIT 1").fetchone():
                        continue
                    atomic_json(checked_path(directory, "worker.json"), {"pid": os.getpid(), "identity": None})
                    return {"state": "idle"}
            except Invalid as exc:
                if str(exc) != "task_already_running":
                    raise
                time.sleep(.05)
