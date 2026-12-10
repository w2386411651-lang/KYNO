"""Use the official task status and provenance readers before admitting a completed prediction."""
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENGINES = {"af3": "af3", "boltz2": "boltz2", "esmfold2": "esmfull", "openfold3": "openfold3"}
IDENTITIES = ("contract.public.json", "contract.json", ".kyno-submission.json", "binding.json",
              "manifest.json", "job.json", "input_receipt.json", "input/request.json", "private_input/spec.json")


def scheduler_settings():
    config = os.environ.get("KYNO_SERVER_CONFIG")
    if config:
        settings = json.loads(Path(config).read_bytes())["scheduler"]
        return dict(settings, python=os.environ["KYNO_SCORE_PYTHON"], scorer=os.environ["KYNO_SCORER_APP"])
    return json.loads((ROOT / "config.json").read_bytes())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def directories(locations):
    found = set()
    for location, pattern in locations:
        base = Path(location).resolve()
        if base.is_dir():
            for root in base.glob(pattern):
                if root in found or not root.is_dir() or root.resolve() != root:
                    continue
                if any((root / name).is_file() for name in IDENTITIES):
                    found.add(root)
                    yield root


@lru_cache
def program(name):
    path = ROOT / (name + "_probe.py")
    return compile(path.read_bytes(), str(path), "exec")


def reader(name, **settings):
    scope = dict(INVENTORY_LIBRARY=True, **settings)
    exec(program(name), scope)
    return scope


def native_finished(path):
    if (path / "COMPLETED").is_file():
        return True
    for name in ("state.json", "status.json", "queue_status.json"):
        marker = path / name
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 65536:
            continue
        state = json.loads(marker.read_bytes())
        if isinstance(state, dict) and state.get("status", state.get("state")) == "completed":
            return True
    return False


def observations(path):
    """Return a cheap status with engine evidence. Only certified terminal roots receive a full probe."""
    scope = reader("repo", REPOSITORY_REQUEST={"timeout": 59})
    hint = next((p for p in path.parts[-4:-1] if p in ENGINES), "auto")
    row = scope["inspect"](path, hint)
    if row and row.get("archive_sha256"):
        return "archived", [], None
    if row and row.get("engine") in ENGINES and row.get("status") == "completed":
        engine = row["engine"]
        candidates = (engine,)
    elif row and row["status"] in {"running", "queued", "paused", "held", "cancelled", "failed", "partial"}:
        return row["status"], [], row.get("updated_at")
    else:
        candidates = (row["engine"],) if row and row.get("engine") in ENGINES else tuple(ENGINES)
    if (path / "contract.public.json").is_file():
        collection = reader("collection")
        try:
            groups = collection["main"]({"root": str(path), "action": "discover"}).get("locations")
        except collection["Fault"]:
            # A collection with an invalid contract cannot admit models. Other roots
            # still need to be scanned and earlier submissions still need polling.
            return "unverified", [], None
        if groups:
            if not all(g.get("status") == "completed" and not g.get("archive_sha256") and
                       g.get("model_count") == g.get("expected_models") and g.get("model_count") for g in groups):
                return "incomplete", [], None
            sources = []
            for g in groups:
                if g["engine"] in ENGINES:
                    source = {k:g[k] for k in ("engine", "task_id", "identity_path", "identity_sha256", "group_id")}
                    source.update(archive_sha256="", revision=None)
                    sources.append((source, g["model_count"], g.get("updated_at")))
            return "completed", sources, max((g.get("updated_at") or "" for g in groups), default="")
    # Unknown arbitrary raw folders cannot safely announce completion. Inspect only named KYNO contracts.
    terminal_native = native_finished(path)
    if (not row or row.get("status") != "completed") and not terminal_native:
        return "unknown", [], row.get("updated_at") if row else None
    if row and row.get("total_models") and row.get("completed_models") not in (None,row["total_models"]):
        return "incomplete", [], row.get("updated_at")
    row = row or {}
    for engine in candidates:
        lib = reader("task", INVENTORY_ROOT=str(path), INVENTORY_ENGINE=engine)
        try:
            data = lib["main"]()
        except ValueError as exc:
            if str(exc) == "not_incremental_campaign":
                lib["MODE"] = "snapshot"
                try:
                    data = lib["main"]()
                except ValueError:
                    if len(candidates) > 1:
                        continue
                    raise
            elif len(candidates) > 1:
                continue
            else:
                raise
        if data.get("status") != "completed" or data.get("archive_sha256"):
            return "incomplete", [], row.get("updated_at")
        total = data.get("expected_models") or data.get("model_count")
        if not total or row.get("total_models") and total != row["total_models"]:
            return "incomplete", [], row.get("updated_at")
        source = {k:data[k] for k in ("engine", "task_id", "identity_path", "identity_sha256")}
        source.update(group_id="", archive_sha256="", revision=None)
        token = [row.get("timing_key"), data.get("input_binding"), row.get("updated_at")]
        return "completed", [(source, total, token)], row.get("updated_at")
    return "unknown", [], None
