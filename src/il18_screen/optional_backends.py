from __future__ import annotations

# mypy: disable-error-code="import-untyped,no-untyped-call"
import importlib.util
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import gemmi

from .backends.gemmi_backend import GemmiBackend


@dataclass(frozen=True)
class SASAResult:
    status: str
    sasa_left_alone: float | None = None
    sasa_right_alone: float | None = None
    sasa_complex: float | None = None
    delta_sasa_total: float | None = None
    left_buried_area: float | None = None
    right_buried_area: float | None = None
    polar_buried_area: float | None = None
    apolar_buried_area: float | None = None
    residue_buried_areas: dict[str, float] = field(default_factory=dict)
    unit: str = "angstrom_squared"
    message: str = ""


def _mapped_chain_copy(
    structure: gemmi.Structure, chain_mapping: dict[str, str]
) -> gemmi.Structure:
    result = gemmi.Structure()
    result.name = structure.name
    result.cell = structure.cell
    result.spacegroup_hm = structure.spacegroup_hm
    model = gemmi.Model(1)
    for source_chain in structure[0]:
        if source_chain.name not in chain_mapping:
            continue
        target_chain = gemmi.Chain(chain_mapping[source_chain.name])
        for residue in source_chain:
            target_chain.add_residue(residue.clone())
        model.add_chain(target_chain)
    result.add_model(model)
    return result


class FreeSASABackend:
    name = "FreeSASABackend"

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec("freesasa") is not None

    @classmethod
    def calculate_interface(
        cls,
        structure: gemmi.Structure,
        left_chain: str,
        right_chain: str,
        output_dir: Path,
        tag: str,
        *,
        minimum_occupancy: float = 0.0,
    ) -> SASAResult:
        return cls.calculate_interface_groups(
            structure,
            {left_chain},
            {right_chain},
            output_dir,
            tag,
            minimum_occupancy=minimum_occupancy,
        )

    @classmethod
    def calculate_interface_groups(
        cls,
        structure: gemmi.Structure,
        left_chains: set[str],
        right_chains: set[str],
        output_dir: Path,
        tag: str,
        *,
        minimum_occupancy: float = 0.0,
    ) -> SASAResult:
        """Calculate buried surface area between two chain groups."""
        if not cls.available():
            return SASAResult("not_available", message="FreeSASA is not installed")
        if not left_chains or not right_chains or left_chains & right_chains:
            return SASAResult("failed", message="Chain groups must be non-empty and disjoint")
        try:
            import freesasa  # type: ignore[import-not-found]

            analysis = GemmiBackend.analysis_copy(
                structure,
                chains=left_chains | right_chains,
                minimum_occupancy=minimum_occupancy,
            )
            conversion_dir = output_dir / "freesasa_conversions" / tag
            conversion_dir.mkdir(parents=True, exist_ok=True)
            chain_names = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
            source_chains = sorted(left_chains) + sorted(right_chains)
            if len(source_chains) > len(chain_names):
                raise ValueError("Too many chains for traceable PDB conversion")
            mapping = dict(zip(source_chains, chain_names[: len(source_chains)], strict=True))
            left_mapping = {chain: mapping[chain] for chain in left_chains}
            right_mapping = {chain: mapping[chain] for chain in right_chains}
            left = _mapped_chain_copy(analysis, left_mapping)
            right = _mapped_chain_copy(analysis, right_mapping)
            complex_structure = _mapped_chain_copy(analysis, mapping)
            paths = {
                "left": conversion_dir / "left.pdb",
                "right": conversion_dir / "right.pdb",
                "complex": conversion_dir / "complex.pdb",
            }
            GemmiBackend.write(left, paths["left"])
            GemmiBackend.write(right, paths["right"])
            GemmiBackend.write(complex_structure, paths["complex"])
            fs_structures = {name: freesasa.Structure(str(path)) for name, path in paths.items()}
            fs_results = {
                name: freesasa.calc(fs_structure) for name, fs_structure in fs_structures.items()
            }
            areas = {name: float(result.totalArea()) for name, result in fs_results.items()}
            delta = areas["left"] + areas["right"] - areas["complex"]
            classifier = freesasa.Classifier()

            def atom_areas(name: str) -> dict[tuple[str, str, str, str], tuple[float, str]]:
                fs_structure = fs_structures[name]
                fs_result = fs_results[name]
                values: dict[tuple[str, str, str, str], tuple[float, str]] = {}
                for index in range(fs_structure.nAtoms()):
                    residue_name = fs_structure.residueName(index).strip()
                    atom_name = fs_structure.atomName(index).strip()
                    key = (
                        fs_structure.chainLabel(index).strip(),
                        fs_structure.residueNumber(index).strip(),
                        residue_name,
                        atom_name,
                    )
                    values[key] = (
                        float(fs_result.atomArea(index)),
                        str(classifier.classify(residue_name, atom_name)),
                    )
                return values

            left_atoms, right_atoms = atom_areas("left"), atom_areas("right")
            complex_atoms = atom_areas("complex")
            buried_by_side = {"left": 0.0, "right": 0.0}
            buried_by_class = {"Polar": 0.0, "Apolar": 0.0}
            residue_buried: dict[str, float] = {}
            reverse_mapping = {mapped: source for source, mapped in mapping.items()}
            for side, alone_atoms in (("left", left_atoms), ("right", right_atoms)):
                for key, (alone_area, atom_class) in alone_atoms.items():
                    complex_area = complex_atoms.get(key, (alone_area, atom_class))[0]
                    buried = max(0.0, alone_area - complex_area)
                    buried_by_side[side] += buried
                    if atom_class in buried_by_class:
                        buried_by_class[atom_class] += buried
                    source_chain = reverse_mapping.get(key[0], key[0])
                    residue_key = f"{source_chain}:{key[1]}"
                    residue_buried[residue_key] = residue_buried.get(residue_key, 0.0) + buried
            log = {
                "backend": cls.name,
                "source_chain_mapping": mapping,
                "left_source_chains": sorted(left_chains),
                "right_source_chains": sorted(right_chains),
                "temporary_format": "PDB",
                "original_structure_unchanged": True,
                "files": {name: str(path) for name, path in paths.items()},
                "formula": "SASA_left_alone + SASA_right_alone - SASA_complex",
                "result": {
                    "sasa_left_alone": areas["left"],
                    "sasa_right_alone": areas["right"],
                    "sasa_complex": areas["complex"],
                    "delta_sasa_total": delta,
                    "left_buried_area": buried_by_side["left"],
                    "right_buried_area": buried_by_side["right"],
                    "polar_buried_area": buried_by_class["Polar"],
                    "apolar_buried_area": buried_by_class["Apolar"],
                    "unit": "angstrom_squared",
                },
            }
            (conversion_dir / "conversion_log.json").write_text(
                json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return SASAResult(
                "success",
                areas["left"],
                areas["right"],
                areas["complex"],
                delta,
                buried_by_side["left"],
                buried_by_side["right"],
                buried_by_class["Polar"],
                buried_by_class["Apolar"],
                residue_buried,
            )
        except Exception as exc:
            return SASAResult("failed", message=f"{type(exc).__name__}: {exc}")


def sasa_as_dict(result: SASAResult) -> dict[str, object]:
    return asdict(result)
