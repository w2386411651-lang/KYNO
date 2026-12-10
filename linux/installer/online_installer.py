"""Install the KYNO Linux CPU scoring service and selected optional scorers."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from zipfile import ZipFile

FEATURES = ("esmfold2", "voroif", "abag_rank", "deeprank_ab")


def install(args, archive):
    import fcntl
    import ensurepip
    from install import activate, configure, unpack
    from online_files import environment, link_managed
    from online_tools import install_optional

    root = args.prefix.expanduser().resolve()
    cache = args.cache.expanduser().resolve()
    info, wheels, assets = [json.loads(archive.read(name)) for name in
                           ("program.json", "online_wheels.json", "online_assets.json")]
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = root / "config/server.json"
        current = root / "current"
        if config.exists() and json.loads(config.read_bytes()).get("distribution") != "scoring":
            raise ValueError("This prefix has another KYNO installation. Choose a new --prefix.")
        if current.exists() or current.is_symlink():
            if not current.is_symlink() or not current.is_dir() or not config.is_file():
                raise ValueError("Cannot identify the current installation. Choose a new --prefix.")
            if json.loads((current / "RELEASE.json").read_bytes()).get("distribution") != "scoring":
                raise ValueError("This prefix contains the full server installation. Choose a new --prefix.")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            bundle = Path(tmp) / "program.tar.gz"
            bundle.write_bytes(archive.read("program.tar.gz"))
            release = unpack(root, bundle, info["sha256"])
        configure(root, release)
        settings = json.loads(config.read_bytes())
        core = root / "envs/online-core"
        previous = core / "KYNO_WHEELS.json"
        richer = previous.is_file() and json.loads(previous.read_bytes()).get("profile") == "esmfold2"
        profile = "esmfold2" if richer or "esmfold2" in args.features else "core"
        python_env = environment(root, cache, wheels, profile)
        variables = dict(os.environ, PYTHONPATH=str(release / "scorer/app"), PYTHONNOUSERSITE="1",
                         PYTHONSAFEPATH="1", PYTHONDONTWRITEBYTECODE="1",
                         KYNO_METRICS_RUNTIME=str(root / settings["paths"]["score_state"]))
        check = subprocess.run([python_env / "bin/python", "-B", release / "scorer/app/run.py", "doctor"],
                               capture_output=True, env=variables, check=False, timeout=120)
        if check.returncode or json.loads(check.stdout).get("ready") is not True:
            raise ValueError("Scorer self-check failed: " + (check.stderr or check.stdout).decode(errors="replace")[:1500])
        link_managed(core, python_env)
        activate(root, release)
        print(f"Core scorer ready: {root}/current/bin/kyno-score", flush=True)
        for metric in dict.fromkeys(args.features):
            if metric != "esmfold2":
                print(f"Installing {metric} and checking an offline example...", flush=True)
                install_optional(metric, root, cache, release, assets, wheels, info["recipe_sha256"])
                print(f"{metric} ready", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path("/opt/ai/kyno"), help="installation directory")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "kyno/downloads"
    parser.add_argument("--cache", type=Path, default=cache, help="reusable verified download cache")
    parser.add_argument("--with", dest="features", nargs="+", choices=FEATURES, default=[], action="extend",
                        help="optional features to install")
    parser.add_argument("--plan", action="store_true", help="show first-install downloads without changing the system")
    args = parser.parse_args()
    with ZipFile(sys.argv[0]) as archive:
        wheels = json.loads(archive.read("online_wheels.json"))
        assets = json.loads(archive.read("online_assets.json"))
        wheel_names = set(wheels["profiles"]["core"])
        prefixes = []
        for feature in set(args.features):
            wheel_names.update(wheels["profiles"].get(feature, []))
            if feature in FEATURES[1:]:
                prefixes.append({"voroif": "voro/", "abag_rank": "abag/", "deeprank_ab": "deep/"}[feature])
        total = sum(wheels["files"][name]["bytes"] for name in wheel_names)
        total += sum(v["bytes"] for name, v in assets.items() if name.startswith(tuple(prefixes)))
        print(f"KYNO core + {', '.join(dict.fromkeys(args.features)) or 'no add-ons'}; first download {total:,} bytes"
              + (" plus the official CPU Docker image" if "deeprank_ab" in args.features else ""), flush=True)
        if "abag_rank" in args.features:
            print("ABAG-Rank pretrained weights: CC BY-NC 4.0. See the authors' license for commercial use.", flush=True)
        if args.plan:
            return
        if sys.platform != "linux" or platform.machine() != "x86_64" or sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
            raise ValueError("This release requires x86_64 Linux, CPython 3.12 and python3.12-venv.")
        if os.geteuid() == 0:
            raise ValueError("Use the non-root account that owns the prediction tasks. See the install guide for /opt/ai/kyno.")
        name, version = platform.libc_ver()
        if name != "glibc" or tuple(int(s) for s in version.split(".")[:2]) < (2, 28):
            raise ValueError("This release requires glibc 2.28 or newer.")
        install(args, archive)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        sys.exit(f"KYNO install: {exc}")
