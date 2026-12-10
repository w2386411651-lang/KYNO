from pathlib import Path
import argparse
import importlib.metadata
import json
import os
import sys
from .io import Invalid, read_json, sha


def parameters(path):
    p = read_json(path)
    expected = {"schema_version", "pae_cutoffs_A", "contact_cutoff_A", "lis_cutoff_A", "max_tokens", "max_file_bytes", "max_models", "threads", "nice_increment"}
    if (set(p) != expected or p["schema_version"] != 1 or p["pae_cutoffs_A"] != [10., 15.] or
            p["contact_cutoff_A"] != 8 or p["lis_cutoff_A"] != 12 or p["threads"] != 1 or p["nice_increment"] != 10):
        raise Invalid("unsupported_parameter_contract")
    if any(type(p[k]) is not int or p[k] <= 0 for k in ("max_tokens", "max_file_bytes", "max_models")):
        raise Invalid("invalid_resource_limit")
    return p


def doctor(base):
    import numpy
    import Bio
    provenance = read_json(base / "vendor/ipsae/SOURCE.json")
    if sha(base / "vendor/ipsae/ipsae.py") != provenance["sha256"]:
        raise Invalid("vendored_author_source_sha256_mismatch")
    deps = {n: importlib.metadata.version(n) for n in ("numpy", "biopython")}
    try:
        import torch
        torch.set_num_threads(1)
        deps["torch"] = torch.__version__
        if torch.cuda.is_initialized():
            raise Invalid("gpu_was_initialized")
    except ImportError:
        deps["torch"] = "absent_esm_unavailable"
    from .metric_registry import METRICS
    from .score_store import DATABASE, SCHEMA_VERSION, write
    with write() as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise Invalid("score_database_self_check_failed")
    return {"ready": True, "python": sys.version.split()[0], "dependencies": deps,
            "score_database": DATABASE, "database_schema": SCHEMA_VERSION, "metrics": sorted(METRICS),
            "gpu_initialized": False, "cpu_threads": 1, "default_parameters": parameters(base / "config/defaults.json")}


def main(argv=None):
    p = argparse.ArgumentParser(description="KYNO CPU interface metrics")
    p.add_argument("command", choices=["doctor", "run", "validate", "verify-results", "desktop-rpc", "desktop-worker", "score-worker", "publish-scores", "import-previous-scores"])
    p.add_argument("--apply", action="store_true", help="apply a checked previous-score import")
    p.add_argument("--check-only", action="store_true")
    p.add_argument("--results", type=Path)
    p.add_argument("--task-root", type=Path)
    p.add_argument("--request", type=Path)
    from .desktop import RUNTIME
    p.add_argument("--runtime", type=Path, default=RUNTIME)
    base = Path(__file__).resolve().parents[2]
    p.add_argument("--config", type=Path, default=base / "config/defaults.json")
    args = p.parse_args(argv)
    try:
        if args.command == "import-previous-scores":
            from .import_previous import import_plan
            if not args.request or (args.apply and args.check_only):
                raise Invalid("previous_score_plan_required")
            if args.apply and os.name == "posix" and os.geteuid() == 0:
                raise Invalid("run_as_task_owner_not_root")
            answer = import_plan(read_json(args.request), apply=args.apply)
        elif args.command == "publish-scores":
            from .score_delivery import publish_delivery
            if not args.task_root or not args.request or not args.results:
                raise Invalid("task_manifest_and_delivery_required")
            if os.name == "posix" and os.geteuid() == 0 and not args.check_only:
                raise Invalid("run_as_task_owner_not_root")
            answer = publish_delivery(args.task_root, args.request, args.results, check_only=args.check_only)
        elif args.command == 'desktop-rpc':
            from .desktop import rpc
            raw = sys.stdin.buffer.read(128 * 1024**2 + 1)
            if len(raw) > 128 * 1024**2:
                raise Invalid('desktop_request_too_large')
            answer = rpc(json.loads(raw), args.runtime)
        elif args.command == 'score-worker':
            from .score_jobs import worker
            answer = worker(args.runtime, parameters(args.config))
        elif args.command == 'desktop-worker':
            from .desktop import worker, root_path
            answer = worker(root_path(str(args.task_root)), args.runtime, parameters(args.config))
        elif args.command == "doctor":
            answer = doctor(base)
        elif args.command == "verify-results":
            from .batch import verify_results
            if not args.results:
                raise Invalid("results_directory_required")
            answer = verify_results(args.results)
        else:
            from .batch import run, validate_request
            from .io import checked_path
            if not args.task_root or not args.request:
                raise Invalid("task_root_and_request_required")
            root = args.task_root.absolute()
            request_path = args.request.absolute()
            if not request_path.is_relative_to(root):
                raise Invalid("request_must_be_inside_task")
            if request_path.is_relative_to(root / "analysis/interface_metrics"):
                raise Invalid("request_overlaps_analysis_output")
            request = read_json(checked_path(root, request_path.relative_to(root).as_posix()), 128 * 1024 * 1024)
            params = parameters(args.config)
            validate_request(request, params)
            if args.command == "validate":
                from .io import verified_file
                for m in request["models"]:
                    for spec in m["files"].values():
                        verified_file(root, spec, params["max_file_bytes"])
                answer = {"valid": True, "models": len(request["models"]), "writes": 0}
            else:
                if os.name == "posix" and os.geteuid() == 0:
                    raise Invalid("run_as_task_owner_not_root")
                answer = run(root, request, args.runtime, params)
        print(json.dumps(answer, ensure_ascii=False, allow_nan=False))
        return 0 if args.command == 'desktop-rpc' else answer.get("exit_code", 0)
    except KeyboardInterrupt:
        print(json.dumps({"state": "interrupted", "reason": "operator_interrupted"}))
        return 130
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Invalid) else type(exc).__name__
        print(json.dumps({"state": "failed", "reason": reason}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
