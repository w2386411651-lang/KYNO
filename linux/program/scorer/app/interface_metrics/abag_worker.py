"""Run the authors' ensemble features and trained ABAG-Rank model in its own CPU interpreter."""
from pathlib import Path
import hashlib
import json
import sys


def main(bundle, work):
    repo, esm = bundle / "repo", bundle / "esm"
    checkpoint = repo / "checkpoints/ABAG_Rank_checkpoint.pt"
    for path, expected in [(checkpoint, "9079326141f86e5a037a20966b3a079dce1032a2732bb9a77bb265e5e7902a10"),
                           (esm / "model.safetensors", "24c5fa474c48f3b754b86efe752d5f189d2bcd88190fa2270fc92b2ef3034189")]:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("public_weights_changed")
    sys.path[:0] = [str(bundle / "vendor"), str(repo)]
    import numpy as np
    import torch
    import preprocess_inference as prep
    import run_inference as abag
    from transformers import EsmModel, EsmTokenizer

    cfg = abag.load_config(repo / "configs/config_ABAG_rank.yaml")
    model, device = abag.load_model(checkpoint, cfg)
    if device.type != "cpu":
        raise ValueError("cpu_runtime_required")
    tokenizer = EsmTokenizer.from_pretrained(esm, local_files_only=True)
    encoder = EsmModel.from_pretrained(esm, local_files_only=True, add_pooling_layer=False).eval()
    samples = []
    for fn in sorted(work.glob("*.npz")):
        with np.load(fn, allow_pickle=False) as data:
            item = {k: data[k] for k in data.files if k != "sequence"}
            item["iptm"], item["ptm"] = float(item["iptm"]), float(item["ptm"])
            item.update(sample_name=fn.stem, residue_one_letter=list(str(data["sequence"])))
        samples.append(item)
    sequence = samples[0]["residue_one_letter"]
    if any(s["residue_one_letter"] != sequence for s in samples):
        raise ValueError("inconsistent_candidate_ensemble")
    embeddings = prep.compute_esm_embeddings(sequence, encoder, tokenizer, device)
    mean = np.mean(np.stack([s["interchain_pae_vals"] for s in samples]), axis=0)
    for sample in samples:
        sample.update(esm_embeddings=embeddings, pae_col_mean=mean)
    prepared = [abag.prepare_features(s, cfg) for s in samples]
    features = [p["features"] for p in prepared]
    scores = abag.run_inference_batch(model, features, [f.shape[1] for f in features],
                                      device, len(samples), [p["sample_features"] for p in prepared])
    (work / "scores.json").write_text(json.dumps([float(v) for v in scores], allow_nan=False))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
