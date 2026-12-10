"""Score one native structure and its companions, without changing engine files."""
from pathlib import PurePosixPath
import re

import numpy as np

from .adapters import chain_hashes, native_arrays, npz, structure
from .io import Invalid, checked_path, read_json, sha
from .pdockq2 import chain_scores
from .score_index import projection, source_stamps, store


def companions(engine, relative):
    base = PurePosixPath(relative)
    stem = base.stem
    if engine == "boltz2":
        names = {"score": [f"confidence_{stem}.json"], "pae": [f"pae_{stem}.npz"],
                 "plddt": [f"plddt_{stem}.npz"]}
    elif engine == "af3":
        indexed = re.fullmatch(r"(.+)_model_([0-9]+)", stem)
        if indexed:
            base_name, sample = indexed.groups()
            names = {"score": [f"{base_name}_summary_confidences_{sample}.json"],
                     "pae": [f"{base_name}_full_data_{sample}.json", f"{base_name}_confidences_{sample}.json"]}
        else:
            prefix = "" if stem == "model" else stem.removesuffix("_model") + "_"
            names = {"score": [prefix + "summary_confidences.json"], "pae": [prefix + "confidences.json"]}
    elif engine == "openfold3":
        names = {"score": [stem + "_scores_bound.json"], "pae": [stem + "_scores_bound.json"]}
    elif engine == "protenix":
        names = {"score": [stem.replace("_sample_", "_summary_confidence_sample_") + ".json"],
                 "pae": [stem.replace("_sample_", "_full_data_sample_") + ".json"]}
    elif engine == "esmfull":
        names = {"score": [stem + ".score.json", stem + "_scores.json"],
                 "pae": [stem + ".confidence.pt"]}
        if stem == "model":
            names["score"].append("score.json")
            names["pae"].append("confidence.pt")
        elif re.fullmatch(r"sample_\d+", stem):
            names["pae"].append(stem.replace("sample_", "confidence_", 1) + ".npz")
    else:
        raise Invalid("engine_interface_adapter_not_supported")
    names["token_map"] = [stem + ".token_map.json"]
    return {role: [(base.parent / name).as_posix() for name in dict.fromkeys(values)]
            for role, values in names.items()}


def find_companions(root, engine, model):
    result = {"model": model}
    for role, options in companions(engine, model).items():
        existing = [rel for rel in options if checked_path(root, rel).is_file()]
        if len(existing) > 1:
            raise Invalid("ambiguous_native_companion")
        if existing:
            result[role] = existing[0]
    if (engine == "esmfull" and result.get("pae", "").endswith(".npz") and "token_map" not in result
            and checked_path(root, "input/request.json").is_file()):
        result["native_request"] = "input/request.json"
    return result


def esm_queue_map(root, files, records, specs, params):
    """Validate native input order against the serialized per-residue confidence trace."""
    path = checked_path(root, "input/request.json")
    if not path.is_file():
        raise Invalid("esm_native_record_mapping_missing")
    request = read_json(path, 32 * 1024**2)
    rid = PurePosixPath(files["model"]).parent.name
    inputs = [r for r in request["records"] if r["id"] == rid]
    if len(inputs) != 1:
        raise Invalid("esm_native_record_mapping_missing")
    import hashlib
    sequences = inputs[0]["sequence"].split(":")
    expected = {chr(65 + i): hashlib.sha256(seq.encode("ascii")).hexdigest() for i, seq in enumerate(sequences)}
    if chain_hashes(records) != expected:
        raise Invalid("esm_native_chain_mapping_mismatch")
    trace = npz(checked_path(root, files["pae"]), "plddt", params["max_file_bytes"])
    ordered = sorted(records, key=lambda r: (r["chain_id"], r["residue_id"]))
    expected_ids = [(chr(65 + i), r + 1) for i, seq in enumerate(sequences) for r in range(len(seq))]
    if [(r["chain_id"], r["residue_id"]) for r in ordered] != expected_ids or trace.shape != (len(ordered),):
        raise Invalid("esm_native_token_mapping_missing")
    b = np.asarray([r.get("ca_bfactor", np.nan) for r in ordered])
    # Both scales occur in serializers. Confirm every residue, including chain boundaries.
    if not any(np.allclose(trace * scale, b, atol=0.0051, rtol=0) for scale in (1., 100.)):
        raise Invalid("esm_native_plddt_token_mapping_mismatch")
    return {"tokens": [{"token_index": i, "chain_id": c, "residue_id": r} for i, (c, r) in enumerate(expected_ids)],
            "source_pae_sha256": specs["pae"]["sha256"], "model_sha256": specs["model"]["sha256"],
            "evidence": "esm_queue_ProteinInput_order_verified_with_native_cif_confidence"}


def verified_sources(root, files, params, expected):
    prior = source_stamps(root, set(files.values()))
    if any(s[0] > params["max_file_bytes"] for s in prior.values()):
        raise Invalid("source_file_too_large")
    checksums = {path: sha(checked_path(root, path)) for path in prior}
    specs = {role: {"path": name, "sha256": checksums[name]} for role, name in files.items()}
    if any(specs.get(role, {}).get("sha256") != checksum for role, checksum in (expected or {}).items()):
        raise Invalid("sealed_source_changed")
    return specs, prior


def native_input(root, engine, files, params, specs, *, confidence=True, chain_evidence=None):
    paths = {role: checked_path(root, name) for role, name in files.items()}
    cif_data = None
    if confidence and engine == "boltz2" and "token_map" not in paths and "pae" in paths:
        from Bio.PDB.MMCIF2Dict import MMCIF2Dict
        cif_data = MMCIF2Dict(str(paths["model"]))
    records, natoms = structure(paths["model"], cif_data=cif_data, pdb_attributes=not confidence)
    if chain_evidence is not None:
        chain_evidence.update(chain_hashes(records))
    if not confidence or len({r["chain_id"] for r in records}) < 2:
        return records, None
    mapping = None
    if "token_map" not in paths and "pae" in paths:
        if engine == "boltz2":
            from .native_boltz_map import token_map
            mapping = token_map(paths["model"], paths["pae"], specs, params, cif_data=cif_data)
        elif engine == "esmfull" and files["pae"].endswith(".npz"):
            mapping = esm_queue_map(root, files, records, specs, params)
    return records, native_arrays(engine, paths, records, natoms, specs, params, token_mapping=mapping)


def evaluate(root, engine, files, params, *, expected=None, role_profiles=None):
    specs, prior = verified_sources(root, files, params, expected)
    hashes, scores, reason, side = {}, {}, None, None
    try:
        records, arrays = native_input(root, engine, files, params, specs, chain_evidence=hashes)
        if len(hashes) < 2:
            raise Invalid("single_protein_chain")
        pae, ca, _, reason = arrays
        scores = chain_scores(pae, records, ca, engine=engine)
        if role_profiles:
            from .io import digest
            side = role_profiles.get(digest(hashes))
    except (Invalid, OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
        reason = str(exc) if isinstance(exc, Invalid) else "native_adapter_" + type(exc).__name__
    if source_stamps(root, set(files.values())) != prior:
        raise Invalid("source_changed_during_calculation")
    record = projection(engine, specs["model"]["sha256"], hashes, scores, reason, side,
                        specs.get("score", {}).get("sha256"), files.get("score"))
    record["inputs"] = sorted(prior)
    record["input_hashes"] = {role: value["sha256"] for role, value in specs.items()}
    return record, prior


def calculate_one(root, engine, files, params, *, expected=None, role_profiles=None):
    record, prior = evaluate(root, engine, files, params, expected=expected, role_profiles=role_profiles)
    store(root, files["model"], prior, record)
    return record
