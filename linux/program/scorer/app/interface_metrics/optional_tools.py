"""Offline adapters to the upstream programs. Only temporary model copies are mounted."""
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import string
import subprocess
import tempfile

import numpy as np

from .adapters import AMINO, native_scores
from .io import Invalid, checked_path, read_json
from .optional_formulas import METHODS, chain_groups
from .metric_registry import METRICS

CONFIG = Path(__file__).resolve().parents[2] / "config/optional_tools.json"
WEIGHTS = ("esm2_t33_650M_UR50D.pt", "esm2_t33_650M_UR50D-contact-regression.pt")


def require_runtime(metric):
    if METRICS[metric].kind != "external":
        return
    runtime(metric)
    root = Path(os.environ.get("KYNO_SCORE_TOOLS") or read_json(CONFIG)["tools_root"])
    receipt = root / "ready" / (metric + ".json")
    if not receipt.is_file() or read_json(receipt).get("verified_method") != METHODS[metric]:
        raise Invalid(metric + "_runtime_unavailable")


def runtime(metric):
    cfg = read_json(CONFIG)
    root = Path(os.environ.get("KYNO_SCORE_TOOLS") or cfg["tools_root"])
    if metric == "abag_rank":
        bundle, python = root / cfg["abag_bundle"], Path(os.environ.get("KYNO_ABAG_PYTHON") or cfg["abag_python"])
        if not all(p.is_file() for p in (python, bundle / "repo/checkpoints/ABAG_Rank_checkpoint.pt",
                                        bundle / "esm/model.safetensors", bundle / "repo/run_inference.py")):
            raise Invalid("abag_runtime_unavailable")
        return bundle, python
    if metric == "voroif":
        script = root / cfg["voro_bundle"] / "voronota-js-voroif-gnn-v2"
        env = root / cfg["voro_environment"]
        if not all(p.is_file() for p in (script, env / "bin/python", env / "bin/Rscript")):
            raise Invalid("voro_runtime_unavailable")
        return script, env
    if metric == "deeprank_ab":
        cache = root / cfg["deeprank_weights"]
        docker = shutil.which("docker")
        if not docker or not all((cache / w).is_file() for w in WEIGHTS):
            raise Invalid("deeprank_runtime_unavailable")
        image = cfg["deeprank_image"]
        if subprocess.run([docker, "image", "inspect", image], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=20).returncode:
            # An offline load can restore the image without its registry alias.
            image = cfg["deeprank_image_id"]
            result = subprocess.run([docker, "image", "inspect", "--format", "{{.Id}}", image],
                                    capture_output=True, text=True, timeout=20)
            if result.returncode or result.stdout.strip() != image:
                raise Invalid("deeprank_runtime_unavailable")
        return docker, image, cache
    return None


def _run(command, directory, env, *, stdin=None):
    try:
        outcome = subprocess.run([str(x) for x in command], cwd=directory, env=env, input=stdin,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1800,
                                 check=False)
    except subprocess.TimeoutExpired:
        raise Invalid("model_score_timeout") from None
    if outcome.returncode:
        raise Invalid("upstream_score_failed")


def _pdb(destination, records, groups):
    # DeepRank-Ab merges antigen chains with a 200-residue gap in its working copy.
    serial = 0
    with destination.open("w", encoding="ascii", newline="\n") as out:
        for alias, chains in groups:
            offset = 1
            for chain in chains:
                selected = sorted((r for r in records if r["chain_id"] == chain), key=lambda r: r["residue_id"])
                for index, residue in enumerate(selected):
                    pos = offset + index if len(chains) > 1 else residue["residue_id"]
                    for atom, (_, xyz) in residue["atoms"].items():
                        serial += 1
                        if not (0 < pos < 10000 and serial < 100000 and len(atom) <= 4
                                and np.all(xyz < 10000) and np.all(xyz > -1000)):
                            raise Invalid("pdb_representation_limit")
                        attrs = residue.get("pdb_attributes", {}).get(atom, {})
                        element = attrs.get("type_symbol", atom.lstrip("0123456789")[0])
                        occupancy = float(attrs.get("occupancy", 1))
                        bfactor = float(attrs.get("B_iso_or_equiv", 0))
                        if not (0 <= occupancy <= 1 and -100 < bfactor < 1000 and len(element) <= 2):
                            raise Invalid("pdb_representation_limit")
                        name = atom if len(atom) == 4 or atom[0].isdigit() else " " + atom
                        x, y, z = xyz
                        out.write(f"ATOM  {serial:5d} {name:4s} {residue['comp']:3s} {alias}{pos:4d}    "
                                  f"{x:8.3f}{y:8.3f}{z:8.3f}{occupancy:6.2f}{bfactor:6.2f}          {element:>2s}\n")
                offset += len(selected) + 200
            out.write("TER\n")
        out.write("END\n")


def _abag(root, engine, inputs, work, env):
    bundle, python = runtime("abag_rank")
    for index, (model, files, records, pae) in enumerate(inputs):
        left, right = chain_groups(records, model.get("assignment"), antibody=True)
        sequence = []
        indices = []
        for chain in left + right:
            indices.extend(sorted((i for i, r in enumerate(records) if r["chain_id"] == chain),
                                  key=lambda i: records[i]["residue_id"]))
        for i in indices:
            sequence.append(AMINO[records[i]["comp"]])
        nleft = sum(r["chain_id"] in left for r in records)
        ca = np.asarray([records[i]["atoms"]["CA"][1] for i in indices])
        ii = np.repeat(np.arange(nleft), len(records) - nleft)
        jj = np.tile(np.arange(nleft, len(records)), nleft)
        scores = native_scores(engine, checked_path(root, files["score"]) if "score" in files else None)
        iptm, ptm = scores["iptm"]["value"], scores["ptm"]["value"]
        if iptm is None or ptm is None:
            raise Invalid("native_iptm_ptm_missing")
        np.savez(work / f"{index:06d}.npz", sequence="".join(sequence), inter_idx=ii, inter_jdx=jj,
                 interchain_ca_distances=np.linalg.norm(ca[ii] - ca[jj], axis=1),
                 interchain_pae_vals=pae[np.asarray(indices)[ii], np.asarray(indices)[jj]],
                 iptm=iptm, ptm=ptm)
    _run([python, "-B", "-I", Path(__file__).with_name("abag_worker.py"), bundle, work], work, env)
    values = read_json(work / "scores.json")
    return [dict(value=float(v), ensemble_size=len(inputs)) for v in values]


def _deeprank_result(directory, stem, has_light):
    # Upstream renames its workspace after it resolves the chain roles.
    name = f"{stem}-deeprank_ab_pred_H{'L' if has_light else 'nb'}_A"
    table = directory / name / f"{name}_predictions.csv"
    if not table.is_file():
        raise Invalid("invalid_external_result")
    with table.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 1 or rows[0].get("pdb_id") != stem:
        raise Invalid("invalid_external_result")
    try:
        value = float(rows[0]["predicted_dockq"])
    except (KeyError, TypeError, ValueError):
        raise Invalid("invalid_external_result") from None
    if not math.isfinite(value):
        raise Invalid("invalid_external_result")
    return value


def external_scores(root, engine, metric, inputs):
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    with tempfile.TemporaryDirectory(prefix="kyno-score-") as directory:
        work = Path(directory)
        if metric == "abag_rank":
            return _abag(root, engine, inputs, work, env)
        model, _, records, _ = inputs[0]
        pdb = work / "input.pdb"
        if metric == "voroif":
            script, environment = runtime(metric)
            chains = sorted({r["chain_id"] for r in records})
            aliases = string.ascii_uppercase + string.ascii_lowercase + string.digits
            if len(chains) > len(aliases):
                raise Invalid("pdb_representation_limit")
            _pdb(pdb, records, [(alias, [chain]) for alias, chain in zip(aliases, chains)])
            env.update(PATH=str(environment / "bin") + os.pathsep + env["PATH"],
                       CONDA_PREFIX=str(environment), CONDA_DEFAULT_ENV="voroif-gnn-v2-env")
            output = work / "result.tsv"
            _run([script, "--output-table-file", output], work, env, stdin=(str(pdb) + "\n").encode())
            lines = output.read_text().splitlines()
            rows = [dict(zip(lines[0].split(), r.split(), strict=True)) for r in lines[1:] if r.strip()]
            if len(rows) != 1 or Path(rows[0]["ID"]).name != pdb.name:
                raise Invalid("invalid_external_result")
            return [dict(value=float(rows[0]["pcadscore"]))]
        docker, image, weights = runtime(metric)
        assignment = model.get("assignment")
        left, right = chain_groups(records, assignment, antibody=True)
        light = [c for c in left if assignment[c]["role"] in {"light", "light_chain", "antibody_light"}]
        heavy = sorted(set(left) - set(light))
        if len(heavy) != 1 or len(light) > 1:
            raise Invalid("antibody_chain_layout_unsupported")
        groups = [("H", heavy), ("A", right)] + ([("L", light)] if light else [])
        data_dir = work / "data"
        data_dir.mkdir()
        _pdb(data_dir / pdb.name, records, groups)
        cidfile = work / "container.id"
        try:
            _run([docker, "run", "--rm", "--init", "--cidfile", cidfile, "--pull=never", "--network=none", "--cpus=2",
                  "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{data_dir}:/data",
                  "-v", f"{weights}:/cache:ro", "-w", "/data", image, "/data/input.pdb",
                  "--heavy_chain_id", "H", "--light_chain_id", "L" if light else "-", "--antigen_chain_id", "A"],
                 work, env)
        except Invalid as exc:
            if str(exc) == "model_score_timeout" and cidfile.is_file():
                cid = cidfile.read_text().strip()
                if re.fullmatch(r"[a-f0-9]{64}", cid):
                    subprocess.run([docker, "stop", "-t", "4", cid], timeout=15, capture_output=True)
            raise
        return [dict(value=_deeprank_result(data_dir, pdb.stem, bool(light)))]
