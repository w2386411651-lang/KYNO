"""Publish independently scored models through the same index as the desktop worker."""
from collections import defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path

from .adapters import chain_hashes, structure
from .io import Invalid, checked_path, digest, sha, verified_file
from .optional_formulas import METHODS, TARGET, ANTIBODY
from .optional_scores import _binding, normalized_assignment
from .metric_registry import METRICS, STRUCTURE_ONLY
from .score_store import publish_scores, write
from .score_index import lookup, source_stamps


def _document(path, limit=128 * 1024**2):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Invalid("delivery_too_large")
    return json.loads(data)


def _identity(item):
    candidate, seed, sample = (item[k] for k in ("id", "seed", "sample"))
    if not isinstance(candidate, str) or not candidate or any(type(n) is not int or n < 0 for n in (seed, sample)):
        raise Invalid("invalid_delivery_model_id")
    return candidate, seed, sample


def _roles(path):
    raw = _document(path)
    result = {}
    for item in raw if isinstance(raw, list) else raw["candidates"]:
        candidate = item.get("id") or item["candidate_id"]
        chains = {}
        for c in item["chains"]:
            chain = c.get("chain_id") or c["id"]
            sequence_sha = c["sequence_sha256"]
            if chain in chains or (c.get("sequence") and
                    hashlib.sha256(c["sequence"].encode("ascii")).hexdigest() != sequence_sha):
                raise Invalid("invalid_delivery_chain_evidence")
            chains[chain] = {"sha": sequence_sha, "role": c["role"]}
        if candidate in result:
            raise Invalid("duplicate_delivery_candidate")
        result[candidate] = normalized_assignment(chains)
    return result


def prepare_delivery(root, manifest, result_file):
    if manifest.get("schema_version") != 1 or sha(result_file) != manifest["delivery_sha256"]:
        raise Invalid("invalid_score_delivery")
    delivery = _document(result_file)
    if delivery["columns"] != ["id", "seed", "sample", "sha", "scores"] or delivery["missing"]:
        raise Invalid("invalid_score_delivery")
    methods = delivery["methods"]
    if not methods or any(METHODS.get(k) != v for k, v in methods.items()):
        raise Invalid("unknown_delivery_method")
    id_spec, role_spec = manifest["identity"], manifest["role_source"]
    if delivery["contract"] != id_spec["sha256"]:
        raise Invalid("delivery_contract_mismatch")
    proofs = source_stamps(root, [id_spec["path"], role_spec["path"]])
    contract = _document(verified_file(root, id_spec, 128 * 1024**2))
    if contract.get("files", {}).get(role_spec["path"], {}).get("sha256") != role_spec["sha256"]:
        raise Invalid("delivery_role_source_mismatch")
    roles = _roles(verified_file(root, role_spec, 128 * 1024**2))
    members = {_identity(m): m for m in manifest["models"]}
    if (len(members) != len(manifest["models"]) or len(members) != len(delivery["rows"])
            or not members or len(members) != delivery["models"]):
        raise Invalid("delivery_model_set_mismatch")
    paths = [m["files"]["model"] for m in members.values()]
    if len(set(paths)) != len(paths):
        raise Invalid("duplicate_delivery_structure")
    cached = {}
    for start in range(0, len(paths), 128):
        cached.update(lookup(root, paths[start:start + 128], internal=True, include_stamps=True)["scores"])

    engine = manifest["engine"]
    groups = defaultdict(list)
    all_stamps = dict(proofs)
    for raw in delivery["rows"]:
        row = dict(zip(delivery["columns"], raw, strict=True))
        key = _identity(row)
        if key not in members:
            raise Invalid("delivery_model_set_mismatch")
        m = members.pop(key)
        files, hashes = m["files"], row["sha"]
        path = files["model"]
        if set(files) != set(hashes) or hashes != m["sha"] or set(row["scores"]) != set(methods):
            raise Invalid("delivery_source_mismatch")
        stamps = source_stamps(root, files.values())
        if any(p in all_stamps and all_stamps[p] != st for p, st in stamps.items()):
            raise Invalid("delivery_source_changed")
        all_stamps.update(stamps)
        prior = cached.get(path, {})
        if (prior.get("engine") == engine and prior.get("input_hashes") == hashes
                and prior.get("_verified_stamps") == stamps):
            chain_shas = prior["chain_sha256"]
        else:
            for role, name in files.items():
                verified_file(root, {"path": name, "sha256": hashes[role]}, 1024**3)
            chain_shas = chain_hashes(structure(checked_path(root, path))[0])
        assignment = roles.get(key[0])
        if not assignment or {c: a["sha"] for c, a in assignment.items()} != chain_shas:
            raise Invalid("delivery_chain_binding_mismatch")
        if assignment != normalized_assignment(m["assignment"]):
            raise Invalid("delivery_chain_role_mismatch")
        model = dict(path=path, candidate=key[0], configuration=m["configuration"], assignment=assignment)
        for metric, score in row["scores"].items():
            if type(score.get("value")) not in (float, int) or not math.isfinite(score["value"]):
                raise Invalid("invalid_delivery_score")
            if METRICS[metric].kind == "pair":
                a, b = score.get("pair", (None, None))
                if (assignment.get(a, {}).get("role") not in ANTIBODY | {"candidate"}
                        or assignment.get(b, {}).get("role") not in TARGET):
                    raise Invalid("delivery_score_pair_mismatch")
            inputs = {"model": path} if metric in STRUCTURE_ONLY else files
            expected = {r: hashes[r] for r in inputs if r == "model" or r in m["sealed_roles"]}
            binding = _binding(engine, model, metric)
            sealed = {name: hashes[r] for r, name in inputs.items() if r != "model"}
            record = dict(score, method=methods[metric], sha=hashes["model"], sealed=sealed,
                          binding=binding, verified_assignment=assignment, candidate=key[0], seed=key[1],
                          sample=key[2], publication_sha256=manifest["delivery_sha256"])
            group = digest([key[0], model["configuration"]]) if METRICS[metric].grouped else path
            groups[(metric, group)].append((path, binding, inputs, expected, record))
    return groups, all_stamps, proofs


def publish_delivery(root, manifest_path, result_file, *, check_only=False):
    root = Path(root).absolute()
    groups, stamps, proofs = prepare_delivery(root, _document(manifest_path), result_file)
    counts = dict(written=0, reused=0, conflicts=0)
    with write(None if check_only else root) as con:
        for (metric, _), items in groups.items():
            items.sort(key=lambda item: item[0])
            group_key = digest([item[:4] for item in items])
            verified = dict(proofs)
            rows = []
            for path, _, inputs, _, record in items:
                if METRICS[metric].grouped and record.get("ensemble_size") != len(items):
                    raise Invalid("delivery_ensemble_incomplete")
                verified.update((name, stamps[name]) for name in inputs.values())
                rows.append((path, metric, dict(record, group=group_key)))
            result = publish_scores(con, rows, verified)
            for name, count in result.items():
                counts[name] += count
        if source_stamps(root, stamps) != stamps:
            raise Invalid("delivery_source_changed")
    return dict(counts, check_only=check_only)
