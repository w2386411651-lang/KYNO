"""ElofssonLab pDockQ2, scored separately for each protein chain versus the rest."""
import math

import numpy as np

def fitted_score(mean_plddt, mean_pae_term):
    x = mean_plddt * mean_pae_term
    return 1.31034849 / (1 + math.exp(-0.0747157696 * (x - 84.7326239))) + 0.00501886443


def chain_scores(pae, records, ca_plddt, *, engine):
    """Inputs already share the verified native protein-residue order."""
    chains = {}
    for index, residue in enumerate(records):
        chains.setdefault(residue["chain_id"], []).append(index)
    if len(chains) < 2 or ca_plddt is None:
        return {}
    confidence_source = "native_ca_plddt"
    if engine == "boltz2":
        # The reference implementation reads the serialized Cα B factor. Boltz
        # writes that same native confidence to CIF with fewer decimal places.
        values = np.asarray([r.get("ca_bfactor", np.nan) for r in records])
        if np.all((0 <= values) & (values <= 100)) and np.allclose(values, ca_plddt, rtol=0, atol=.0051):
            ca_plddt = values
            confidence_source = "cif_ca_bfactor_verified_by_native_plddt"
    coordinates = np.asarray([r["atoms"]["CA"][1] for r in records], dtype=float)
    totals = {chain: [0, 0., 0.] for chain in chains}
    groups = [(name, np.asarray(items)) for name, items in chains.items()]
    for index, (left, xs) in enumerate(groups):
        for right, ys in groups[index + 1:]:
            # Bound temporary coordinate arrays, even for a very long protomer.
            for offset in range(0, len(xs), 128):
                part = xs[offset:offset + 128]
                delta = coordinates[part, None, :] - coordinates[ys]
                i, j = np.nonzero(np.einsum("ijk,ijk->ij", delta, delta) <= 64.)
                if not len(i):
                    continue
                a, b = part[i], ys[j]
                for chain, src, dst in ((left, a, b), (right, b, a)):
                    stats = totals[chain]
                    stats[0] += len(src)
                    stats[1] += float(np.sum(ca_plddt[src], dtype=float))
                    stats[2] += float(np.sum(1 / (1 + (pae[src, dst] / 10.) ** 2), dtype=float))
    result = {}
    for chain, (count, sum_plddt, sum_pae) in totals.items():
        mean_plddt = sum_plddt / count if count else 0.
        mean_pae = sum_pae / count if count else 0.
        result[chain] = {"value": fitted_score(mean_plddt, mean_pae), "contacts": count,
                         "plddt_source": confidence_source}
    return result
