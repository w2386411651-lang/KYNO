"""Explicit native formats. File names never determine chain identity or pairing."""
from collections import OrderedDict
import hashlib
import zipfile
import numpy as np
from Bio.PDB.MMCIF2Dict import MMCIF2Dict
from .io import Invalid, read_json

AMINO = dict(zip(
    "ALA CYS ASP GLU PHE GLY HIS ILE LYS LEU MET ASN PRO GLN ARG SER THR VAL TRP TYR".split(),
    "ACDEFGHIKLMNPQRSTVWY"))
ENGINES = {"af3", "boltz2", "esmfull", "openfold3", "protenix"}


def metric(value=None, *, origin="derived", unit="dimensionless", source=None, reason=None):
    return {"value": value, "origin": origin, "unit": unit, "source": source, "reason": reason}


def chain_hashes(records):
    sequences = {}
    for r in records:
        sequences.setdefault(r["chain_id"], []).append((r["residue_id"], AMINO[r["comp"]]))
    return {chain: hashlib.sha256("".join(aa for _, aa in sorted(seq)).encode()).hexdigest()
            for chain, seq in sequences.items()}


def structure(path, expected_sequences=None, *, cif_data=None, pdb_attributes=False):
    """Use label chain/residue IDs. No residue-number/chain-length guessing."""
    d = cif_data if cif_data is not None else MMCIF2Dict(str(path))
    fields = ["label_asym_id", "label_seq_id", "label_comp_id", "label_atom_id",
              "Cartn_x", "Cartn_y", "Cartn_z"]
    try:
        columns = [d["_atom_site." + k] for k in fields]
        n = len(columns[0])
        if not n or any(len(x) != n for x in columns):
            raise Invalid("cif_atom_table_mismatch")
        if len(set(d.get("_atom_site.pdbx_PDB_model_num", ["1"]))) != 1:
            raise Invalid("multiple_structure_models")
        residues = OrderedDict()
        for i, (chain, rid, comp, name, x, y, z) in enumerate(zip(*columns)):
            if rid in (".", "?") or comp not in AMINO:
                continue  # Ligands, ions and nucleic acids are never protein tokens.
            key = (chain, int(rid))
            rec = residues.setdefault(key, {"chain_id": chain, "residue_id": int(rid),
                                            "comp": comp, "atoms": {}})
            if rec["comp"] != comp or name in rec["atoms"]:
                raise Invalid("ambiguous_residue_or_altloc")
            xyz = np.array([float(x), float(y), float(z)])
            if not np.isfinite(xyz).all():
                raise Invalid("nonfinite_coordinates")
            rec["atoms"][name] = (i, xyz)
            if pdb_attributes:
                values = {}
                for column in ("type_symbol", "occupancy", "B_iso_or_equiv"):
                    field = d.get("_atom_site." + column)
                    if field is not None and len(field) == n and field[i] not in (".", "?"):
                        values[column] = field[i]
                rec.setdefault("pdb_attributes", {})[name] = values
        records = list(residues.values())
        for r in records:
            if "CA" not in r["atoms"]:
                raise Invalid("protein_CA_missing")
            b_factors = d.get("_atom_site.B_iso_or_equiv")
            if b_factors is not None and len(b_factors) == n:
                try:
                    r["ca_bfactor"] = float(b_factors[r["atoms"]["CA"][0]])
                except (ValueError, TypeError):
                    pass
        if not records or expected_sequences is not None and chain_hashes(records) != expected_sequences:
            raise Invalid("protein_chain_sequence_sha256_mismatch")
        return records, n
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("invalid_cif_protein_mapping") from None


def array(value, shape=None):
    try:
        a = np.asarray(value, dtype=float)
    except (ValueError, TypeError):
        raise Invalid("invalid_numeric_array") from None
    if (shape is not None and a.shape != shape) or not a.size or not np.isfinite(a).all():
        raise Invalid("array_shape_or_finite_check_failed")
    return a


def npz(path, key, max_bytes):
    # Check expanded ZIP sizes before numpy allocates a compressed payload.
    with zipfile.ZipFile(path) as archive:
        if sum(i.file_size for i in archive.infolist()) > max_bytes:
            raise Invalid("expanded_array_too_large")
    with np.load(path, allow_pickle=False) as f:
        if key not in f:
            raise Invalid("native_array_key_missing")
        return array(f[key])


def native_scores(engine, score_path, missing_reason=None):
    if engine not in ENGINES:
        raise Invalid("unsupported_engine")
    # Keep confidence_score and ranking_score distinct. No cross-engine substitutes.
    allowed = {
        "af3": {"iptm", "ptm", "ranking_score", "has_clash", "fraction_disordered"},
        "boltz2": {"iptm", "ptm", "confidence_score", "complex_plddt", "complex_iplddt", "complex_pde", "complex_ipde"},
        "esmfull": {"iptm", "ptm", "plddt", "gpde"},
        "openfold3": {"iptm", "ptm"},
        "protenix": {"iptm", "ptm", "ranking_score", "plddt", "has_clash", "gpde", "protein_iptm", "ligand_iptm"},
    }
    fields = sorted(set.union(*allowed.values()))
    values = read_json(score_path) if score_path else {}
    if not isinstance(values, dict):
        raise Invalid("invalid_native_score_object")
    out = {}
    for field in fields:
        unit = "angstrom" if field in {"complex_pde", "complex_ipde", "gpde"} else "dimensionless"
        if "plddt" in field:
            unit = "0_to_1" if engine in {"boltz2", "esmfull"} else "0_to_100"
        if field == "has_clash":
            unit = "boolean"
        reason = None
        value = values.get(field)
        if field not in allowed[engine]:
            reason = "engine_does_not_output_field"
        elif score_path is None:
            reason = missing_reason or "native_score_file_not_provided"
        elif value is None:
            reason = "native_field_absent"
        elif field == "has_clash" and type(value) is not bool:
            reason = "invalid_native_boolean"
        elif field != "has_clash" and (type(value) not in (int, float) or not np.isfinite(value)):
            reason = "invalid_native_numeric_value"
        elif field in {"iptm", "ptm", "confidence_score", "fraction_disordered", "protein_iptm", "ligand_iptm"} and not 0 <= value <= 1:
            reason = "native_score_out_of_range"
        elif "plddt" in field and not 0 <= value <= (1 if unit == "0_to_1" else 100):
            reason = "native_score_out_of_range"
        elif unit == "angstrom" and value < 0:
            reason = "native_error_negative"
        out[field] = metric(None if reason else value, origin="native", unit=unit,
                            source=f"{engine}:{field}", reason=reason)
    return out


def native_arrays(engine, paths, records, natoms, specs, params, *, token_mapping=None):
    """Return protein-only PAE and optional CA/CB pLDDT (0..100)."""
    raw = {}
    if "pae" not in paths:
        raise Invalid("pae_file_not_provided")
    if engine == "boltz2":
        pae = npz(paths["pae"], "pae", params["max_file_bytes"])
    elif engine in {"af3", "protenix", "openfold3"}:
        raw = read_json(paths["pae"], params["max_file_bytes"])
        pae = array(raw.get("token_pair_pae" if engine == "protenix" else "pae"))
    elif engine == "esmfull" and paths["pae"].suffix == ".npz":
        pae = npz(paths["pae"], "pae", params["max_file_bytes"])
        raw["plddt"] = npz(paths["pae"], "plddt", params["max_file_bytes"])
    elif engine == "esmfull":
        import torch
        torch.set_num_threads(1)
        if torch.cuda.is_initialized():
            raise Invalid("gpu_was_initialized")
        raw = torch.load(paths["pae"], map_location="cpu", weights_only=True)
        if not isinstance(raw, dict) or "pae" not in raw:
            raise Invalid("esm_pae_tensor_missing")
        pae = array(raw["pae"].float().numpy())
    else:
        raise Invalid("unsupported_engine")
    if pae.ndim != 2 or pae.shape[0] != pae.shape[1] or np.min(pae) < 0:
        raise Invalid("pae_not_nonnegative_square")
    n = len(pae)
    if n > params["max_tokens"]:
        raise Invalid("pae_token_limit_exceeded")
    identities = [(r["chain_id"], r["residue_id"]) for r in records]
    if "token_map" in paths or token_mapping is not None:
        mapping = read_json(paths["token_map"]) if "token_map" in paths else token_mapping
        if (mapping.get("source_pae_sha256") != specs["pae"]["sha256"] or
                mapping.get("model_sha256") != specs["model"]["sha256"]):
            raise Invalid("token_map_source_sha256_mismatch")
        if not mapping.get("evidence"):
            raise Invalid("token_map_evidence_missing")
        tokens = mapping.get("tokens", [])
        try:
            keys = [(t["chain_id"], t["residue_id"]) for t in tokens]
            ids = [t["token_index"] for t in tokens]
            if any(type(t["residue_id"]) is not int or type(t["token_index"]) is not int for t in tokens):
                raise Invalid("token_map_indices_not_integers")
            if len(keys) != len(set(keys)) or set(keys) != set(identities):
                raise Invalid("token_map_protein_identity_mismatch")
            index = dict(zip(keys, ids))
            indices = [index[k] for k in identities]
        except (KeyError, TypeError):
            raise Invalid("invalid_token_map") from None
    elif engine in {"af3", "openfold3"}:
        try:
            keys = list(zip(raw["token_chain_ids"], raw["token_res_ids"], strict=True))
            from collections import Counter
            counts = Counter(keys)
            if len(keys) != n or any(counts[k] != 1 for k in identities):
                raise Invalid(engine + "_native_token_identity_ambiguous")
            index = {key: i for i, key in enumerate(keys)}
            indices = [index[k] for k in identities]
        except Invalid:
            raise
        except (KeyError, TypeError, ValueError):
            raise Invalid(engine + "_native_token_mapping_missing") from None
    elif engine == "protenix":
        try:
            a2t = raw["atom_to_token_idx"]
            asym = raw["token_asym_id"]
            if len(a2t) != natoms or len(asym) != n or any(type(x) is not int for x in a2t):
                raise Invalid("protenix_native_mapping_shape_mismatch")
            indices = [a2t[r["atoms"]["CA"][0]] for r in records]
            bychain = {}
            for r, i in zip(records, indices):
                if not 0 <= i < n:
                    raise Invalid("token_index_out_of_range")
                bychain.setdefault(r["chain_id"], set()).add(asym[i])
            if any(len(v) != 1 for v in bychain.values()) or len({next(iter(v)) for v in bychain.values()}) != len(bychain):
                raise Invalid("protenix_chain_token_mismatch")
        except (KeyError, IndexError, TypeError):
            raise Invalid("protenix_native_token_mapping_missing") from None
    else:
        # Boltz NPZ and ESM tensors do not contain residue chain identifiers.
        raise Invalid("sha_bound_protein_token_map_required")
    if len(set(indices)) != len(indices) or any(type(i) is not int or i < 0 or i >= n for i in indices):
        raise Invalid("invalid_or_duplicate_token_indices")
    for name in ("token_has_frame", "frame_mask"):
        if name in raw:
            frames = np.asarray(raw[name])
            if frames.shape == (n,) and np.isin(frames, [0, 1]).all():
                for record, index in zip(records, indices):
                    record["frame_valid"] = bool(frames[index])
                break
    plddt_reason = None
    ca = cb = None
    try:
        if engine == "openfold3":
            ca = array(raw.get("token_ca_plddt"), (n,))[indices]
            cb = array(raw.get("token_cb_plddt"), (n,))[indices]
        elif engine in {"af3", "protenix"}:
            pl = array(raw.get("atom_plddts" if engine == "af3" else "atom_plddt"), (natoms,))
            if engine == "protenix":
                if np.min(pl) < 0 or np.max(pl) > 1:
                    raise Invalid("protenix_atom_plddt_not_0_to_1")
                pl = pl * 100
            ca = pl[[r["atoms"]["CA"][0] for r in records]]
            cb = pl[[r["atoms"].get("CB", r["atoms"]["CA"])[0] for r in records]]
        else:
            if engine == "esmfull":
                if "plddt" not in raw:
                    raise Invalid("esm_plddt_tensor_missing")
                value = raw["plddt"]
                pl = array(value if isinstance(value, np.ndarray) else value.float().numpy(), (n,))
            else:
                if "plddt" not in paths:
                    raise Invalid("plddt_file_not_provided")
                pl = npz(paths["plddt"], "plddt", params["max_file_bytes"])
                if pl.shape != (n,):
                    raise Invalid("plddt_token_shape_mismatch")
            # Engine versions covered by this schema output token pLDDT on 0..1.
            if np.min(pl) < 0 or np.max(pl) > 1:
                raise Invalid("native_token_plddt_not_0_to_1")
            ca = cb = pl[indices] * 100
        if np.min(ca) < 0 or np.max(ca) > 100 or np.min(cb) < 0 or np.max(cb) > 100:
            raise Invalid("atom_plddt_not_0_to_100")
    except (Invalid, KeyError, TypeError, AttributeError) as exc:
        ca = cb = None
        plddt_reason = str(exc) if isinstance(exc, Invalid) else "native_plddt_key_or_tensor_type_invalid"
    return pae[np.ix_(indices, indices)], ca, cb, plddt_reason
