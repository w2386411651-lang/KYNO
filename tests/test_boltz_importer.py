from __future__ import annotations

import hashlib
import json
from pathlib import Path

import gemmi
import numpy as np

from il18_screen.backends.gemmi_backend import GemmiBackend
from il18_screen.boltz_extract import extract_boltz_files
from il18_screen.boltz_importer import discover_boltz_poses


def _boltz_test_structure(
    path: Path,
    source: gemmi.Structure,
) -> tuple[str, str]:
    filtered = GemmiBackend.analysis_copy(source, chains={"A", "B"})
    result = gemmi.Structure()
    result.cell = filtered.cell
    result.spacegroup_hm = filtered.spacegroup_hm
    model = gemmi.Model(1)
    sequences: list[str] = []
    for source_name, target_name in (("B", "A"), ("A", "B")):
        source_chain = filtered[0].find_chain(source_name)
        assert source_chain is not None
        chain = gemmi.Chain(target_name)
        for residue in source_chain:
            cloned = residue.clone()
            cloned.subchain = target_name
            chain.add_residue(cloned)
        model.add_chain(chain)
    result.add_model(model)
    GemmiBackend.write(result, path)
    records = GemmiBackend.chain_records(result)
    sequences.extend(item.sequence for item in records)
    return sequences[0], sequences[1]


def test_boltz_importer_maps_candidate_and_preserves_native_confidence(
    tmp_path: Path,
    generic_complex_structure: gemmi.Structure,
) -> None:
    prediction = tmp_path / "predictions" / "job"
    prediction.mkdir(parents=True)
    model = prediction / "job_model_0 (2).pdb"
    target, partner = _boltz_test_structure(model, generic_complex_structure)
    (prediction / "confidence_job_model_0 (2).json").write_text(
        json.dumps(
            {
                "confidence_score": 0.82,
                "ptm": 0.78,
                "iptm": 0.65,
                "protein_iptm": 0.65,
                "complex_plddt": 0.86,
                "complex_iplddt": 0.81,
                "complex_pde": 0.7,
                "complex_ipde": 5.2,
                "pair_chains_iptm": {
                    "0": {"0": 0.9, "1": 0.61},
                    "1": {"0": 0.67, "1": 0.9},
                },
            }
        ),
        encoding="utf-8",
    )
    total = len(target) + len(partner)
    pae = np.full((total, total), 20.0, dtype=np.float32)
    pae[: len(target), len(target) :] = 6.0
    pae[len(target) :, : len(target)] = 5.0
    np.savez(prediction / "pae_job_model_0 (2).npz", pae=pae)
    (tmp_path / "settings (2).json").write_text(
        json.dumps(
            {
                "version": "2.2.1",
                "seed": 12345,
                "molecules": [{"chainId": "A"}, {"chainId": "B"}],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "metrics (2).csv").write_text(
        "model,ipSAE_AB_max,pDockQ_AB_max,pDockQ2_AB_max\n0,0.12,0.34,0.23\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "candidate_id,sequence_sha256\n"
        f"VHH_0001,{hashlib.sha256(partner.encode('ascii')).hexdigest()}\n",
        encoding="utf-8",
    )

    records = discover_boltz_poses(tmp_path, manifest, target)

    assert len(records) == 1
    record = records[0]
    assert record.candidate_id == "VHH_0001"
    assert "copy-2" in record.job_name
    assert record.source_backend == "Boltz-2"
    assert record.source_version == "2.2.1"
    assert record.seed == "12345" and record.sample == "0"
    assert record.confidence_score == 0.82
    assert record.chain_pair_iptm == 0.61
    assert record.pair_chain_iptm_ab == 0.61
    assert record.pair_chain_iptm_ba == 0.67
    assert record.chain_pair_pae_min == 5.0
    assert record.ipsae == 0.12 and record.pdockq == 0.34 and record.pdockq2 == 0.23

    for source_name, duplicate_name in (
        ("job_model_0 (2).pdb", "job_model_0 (3).pdb"),
        ("confidence_job_model_0 (2).json", "confidence_job_model_0 (3).json"),
        ("pae_job_model_0 (2).npz", "pae_job_model_0 (3).npz"),
    ):
        (prediction / duplicate_name).write_bytes((prediction / source_name).read_bytes())
    (tmp_path / "settings (3).json").write_bytes((tmp_path / "settings (2).json").read_bytes())
    (tmp_path / "metrics (3).csv").write_bytes((tmp_path / "metrics (2).csv").read_bytes())
    clean = tmp_path.with_name(tmp_path.name + "_clean")

    extraction = extract_boltz_files(tmp_path, clean, manifest, target)

    assert extraction["discovered_job_count"] == 2
    assert extraction["kept_unique_job_count"] == 1
    assert extraction["duplicate_job_count"] == 1
    assert extraction["kept_unique_model_count"] == 1
    assert extraction["original_source_modified"] is False
    clean_records = discover_boltz_poses(clean, manifest, target)
    assert len(clean_records) == 1
    assert clean_records[0].candidate_id == "VHH_0001"
    assert "sequence" not in (next(clean.rglob("settings.json"))).read_text(encoding="utf-8")
