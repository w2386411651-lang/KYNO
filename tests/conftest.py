from __future__ import annotations

from pathlib import Path

import gemmi
import pytest

from il18_screen.backends.gemmi_backend import GemmiBackend


def _generic_three_chain_complex() -> gemmi.Structure:
    """Build a tiny public, deterministic protein complex for structure tests."""

    structure = gemmi.Structure()
    structure.name = "generic_three_chain_complex"
    structure.cell = gemmi.UnitCell(80, 80, 80, 90, 90, 90)
    structure.spacegroup_hm = "P 1"
    model = gemmi.Model(1)
    chain_specs = (
        ("A", "partner_a", 0.0, ("ALA", "GLY", "SER")),
        ("B", "target_b", 3.2, ("VAL", "THR", "LEU")),
        ("C", "partner_c", 6.4, ("ALA", "GLY", "SER")),
    )
    atom_specs = (
        ("N", "N", -1.15),
        ("CA", "C", 0.0),
        ("C", "C", 1.20),
        ("O", "O", 1.85),
    )
    for chain_name, label_chain, x_offset, residue_names in chain_specs:
        chain = gemmi.Chain(chain_name)
        for index, residue_name in enumerate(residue_names, 1):
            residue = gemmi.Residue()
            residue.name = residue_name
            residue.seqid = gemmi.SeqId(100 + index, " ")
            residue.label_seq = index
            residue.subchain = label_chain
            for atom_name, element, atom_offset in atom_specs:
                atom = gemmi.Atom()
                atom.name = atom_name
                atom.element = gemmi.Element(element)
                atom.occ = 1.0
                atom.b_iso = 20.0
                atom.pos = gemmi.Position(
                    x_offset + atom_offset,
                    float(index - 1) * 3.8,
                    0.0,
                )
                residue.add_atom(atom)
            chain.add_residue(residue)
        model.add_chain(chain)
    structure.add_model(model)
    return structure


@pytest.fixture
def generic_complex_structure() -> gemmi.Structure:
    return _generic_three_chain_complex()


@pytest.fixture
def generic_complex_pdb(
    tmp_path: Path,
    generic_complex_structure: gemmi.Structure,
) -> Path:
    path = tmp_path / "generic_three_chain_complex.pdb"
    GemmiBackend.write(generic_complex_structure, path)
    return path


@pytest.fixture
def generic_complex_cif(
    tmp_path: Path,
    generic_complex_structure: gemmi.Structure,
) -> Path:
    path = tmp_path / "generic_three_chain_complex.cif"
    GemmiBackend.write(generic_complex_structure, path)
    return path
