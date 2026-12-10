"""Dunbrack IPSAE v4 equations (MIT; see vendor/ipsae/ipsae.py).

This project adapter is not an official ESM/Protenix adapter. All PAE directions
remain native. No experimental binding probability or affinity is inferred.
"""
from itertools import combinations
import math
import numpy as np
from .adapters import metric
from .io import Invalid


def directional(pae, cutoff):
    a = np.asarray(pae, dtype=float)
    if a.ndim != 2 or not a.size or not np.isfinite(a).all() or np.min(a) < 0:
        raise Invalid("invalid_directional_pae")
    if not math.isfinite(cutoff) or cutoff <= 0:
        raise Invalid("invalid_pae_cutoff")
    valid = a < cutoff
    n = valid.sum(axis=1)
    d0 = np.maximum(1., 1.24 * np.cbrt(np.maximum(26, n) - 15) - 1.8)
    scores = np.divide(((1 / (1 + (a / d0[:, None]) ** 2)) * valid).sum(axis=1),
                       n, out=np.zeros(len(n)), where=n > 0)
    row = int(np.argmax(scores))
    return {"value": float(scores[row]), "align_row": row,
            "effective_residues": int(n[row]), "d0_A": float(d0[row])}


def pair(p, q, left, right, ca1, ca2, cb1, cb2, params, plddt_reason):
    out = {}
    for cut in params["pae_cutoffs_A"]:
        f, r = directional(p, cut), directional(q, cut)
        f["align_residue_id"] = left[f.pop("align_row")]["residue_id"]
        r["align_residue_id"] = right[r.pop("align_row")]["residue_id"]
        prefix = f"ipsae_{cut:g}A"
        out[prefix] = metric(max(f["value"], r["value"]), source="Dunbrack_v4_d0res_directional_max")
        for name, value in (("forward", f), ("reverse", r)):
            out[f"{prefix}_{name}"] = {**metric(value.pop("value"), source="Dunbrack_v4_d0res"), **value}
    lis_cut = params["lis_cutoff_A"]
    lis = lambda a: float(np.mean(1 - a[a < lis_cut] / lis_cut)) if (a < lis_cut).any() else 0.
    out["lis"] = metric((lis(p) + lis(q)) / 2, source="LIS_directional_mean")
    out["low_pae_fraction_10A"] = metric(float(((p < 10).sum() + (q < 10).sum()) / (p.size + q.size)))
    geom_fields = {"cb_contact_pairs_8A": "count", "contact_pae_median_A": "angstrom",
                   "interface_ca_plddt": "0_to_100", "interface_cb_plddt": "0_to_100",
                   "pdockq": "dimensionless", "pdockq2_forward": "dimensionless",
                   "pdockq2_reverse": "dimensionless", "pdockq2_max": "dimensionless",
                   "pdockq2_min": "dimensionless"}
    try:
        def coords(rr):
            return np.array([r["atoms"]["CA" if r["comp"] == "GLY" else "CB"][1] for r in rr])
        xyz1, xyz2 = coords(left), coords(right)
    except KeyError:
        out.update({k: metric(unit=u, reason="nonglycine_CB_missing") for k, u in geom_fields.items()})
        return out
    distances = np.linalg.norm(xyz1[:, None] - xyz2[None, :], axis=2)
    contacts = distances <= params["contact_cutoff_A"]
    n = int(contacts.sum())
    out["cb_contact_pairs_8A"] = metric(n, unit="count", source="CB_CB_Gly_CA_distance_le_8A")
    out["contact_pae_median_A"] = metric(float(np.median(np.r_[p[contacts], q[contacts.T]])) if n else None,
                                         unit="angstrom", reason=None if n else "no_8A_contacts")
    if ca1 is None:
        out.update({k: metric(unit=u, reason=plddt_reason) for k, u in geom_fields.items() if k not in out})
        return out
    for name, v1, v2 in (("ca", ca1, ca2), ("cb", cb1, cb2)):
        out[f"interface_{name}_plddt"] = metric(float(np.r_[v1[contacts.any(1)], v2[contacts.any(0)]].mean()) if n else None,
                                                  unit="0_to_100", reason=None if n else "no_8A_contacts")
    if not n:
        for name in ("pdockq", "pdockq2_forward", "pdockq2_reverse", "pdockq2_max", "pdockq2_min"):
            out[name] = metric(0., source="Dunbrack_v4_no_contacts")
        return out
    meanpl = out["interface_cb_plddt"]["value"]
    out["pdockq"] = metric(.724 / (1 + math.exp(-.052 * (meanpl * math.log10(n) - 152.611))) + .018,
                            source="Dunbrack_v4_pDockQ")
    values = []
    for name, a, mask in (("forward", p, contacts), ("reverse", q, contacts.T)):
        x = meanpl * float(np.mean(1 / (1 + (a[mask] / 10) ** 2)))
        val = 1.31 / (1 + math.exp(-.075 * (x - 84.733))) + .005
        values.append(val)
        out[f"pdockq2_{name}"] = metric(val, source="Dunbrack_v4_pDockQ2")
    out["pdockq2_max"] = metric(max(values), source="Dunbrack_v4_symmetric_max")
    out["pdockq2_min"] = metric(min(values), source="project_conservative_directional_min")
    return out


def calculate(pae, records, ca, cb, candidate_chains, target_chains, params, plddt_reason=None):
    chains = sorted({r["chain_id"] for r in records})
    candidates, targets = set(candidate_chains), set(target_chains)
    if (not candidates or not targets or candidates & targets or
            not candidates | targets <= set(chains) or
            len(candidates) != len(candidate_chains) or len(targets) != len(target_chains)):
        raise Invalid("invalid_candidate_target_chain_assignment")
    out = []
    for left, right in combinations(chains, 2):
        ix = [i for i, r in enumerate(records) if r["chain_id"] == left]
        iy = [i for i, r in enumerate(records) if r["chain_id"] == right]
        cross = (left in candidates and right in targets) or (right in candidates and left in targets)
        values = pair(pae[np.ix_(ix, iy)], pae[np.ix_(iy, ix)], [records[i] for i in ix], [records[i] for i in iy],
                      None if ca is None else ca[ix], None if ca is None else ca[iy],
                      None if cb is None else cb[ix], None if cb is None else cb[iy], params, plddt_reason)
        out.append({"chain_1": left, "chain_2": right, "candidate_target_pair": cross,
                    "forward_direction": f"{left}_aligned_to_{right}_scored", "metrics": values})
    return {"pairs": out, "protein_mean_ca_plddt": metric(float(ca.mean()) if ca is not None else None,
            unit="0_to_100", reason=plddt_reason if ca is None else None),
            "assembly_score": metric(reason="pair_scores_are_not_an_assembly_score")}
