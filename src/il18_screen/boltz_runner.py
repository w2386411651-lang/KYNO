"""Portable Boltz-2 input preparation and execution support."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import gemmi
import yaml

from .prediction_package import publish_prediction_package
from .text_table_tool import (
    ParsedTextTable,
    detect_name_column,
    detect_protein_sequence_column,
)

MsaMode = Literal["empty", "auto"]
ProviderName = Literal["auto", "wsl", "native"]
PresetName = Literal["quick", "standard", "thorough"]
_STANDARD_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")
_CONSOLE_PROGRESS_PERCENT = re.compile(r"(?<!\d)(\d{1,3})%(?!\d)")
_PRESETS: dict[PresetName, tuple[int, int, int]] = {
    "quick": (1, 50, 1),
    "standard": (3, 200, 5),
    "thorough": (5, 300, 5),
}


@dataclass(frozen=True)
class BoltzProviderConfig:
    """Location of an independently installed Boltz runtime."""

    provider: ProviderName = "auto"
    wsl_distribution: str = "Ubuntu-24.04"
    executable: str = ""
    cache_dir: str = ""


@dataclass(frozen=True)
class BoltzRunOptions:
    """Hardware-safe defaults for one Boltz prediction job."""

    input_path: str | Path
    output_dir: str | Path
    preset: PresetName = "standard"
    accelerator: Literal["gpu", "cpu"] = "gpu"
    devices: int = 1
    max_parallel_samples: int = 1
    num_workers: int = 0
    preprocessing_threads: int = 4
    output_format: Literal["mmcif", "pdb"] = "mmcif"
    seed: int | None = 42
    recycling_steps: int | None = None
    sampling_steps: int | None = None
    diffusion_samples: int | None = None
    no_kernels: bool = True
    override: bool = False
    use_msa_server: bool = False
    use_potentials: bool = False
    write_full_pae: bool = False
    write_full_pde: bool = False
    retain_top_model_only: bool = False
    remove_processed: bool = False
    include_logs: bool = False


@dataclass(frozen=True)
class BoltzEnvironmentStatus:
    """User-facing result of checking one Boltz execution provider."""

    provider: Literal["wsl", "native"]
    available: bool
    executable: str = ""
    cache_dir: str = ""
    version: str = ""
    gpu_available: bool = False
    cuda_kernels_available: bool | None = None
    gpu_name: str = ""
    gpu_memory_gb: float | None = None
    model_ready: bool = False
    message: str = ""


@dataclass(frozen=True)
class BoltzRunResult:
    provider: Literal["wsl", "native"]
    output_dir: str
    return_code: int
    cancelled: bool


@dataclass(frozen=True)
class BoltzTemplateInputFiles:
    """Portable Boltz YAML package containing its structural template asset."""

    input_dir: Path
    input_yaml: Path
    template_file: Path


def parse_boltz_progress_percent(message: str) -> int | None:
    """Extract a trustworthy 0–100 percentage from streamed Boltz/tqdm output."""

    matches = _CONSOLE_PROGRESS_PERCENT.findall(message)
    if not matches:
        return None
    value = int(matches[-1])
    return value if 0 <= value <= 100 else None


def boltz_runtime_parameters(options: BoltzRunOptions) -> tuple[int, int, int]:
    recycling_steps, sampling_steps, preset_samples = _PRESETS[options.preset]
    if options.recycling_steps is not None:
        recycling_steps = options.recycling_steps
    if options.sampling_steps is not None:
        sampling_steps = options.sampling_steps
    # “只保留第一名”是完成后的磁盘精简，不得偷换成只计算一个样本。
    diffusion_samples = (
        options.diffusion_samples
        if options.diffusion_samples is not None
        else (5 if options.retain_top_model_only else preset_samples)
    )
    for label, value in (
        ("recycling_steps", recycling_steps),
        ("sampling_steps", sampling_steps),
        ("diffusion_samples", diffusion_samples),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"Boltz-2 {label} 必须是大于 0 的整数")
    return recycling_steps, sampling_steps, diffusion_samples


def _protein_sequence(value: str, *, label: str) -> str:
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    sequence = "".join(line for line in lines if not line.startswith(">"))
    sequence = "".join(sequence.split()).upper().rstrip("*")
    invalid = sorted(set(sequence) - _STANDARD_AMINO_ACIDS)
    if len(sequence) < 20 or invalid:
        detail = f"，含无效字符：{''.join(invalid)}" if invalid else ""
        raise ValueError(f"{label}不是有效的蛋白质序列（至少20 aa{detail}）")
    return sequence


def _safe_name(value: str, fallback: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_.-")
    return safe or fallback


def _resolved_provider(provider: ProviderName) -> Literal["wsl", "native"]:
    if provider == "auto":
        return "wsl" if sys.platform == "win32" else "native"
    return provider


def windows_to_wsl_path(path: str | Path, *, distribution: str) -> str:
    """Translate drive and WSL UNC paths without requiring a running shell."""

    value = str(path).strip()
    if value.startswith("/"):
        return value
    normalised = value.replace("\\", "/")
    lowered = normalised.lower()
    for prefix in ("//wsl.localhost/", "//wsl$/"):
        if lowered.startswith(prefix):
            remainder = normalised[len(prefix) :]
            distro, separator, linux_path = remainder.partition("/")
            if not separator:
                return "/"
            if distro.casefold() != distribution.casefold():
                raise ValueError(f"路径属于 WSL 发行版 {distro}，当前选择的是 {distribution}")
            return "/" + linux_path.lstrip("/")
    if re.match(r"^[A-Za-z]:/", normalised):
        drive = normalised[0].lower()
        return f"/mnt/{drive}/{normalised[3:]}"
    return normalised


def validate_boltz_yaml_input(path: str | Path) -> int:
    """Confirm that a local prediction input is one YAML file or a YAML batch folder."""

    candidate = Path(path)
    if not candidate.exists():
        raise FileNotFoundError(f"找不到 Boltz-2 输入：{candidate}")
    if candidate.is_file():
        if candidate.suffix.casefold() not in {".yaml", ".yml"}:
            raise ValueError("Boltz-2 预测输入必须是标准 YAML（.yaml 或 .yml），不是 TXT 或 JSON")
        return 1
    if not candidate.is_dir():
        raise ValueError("Boltz-2 输入必须是一个 YAML 文件或包含 YAML 文件的文件夹")
    yaml_count = sum(
        1 for item in candidate.iterdir() if item.suffix.casefold() in {".yaml", ".yml"}
    )
    if yaml_count == 0:
        raise ValueError("所选文件夹中没有 Boltz-2 YAML（.yaml 或 .yml）输入文件")
    return yaml_count


def build_boltz_command(
    provider: BoltzProviderConfig,
    options: BoltzRunOptions,
) -> list[str]:
    """Build an argv-only Boltz command suitable for subprocess execution."""

    resolved_provider = _resolved_provider(provider.provider)
    executable = provider.executable.strip() or "boltz"
    cache_dir = provider.cache_dir.strip()
    input_path = str(options.input_path)
    output_dir = str(options.output_dir)
    if resolved_provider == "wsl":
        input_path = windows_to_wsl_path(input_path, distribution=provider.wsl_distribution)
        output_dir = windows_to_wsl_path(output_dir, distribution=provider.wsl_distribution)

    recycling_steps, sampling_steps, diffusion_samples = boltz_runtime_parameters(options)
    boltz_arguments = [
        executable,
        "predict",
        input_path,
        "--out_dir",
        output_dir,
        "--accelerator",
        options.accelerator,
        "--devices",
        str(options.devices),
        "--recycling_steps",
        str(recycling_steps),
        "--sampling_steps",
        str(sampling_steps),
        "--diffusion_samples",
        str(diffusion_samples),
        "--max_parallel_samples",
        str(options.max_parallel_samples),
        "--num_workers",
        str(options.num_workers),
        "--preprocessing-threads",
        str(options.preprocessing_threads),
        "--output_format",
        options.output_format,
    ]
    if cache_dir:
        boltz_arguments.extend(["--cache", cache_dir])
    if options.no_kernels:
        boltz_arguments.append("--no_kernels")
    if options.override:
        boltz_arguments.append("--override")
    if options.seed is not None:
        boltz_arguments.extend(["--seed", str(options.seed)])
    if options.use_msa_server:
        boltz_arguments.append("--use_msa_server")
    if options.use_potentials:
        boltz_arguments.append("--use_potentials")
    if options.write_full_pae:
        boltz_arguments.append("--write_full_pae")
    if options.write_full_pde:
        boltz_arguments.append("--write_full_pde")

    if resolved_provider == "wsl":
        prefix = [
            "wsl.exe",
            "-d",
            provider.wsl_distribution,
            "--",
        ]
        if cache_dir:
            prefix.extend(["env", f"BOLTZ_CACHE={cache_dir}"])
        return prefix + boltz_arguments
    return boltz_arguments


def _run_capture(command: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _wsl_command(distribution: str, *arguments: str) -> list[str]:
    return ["wsl.exe", "-d", distribution, "--", *arguments]


def _wsl_home(distribution: str) -> str:
    result = _run_capture(_wsl_command(distribution, "sh", "-lc", 'printf "%s" "$HOME"'))
    return result.stdout.strip() if result.returncode == 0 else ""


def _expand_wsl_home(value: str, home: str) -> str:
    if value == "~":
        return home
    if value.startswith("~/"):
        return home.rstrip("/") + "/" + value[2:]
    if value.startswith("$HOME/"):
        return home.rstrip("/") + "/" + value[6:]
    return value


def _inspect_python_runtime(
    command_prefix: list[str],
    python_executable: str,
) -> tuple[str, bool, str, float | None]:
    script = (
        "import importlib.metadata,json,torch;"
        "p=torch.cuda.get_device_properties(0) if torch.cuda.is_available() else None;"
        "print(json.dumps({"
        "'version':importlib.metadata.version('boltz'),"
        "'cuda':torch.cuda.is_available(),"
        "'gpu':torch.cuda.get_device_name(0) if torch.cuda.is_available() else '',"
        "'memory':round(p.total_memory/1024**3,1) if p else None"
        "}))"
    )
    result = _run_capture([*command_prefix, python_executable, "-c", script], timeout=45)
    if result.returncode != 0:
        return "", False, "", None
    try:
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return "", False, "", None
    return (
        str(payload.get("version", "")),
        bool(payload.get("cuda", False)),
        str(payload.get("gpu", "")),
        float(payload["memory"]) if payload.get("memory") is not None else None,
    )


def _inspect_cuda_kernels(
    command_prefix: list[str],
    python_executable: str,
) -> bool:
    script = (
        "import importlib.util;"
        "required=('cuequivariance_torch','cuequivariance_ops_torch');"
        "print(int(all(importlib.util.find_spec(name) is not None for name in required)))"
    )
    result = _run_capture([*command_prefix, python_executable, "-c", script], timeout=30)
    return result.returncode == 0 and result.stdout.strip().splitlines()[-1:] == ["1"]


def resolve_boltz_run_options(
    status: BoltzEnvironmentStatus,
    options: BoltzRunOptions,
) -> tuple[BoltzRunOptions, str]:
    """Fall back safely when a local CUDA-kernel installation is unavailable."""

    if (
        options.accelerator == "gpu"
        and not options.no_kernels
        and status.cuda_kernels_available is False
    ):
        return (
            replace(options, no_kernels=True),
            "本地环境未安装 cuEquivariance CUDA 加速组件；"
            "本次已自动使用 Boltz-2 兼容模式继续运行，速度可能较慢。",
        )
    return options, ""


def inspect_boltz_environment(
    provider: BoltzProviderConfig,
) -> BoltzEnvironmentStatus:
    """Check Boltz, CUDA and model files without modifying the computer."""

    resolved_provider = _resolved_provider(provider.provider)
    if resolved_provider == "native":
        requested = provider.executable.strip()
        executable = (
            str(Path(requested).expanduser().resolve())
            if requested and Path(requested).expanduser().is_file()
            else shutil.which(requested or "boltz") or ""
        )
        if not executable:
            return BoltzEnvironmentStatus(
                provider="native",
                available=False,
                message="未找到本机 Boltz 可执行程序，请先安装或填写正确路径。",
            )
        cache = provider.cache_dir.strip()
        if cache:
            cache_path = Path(cache).expanduser()
        else:
            project_cache = Path.home() / "boltz2" / "cache"
            cache_path = project_cache if project_cache.is_dir() else Path.home() / ".boltz"
        python_executable = str(Path(executable).with_name("python"))
        version, cuda, gpu_name, memory = _inspect_python_runtime([], python_executable)
        cuda_kernels = _inspect_cuda_kernels([], python_executable) if cuda else False
        model_ready = all(
            (cache_path / filename).is_file()
            for filename in ("boltz2_conf.ckpt", "boltz2_aff.ckpt")
        )
        return BoltzEnvironmentStatus(
            provider="native",
            available=True,
            executable=executable,
            cache_dir=str(cache_path),
            version=version,
            gpu_available=cuda,
            cuda_kernels_available=cuda_kernels,
            gpu_name=gpu_name,
            gpu_memory_gb=memory,
            model_ready=model_ready,
            message="本机 Boltz 环境可用。",
        )

    if not shutil.which("wsl.exe"):
        return BoltzEnvironmentStatus(
            provider="wsl",
            available=False,
            message="未检测到 WSL，请安装 WSL2，或改用本机/Linux 运行方式。",
        )
    distribution = provider.wsl_distribution.strip()
    distro_check = _run_capture(["wsl.exe", "-l", "-q"])
    distributions = {
        line.strip().replace("\x00", "").casefold()
        for line in distro_check.stdout.splitlines()
        if line.strip().replace("\x00", "")
    }
    if distribution.casefold() not in distributions:
        return BoltzEnvironmentStatus(
            provider="wsl",
            available=False,
            message=f"没有找到 WSL 发行版 {distribution}。",
        )
    home = _wsl_home(distribution)
    requested = _expand_wsl_home(provider.executable.strip(), home)
    if requested:
        executable_check = _run_capture(_wsl_command(distribution, "test", "-x", requested))
        executable = requested if executable_check.returncode == 0 else ""
    else:
        executable = ""
        for candidate in (
            f"{home}/boltz2/environment/venv/bin/boltz",
            f"{home}/.local/bin/boltz",
        ):
            found = _run_capture(_wsl_command(distribution, "test", "-x", candidate))
            if found.returncode == 0:
                executable = candidate
                break
        if not executable:
            found = _run_capture(_wsl_command(distribution, "sh", "-lc", "command -v boltz"))
            executable = found.stdout.strip() if found.returncode == 0 else ""
    if not executable:
        return BoltzEnvironmentStatus(
            provider="wsl",
            available=False,
            message=f"在 {distribution} 中没有找到 Boltz，请填写安装环境中的 boltz 路径。",
        )

    requested_cache = _expand_wsl_home(provider.cache_dir.strip(), home)
    if requested_cache:
        cache_dir = requested_cache
    else:
        preferred = f"{home}/boltz2/cache"
        preferred_check = _run_capture(_wsl_command(distribution, "test", "-d", preferred))
        cache_dir = preferred if preferred_check.returncode == 0 else f"{home}/.boltz"
    python_executable = str(Path(executable).with_name("python")).replace("\\", "/")
    version, cuda, gpu_name, memory = _inspect_python_runtime(
        _wsl_command(distribution), python_executable
    )
    cuda_kernels = (
        _inspect_cuda_kernels(_wsl_command(distribution), python_executable) if cuda else False
    )
    model_check = _run_capture(
        _wsl_command(
            distribution,
            "test",
            "-f",
            f"{cache_dir}/boltz2_conf.ckpt",
            "-a",
            "-f",
            f"{cache_dir}/boltz2_aff.ckpt",
        )
    )
    return BoltzEnvironmentStatus(
        provider="wsl",
        available=True,
        executable=executable,
        cache_dir=cache_dir,
        version=version,
        gpu_available=cuda,
        cuda_kernels_available=cuda_kernels,
        gpu_name=gpu_name,
        gpu_memory_gb=memory,
        model_ready=model_check.returncode == 0,
        message=f"{distribution} 中的 Boltz 环境可用。",
    )


def run_boltz_prediction(
    provider: BoltzProviderConfig,
    options: BoltzRunOptions,
    *,
    callback: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    process_started: Callable[[subprocess.Popen[str]], None] | None = None,
) -> BoltzRunResult:
    """Run Boltz with streamed text output and cooperative cancellation."""

    status = inspect_boltz_environment(provider)
    if not status.available:
        raise RuntimeError(status.message)
    if options.accelerator == "gpu" and not status.gpu_available:
        raise RuntimeError("当前 Boltz 环境没有可用的 CUDA GPU，请改用 CPU 或检查显卡驱动。")
    resolved_provider = BoltzProviderConfig(
        provider=status.provider,
        wsl_distribution=provider.wsl_distribution,
        executable=status.executable,
        cache_dir=status.cache_dir,
    )
    effective_options, compatibility_warning = resolve_boltz_run_options(status, options)
    if compatibility_warning and callback is not None:
        callback(compatibility_warning)
    output_root = Path(options.output_dir).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    task_name = boltz_task_name_from_input(options.input_path)
    final_output = output_root / task_name
    if final_output.exists() and any(final_output.iterdir()) and not options.override:
        raise FileExistsError(
            f"同名结果任务已存在：{final_output}。请更改输入/任务名称，或明确启用覆盖。"
        )
    native_output = Path(
        tempfile.mkdtemp(prefix=f".kyno-native-{task_name}-", dir=output_root)
    )
    published_output = Path(
        tempfile.mkdtemp(prefix=f".kyno-published-{task_name}-", dir=output_root)
    )
    execution_input, working_directory, yaml_staging = _stage_boltz_yaml_inputs(
        options.input_path
    )
    effective_options = replace(
        effective_options,
        input_path=execution_input,
        output_dir=native_output,
    )
    command = build_boltz_command(resolved_provider, effective_options)
    environment = os.environ.copy()
    if status.provider == "native" and status.cache_dir:
        environment["BOLTZ_CACHE"] = status.cache_dir

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    log_handle = None
    try:
        if options.include_logs:
            logs_dir = native_output / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_handle = (logs_dir / "boltz.log").open("w", encoding="utf-8", newline="\n")
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=environment,
            cwd=working_directory,
            creationflags=creation_flags,
        )
        if process_started is not None:
            process_started(process)
        if callback is not None:
            callback(f"已启动 Boltz-2（进程 {process.pid}）")

        cancelled = False
        assert process.stdout is not None
        while True:
            line = process.stdout.readline()
            if line:
                if log_handle is not None:
                    log_handle.write(line)
                    log_handle.flush()
                if callback is not None:
                    callback(line.rstrip())
            if cancel_event is not None and cancel_event.is_set() and process.poll() is None:
                cancelled = True
                process.terminate()
            if not line and process.poll() is not None:
                break
        return_code = process.wait()
        if log_handle is not None:
            log_handle.close()
            log_handle = None
        if return_code != 0 and not cancelled:
            raise RuntimeError(f"Boltz-2运行失败，退出码{return_code}。请检查任务日志。")
        if not cancelled:
            publish_prediction_package(
                native_output,
                published_output,
                source_tool="Boltz-2",
                include_logs=options.include_logs,
                retain_top_model_only=options.retain_top_model_only,
            )
            _install_local_boltz_package(
                published_output,
                final_output,
                override=options.override,
            )
            if callback is not None:
                callback(f"统一结果已生成：{final_output / 'scores.xlsx'}")
        return BoltzRunResult(
            provider=status.provider,
            output_dir=str(final_output if not cancelled else output_root),
            return_code=return_code,
            cancelled=cancelled,
        )
    finally:
        if log_handle is not None:
            log_handle.close()
        shutil.rmtree(native_output, ignore_errors=True)
        shutil.rmtree(published_output, ignore_errors=True)
        if yaml_staging is not None:
            shutil.rmtree(yaml_staging, ignore_errors=True)


def _stage_boltz_yaml_inputs(
    input_path: str | Path,
) -> tuple[str | Path, Path | None, Path | None]:
    """Hide template assets from Boltz's YAML-directory validator.

    Boltz resolves relative template paths from the process working directory,
    but rejects any subdirectory found beside a YAML batch. A temporary folder
    containing only YAML copies satisfies both requirements.
    """

    source = Path(input_path).expanduser()
    if not source.exists():
        # Preserve native Linux paths supplied to the WSL provider.
        return input_path, None, None
    source = source.resolve()
    if source.is_file():
        return source, source.parent, None
    staging = Path(tempfile.mkdtemp(prefix="kyno-boltz-yaml-inputs-"))
    for yaml_path in sorted(source.iterdir()):
        if yaml_path.is_file() and yaml_path.suffix.casefold() in {".yaml", ".yml"}:
            shutil.copy2(yaml_path, staging / yaml_path.name)
    return staging, source, staging


def boltz_task_name_from_input(input_path: str | Path) -> str:
    """Return the stable local task name without mutating the selected input."""

    raw = str(input_path).rstrip("/\\")
    leaf = re.split(r"[/\\]", raw)[-1]
    leaf_path = Path(leaf)
    stem = leaf_path.stem if leaf_path.suffix.casefold() in {".yaml", ".yml"} else leaf
    return _safe_name(stem, "boltz_task")


def _install_local_boltz_package(
    published_output: Path,
    final_output: Path,
    *,
    override: bool,
) -> None:
    if final_output.exists():
        if any(final_output.iterdir()):
            if not override:
                raise FileExistsError(f"同名结果任务已存在：{final_output}")
            shutil.rmtree(final_output)
        else:
            final_output.rmdir()
    published_output.replace(final_output)


def write_boltz_protein_pair_yaml(
    output_dir: Path,
    *,
    job_name: str,
    target_name: str,
    target_sequence: str,
    binder_name: str,
    binder_sequence: str,
) -> Path:
    """Create one portable, two-protein Boltz YAML from manual GUI input."""

    requested_name = job_name.strip()
    if not requested_name:
        raise ValueError("请填写任务名称")
    target = _protein_sequence(target_sequence, label=f"靶蛋白 {target_name.strip() or 'A'}")
    binder = _protein_sequence(binder_sequence, label=f"候选链 {binder_name.strip() or 'B'}")
    path = Path(output_dir).expanduser() / f"{_safe_name(requested_name, 'boltz_manual')}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "sequences": [
            {"protein": {"id": "A", "sequence": target, "msa": "empty"}},
            {"protein": {"id": "B", "sequence": binder, "msa": "empty"}},
        ],
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def write_boltz_protein_complex_yaml(
    output_dir: Path,
    *,
    job_name: str,
    protein_chains: list[tuple[str, str]],
    msa_mode: MsaMode = "empty",
) -> Path:
    """Create one portable Boltz YAML for an arbitrary protein complex."""

    requested_name = job_name.strip()
    if not requested_name:
        raise ValueError("Boltz 复合物预测必须填写任务名称")
    if not protein_chains:
        raise ValueError("Boltz 预测至少需要一条蛋白链")
    if msa_mode not in {"empty", "auto"}:
        raise ValueError("未知的 Boltz MSA 模式")

    seen_ids: set[str] = set()
    sequences: list[dict[str, dict[str, str]]] = []
    for chain_id, sequence in protein_chains:
        normalized_id = str(chain_id).strip()
        if not normalized_id or not re.fullmatch(r"[A-Za-z0-9]+", normalized_id):
            raise ValueError(f"Boltz 查询链 ID 无效：{chain_id!r}")
        if normalized_id in seen_ids:
            raise ValueError(f"Boltz 查询链 ID 重复：{normalized_id}")
        seen_ids.add(normalized_id)
        protein = {
            "id": normalized_id,
            "sequence": _protein_sequence(
                sequence,
                label=f"蛋白链 {normalized_id}",
            ),
        }
        if msa_mode == "empty":
            protein["msa"] = "empty"
        sequences.append({"protein": protein})

    path = Path(output_dir).expanduser() / (
        f"{_safe_name(requested_name, 'boltz_complex')}.yaml"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "sequences": sequences}
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def write_boltz_multichain_template_yaml(
    output_dir: Path,
    *,
    job_name: str,
    protein_chains: list[tuple[str, str]],
    template_path: Path,
    template_mapping: list[tuple[str, str]],
    force_template: bool = False,
    template_threshold: float = 2.0,
) -> BoltzTemplateInputFiles:
    """Create a portable Boltz-2 package for one multichain protein template.

    Query chains omitted from ``template_mapping`` remain untemplated. This is
    the intended receptor-template/binder-prediction setup for STEAP1 A/B/C
    with a VHH D chain or antibody H/L chains.
    """

    requested_name = job_name.strip()
    if not requested_name:
        raise ValueError("多链模板预测必须填写任务名称")
    if not protein_chains:
        raise ValueError("多链模板预测至少需要一条蛋白链")

    normalised_chains: list[tuple[str, str]] = []
    seen_query_ids: set[str] = set()
    for chain_id, sequence in protein_chains:
        query_id = str(chain_id).strip()
        if not query_id or not re.fullmatch(r"[A-Za-z0-9]+", query_id):
            raise ValueError(f"Boltz 查询链 ID 无效：{chain_id!r}")
        if query_id in seen_query_ids:
            raise ValueError(f"Boltz 查询链 ID 重复：{query_id}")
        seen_query_ids.add(query_id)
        normalised_chains.append(
            (query_id, _protein_sequence(sequence, label=f"蛋白链 {query_id}"))
        )

    source_template = Path(template_path).expanduser().resolve()
    if not source_template.is_file():
        raise FileNotFoundError(f"找不到多链结构模板：{source_template}")
    suffix = source_template.suffix.casefold()
    if suffix not in {".cif", ".mmcif", ".pdb"}:
        raise ValueError("Boltz 多链模板必须是 CIF/mmCIF 或 PDB 文件")
    try:
        structure = gemmi.read_structure(str(source_template))
    except RuntimeError as exc:
        raise ValueError(f"无法读取多链结构模板：{source_template.name}") from exc
    if len(structure) == 0:
        raise ValueError("多链结构模板中没有模型")
    available_template_ids = {chain.name for chain in structure[0]}

    if not template_mapping:
        raise ValueError("多链结构模板至少需要一组查询链到模板链的映射")
    query_template_ids: list[str] = []
    source_template_ids: list[str] = []
    for query_chain, template_chain in template_mapping:
        query_id = str(query_chain).strip()
        template_id = str(template_chain).strip()
        if query_id not in seen_query_ids:
            raise ValueError(f"模板映射中的查询链不存在：{query_id}")
        if template_id not in available_template_ids:
            raise ValueError(
                f"模板文件中没有链 {template_id}；可用链："
                + ", ".join(sorted(available_template_ids))
            )
        if query_id in query_template_ids:
            raise ValueError(f"查询链 {query_id} 被重复映射到模板")
        query_template_ids.append(query_id)
        # Boltz splits each PDB chain into numbered polymer subchains (A1,
        # A2, ...). A conventional one-polymer-per-chain PDB therefore maps
        # the user-visible chain A to Boltz template chain A1.
        source_template_ids.append(
            f"{template_id}1" if suffix == ".pdb" else template_id
        )

    threshold = float(template_threshold)
    if force_template and not 0.1 <= threshold <= 50.0:
        raise ValueError("强制模板偏移阈值必须在 0.1–50.0 Å 之间")

    safe_name = _safe_name(requested_name, "boltz_multichain_template")
    input_dir = Path(output_dir).expanduser() / safe_name
    if input_dir.exists() and any(input_dir.iterdir()):
        raise FileExistsError(f"同名 Boltz 多链模板输入已存在：{input_dir}")
    templates_dir = input_dir / "templates"
    templates_dir.mkdir(parents=True, exist_ok=True)
    template_name = _safe_name(source_template.stem, "template") + suffix
    packaged_template = templates_dir / template_name
    if source_template != packaged_template.resolve():
        shutil.copy2(source_template, packaged_template)

    template_spec: dict[str, object] = {
        "cif" if suffix in {".cif", ".mmcif"} else "pdb": (
            f"templates/{packaged_template.name}"
        ),
        "chain_id": query_template_ids,
        "template_id": source_template_ids,
        "force": bool(force_template),
    }
    if force_template:
        template_spec["threshold"] = threshold
    payload = {
        "version": 1,
        "sequences": [
            {
                "protein": {
                    "id": chain_id,
                    "sequence": sequence,
                    "msa": "empty",
                }
            }
            for chain_id, sequence in normalised_chains
        ],
        "templates": [template_spec],
    }
    input_yaml = input_dir / f"{safe_name}.yaml"
    input_yaml.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return BoltzTemplateInputFiles(
        input_dir=input_dir,
        input_yaml=input_yaml,
        template_file=packaged_template,
    )


def write_boltz_protein_yaml_batch(
    output_dir: Path,
    table: ParsedTextTable,
    target_sequence: str,
    *,
    target_name: str = "target",
    sequence_column: int | None = None,
    name_column: int | None = None,
    name_prefix: str = "candidate",
    msa_mode: MsaMode = "empty",
) -> list[Path]:
    """Write one portable Boltz YAML input per protein-protein candidate."""

    if msa_mode not in {"empty", "auto"}:
        raise ValueError("未知的 Boltz MSA 模式")
    target = _protein_sequence(target_sequence, label=f"靶蛋白 {target_name}")
    sequence_index = (
        detect_protein_sequence_column(table) if sequence_column is None else sequence_column
    )
    if not 0 <= sequence_index < len(table.headers):
        raise ValueError("候选序列列超出表格范围")
    resolved_name_column = (
        detect_name_column(table, sequence_column=sequence_index)
        if name_column is None
        else name_column
    )
    if resolved_name_column is not None and not 0 <= resolved_name_column < len(table.headers):
        raise ValueError("候选名称列超出表格范围")
    if not table.rows:
        raise ValueError("表格中没有可导出的候选序列")

    output_dir.mkdir(parents=True, exist_ok=True)
    used_names: dict[str, int] = {}
    paths: list[Path] = []
    for row_number, row in enumerate(table.rows, start=1):
        candidate = _protein_sequence(row[sequence_index], label=f"第 {row_number} 行候选序列")
        requested = row[resolved_name_column].strip() if resolved_name_column is not None else ""
        fallback_name = f"{_safe_name(name_prefix, 'candidate')}_{row_number:04d}"
        base_name = _safe_name(requested, fallback_name)
        occurrence = used_names.get(base_name, 0) + 1
        used_names[base_name] = occurrence
        job_name = base_name if occurrence == 1 else f"{base_name}_{occurrence}"
        target_protein = {
            "id": "A",
            "sequence": target,
        }
        candidate_protein = {
            "id": "B",
            "sequence": candidate,
        }
        if msa_mode == "empty":
            target_protein["msa"] = "empty"
            candidate_protein["msa"] = "empty"
        payload = {
            "version": 1,
            "sequences": [
                {"protein": target_protein},
                {"protein": candidate_protein},
            ],
        }
        path = output_dir / f"{job_name}.yaml"
        path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        paths.append(path)
    return paths
