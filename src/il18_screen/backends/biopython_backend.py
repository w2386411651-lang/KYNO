from __future__ import annotations

# mypy: disable-error-code="no-untyped-call"
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from Bio import Align
from Bio.PDB.MMCIFParser import MMCIFParser
from Bio.PDB.NeighborSearch import NeighborSearch
from Bio.PDB.PDBParser import PDBParser
from Bio.PDB.Polypeptide import is_aa
from Bio.PDB.Superimposer import Superimposer

from .gemmi_backend import ResidueRef


@dataclass(frozen=True)
class SequenceMapping:
    identity: float
    coverage: float
    pairs: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class BiopythonContactResult:
    left_residues: frozenset[tuple[int, str]]
    right_residues: frozenset[tuple[int, str]]
    atom_pair_count: int


class BiopythonValidationBackend:
    """Sequence mapping and independent, small-scale structural validation."""

    name = "BiopythonValidationBackend"

    @staticmethod
    def align_sequences(target: str, observed: str) -> SequenceMapping:
        if not target or not observed:
            return SequenceMapping(0.0, 0.0, ())
        aligner = Align.PairwiseAligner(mode="local")
        aligner.match_score = 2.0
        aligner.mismatch_score = -1.0
        aligner.open_gap_score = -2.0
        aligner.extend_gap_score = -0.5
        alignments = aligner.align(target, observed)
        if len(alignments) == 0:
            return SequenceMapping(0.0, 0.0, ())
        alignment = alignments[0]
        pairs: list[tuple[int, int]] = []
        for target_block, observed_block in zip(
            alignment.aligned[0], alignment.aligned[1], strict=True
        ):
            target_start, target_end = (int(value) for value in target_block)
            observed_start, observed_end = (int(value) for value in observed_block)
            block_length = min(target_end - target_start, observed_end - observed_start)
            pairs.extend(
                (target_start + offset, observed_start + offset) for offset in range(block_length)
            )
        matches = sum(target[left] == observed[right] for left, right in pairs)
        identity = matches / len(pairs) if pairs else 0.0
        coverage = len({left for left, _right in pairs}) / len(target)
        return SequenceMapping(identity, coverage, tuple(pairs))

    @staticmethod
    def _read(path: Path) -> Any:
        if path.suffix.lower() in {".cif", ".mmcif"}:
            return MMCIFParser(QUIET=True, auth_chains=True, auth_residues=True).get_structure(
                path.stem, str(path)
            )
        return PDBParser(QUIET=True).get_structure(path.stem, str(path))

    @staticmethod
    def _atom_lookup(structure: Any, model_index: int = 0) -> dict[tuple[str, int, str], Any]:
        lookup: dict[tuple[str, int, str], Any] = {}
        model = list(structure.get_models())[model_index]
        for chain in model:
            for residue in chain:
                if not is_aa(residue, standard=False) or "CA" not in residue:
                    continue
                _hetero, number, insertion = residue.id
                lookup[(chain.id, int(number), str(insertion).strip())] = residue["CA"]
        return lookup

    @classmethod
    def validate_superposition(
        cls,
        reference_path: Path,
        mobile_path: Path,
        residue_pairs: Iterable[tuple[ResidueRef, ResidueRef]],
    ) -> tuple[float, int]:
        reference_lookup = cls._atom_lookup(cls._read(reference_path))
        mobile_lookup = cls._atom_lookup(cls._read(mobile_path))
        fixed: list[Any] = []
        moving: list[Any] = []
        for reference_ref, mobile_ref in residue_pairs:
            reference_atom = reference_lookup.get(
                (
                    reference_ref.auth_chain,
                    reference_ref.auth_number,
                    reference_ref.insertion_code,
                )
            )
            mobile_atom = mobile_lookup.get(
                (mobile_ref.auth_chain, mobile_ref.auth_number, mobile_ref.insertion_code)
            )
            if reference_atom is not None and mobile_atom is not None:
                fixed.append(reference_atom)
                moving.append(mobile_atom)
        if len(fixed) < 3:
            raise ValueError("Biopython found fewer than three matched C-alpha atoms")
        superimposer = Superimposer()
        superimposer.set_atoms(fixed, moving)
        if superimposer.rms is None:
            raise ValueError("Biopython superposition did not produce an RMSD")
        return float(superimposer.rms), len(fixed)

    @classmethod
    def validate_contacts(
        cls,
        path: Path,
        left_chain: str,
        right_chain: str,
        cutoff: float,
    ) -> BiopythonContactResult:
        structure = cls._read(path)
        model = list(structure.get_models())[0]
        atoms = [
            atom
            for atom in model.get_atoms()
            if atom.element != "H"
            and (atom.occupancy is None or atom.occupancy > 0)
            and is_aa(atom.get_parent(), standard=False)
        ]
        search = NeighborSearch(atoms)
        left_residues: set[tuple[int, str]] = set()
        right_residues: set[tuple[int, str]] = set()
        atom_pair_count = 0
        for atom_a, atom_b in search.search_all(cutoff, level="A"):
            residue_a, residue_b = atom_a.get_parent(), atom_b.get_parent()
            chain_a, chain_b = residue_a.get_parent().id, residue_b.get_parent().id
            if {chain_a, chain_b} != {left_chain, right_chain}:
                continue
            if chain_a == left_chain:
                left, right = residue_a, residue_b
            else:
                left, right = residue_b, residue_a
            left_residues.add((int(left.id[1]), str(left.id[2]).strip()))
            right_residues.add((int(right.id[1]), str(right.id[2]).strip()))
            atom_pair_count += 1
        return BiopythonContactResult(
            frozenset(left_residues), frozenset(right_residues), atom_pair_count
        )
