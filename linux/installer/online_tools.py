"""Install selected upstream scorers and register them only after an offline inference."""
import csv
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile

from online_files import download, environment, link_managed


def cached_file(cache, name, assets):
    return download(cache, Path(name).name, assets[name])


def materialize(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
            raise
        shutil.copyfile(source, destination)


def offline_env():
    return dict(os.environ, CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                TOKENIZERS_PARALLELISM="false", PYTHONDONTWRITEBYTECODE="1")


def voroif(staged, work, context):
    for name in ("R", "Rscript"):
        if not shutil.which(name):
            raise ValueError("VoroIF-GNN requires system R. On Ubuntu install r-base-core, then retry.")
    env = environment(context["root"], context["cache"], context["wheels"], "voroif")
    for name in ("R", "Rscript"):
        link_managed(env / "bin" / name, Path(shutil.which(name)).absolute())
    link_managed(staged / "env", env)
    archive = cached_file(context["cache"], "voro/source.tar.gz", context["assets"])
    with tarfile.open(archive) as tf:
        tf.extractall(staged, filter="data")
    source = staged / "voroif-gnn-v2-app-c9f0be185b7cf86025c18fe8629dac32c902ee72"
    bundle = staged / "bundle"
    source.rename(bundle)
    fixture = bundle / "tests/input/model1.pdb"
    table = work / "scores.tsv"
    variables = dict(offline_env(), PATH=str(env / "bin") + os.pathsep + os.environ["PATH"],
                     CONDA_DEFAULT_ENV="voroif-gnn-v2-env", CONDA_PREFIX=str(env))
    subprocess.run([bundle / "voronota-js-voroif-gnn-v2", "--output-table-file", table],
                   input=str(fixture) + "\n", text=True, cwd=work, env=variables, check=True, timeout=1200)
    header, row = [line.split() for line in table.read_text().splitlines() if line.strip()]
    result = dict(zip(header, row, strict=True))
    value = float(result["pcadscore"])
    if Path(result["ID"]).name != fixture.name or not math.isclose(value, .976199693464367, abs_tol=1e-5):
        raise ValueError("VoroIF-GNN fixture did not reproduce its reference pCAD-score")
    return {"model1_pcadscore": value}


def abag_rank(staged, work, context):
    env = environment(context["root"], context["cache"], context["wheels"], "abag_rank")
    link_managed(staged / "env", env)
    bundle = staged / "bundle"
    for name in context["assets"]:
        if name.startswith("abag/"):
            materialize(cached_file(context["cache"], name, context["assets"]), bundle / name.removeprefix("abag/"))
    python = env / "bin/python"
    # Two synthetic members of the same ensemble exercise the actual authors' CPU model.
    fixture = """import numpy as np
ii = np.repeat(np.arange(4), 4)
jj = np.tile(np.arange(4, 8), 4)
for i in range(2):
    np.savez(f"{i}.npz", sequence="ACDEFGHI", inter_idx=ii, inter_jdx=jj,
             interchain_ca_distances=3.0 + (jj-ii)/2 + i, interchain_pae_vals=2.0 + (jj-ii)/2 + i,
             iptm=0.7 + i/10, ptm=0.8)
"""
    subprocess.run([python, "-IBc", fixture], check=True, cwd=work)
    subprocess.run([python, "-IB", context["release"] / "scorer/app/interface_metrics/abag_worker.py",
                    bundle, work], cwd=work, env=offline_env(), check=True, timeout=900)
    scores = json.loads((work / "scores.json").read_bytes())
    if len(scores) != 2 or not all(math.isfinite(v) for v in scores) or scores[0] == scores[1]:
        raise ValueError("ABAG-Rank did not produce two distinct finite ensemble scores")
    return {"synthetic_ensemble_scores": scores}


def deeprank_ab(staged, work, context):
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("DeepRank-Ab requires Docker Engine and permission to run docker.")
    subprocess.run([docker, "info"], check=True, stdout=subprocess.DEVNULL, timeout=30)
    image = context["config"]["deeprank_image"]
    if subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=30).returncode:
        subprocess.run([docker, "pull", "--platform", "linux/amd64", image], check=True)
    weights = staged / "weights"
    for name in context["assets"]:
        if name.startswith("deep/") and name.endswith(".pt"):
            materialize(cached_file(context["cache"], name, context["assets"]), weights / Path(name).name)
    shutil.copyfile(cached_file(context["cache"], "deep/test.pdb", context["assets"]), work / "test.pdb")
    cidfile = staged / "smoke.cid"
    try:
        subprocess.run([docker, "run", "--rm", "--init", "--cidfile", cidfile, "--pull=never", "--network=none", "--cpus=2",
                        "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{work}:/data", "-v", f"{weights}:/cache:ro",
                        "-w", "/data", image, "/data/test.pdb", "--heavy_chain_id", "H", "--light_chain_id", "L",
                        "--antigen_chain_id", "A"], check=True, timeout=1800)
    finally:
        if cidfile.is_file():
            cid = cidfile.read_text().strip()
            if re.fullmatch(r"[a-f0-9]{64}", cid):
                subprocess.run([docker, "stop", "-t", "4", cid], capture_output=True, timeout=20)
            cidfile.unlink()
    name = "test-deeprank_ab_pred_HL_A"
    with (work / name / (name + "_predictions.csv")).open(newline="") as stream:
        row, = csv.DictReader(stream)
    value = float(row["predicted_dockq"])
    if row["pdb_id"] != "test" or not math.isclose(value, .7973260879516602, abs_tol=1e-4):
        raise ValueError("DeepRank-Ab fixture did not reproduce its reference predicted DockQ")
    return {"example_predicted_dockq": value, "image": image}


def install_optional(metric, root, cache, release, assets, wheels, recipe_sha):
    cfg = json.loads((release / "scorer/config/optional_tools.json").read_bytes())
    registry = runpy.run_path(str(release / "scorer/app/interface_metrics/metric_registry.py"))["METRICS"]
    tools = root / "tools/online"
    components = tools / "components"
    components.mkdir(parents=True, exist_ok=True)
    component = components / metric
    receipt = component / "ready.json"
    source_prefix = {"voroif": "voro/", "abag_rank": "abag/", "deeprank_ab": "deep/"}[metric]
    pins = [a["sha256"] for n, a in sorted(assets.items()) if n.startswith(source_prefix)]
    pins.extend(wheels["files"][name]["sha256"] for name in wheels["profiles"].get(metric, []))
    identity = hashlib.sha256(json.dumps([release.name, recipe_sha, pins]).encode()).hexdigest()
    aliases = {"voroif": {cfg["voro_environment"]: "env", cfg["voro_bundle"]: "bundle"},
               "abag_rank": {"abag-env": "env", cfg["abag_bundle"]: "bundle"},
               "deeprank_ab": {cfg["deeprank_weights"]: "weights"}}[metric]
    aliases["ready/" + metric + ".json"] = "ready.json"
    required = {"voroif": ("bundle/voronota-js-voroif-gnn-v2", "env/bin/python", "env/bin/Rscript", "env/bin/R"),
                "abag_rank": ("env/bin/python", "bundle/repo/checkpoints/ABAG_Rank_checkpoint.pt",
                              "bundle/esm/model.safetensors", "bundle/repo/run_inference.py"),
                "deeprank_ab": tuple("weights/" + Path(key).name for key in assets if key.startswith("deep/") and key.endswith(".pt"))}
    ready = receipt.is_file() and json.loads(receipt.read_bytes()).get("install_identity") == identity
    if ready and metric == "deeprank_ab":
        docker = shutil.which("docker")
        ready = bool(docker and not subprocess.run([docker, "image", "inspect", cfg["deeprank_image"]],
                                                   capture_output=True, timeout=30).returncode)
    if ready and all((component / name).is_file() for name in required[metric]):
        for path, name in aliases.items():
            link_managed(tools / path, component / name)
        return
    staged = Path(tempfile.mkdtemp(prefix=metric + "-", dir=components))
    context = dict(root=root, cache=cache, release=release, assets=assets, wheels=wheels, config=cfg)
    try:
        with tempfile.TemporaryDirectory(prefix="kyno-public-test-") as temp:
            check = {"voroif": voroif, "abag_rank": abag_rank, "deeprank_ab": deeprank_ab}[metric]
            evidence = check(staged, Path(temp), context)
        (staged / "ready.json").write_text(json.dumps(dict(verified_method=registry[metric].method,
                                                  install_identity=identity, validation=evidence), indent=2))
        for path, name in aliases.items():
            link_managed(tools / path, component / name)
        link_managed(component, staged)
    except BaseException:
        if component.resolve() != staged:
            shutil.rmtree(staged)
        raise
