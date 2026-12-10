"""Boltz native CIF serializer: one standard protein residue or one ligand atom per token.

    This is the same mapping checked against the frozen CD7 Boltz native samples.
    Reject unsupported polymer chemistry, order changes and dimension mismatches.
"""
from collections import OrderedDict
from Bio.PDB.MMCIF2Dict import MMCIF2Dict
from .adapters import AMINO, npz
from .io import Invalid


def token_map(model, pae, specs, params, *, cif_data=None):
    d = cif_data if cif_data is not None else MMCIF2Dict(str(model))
    residues = OrderedDict()
    comp_types = dict(zip(d.get('_chem_comp.id', []), d.get('_chem_comp.type', [])))
    for chain, rid, comp, atom in zip(*(d['_atom_site.' + k] for k in
                                       ('label_asym_id', 'label_seq_id', 'label_comp_id', 'label_atom_id')), strict=True):
        residues.setdefault((chain, rid, comp), []).append(atom)
    tokens, count = [], 0
    for (chain, rid, comp), atoms in residues.items():
        nonpoly = comp_types.get(comp, '').lower() == 'non-polymer'
        if rid not in {'.', '?'} and not nonpoly:
            if comp not in AMINO or atoms.count('CA') != 1:
                raise Invalid('boltz_nonstandard_polymer_requires_token_map')
            tokens.append({'chain_id': chain, 'residue_id': int(rid), 'token_index': count})
            count += 1
        else:
            count += len(atoms)
    matrix = npz(pae, 'pae', params['max_file_bytes'])
    if matrix.shape != (count, count):
        raise Invalid('boltz_native_token_count_mismatch')
    return {'source_pae_sha256': specs['pae']['sha256'], 'model_sha256': specs['model']['sha256'],
            'evidence': {'adapter': 'boltz_native_cif_standard_polymer_atom_tokens_v1'}, 'tokens': tokens}
