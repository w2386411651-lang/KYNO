"""Projection of a per-chain result for existing desktop and scientific callers."""
from .io import Invalid, digest
from .metric_registry import METRICS
from . import score_store
from .score_store import source_stamps

METHOD = METRICS["pdockq2"].method


def chain_record(record):
    item = dict(record)
    chains = item.pop("by_chain", {})
    if chains and item.get("reason"):
        item["partial_by_chain"] = chains
    return dict(item, sha=item["structure_sha256"], value=chains if not item.get("reason") else None,
                sealed=item.get("input_hashes", {}),
                binding=digest([item["engine"], item.get("chain_sha256"), item.get("antibody_chain")]))


def store(root, path, stamps, record):
    return score_store.save(root, [(path, "pdockq2", chain_record(record))], stamps)


def lookup(root, paths, *, internal=False, include_stamps=False, records=None):
    if not isinstance(paths, list) or not 0 < len(paths) <= 128 or any(
            not isinstance(p, str) or len(p) > 4096 for p in paths):
        raise Invalid("invalid_score_page")
    result = {}
    if records is None:
        records = score_store.records(root, paths, metrics=("pdockq2",))
    for path, metric, source, saved in records:
        if metric != "pdockq2":
            continue
        record = dict(source)
        try:
            current = source_stamps(root, saved)
        except (OSError, Invalid):
            current = None
        if current != saved or record.get("method") != METHOD:
            result[path] = {"reason": "source_changed"}
            continue
        record["by_chain"] = record.pop("value", None) or record.pop("partial_by_chain", {})
        for key in ("sha", "binding", "sealed"):
            record.pop(key, None)
        if internal and include_stamps:
            record["_verified_stamps"] = saved
        if not internal:
            record.pop("inputs", None)
            record.pop("input_hashes", None)
        result[path] = record
    return {"method": METHOD, "state": "available" if result else "not_calculated", "scores": result}


def projection(engine, model_sha, hashes, scores, reason=None, antibody=None, score_sha=None, score_path=None):
    return {"method": METHOD, "engine": engine, "structure_sha256": model_sha,
            "chain_sha256": hashes, "by_chain": scores, "reason": reason,
            "antibody_chain": antibody, "score_sha256": score_sha, "score_path": score_path}
