"""One durable source of user-editable KYNO paths and service addresses."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from pathlib import Path
from typing import Any

from .server_path_contract import resolve_project_workspace
from .workspace_paths import KynoWorkspacePaths, default_nanobody_root

_APPLICATION_SETTINGS_SCHEMA_VERSION = 4


@dataclass(frozen=True)
class ApplicationSettings:
    schema_version: int = _APPLICATION_SETTINGS_SCHEMA_VERSION

    research_workspace_root: str = ""

    boltz_local_executable: str = ""
    boltz_local_cache_dir: str = ""
    boltz_local_input_path: str = ""
    boltz_local_output_dir: str = ""

    af3_host: str = ""
    af3_ssh_port: str = ""
    af3_username: str = ""
    af3_authentication: str = "ssh_key"
    af3_private_key_path: str = ""
    af3_remote_workspace: str = ""
    af3_directory_layout: str = "legacy"
    af3_target_slug: str = ""
    af3_scheduler: str = "direct"
    af3_launcher_command: str = ""
    af3_json_input_path: str = ""
    af3_local_job_dir: str = ""
    af3_download_dir: str = ""
    af3_result_mode: str = "balanced"
    af3_compact_after_download: bool = False
    af3_msa_reuse_mode: str = "exact"
    af3_scoring_profile: str = "standard"
    af3_first_seed: int = 0
    af3_seed_count: int = 5
    af3_num_diffusion_samples: int = 1
    af3_num_recycles: int = 10
    af3_max_template_date: str = "2022-09-28"

    esmfold2_default_model: str = "full"
    esmfold2_first_seed: int = 0
    esmfold2_seed_count: int = 5
    esmfold2_num_diffusion_samples: int = 1
    esmfold2_num_loops: int = 3
    esmfold2_num_sampling_steps: int = 50
    esmfold2_lm_dropout: float = 0.3

    boltz_first_seed: int = 0
    boltz_seed_count: int = 5
    boltz_num_diffusion_samples: int = 1
    boltz_num_recycles: int = 3
    boltz_num_sampling_steps: int = 200
    boltz_max_parallel_samples: int = 1
    boltz_server_host: str = ""
    boltz_server_ssh_port: str = ""
    boltz_server_username: str = ""
    boltz_server_authentication: str = "ssh_key"
    boltz_server_private_key_path: str = ""
    boltz_server_remote_workspace: str = ""
    boltz_server_directory_layout: str = "legacy"
    boltz_server_target_slug: str = ""
    boltz_server_executable: str = ""
    boltz_server_cache_dir: str = ""
    boltz_server_scheduler: str = "direct"
    boltz_server_slurm_partition: str = ""
    boltz_server_slurm_account: str = ""
    boltz_server_slurm_qos: str = ""
    boltz_server_download_dir: str = ""
    boltz_server_result_mode: str = "balanced"


_STRING_FIELDS = {
    field.name for field in fields(ApplicationSettings) if field.type == "str"
}
_INT_FIELDS = {
    field.name for field in fields(ApplicationSettings) if field.type == "int"
}
_FLOAT_FIELDS = {
    field.name for field in fields(ApplicationSettings) if field.type == "float"
}
_BOOL_FIELDS = {
    field.name for field in fields(ApplicationSettings) if field.type == "bool"
}
_PORTABLE_KIND = "kyno-portable-preferences"
_PORTABLE_SCHEMA_VERSION = 1
_MAX_PORTABLE_SETTINGS_BYTES = 1024 * 1024
_WINDOWS_ABSOLUTE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_PORTABLE_FIELDS = frozenset(
    {
        "af3_result_mode",
        "af3_compact_after_download",
        "af3_msa_reuse_mode",
        "af3_scoring_profile",
        "af3_first_seed",
        "af3_seed_count",
        "af3_num_diffusion_samples",
        "af3_num_recycles",
        "af3_max_template_date",
        "esmfold2_default_model",
        "esmfold2_first_seed",
        "esmfold2_seed_count",
        "esmfold2_num_diffusion_samples",
        "esmfold2_num_loops",
        "esmfold2_num_sampling_steps",
        "esmfold2_lm_dropout",
        "boltz_first_seed",
        "boltz_seed_count",
        "boltz_num_diffusion_samples",
        "boltz_num_recycles",
        "boltz_num_sampling_steps",
        "boltz_max_parallel_samples",
        "boltz_server_result_mode",
    }
)


def _reject_machine_paths(value: Any) -> None:
    """Fail closed if a portable preference contains a machine-bound path."""

    if isinstance(value, str):
        normalized = value.strip()
        if (
            _WINDOWS_ABSOLUTE_PATH.match(normalized)
            or normalized.startswith(("\\\\", "/", "~/", "~\\"))
            or normalized.lower().startswith(("%userprofile%\\", "%userprofile%/"))
        ):
            raise ValueError("KYNO 偏好不能包含本机路径")
        return
    if isinstance(value, dict):
        for nested in value.values():
            _reject_machine_paths(nested)
        return
    if isinstance(value, (list, tuple)):
        for nested in value:
            _reject_machine_paths(nested)
_PORTABLE_ENUMS: dict[str, frozenset[str]] = {
    "af3_result_mode": frozenset({"balanced", "minimal", "complete"}),
    "af3_msa_reuse_mode": frozenset({"none", "exact", "vhh-family"}),
    "af3_scoring_profile": frozenset({"standard", "fixed75_vhh"}),
    "esmfold2_default_model": frozenset({"fast", "full"}),
    "boltz_server_result_mode": frozenset({"balanced", "minimal", "complete"}),
}


def load_application_settings(path: Path) -> ApplicationSettings:
    """Load settings without inventing values for absent or blank paths."""

    if not path.is_file():
        return ApplicationSettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 KYNO 设置：{path}") from exc
    if not isinstance(payload, dict):
        raise ValueError("KYNO 设置文件必须是一个 JSON 对象")
    schema_version = payload.get("schema_version", 1)
    if (
        type(schema_version) is not int
        or not 1 <= schema_version <= _APPLICATION_SETTINGS_SCHEMA_VERSION
    ):
        raise ValueError("KYNO 设置文件版本不受支持")
    values: dict[str, Any] = {"schema_version": schema_version}
    valid_names = {field.name for field in fields(ApplicationSettings)}
    for name, value in payload.items():
        if name not in valid_names:
            continue
        if name in _STRING_FIELDS:
            values[name] = "" if value is None else str(value)
        elif name in _INT_FIELDS:
            try:
                values[name] = int(value)
            except (TypeError, ValueError):
                continue
        elif name in _FLOAT_FIELDS:
            try:
                values[name] = float(value)
            except (TypeError, ValueError):
                continue
        elif name in _BOOL_FIELDS:
            values[name] = value if isinstance(value, bool) else False
    return ApplicationSettings(**values)


def save_application_settings(path: Path, settings: ApplicationSettings) -> Path:
    """Atomically persist settings; passwords are intentionally not represented."""

    _validate_prediction_defaults(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(asdict(settings), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def _validate_prediction_defaults(settings: ApplicationSettings) -> None:
    resolve_project_workspace(
        directory_layout=settings.af3_directory_layout,
        target_slug=settings.af3_target_slug,
        engine="alphafold3",
        saved_workspace=settings.af3_remote_workspace,
    )
    resolve_project_workspace(
        directory_layout=settings.boltz_server_directory_layout,
        target_slug=settings.boltz_server_target_slug,
        engine="boltz2",
        saved_workspace=settings.boltz_server_remote_workspace,
    )
    for label, value, maximum in (
        ("AF3 起始种子", settings.af3_first_seed, 2**31 - 1),
        ("AF3 种子数", settings.af3_seed_count, 100),
        ("AF3 扩散样本", settings.af3_num_diffusion_samples, 999),
        ("AF3 循环次数", settings.af3_num_recycles, 999),
        ("ESMFold2 起始种子", settings.esmfold2_first_seed, 2**31 - 1),
        ("ESMFold2 种子数", settings.esmfold2_seed_count, 20),
        ("ESMFold2 扩散样本", settings.esmfold2_num_diffusion_samples, 5),
        ("ESMFold2 循环次数", settings.esmfold2_num_loops, 40),
        ("ESMFold2 采样步数", settings.esmfold2_num_sampling_steps, 400),
        ("Boltz-2 起始种子", settings.boltz_first_seed, 2**31 - 1),
        ("Boltz-2 种子数", settings.boltz_seed_count, 100),
        ("Boltz-2 扩散样本", settings.boltz_num_diffusion_samples, 999),
        ("Boltz-2 循环次数", settings.boltz_num_recycles, 999),
        ("Boltz-2 采样步数", settings.boltz_num_sampling_steps, 9999),
        ("Boltz-2 样本并行", settings.boltz_max_parallel_samples, 16),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError(f"{label}超出允许范围")
    for label, value in (
        ("AF3 种子数", settings.af3_seed_count),
        ("AF3 扩散样本", settings.af3_num_diffusion_samples),
        ("AF3 循环次数", settings.af3_num_recycles),
        ("ESMFold2 种子数", settings.esmfold2_seed_count),
        ("ESMFold2 扩散样本", settings.esmfold2_num_diffusion_samples),
        ("ESMFold2 循环次数", settings.esmfold2_num_loops),
        ("ESMFold2 采样步数", settings.esmfold2_num_sampling_steps),
        ("Boltz-2 种子数", settings.boltz_seed_count),
        ("Boltz-2 扩散样本", settings.boltz_num_diffusion_samples),
        ("Boltz-2 循环次数", settings.boltz_num_recycles),
        ("Boltz-2 采样步数", settings.boltz_num_sampling_steps),
        ("Boltz-2 样本并行", settings.boltz_max_parallel_samples),
    ):
        if value < 1:
            raise ValueError(f"{label}必须大于 0")
    for field_name, allowed_values in _PORTABLE_ENUMS.items():
        if getattr(settings, field_name) not in allowed_values:
            raise ValueError(f"KYNO 偏好字段取值不受支持：{field_name}")
    try:
        template_date = date.fromisoformat(settings.af3_max_template_date)
    except ValueError as exc:
        raise ValueError("AF3 模板截止日期必须是有效的 YYYY-MM-DD") from exc
    if template_date.isoformat() != settings.af3_max_template_date:
        raise ValueError("AF3 模板截止日期必须是有效的 YYYY-MM-DD")
    if not 0.0 <= settings.esmfold2_lm_dropout <= 1.0:
        raise ValueError("ESMFold2 LM dropout 必须在 0–1 之间")
    if settings.esmfold2_num_sampling_steps < 10:
        raise ValueError("ESMFold2 采样步数必须在 10–400 之间")


def _validated_portable_preferences(
    preferences: dict[str, Any],
) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for name, value in preferences.items():
        if name in _STRING_FIELDS and type(value) is not str:
            raise ValueError(f"KYNO 偏好字段类型不正确：{name}")
        if name in _INT_FIELDS and type(value) is not int:
            raise ValueError(f"KYNO 偏好字段类型不正确：{name}")
        if name in _BOOL_FIELDS and type(value) is not bool:
            raise ValueError(f"KYNO 偏好字段类型不正确：{name}")
        if name in _FLOAT_FIELDS:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"KYNO 偏好字段类型不正确：{name}")
            try:
                value = float(value)
            except OverflowError as exc:
                raise ValueError(f"KYNO 偏好字段数值超出允许范围：{name}") from exc
        normalized[name] = value
    return normalized


def export_portable_settings(path: Path, settings: ApplicationSettings) -> Path:
    """Export preferences only; never include machine paths or server identity."""

    payload = asdict(settings)
    preferences = _validated_portable_preferences(
        {name: payload[name] for name in sorted(_PORTABLE_FIELDS)}
    )
    # Machine connection fields are outside the portable contract and may be unfinished.
    _validate_prediction_defaults(replace(ApplicationSettings(), **preferences))
    portable = {
        "kind": _PORTABLE_KIND,
        "schema_version": _PORTABLE_SCHEMA_VERSION,
        "preferences": preferences,
    }
    _reject_machine_paths(portable["preferences"])
    destination = path.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp")
    temporary.write_text(
        json.dumps(portable, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(destination)
    return destination


def import_portable_settings(
    path: Path,
    current: ApplicationSettings,
) -> ApplicationSettings:
    """Merge portable preferences while preserving this computer's paths and login data."""

    source = path.expanduser().resolve()
    try:
        with source.open("rb") as handle:
            encoded = handle.read(_MAX_PORTABLE_SETTINGS_BYTES + 1)
    except OSError as exc:
        raise ValueError("无法读取 KYNO 偏好文件") from exc
    if len(encoded) > _MAX_PORTABLE_SETTINGS_BYTES:
        raise ValueError("KYNO 偏好文件不能超过 1 MiB")
    try:
        payload = json.loads(encoded.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("无法读取 KYNO 偏好文件") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "kind",
        "schema_version",
        "preferences",
    }:
        raise ValueError("KYNO 偏好文件结构不受支持")
    schema_version = payload.get("schema_version")
    if (
        payload.get("kind") != _PORTABLE_KIND
        or type(schema_version) is not int
        or schema_version != _PORTABLE_SCHEMA_VERSION
    ):
        raise ValueError("KYNO 偏好文件版本不受支持")
    preferences = payload.get("preferences")
    if not isinstance(preferences, dict):
        raise ValueError("KYNO 偏好文件内容不受支持")
    unknown = set(preferences) - _PORTABLE_FIELDS
    if unknown:
        raise ValueError("KYNO 偏好文件含有不受支持的字段")
    if not preferences:
        raise ValueError("KYNO 偏好文件没有可导入内容")
    normalized = _validated_portable_preferences(preferences)
    _reject_machine_paths(normalized)
    candidate = replace(current, **normalized)
    _validate_prediction_defaults(candidate)
    return candidate


def _preserve_settings_before_upgrade(path: Path, schema_version: int) -> Path:
    """Create one exact, create-only backup before replacing older settings."""

    backup = path.with_name(
        f"application_settings.schema{schema_version}.backup.json"
    )
    try:
        os.link(path, backup)
    except FileExistsError:
        if backup.read_bytes() != path.read_bytes():
            raise ValueError(
                "旧版 KYNO 设置备份已存在但内容不一致，已停止迁移"
            ) from None
    return backup


def _read_legacy_profile(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _text(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key, "")
    return "" if value is None else str(value)


def _same_path(value: str, expected: Path) -> bool:
    if not value.strip():
        return False
    return os.path.normcase(os.path.normpath(value)) == os.path.normcase(
        os.path.normpath(str(expected))
    )


def _upgrade_known_workspace_defaults(
    project_root: Path,
    settings: ApplicationSettings,
    research_paths: KynoWorkspacePaths,
) -> ApplicationSettings:
    if settings.schema_version >= _APPLICATION_SETTINGS_SCHEMA_VERSION:
        return settings
    root = project_root.resolve()
    updates: dict[str, Any] = {
        "schema_version": _APPLICATION_SETTINGS_SCHEMA_VERSION,
    }
    if settings.schema_version >= 2:
        return replace(settings, **updates)
    updates["research_workspace_root"] = (
        settings.research_workspace_root.strip() or str(research_paths.root)
    )
    known_defaults = {
        "boltz_local_input_path": (
            (root / "workspace" / "boltz_inputs",),
            research_paths.inbox_b2,
        ),
        "boltz_local_output_dir": (
            (root / "outputs" / "boltz2",),
            research_paths.local_results_b2,
        ),
        "af3_json_input_path": (
            (root / "workspace" / "af3_jobs",),
            research_paths.inbox_af3,
        ),
        "af3_local_job_dir": (
            (root / "workspace" / "af3_jobs" / "direct",),
            research_paths.prepared_af3,
        ),
        "af3_download_dir": (
            (
                root / "workspace" / "server_downloads" / "alphafold",
                root / "workspace" / "server_downloads" / "alphafold3",
            ),
            research_paths.root,
        ),
        "boltz_server_download_dir": (
            (root / "workspace" / "server_downloads" / "boltz2",),
            research_paths.root,
        ),
    }
    for field_name, (legacy_paths, new_path) in known_defaults.items():
        current = str(getattr(settings, field_name))
        if any(_same_path(current, legacy_path) for legacy_path in legacy_paths):
            updates[field_name] = str(new_path)
    return replace(settings, **updates)


def bootstrap_application_settings(
    project_root: Path,
    *,
    research_root: Path | None = None,
) -> ApplicationSettings:
    """Create the authoritative file once, migrating only real legacy values."""

    root = project_root.resolve()
    settings_dir = root / "workspace" / "settings"
    settings_path = settings_dir / "application_settings.json"
    research_paths = KynoWorkspacePaths.from_root(
        research_root or default_nanobody_root()
    )
    if settings_path.is_file():
        settings = load_application_settings(settings_path)
        upgraded = _upgrade_known_workspace_defaults(root, settings, research_paths)
        if upgraded != settings:
            _preserve_settings_before_upgrade(settings_path, settings.schema_version)
            save_application_settings(settings_path, upgraded)
        return upgraded

    af3 = _read_legacy_profile(settings_dir / "af3_server_profile.json")
    boltz = _read_legacy_profile(settings_dir / "boltz_server_profile.json")
    settings = ApplicationSettings(
        research_workspace_root=str(research_paths.root),
        boltz_local_input_path=str(research_paths.inbox_b2),
        boltz_local_output_dir=str(research_paths.local_results_b2),
        af3_host=_text(af3, "host"),
        af3_ssh_port=_text(af3, "port"),
        af3_username=_text(af3, "username"),
        af3_authentication=_text(af3, "authentication") or "ssh_key",
        af3_private_key_path=_text(af3, "private_key_path"),
        af3_remote_workspace=_text(af3, "remote_workspace"),
        af3_directory_layout=_text(af3, "directory_layout") or "legacy",
        af3_target_slug=_text(af3, "target_slug"),
        af3_scheduler=_text(af3, "scheduler") or "direct",
        af3_launcher_command=_text(af3, "launcher_command"),
        af3_json_input_path=str(research_paths.inbox_af3),
        af3_local_job_dir=str(research_paths.prepared_af3),
        af3_download_dir=str(research_paths.root),
        boltz_server_host=_text(boltz, "host"),
        boltz_server_ssh_port=_text(boltz, "port"),
        boltz_server_username=_text(boltz, "username"),
        boltz_server_authentication=_text(boltz, "authentication") or "ssh_key",
        boltz_server_private_key_path=_text(boltz, "private_key_path"),
        boltz_server_remote_workspace=_text(boltz, "remote_workspace"),
        boltz_server_directory_layout=(
            _text(boltz, "directory_layout") or "legacy"
        ),
        boltz_server_target_slug=_text(boltz, "target_slug"),
        boltz_server_executable=_text(boltz, "boltz_executable"),
        boltz_server_cache_dir=_text(boltz, "cache_dir"),
        boltz_server_scheduler=_text(boltz, "scheduler") or "direct",
        boltz_server_slurm_partition=_text(boltz, "slurm_partition"),
        boltz_server_slurm_account=_text(boltz, "slurm_account"),
        boltz_server_slurm_qos=_text(boltz, "slurm_qos"),
        boltz_server_download_dir=str(research_paths.root),
    )
    save_application_settings(settings_path, settings)
    return settings
