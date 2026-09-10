from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import yaml

from .af3_extract import extract_af3_files
from .boltz_extract import extract_boltz_files
from .boltz_runner import (
    BoltzProviderConfig,
    BoltzRunOptions,
    build_boltz_command,
    inspect_boltz_environment,
    run_boltz_prediction,
)
from .candidates import load_private_candidates, prepare_candidates
from .fab_workflow import analyse_fab_results
from .numbering import number_candidates_strict
from .workspace import initialize_run
from .workspace_paths import KynoWorkspacePaths, default_nanobody_root

COMMANDS = (
    "init-run",
    "prepare-candidates",
    "number-candidates",
    "analyse-fab",
    "boltz-check",
    "predict-boltz",
    "extract-boltz-files",
    "extract-af3-files",
)


def build_parser() -> argparse.ArgumentParser:
    workspace_paths = KynoWorkspacePaths.from_root(default_nanobody_root())
    parser = argparse.ArgumentParser(prog="il18-screen", description="KYNO research workflow tools")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in COMMANDS:
        subparser = subparsers.add_parser(command)
        if command == "init-run":
            subparser.add_argument("--run-id", required=True)
            subparser.add_argument(
                "--backend",
                choices=("af3", "boltz", "structures", "other"),
                required=True,
            )
            subparser.add_argument("--description", default="")
            subparser.add_argument(
                "--workspace-root",
                default=str(workspace_paths.analysis_workspace),
            )
            subparser.add_argument("--dry-run", action="store_true")
            continue
        if command == "prepare-candidates":
            subparser.add_argument("--input", required=True)
            subparser.add_argument(
                "--output-dir",
                default=str(workspace_paths.navigator / "prepared" / "candidates"),
            )
            subparser.add_argument("--minimum-length", type=int, default=90)
            subparser.add_argument("--maximum-length", type=int, default=150)
            continue
        if command == "number-candidates":
            subparser.add_argument("--private-manifest", required=True)
            subparser.add_argument(
                "--output-dir",
                default=str(workspace_paths.navigator / "prepared" / "numbering"),
            )
            subparser.add_argument("--candidate-id")
            subparser.add_argument("--limit", type=int)
            continue
        if command == "analyse-fab":
            subparser.add_argument("--af3-results", required=True)
            subparser.add_argument("--candidate-manifest", required=True)
            subparser.add_argument("--config", default="config/fab_analysis.yaml")
            subparser.add_argument("--output-dir", required=True)
            subparser.add_argument("--run-freesasa", action="store_true")
            continue
        if command in {"boltz-check", "predict-boltz"}:
            subparser.add_argument(
                "--provider",
                choices=("auto", "wsl", "native"),
                default="auto",
            )
            subparser.add_argument("--wsl-distribution", default="Ubuntu-24.04")
            subparser.add_argument("--boltz-executable", default="")
            subparser.add_argument("--cache", default="")
            if command == "predict-boltz":
                subparser.add_argument("--input", required=True)
                subparser.add_argument("--output-dir", required=True)
                subparser.add_argument(
                    "--preset",
                    choices=("quick", "standard", "thorough"),
                    default="standard",
                )
                subparser.add_argument("--accelerator", choices=("gpu", "cpu"), default="gpu")
                subparser.add_argument("--preprocessing-threads", type=int, default=4)
                subparser.add_argument("--output-format", choices=("mmcif", "pdb"), default="mmcif")
                subparser.add_argument("--seed", type=int, default=42)
                subparser.add_argument("--allow-kernels", action="store_true")
                subparser.add_argument("--override", action="store_true")
                subparser.add_argument(
                    "--retain-top-model-only",
                    action="store_true",
                    help="完整计算5个模型并排名，成功后只保留model_0；只节省磁盘",
                )
                subparser.add_argument(
                    "--remove-processed",
                    action="store_true",
                    help="任务成功后删除processed中间目录",
                )
                subparser.add_argument("--dry-run", action="store_true")
            continue
        if command == "extract-boltz-files":
            subparser.add_argument("--source", required=True)
            subparser.add_argument("--destination", required=True)
            subparser.add_argument("--candidate-manifest", required=True)
            subparser.add_argument("--config", default="config/fab_analysis.yaml")
            subparser.add_argument("--overwrite", action="store_true")
            subparser.add_argument("--dry-run", action="store_true")
            continue
        if command == "extract-af3-files":
            subparser.add_argument("--source", required=True)
            subparser.add_argument("--destination", required=True)
            subparser.add_argument("--include-full-confidences", action="store_true")
            subparser.add_argument("--overwrite", action="store_true")
            subparser.add_argument("--dry-run", action="store_true")
            subparser.add_argument("--candidate-manifest")
            subparser.add_argument("--mapping-output")
            continue
    return parser


def _run_fab_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    target = str(raw.get("target", {}).get("sequence", "")).replace(" ", "").upper()
    if not target:
        raise ValueError("Fab analysis requires target.sequence in the YAML config")
    result = analyse_fab_results(
        Path(args.af3_results).resolve(),
        Path(args.candidate_manifest).resolve(),
        target,
        Path(args.output_dir).resolve(),
        run_freesasa=args.run_freesasa,
        settings=raw,
    )
    print(
        f"三链Fab分析完成：发现 {result['pose_count']} 个姿势，"
        f"成功 {result['successful_pose_count']}，失败 {result['failed_pose_count']}；"
        f"输出目录 {result['output_dir']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init-run":
            result = initialize_run(
                Path(args.workspace_root),
                args.run_id,
                args.backend,
                args.description,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "prepare-candidates":
            summary = prepare_candidates(
                Path(args.input).resolve(),
                Path(args.output_dir).resolve(),
                minimum_length=args.minimum_length,
                maximum_length=args.maximum_length,
            )
            print(
                f"候选预处理完成：接受 {summary.accepted}，拒绝 {summary.rejected}，"
                f"警告 {summary.warnings}；输出目录 {summary.output_dir}"
            )
            return 0
        if args.command == "number-candidates":
            candidates = load_private_candidates(Path(args.private_manifest).resolve())
            if args.candidate_id:
                candidates = [item for item in candidates if item.candidate_id == args.candidate_id]
            if args.limit is not None:
                candidates = candidates[: args.limit]
            if not candidates:
                raise ValueError("No candidates selected for numbering")
            numbered = number_candidates_strict(
                candidates,
                "imgt",
                Path(args.output_dir).resolve(),
                allowed_chain_types={"H"},
            )
            succeeded = sum(item.status == "numbered" for item in numbered.values())
            print(f"真实编号完成：成功 {succeeded}，失败 {len(numbered) - succeeded}")
            return 0
        if args.command == "analyse-fab":
            return _run_fab_command(args)
        if args.command in {"boltz-check", "predict-boltz"}:
            provider = BoltzProviderConfig(
                provider=args.provider,
                wsl_distribution=args.wsl_distribution,
                executable=args.boltz_executable,
                cache_dir=args.cache,
            )
            if args.command == "boltz-check":
                status = inspect_boltz_environment(provider)
                print(json.dumps(asdict(status), ensure_ascii=False, indent=2))
                return 0 if status.available else 2
            options = BoltzRunOptions(
                input_path=args.input,
                output_dir=args.output_dir,
                preset=args.preset,
                accelerator=args.accelerator,
                preprocessing_threads=args.preprocessing_threads,
                output_format=args.output_format,
                seed=args.seed,
                no_kernels=not args.allow_kernels,
                override=args.override,
                retain_top_model_only=args.retain_top_model_only,
                remove_processed=args.remove_processed,
            )
            if args.dry_run:
                status = inspect_boltz_environment(provider)
                if status.available:
                    provider = BoltzProviderConfig(
                        provider=status.provider,
                        wsl_distribution=provider.wsl_distribution,
                        executable=status.executable,
                        cache_dir=status.cache_dir,
                    )
                command = build_boltz_command(provider, options)
                print(json.dumps(command, ensure_ascii=False, indent=2))
                return 0
            boltz_run_result = run_boltz_prediction(provider, options, callback=print)
            print(json.dumps(asdict(boltz_run_result), ensure_ascii=False, indent=2))
            return 0
        if args.command == "extract-boltz-files":
            config_path = Path(args.config).resolve()
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            target = str(raw.get("target", {}).get("sequence", "")).replace(" ", "").upper()
            if not target:
                raise ValueError("Boltz extraction requires target.sequence in the YAML config")
            result = extract_boltz_files(
                Path(args.source),
                Path(args.destination),
                Path(args.candidate_manifest),
                target,
                overwrite=args.overwrite,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "extract-af3-files":
            result = extract_af3_files(
                Path(args.source),
                Path(args.destination),
                include_full_confidences=args.include_full_confidences,
                overwrite=args.overwrite,
                dry_run=args.dry_run,
                candidate_manifest=(
                    Path(args.candidate_manifest) if args.candidate_manifest else None
                ),
                mapping_output=Path(args.mapping_output) if args.mapping_output else None,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        raise ValueError(f"unsupported command: {args.command}")
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
