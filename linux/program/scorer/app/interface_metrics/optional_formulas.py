"""Protein chain-pair scores for explicitly identified candidate and target groups."""
from itertools import product

import numpy as np
from Bio.PDB.kdtrees import KDTree

from .adapters import chain_hashes
from .io import Invalid
from .metrics import directional


from .metric_registry import OPTIONAL_METHODS as METHODS

ANTIBODY = {"antibody_heavy", "antibody_light", "heavy", "light", "vhh", "heavy_chain", "light_chain"}
TARGET = {"target", "antigen", "receptor"}


def chain_groups(records, assignment, *, antibody=False):
    hashes = chain_hashes(records)
    if not assignment or {k: v["sha"] for k, v in assignment.items()} != hashes:
        raise Invalid("chain_binding_mismatch")
    allowed = ANTIBODY if antibody else ANTIBODY | {"candidate"}
    left = sorted(k for k, v in assignment.items() if v["role"] in allowed)
    right = sorted(k for k, v in assignment.items() if v["role"] in TARGET)
    if not left or not right or len(left) + len(right) != len(hashes):
        raise Invalid("chain_roles_unknown")
    return left, right


def clis(p, q, left, right):
    def coords(chain):
        try:
            return np.asarray([r["atoms"]["CA" if r["comp"] == "GLY" else "CB"][1] for r in chain])
        except KeyError:
            raise Invalid("nonglycine_CB_missing") from None
    a, b = coords(left), coords(right)
    contacts = np.linalg.norm(a[:, None] - b, axis=2) <= 8.
    def mean(block, mask):
        active = mask & (block <= 12.)
        return float((1. - block[active] / 12.).mean()) if active.any() else 0.
    return (mean(p, contacts) + mean(q, contacts.T)) / 2.


def _heavy_atoms(chain):
    return np.asarray([xyz for r in chain for name, (_, xyz) in r["atoms"].items()
                       if not name.lstrip("0123456789").upper().startswith(("H", "D"))], dtype=float)


def _frame(r):
    if "frame_valid" in r:
        return r["frame_valid"]
    atoms = r["atoms"]
    if not {"N", "CA", "C"} <= atoms.keys():
        return False
    n, ca, c = (atoms[k][1] for k in ("N", "CA", "C"))
    return bool(np.linalg.norm(np.cross(ca - n, c - n)) > 1.e-4)


def _ipsae2_direction(block, aligned, minimum_d0):
    block = block[np.asarray([_frame(r) for r in aligned], dtype=bool)]
    if not len(block):
        return None
    mask = block <= 10.
    count = mask.sum(axis=1)
    d0 = np.maximum(minimum_d0, 1.24 * np.cbrt(np.maximum(count, 1) - 15.) - 1.8)
    total = np.where(mask, 1. / (1. + (block / d0[:, None]) ** 2), 0.).sum(axis=1)
    return float(np.max(total / np.maximum(1, count)))


def pair_score(metric, pae, records, assignment):
    candidate, target = chain_groups(records, assignment)
    indices = {c: [i for i, r in enumerate(records) if r["chain_id"] == c] for c in candidate + target}
    values = []
    for a, b in product(candidate, target):
        i, j = indices[a], indices[b]
        left, right = [records[k] for k in i], [records[k] for k in j]
        p, q = pae[np.ix_(i, j)], pae[np.ix_(j, i)]
        if metric == "clis":
            value = clis(p, q, left, right)
        elif metric == "ipsae":
            value = max(directional(p, 10.)["value"], directional(q, 10.)["value"])
        elif metric in {"ipsae2", "ipsae2_current"}:
            tree = KDTree(_heavy_atoms(right))
            if not any(tree.search(xyz, 5.) for xyz in _heavy_atoms(left)):
                continue
            minimum_d0 = 2. if metric == "ipsae2_current" else 1.
            directions = [_ipsae2_direction(p, left, minimum_d0), _ipsae2_direction(q, right, minimum_d0)]
            value = max((v for v in directions if v is not None), default=None)
            if value is None:
                continue
        else:
            raise Invalid("unknown_score_metric")
        values.append((value, a, b))
    if not values:
        raise Invalid("no_eligible_contact_pair_or_frame")
    value, a, b = max(values, key=lambda item: item[0])
    return dict(value=value, pair=[a, b], pairs_scored=len(values))
