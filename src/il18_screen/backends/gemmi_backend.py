from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import gemmi


@dataclass(frozen=True, order=True)
class ResidueRef:
    auth_chain: str
    label_chain: str
    auth_number: int
    insertion_code: str
    label_number: int | None
    residue_name: str
    amino_acid: str

    @property
    def auth_label(self) -> str:
        return f"{self.auth_chain}:{self.auth_number}{self.insertion_code}"


@dataclass(frozen=True)
class ChainRecord:
    auth_chain: str
    label_chain: str
    sequence: str
    residues: tuple[ResidueRef, ...]


@dataclass(frozen=True)
class GemmiContactResult:
    residue_pairs: tuple[tuple[ResidueRef, ResidueRef, float], ...]
    left_residues: frozenset[ResidueRef]
    right_residues: frozenset[ResidueRef]
    atom_pair_count: int
    minimum_distance: float | None


@dataclass(frozen=True)
class GemmiAtomContact:
    left_residue: ResidueRef
    right_residue: ResidueRef
    left_atom: str
    right_atom: str
    left_element: str
    right_element: str
    distance: float


@dataclass(frozen=True)
class SuperpositionResult:
    rmsd: float
    matched_atoms: int
    rotation: tuple[tuple[float, float, float], ...]
    translation: tuple[float, float, float]
    transform: gemmi.Transform


class GemmiBackend:
    """Primary structure engine for parsing, filtering, contacts and transforms."""

    name = "GemmiBackend"

    @staticmethod
    def read(path: Path) -> gemmi.Structure:
        if not path.exists():
            raise FileNotFoundError(f"Structure file not found: {path}")
        structure = gemmi.read_structure(str(path))
        if len(structure) == 0:
            raise ValueError(f"Structure has no models: {path.name}")
        return structure

    @staticmethod
    def _amino_acid(residue: gemmi.Residue) -> str:
        info = gemmi.find_tabulated_residue(residue.name)
        if not info.found() or not info.is_amino_acid():
            return "X"
        return info.one_letter_code.upper()

    @classmethod
    def residue_ref(cls, chain: gemmi.Chain, residue: gemmi.Residue) -> ResidueRef:
        auth_number = residue.seqid.num
        if auth_number is None:
            raise ValueError(f"Residue without author number in chain {chain.name}")
        return ResidueRef(
            auth_chain=chain.name,
            label_chain=residue.subchain or chain.name,
            auth_number=auth_number,
            insertion_code=residue.seqid.icode.strip(),
            label_number=residue.label_seq,
            residue_name=residue.name,
            amino_acid=cls._amino_acid(residue),
        )

    @classmethod
    def chain_records(cls, structure: gemmi.Structure, model_index: int = 0) -> list[ChainRecord]:
        if model_index < 0 or model_index >= len(structure):
            raise IndexError(f"Model index out of range: {model_index}")
        records: list[ChainRecord] = []
        for chain in structure[model_index]:
            residue_refs = tuple(
                cls.residue_ref(chain, residue)
                for residue in chain
                if cls._amino_acid(residue) != "X"
            )
            if residue_refs:
                records.append(
                    ChainRecord(
                        chain.name,
                        residue_refs[0].label_chain,
                        "".join(item.amino_acid for item in residue_refs),
                        residue_refs,
                    )
                )
        return records

    @classmethod
    def analysis_copy(
        cls,
        structure: gemmi.Structure,
        *,
        model_index: int = 0,
        chains: set[str] | None = None,
        minimum_occupancy: float = 0.0,
    ) -> gemmi.Structure:
        """Create a protein-only, heavy-atom copy; never mutate the source structure."""
        result = gemmi.Structure()
        result.name = structure.name
        # Contact analysis targets the supplied biological complex, not crystal packing mates.
        result.cell = gemmi.UnitCell(1000, 1000, 1000, 90, 90, 90)
        result.spacegroup_hm = "P 1"
        model = gemmi.Model(1)
        for source_chain in structure[model_index]:
            if chains is not None and source_chain.name not in chains:
                continue
            target_chain = gemmi.Chain(source_chain.name)
            for source_residue in source_chain:
                if cls._amino_acid(source_residue) == "X":
                    continue
                target_residue = source_residue.clone()
                best_by_name: dict[str, tuple[float, int, int]] = {}
                for index, atom in enumerate(target_residue):
                    if atom.element.name == "H" or atom.occ < minimum_occupancy:
                        continue
                    priority = 1 if atom.altloc in ("\x00", "A") else 0
                    current = best_by_name.get(atom.name)
                    key = (float(atom.occ), priority)
                    if current is None or key > (current[0], current[1]):
                        best_by_name[atom.name] = (float(atom.occ), priority, index)
                for index in range(len(target_residue) - 1, -1, -1):
                    atom = target_residue[index]
                    selected = best_by_name.get(atom.name)
                    if (
                        atom.element.name == "H"
                        or atom.occ < minimum_occupancy
                        or selected is None
                        or index != selected[2]
                    ):
                        del target_residue[index]
                if len(target_residue):
                    target_chain.add_residue(target_residue)
            if len(target_chain):
                model.add_chain(target_chain)
        result.add_model(model)
        return result

    @classmethod
    def contacts(
        cls,
        structure: gemmi.Structure,
        left_chain: str,
        right_chain: str,
        cutoff: float,
        *,
        model_index: int = 0,
        minimum_occupancy: float = 0.0,
    ) -> GemmiContactResult:
        if cutoff <= 0:
            raise ValueError("Contact cutoff must be positive")
        analysis = cls.analysis_copy(
            structure,
            model_index=model_index,
            chains={left_chain, right_chain},
            minimum_occupancy=minimum_occupancy,
        )
        present = {chain.name for chain in analysis[0]}
        missing = {left_chain, right_chain} - present
        if missing:
            raise ValueError("Missing protein chain(s): " + ", ".join(sorted(missing)))
        all_atoms = [atom for chain in analysis[0] for residue in chain for atom in residue]
        coordinates = [atom.pos for atom in all_atoms]
        coordinate_minima = (
            min(position.x for position in coordinates),
            min(position.y for position in coordinates),
            min(position.z for position in coordinates),
        )
        coordinate_maxima = (
            max(position.x for position in coordinates),
            max(position.y for position in coordinates),
            max(position.z for position in coordinates),
        )
        margin = max(5.0, 2.0 * cutoff)
        lengths = (
            coordinate_maxima[0] - coordinate_minima[0] + 2.0 * margin,
            coordinate_maxima[1] - coordinate_minima[1] + 2.0 * margin,
            coordinate_maxima[2] - coordinate_minima[2] + 2.0 * margin,
        )
        for atom in all_atoms:
            atom.pos = gemmi.Position(
                atom.pos.x - coordinate_minima[0] + margin,
                atom.pos.y - coordinate_minima[1] + margin,
                atom.pos.z - coordinate_minima[2] + margin,
            )
        analysis.cell = gemmi.UnitCell(lengths[0], lengths[1], lengths[2], 90, 90, 90)
        analysis.spacegroup_hm = "P 1"
        grid_radius = max(cutoff, max(lengths) / 128.0)
        neighbor_search = gemmi.NeighborSearch(analysis, grid_radius, 0).populate(include_h=False)
        search = gemmi.ContactSearch(cutoff)
        search.ignore = gemmi.ContactSearch.Ignore.SameChain
        search.min_occupancy = minimum_occupancy
        search.twice = False
        residue_pair_minima: dict[tuple[ResidueRef, ResidueRef], float] = {}
        atom_pair_count = 0
        minimum_distance: float | None = None
        for contact in search.find_contacts(neighbor_search):
            if contact.image_idx != 0:
                continue
            left_cra, right_cra = contact.partner1, contact.partner2
            names = {left_cra.chain.name, right_cra.chain.name}
            if names != {left_chain, right_chain}:
                continue
            if left_cra.chain.name == left_chain:
                left_ref = cls.residue_ref(left_cra.chain, left_cra.residue)
                right_ref = cls.residue_ref(right_cra.chain, right_cra.residue)
            else:
                left_ref = cls.residue_ref(right_cra.chain, right_cra.residue)
                right_ref = cls.residue_ref(left_cra.chain, left_cra.residue)
            atom_pair_count += 1
            distance = float(contact.dist)
            minimum_distance = (
                distance if minimum_distance is None else min(minimum_distance, distance)
            )
            key = (left_ref, right_ref)
            residue_pair_minima[key] = min(residue_pair_minima.get(key, float("inf")), distance)
        pairs = tuple(
            (left, right, distance)
            for (left, right), distance in sorted(
                residue_pair_minima.items(), key=lambda item: item[0]
            )
        )
        return GemmiContactResult(
            pairs,
            frozenset(left for left, _right, _distance in pairs),
            frozenset(right for _left, right, _distance in pairs),
            atom_pair_count,
            minimum_distance,
        )

    @classmethod
    def atom_contacts(
        cls,
        structure: gemmi.Structure,
        left_chain: str,
        right_chain: str,
        cutoff: float,
        *,
        model_index: int = 0,
        minimum_occupancy: float = 0.0,
    ) -> tuple[GemmiAtomContact, ...]:
        """Return heavy-atom inter-chain contacts found by Gemmi ContactSearch."""
        if cutoff <= 0:
            raise ValueError("Contact cutoff must be positive")
        analysis = cls.analysis_copy(
            structure,
            model_index=model_index,
            chains={left_chain, right_chain},
            minimum_occupancy=minimum_occupancy,
        )
        present = {chain.name for chain in analysis[0]}
        missing = {left_chain, right_chain} - present
        if missing:
            raise ValueError("Missing protein chain(s): " + ", ".join(sorted(missing)))
        atoms = [atom for chain in analysis[0] for residue in chain for atom in residue]
        minima = tuple(min(getattr(atom.pos, axis) for atom in atoms) for axis in "xyz")
        maxima = tuple(max(getattr(atom.pos, axis) for atom in atoms) for axis in "xyz")
        margin = max(5.0, 2.0 * cutoff)
        lengths = tuple(maxima[i] - minima[i] + 2.0 * margin for i in range(3))
        for atom in atoms:
            atom.pos = gemmi.Position(
                atom.pos.x - minima[0] + margin,
                atom.pos.y - minima[1] + margin,
                atom.pos.z - minima[2] + margin,
            )
        analysis.cell = gemmi.UnitCell(
            float(lengths[0]), float(lengths[1]), float(lengths[2]), 90, 90, 90
        )
        analysis.spacegroup_hm = "P 1"
        neighbor_search = gemmi.NeighborSearch(
            analysis, max(cutoff, max(lengths) / 128.0), 0
        ).populate(include_h=False)
        search = gemmi.ContactSearch(cutoff)
        search.ignore = gemmi.ContactSearch.Ignore.SameChain
        search.min_occupancy = minimum_occupancy
        search.twice = False
        found: list[GemmiAtomContact] = []
        for contact in search.find_contacts(neighbor_search):
            if contact.image_idx != 0:
                continue
            first, second = contact.partner1, contact.partner2
            if {first.chain.name, second.chain.name} != {left_chain, right_chain}:
                continue
            left, right = (first, second) if first.chain.name == left_chain else (second, first)
            found.append(
                GemmiAtomContact(
                    cls.residue_ref(left.chain, left.residue),
                    cls.residue_ref(right.chain, right.residue),
                    left.atom.name,
                    right.atom.name,
                    left.atom.element.name,
                    right.atom.element.name,
                    float(contact.dist),
                )
            )
        return tuple(
            sorted(
                found,
                key=lambda item: (
                    item.left_residue,
                    item.right_residue,
                    item.left_atom,
                    item.right_atom,
                ),
            )
        )

    @classmethod
    def minimum_chain_distance(
        cls,
        structure: gemmi.Structure,
        left_chain: str,
        right_chain: str,
        *,
        maximum_distance: float,
        initial_radius: float = 5.0,
        model_index: int = 0,
        minimum_occupancy: float = 0.0,
    ) -> float | None:
        """Find the minimum inter-chain distance without enumerating a huge search sphere."""
        if maximum_distance <= 0 or initial_radius <= 0:
            raise ValueError("Distance limits must be positive")
        radius = min(initial_radius, maximum_distance)
        while True:
            result = cls.contacts(
                structure,
                left_chain,
                right_chain,
                radius,
                model_index=model_index,
                minimum_occupancy=minimum_occupancy,
            )
            if result.minimum_distance is not None:
                return result.minimum_distance
            if radius >= maximum_distance:
                return None
            radius = min(maximum_distance, radius * 2.0)

    @staticmethod
    def _residue_lookup(
        structure: gemmi.Structure, chain_name: str, model_index: int
    ) -> dict[tuple[int, str], gemmi.Residue]:
        chain = structure[model_index].find_chain(chain_name)
        if chain is None:
            raise ValueError(f"Chain not found: {chain_name}")
        result: dict[tuple[int, str], gemmi.Residue] = {}
        for residue in chain:
            number = residue.seqid.num
            if number is not None:
                result[(number, residue.seqid.icode.strip())] = residue
        return result

    @classmethod
    def superpose_ca(
        cls,
        reference: gemmi.Structure,
        mobile: gemmi.Structure,
        residue_pairs: Iterable[tuple[ResidueRef, ResidueRef]],
        *,
        reference_model: int = 0,
        mobile_model: int = 0,
    ) -> SuperpositionResult:
        reference_positions: list[gemmi.Position] = []
        mobile_positions: list[gemmi.Position] = []
        reference_lookups: dict[str, dict[tuple[int, str], gemmi.Residue]] = {}
        mobile_lookups: dict[str, dict[tuple[int, str], gemmi.Residue]] = {}
        for reference_ref, mobile_ref in residue_pairs:
            reference_lookup = reference_lookups.setdefault(
                reference_ref.auth_chain,
                cls._residue_lookup(reference, reference_ref.auth_chain, reference_model),
            )
            mobile_lookup = mobile_lookups.setdefault(
                mobile_ref.auth_chain,
                cls._residue_lookup(mobile, mobile_ref.auth_chain, mobile_model),
            )
            reference_residue = reference_lookup.get(
                (reference_ref.auth_number, reference_ref.insertion_code)
            )
            mobile_residue = mobile_lookup.get((mobile_ref.auth_number, mobile_ref.insertion_code))
            if reference_residue is None or mobile_residue is None:
                continue
            reference_ca = reference_residue.find_atom("CA", "*")
            mobile_ca = mobile_residue.find_atom("CA", "*")
            if reference_ca is None or mobile_ca is None:
                continue
            reference_positions.append(reference_ca.pos)
            mobile_positions.append(mobile_ca.pos)
        if len(reference_positions) < 3:
            raise ValueError("At least three matched target C-alpha atoms are required")
        result = gemmi.superpose_positions(reference_positions, mobile_positions)
        matrix_values = result.transform.mat.tolist()
        vector = result.transform.vec
        return SuperpositionResult(
            float(result.rmsd),
            int(result.count),
            tuple((float(row[0]), float(row[1]), float(row[2])) for row in matrix_values),
            (float(vector.x), float(vector.y), float(vector.z)),
            result.transform,
        )

    @staticmethod
    def transformed_copy(structure: gemmi.Structure, transform: gemmi.Transform) -> gemmi.Structure:
        result = structure.clone()
        for model in result:
            for chain in model:
                for residue in chain:
                    for atom in residue:
                        transformed = transform.apply(atom.pos)
                        atom.pos = gemmi.Position(transformed.x, transformed.y, transformed.z)
        return result

    @staticmethod
    def write(structure: gemmi.Structure, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() in {".cif", ".mmcif"}:
            structure.make_mmcif_document().write_file(str(path))
        else:
            structure.write_pdb(str(path))
