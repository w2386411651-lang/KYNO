"""Safe local configuration for a future AlphaFold 3 server connection.

This module deliberately stores server *settings*, not credentials.  A password may
be held by the GUI for one session but is always excluded from the profile written
to disk.  Uploading and remote execution are kept behind this small interface so a
future SSH/Slurm implementation cannot leak into scientific-analysis code.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import sys
import tarfile
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from .af3_scoring_profiles import (
    FIXED75_SCORING_CONTRACT_VERSION,
    FIXED75_VHH_PROFILE,
    STANDARD_AF3_PROFILE,
    fixed75_reference_mmcif_from_input_payload,
    normalize_af3_scoring_profile,
)
from .af3_summary import render_remote_af3_summary_python
from .af3_vhh_family_batch import (
    FamilyBatchPlan,
    FamilyBatchPlanBuilder,
    Fixed75VhhBatchItem,
    RuntimeFamilyMetricAdapter,
)
from .job_naming import normalize_job_name
from .prediction_artifacts import (
    PredictionStructureDownloadReceipt,
    download_verified_prediction_structure,
    inspect_remote_prediction_structure,
    validate_prediction_relative_path,
)
from .prediction_package import publish_prediction_package
from .server_path_contract import resolve_project_workspace
from .server_projects import (
    DownloadSizeRule,
    ServerCommandResult,
    ServerProject,
    filter_server_projects,
    load_persisted_submitted_times,
    parse_remote_json_document,
    scan_server_projects,
)
from .submission_gateway_client import (
    stamp_existing_submission,
    validate_submission_plan,
)

AuthenticationMethod = Literal["ssh_key", "password"]
SchedulerKind = Literal["direct", "slurm"]
Af3ResultMode = Literal["complete", "balanced", "minimal"]
Af3MsaReuseMode = Literal["none", "exact", "vhh-family"]


class Af3RemoteSession(Protocol):
    """Shared SSH/SFTP surface required by the AlphaFold project center."""

    def make_directories(self, path: str) -> None: ...

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...

    def write_text(self, remote_path: str, content: str) -> None: ...

    def run(self, command: str, *, timeout: float | None = None) -> ServerCommandResult: ...

    def download_tree(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...


Af3RemoteJob = ServerProject
AF3_RESULT_MODE_ORDER: tuple[Af3ResultMode, ...] = ("balanced", "minimal", "complete")
AF3_MSA_MAX_CONCURRENCY = 64
AF3_VHH_FAMILY_MAX_SOURCE_ITEMS = 50

AF3_DOWNLOAD_SIZE_RULES: dict[str, DownloadSizeRule] = {
    "balanced": {
        "all_roots": ("input",),
        "output_groups": (
            {
                "include": (
                    "*.cif",
                    "*_summary_confidences.json",
                    "ranking_scores.csv",
                    "COMMIT.json",
                ),
                "exclude": (),
            },
            {
                "include": ("*_confidences.json",),
                "exclude": ("*_summary_confidences.json",),
                "path_exclude": ("output/**/seed-*/*",),
            },
        ),
    },
    "minimal": {
        "all_roots": ("input",),
        "output_groups": (
            {
                "include": (
                    "*_model.cif",
                    "*_summary_confidences.json",
                    "ranking_scores.csv",
                    "COMMIT.json",
                ),
                "exclude": (),
                "path_exclude": ("output/**/seed-*/*",),
            },
        ),
    },
    "complete": {
        "all_roots": ("input", "output"),
        "output_groups": (),
    },
}

_AF3_RESULT_MODE_BASE_LABELS: dict[Af3ResultMode, str] = {
    "balanced": "标准结果",
    "minimal": "最佳模型",
    "complete": "完整研究归档",
}


def _format_estimated_download_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "大小待同步"
    size = max(0, int(size_bytes))
    if size >= 1024**3:
        return f"约 {size / 1024**3:.1f} GB"
    return f"约 {size / 1024**2:.1f} MB"


def af3_result_mode_labels(
    job: Af3RemoteJob | Iterable[Af3RemoteJob] | None,
    *,
    include_logs: bool = False,
) -> dict[Af3ResultMode, str]:
    """Return user-visible download choices while retaining stable mode keys."""

    jobs = () if job is None else (job,) if isinstance(job, ServerProject) else tuple(job)
    byte_fields: dict[Af3ResultMode, str] = {
        "balanced": "download_balanced_bytes",
        "minimal": "download_minimal_bytes",
        "complete": "download_complete_bytes",
    }
    labels: dict[Af3ResultMode, str] = {}
    for mode, base_label in _AF3_RESULT_MODE_BASE_LABELS.items():
        size: int | None = 0 if jobs else None
        for selected_job in jobs:
            mode_size = getattr(selected_job, byte_fields[mode], None)
            log_size = getattr(selected_job, "download_logs_bytes", None) if include_logs else 0
            if mode_size is None or log_size is None:
                size = None
                break
            if size is None:
                break
            size += max(0, int(mode_size)) + max(0, int(log_size))
        labels[mode] = f"{base_label}（{_format_estimated_download_size(size)}）"
    return labels


def _af3_result_mode_find_selector(
    result_mode: Af3ResultMode,
    *,
    include_logs: bool,
) -> str:
    """Build the selector from the same rules used for synced byte counts."""

    rules = AF3_DOWNLOAD_SIZE_RULES[result_mode]
    selectors: list[str] = []
    all_roots = tuple(rules["all_roots"])
    if all_roots:
        selectors.append(f"find {' '.join(all_roots)} -type f -print0")
    for group in rules["output_groups"]:
        includes = tuple(group.get("include", ()))
        excludes = tuple(group.get("exclude", ()))
        path_includes = tuple(group.get("path_include", ()))
        path_excludes = tuple(group.get("path_exclude", ()))
        names = " -o ".join(f"-name {shlex.quote(pattern)}" for pattern in includes)
        excluded_names = "".join(f" ! -name {shlex.quote(pattern)}" for pattern in excludes)
        paths = " -o ".join(f"-path {shlex.quote(pattern)}" for pattern in path_includes)
        excluded_paths = "".join(f" ! -path {shlex.quote(pattern)}" for pattern in path_excludes)
        path_clause = f" \\( {paths} \\)" if paths else ""
        selectors.append(
            f"find output -type f \\( {names} \\){excluded_names}"
            f"{path_clause}{excluded_paths} -print0"
        )
    if include_logs:
        selectors.append("if test -d logs; then find logs -type f -print0; fi")
    return "; ".join(selectors)


@dataclass(frozen=True)
class Af3RunParameters:
    """Task-level AF3 inference controls that are safe to expose in KYNO."""

    num_diffusion_samples: int = 5
    num_recycles: int = 10
    max_template_date: str = "2022-09-28"
    shard_size: int = 25
    remember_msa: bool = True
    msa_reuse_mode: Af3MsaReuseMode = "exact"

    def validated(self) -> Af3RunParameters:
        if (
            isinstance(self.num_diffusion_samples, bool)
            or not isinstance(self.num_diffusion_samples, int)
            or self.num_diffusion_samples < 1
        ):
            raise ValueError("AF3 diffusion 采样数必须是大于 0 的整数")
        if (
            isinstance(self.num_recycles, bool)
            or not isinstance(self.num_recycles, int)
            or self.num_recycles < 1
        ):
            raise ValueError("AF3 循环次数必须是大于 0 的整数")
        if (
            isinstance(self.shard_size, bool)
            or not isinstance(self.shard_size, int)
            or self.shard_size < 1
            or self.shard_size > 25
        ):
            raise ValueError("AF3 每片任务数必须是大于 0 的整数")
        if not isinstance(self.remember_msa, bool):
            raise ValueError("AF3 remember_msa must be a boolean")
        if self.msa_reuse_mode not in ("none", "exact", "vhh-family"):
            raise ValueError("AF3 msa_reuse_mode must be none, exact, or vhh-family")
        cutoff = self.max_template_date.strip()
        if cutoff:
            try:
                parsed = date.fromisoformat(cutoff)
            except ValueError as exc:
                raise ValueError("模板截止日期必须使用 YYYY-MM-DD 格式") from exc
            if parsed.isoformat() != cutoff:
                raise ValueError("模板截止日期必须使用 YYYY-MM-DD 格式")
        return self

    def launcher_tokens(self, *, include_shard_size: bool = True) -> list[str]:
        self.validated()
        tokens = [
            "--num-diffusion-samples",
            str(self.num_diffusion_samples),
            "--num-recycles",
            str(self.num_recycles),
        ]
        cutoff = self.max_template_date.strip()
        if cutoff:
            tokens.extend(("--max-template-date", cutoff))
        tokens.extend(("--remember-msa", "true" if self.remember_msa else "false"))
        tokens.extend(("--msa-reuse-mode", self.msa_reuse_mode))
        if include_shard_size:
            tokens.extend(("--shard-size", str(self.shard_size)))
        return tokens


@dataclass(frozen=True)
class Af3VhhFamilyPlanProvider:
    """Pinned local planner proposing evidence for independent server verification."""

    builder: FamilyBatchPlanBuilder
    expected_policy_version: str
    expected_policy_sha256: str
    expected_tool_sha256: str

    def build(self, items: Iterable[Fixed75VhhBatchItem]) -> FamilyBatchPlan:
        plan = self.builder.build(items)
        manifest = plan.to_manifest()
        if (
            not plan.is_client_proposal
            or manifest.get("policy_version") != self.expected_policy_version
            or manifest.get("policy_sha256") != self.expected_policy_sha256
            or manifest.get("tool_sha256") != self.expected_tool_sha256
        ):
            raise ValueError("VHH family client proposal does not match the pinned local provider")
        return plan


@dataclass(frozen=True)
class _PreparedVhhFamilyPlan:
    local_path: Path
    artifact_sha256: str
    plan_sha256: str
    policy_version: str
    policy_sha256: str
    tool_sha256: str


_FAMILY_PROVIDER_KIND = "kyno-af3-vhh-family-provider-identity"
_FAMILY_POLICY_KIND = "kyno-af3-vhh-family-candidate-policy"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def _canonical_ascii_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _regular_file_sha256(path: Path) -> str:
    try:
        before = path.lstat()
    except OSError as exc:
        raise ValueError("VHH 家族本地 provider 资源缺失") from exc
    if path.is_symlink() or not stat.S_ISREG(before.st_mode):
        raise ValueError("VHH 家族本地 provider 资源不安全")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (
            before.st_dev,
            before.st_ino,
            before.st_size,
        ):
            raise ValueError("VHH 家族本地 provider 资源在读取前发生变化")
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
        opened.st_dev,
        opened.st_ino,
        opened.st_size,
        opened.st_mtime_ns,
    ):
        raise ValueError("VHH 家族本地 provider 资源在读取时发生变化")
    return digest.hexdigest()


def _read_small_regular_file(path: Path, *, maximum_bytes: int, label: str) -> bytes:
    try:
        before = path.lstat()
    except OSError as exc:
        raise ValueError(f"{label} 缺失") from exc
    if (
        path.is_symlink()
        or not stat.S_ISREG(before.st_mode)
        or before.st_size < 1
        or before.st_size > maximum_bytes
    ):
        raise ValueError(f"{label} 不安全")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (
            before.st_dev,
            before.st_ino,
            before.st_size,
        ):
            raise ValueError(f"{label} 在读取前发生变化")
        content = stream.read(maximum_bytes + 1)
        after = os.fstat(stream.fileno())
    if len(content) > maximum_bytes or (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns):
        raise ValueError(f"{label} 在读取时发生变化")
    return content


def _validated_identity_file_rows(
    raw: object,
    *,
    root: Path,
    require_complete_tree: bool,
) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("VHH 家族 provider identity 文件清单无效")
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    resolved_root = root.resolve(strict=True)
    for raw_row in raw:
        if not isinstance(raw_row, dict) or set(raw_row) != {"path", "sha256"}:
            raise ValueError("VHH 家族 provider identity 文件清单无效")
        relative = raw_row.get("path")
        expected_sha256 = raw_row.get("sha256")
        if (
            not isinstance(relative, str)
            or not relative
            or "\\" in relative
            or relative.startswith("/")
            or ":" in relative
            or relative in seen
            or any(part in {"", ".", ".."} for part in relative.split("/"))
            or not isinstance(expected_sha256, str)
            or _SHA256_PATTERN.fullmatch(expected_sha256) is None
        ):
            raise ValueError("VHH 家族 provider identity 文件清单无效")
        seen.add(relative)
        candidate = root.joinpath(*relative.split("/"))
        try:
            resolved_candidate = candidate.resolve(strict=True)
            if (
                resolved_candidate.parent != resolved_root
                and resolved_root not in resolved_candidate.parents
            ):
                raise ValueError("VHH 家族 provider identity 文件越界")
        except OSError as exc:
            raise ValueError("VHH 家族本地 provider 资源缺失") from exc
        if _regular_file_sha256(candidate) != expected_sha256:
            raise ValueError("VHH 家族本地 provider 资源摘要漂移")
        rows.append({"path": relative, "sha256": expected_sha256})
    if rows != sorted(rows, key=lambda row: row["path"]):
        raise ValueError("VHH 家族 provider identity 文件清单不是规范顺序")
    if require_complete_tree:
        actual = {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file()
            and not path.is_symlink()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        }
        if actual != seen:
            raise ValueError("VHH 家族本地 provider 文件集合漂移")
    return rows


def _family_provider_resource_paths(bundle_root: Path | None = None) -> tuple[Path, Path, Path]:
    if bundle_root is not None:
        root = bundle_root.resolve()
        asset_root = root / "assets" / "af3_vhh_family"
        adapter = root / "server" / "alphafold3" / "runtime" / "af3_vhh_family_metric.py"
    else:
        frozen_root = getattr(sys, "_MEIPASS", None)
        if frozen_root is not None:
            root = Path(frozen_root)
            asset_root = root / "assets" / "af3_vhh_family"
            adapter = root / "server" / "alphafold3" / "runtime" / "af3_vhh_family_metric.py"
        else:
            source_root = Path(__file__).resolve().parents[2]
            asset_root = source_root / "assets" / "af3_vhh_family"
            adapter = (
                source_root.parents[1]
                / "server"
                / "alphafold3"
                / "runtime"
                / "af3_vhh_family_metric.py"
            )
    return (
        asset_root / "af3_vhh_family_provider_identity.json",
        asset_root / "af3_vhh_family_policy.json",
        adapter,
    )


def _load_family_provider_identity(
    receipt_path: Path,
    *,
    adapter_path: Path,
) -> tuple[str, str]:
    try:
        raw = _read_small_regular_file(
            receipt_path,
            maximum_bytes=8 * 1024 * 1024,
            label="受批准的 VHH 家族 provider identity",
        )
        payload = json.loads(raw.decode("ascii"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("缺少受批准的 VHH 家族 provider identity") from exc
    if (
        not isinstance(payload, dict)
        or set(payload)
        != {
            "schema_version",
            "kind",
            "provider",
            "package_build_sha256",
            "models",
            "distribution",
            "adapter",
            "build_evidence",
            "identity_sha256",
        }
        or _canonical_ascii_json(payload) != raw
        or payload.get("schema_version") != 2
        or payload.get("kind") != _FAMILY_PROVIDER_KIND
    ):
        raise ValueError("VHH 家族 provider identity 格式无效")
    identity = {
        key: payload[key]
        for key in (
            "schema_version",
            "kind",
            "provider",
            "package_build_sha256",
            "models",
            "distribution",
            "adapter",
        )
    }
    identity_sha256 = payload.get("identity_sha256")
    if (
        not isinstance(identity_sha256, str)
        or _SHA256_PATTERN.fullmatch(identity_sha256) is None
        or hashlib.sha256(_canonical_ascii_json(identity)).hexdigest() != identity_sha256
    ):
        raise ValueError("VHH 家族 provider identity 摘要漂移")
    provider = payload.get("provider")
    if (
        not isinstance(provider, dict)
        or set(provider) != {"name", "version"}
        or provider.get("name") != "ANARCII"
        or not isinstance(provider.get("version"), str)
        or re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:[A-Za-z0-9.+-]*)", provider["version"]) is None
    ):
        raise ValueError("VHH 家族 provider 版本身份无效")
    installed_version = importlib.metadata.version("anarcii")
    if installed_version != provider["version"]:
        raise ValueError("VHH 家族 ANARCII 版本漂移")
    import anarcii  # type: ignore[import-untyped]

    package_root = Path(anarcii.__file__).resolve().parent
    distribution_root = package_root.parent / f"anarcii-{installed_version}.dist-info"
    build_evidence = payload.get("build_evidence")
    if not isinstance(build_evidence, dict) or set(build_evidence) != {"package_files"}:
        raise ValueError("VHH 家族 provider 构建证据无效")
    package_rows = _validated_identity_file_rows(
        build_evidence["package_files"],
        root=package_root,
        require_complete_tree=True,
    )
    package_build_sha256 = payload.get("package_build_sha256")
    if (
        not isinstance(package_build_sha256, str)
        or _SHA256_PATTERN.fullmatch(package_build_sha256) is None
        or hashlib.sha256(_canonical_ascii_json(package_rows)).hexdigest() != package_build_sha256
    ):
        raise ValueError("VHH 家族 provider 构建摘要漂移")
    sections = (
        ("models", package_root, False),
        ("distribution", distribution_root, False),
    )
    for section_name, root, complete in sections:
        section = payload.get(section_name)
        if not isinstance(section, dict) or set(section) != {"files", "sha256"}:
            raise ValueError("VHH 家族 provider identity 分区无效")
        rows = _validated_identity_file_rows(
            section["files"], root=root, require_complete_tree=complete
        )
        if section.get("sha256") != hashlib.sha256(_canonical_ascii_json(rows)).hexdigest():
            raise ValueError("VHH 家族 provider identity 分区摘要漂移")
        if section_name == "models" and any(row not in package_rows for row in rows):
            raise ValueError("VHH 家族 provider 模型证据与构建证据不一致")
    adapter = payload.get("adapter")
    if (
        not isinstance(adapter, dict)
        or set(adapter) != {"name", "sha256"}
        or adapter.get("name") != "af3_vhh_family_metric.py"
        or adapter.get("sha256") != _regular_file_sha256(adapter_path)
    ):
        raise ValueError("VHH 家族 metric adapter 摘要漂移")
    return identity_sha256, installed_version


def _load_family_candidate_policy(metric_module: Any, policy_path: Path) -> Any:
    if policy_path.is_symlink():
        raise ValueError("VHH 家族候选 policy 工件不安全")
    if not policy_path.exists():
        return metric_module.CandidateEdgePolicy(
            prefilter_identity_threshold=1.0,
            require_same_indel_layout=True,
            require_same_cysteine_pattern=True,
            policy_version="v13.1-no-approved-region-policy-singleton-1",
            min_region_identities=(),
        )
    if not policy_path.is_file():
        raise ValueError("VHH 家族候选 policy 工件不安全")
    try:
        raw = _read_small_regular_file(
            policy_path,
            maximum_bytes=64 * 1024,
            label="VHH 家族候选 policy 工件",
        )
        payload = json.loads(raw.decode("ascii"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("VHH 家族候选 policy 工件无效") from exc
    expected_fields = {
        "schema_version",
        "kind",
        "policy_version",
        "prefilter_identity_threshold",
        "require_same_indel_layout",
        "require_same_cysteine_pattern",
        "min_region_identities",
        "policy_sha256",
    }
    if (
        not isinstance(payload, dict)
        or set(payload) != expected_fields
        or _canonical_ascii_json(payload) != raw
        or payload.get("schema_version") != 1
        or payload.get("kind") != _FAMILY_POLICY_KIND
        or not isinstance(payload.get("min_region_identities"), list)
        or isinstance(payload.get("prefilter_identity_threshold"), bool)
        or not isinstance(payload.get("prefilter_identity_threshold"), (int, float))
        or type(payload.get("require_same_indel_layout")) is not bool
        or type(payload.get("require_same_cysteine_pattern")) is not bool
        or not isinstance(payload.get("policy_version"), str)
        or any(
            not isinstance(row, list)
            or len(row) != 2
            or not isinstance(row[0], str)
            or isinstance(row[1], bool)
            or not isinstance(row[1], (int, float))
            for row in payload.get("min_region_identities", [])
        )
    ):
        raise ValueError("VHH 家族候选 policy 工件无效")
    policy = metric_module.CandidateEdgePolicy(
        prefilter_identity_threshold=payload.get("prefilter_identity_threshold"),
        require_same_indel_layout=payload.get("require_same_indel_layout"),
        require_same_cysteine_pattern=payload.get("require_same_cysteine_pattern"),
        policy_version=payload.get("policy_version"),
        min_region_identities=tuple(tuple(row) for row in payload["min_region_identities"]),
    )
    policy.validate()
    if payload.get("policy_sha256") != policy.fingerprint():
        raise ValueError("VHH 家族候选 policy 摘要漂移")
    return policy


def load_af3_vhh_family_plan_provider(
    *, bundle_root: Path | None = None
) -> Af3VhhFamilyPlanProvider:
    """Load the frozen, pinned offline provider; never self-declare an identity."""

    receipt_path, policy_path, adapter_path = _family_provider_resource_paths(bundle_root)
    tool_sha256, _provider_version = _load_family_provider_identity(
        receipt_path,
        adapter_path=adapter_path,
    )
    adapter_sha256 = _regular_file_sha256(adapter_path)
    spec = importlib.util.spec_from_file_location("kyno_pinned_af3_vhh_family_metric", adapter_path)
    if spec is None or spec.loader is None:
        raise ValueError("VHH 家族 metric adapter 无法加载")
    metric_module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(metric_module)
        if _regular_file_sha256(adapter_path) != adapter_sha256:
            raise ValueError("VHH 家族 metric adapter 在加载时发生变化")
        policy = _load_family_candidate_policy(metric_module, policy_path)
        numberer = metric_module.AnarciiImgtNumberer.create_if_available()
        builder = FamilyBatchPlanBuilder(
            metric_backend=RuntimeFamilyMetricAdapter(
                graph_builder=metric_module.build_candidate_graph,
                numberer=numberer,
                policy=policy,
                tool_sha256=tool_sha256,
            )
        )
        return Af3VhhFamilyPlanProvider(
            builder=builder,
            expected_policy_version=policy.policy_version,
            expected_policy_sha256=policy.fingerprint(),
            expected_tool_sha256=tool_sha256,
        )
    except Exception:
        raise ValueError("VHH 家族本地 provider 初始化失败") from None


def _safe_job_prefix(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in "._-" else "-" for char in value)
    safe = re.sub(r"-+", "-", safe).strip("._-")
    return safe[:64].rstrip("._-") or "af3"


def _new_job_id(prefix: str = "af3") -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{timestamp}_{uuid4().hex[:6]}"


def _reserve_remote_job_directory(
    session: Af3RemoteSession,
    *,
    jobs_root: str,
    remote_job_dir: str,
    job_id: str,
) -> None:
    """Atomically reserve one remote name before any input is uploaded."""

    command = (
        f"jobs_root={shlex.quote(jobs_root)}; target={shlex.quote(remote_job_dir)}; "
        'mkdir -p -- "$jobs_root" || exit 74; '
        'if mkdir -- "$target" 2>/dev/null; then exit 0; fi; '
        'if test -e "$target"; then exit 73; fi; exit 74'
    )
    result = session.run(command, timeout=30)
    exit_code = int(getattr(result, "exit_code", 1))
    if exit_code == 73:
        raise ValueError(f"任务名称已存在，请更换任务名称：{job_id}")
    if exit_code != 0:
        detail = (
            str(getattr(result, "stderr", "")).strip()
            or str(getattr(result, "stdout", "")).strip()
            or "服务器无法预留任务目录"
        )
        raise RuntimeError(f"AF3 任务目录创建失败：{detail}")


def _read_af3_json_payload(source: Path) -> tuple[object, str]:
    """Read a user-provided AF3 JSON in common Windows editor encodings.

    JSON exchanged with the server is always normalized to ordinary UTF-8, but
    a source file remains untouched.  This accepts the UTF-8 BOM and UTF-16
    forms that Notepad can create as well as normal UTF-8 written by VS Code.
    """

    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ValueError(f"无法读取 AF3 输入 JSON：{source}") from exc

    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        encoding = "utf-8"

    try:
        content = raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError(
            f"AF3 输入 JSON 编码无法识别：{source}。请使用 UTF-8 或 UTF-16 保存。"
        ) from exc
    try:
        return json.loads(content), encoding
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"AF3 输入 JSON 格式错误：第 {exc.lineno} 行、第 {exc.colno} 列：{exc.msg}"
        ) from exc


@dataclass(frozen=True)
class _LoadedAf3Json:
    source: Path
    payload: object
    rows: tuple[dict[str, Any], ...]
    encoding: str


def _load_af3_json(path: Path) -> _LoadedAf3Json:
    """Read and validate one AF3 JSON without modifying the source file."""

    source = path.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"AF3 输入 JSON 不存在：{source}")
    if source.suffix.casefold() != ".json":
        raise ValueError("AF3 输入文件必须是 .json 文件")
    payload, encoding = _read_af3_json_payload(source)
    if isinstance(payload, dict):
        rows = [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        raise ValueError("AF3 输入 JSON 必须是对象或对象列表")
    if not rows:
        raise ValueError("AF3 输入 JSON 不能为空")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("AF3 输入 JSON 列表中的每一项都必须是对象")
    validated_rows = tuple(row for row in rows if isinstance(row, dict))
    return _LoadedAf3Json(
        source=source,
        payload=payload,
        rows=validated_rows,
        encoding=encoding,
    )


def _validate_af3_json(path: Path) -> Path:
    return _load_af3_json(path).source


def _prepare_af3_upload(loaded: _LoadedAf3Json, destination: Path) -> Path:
    """Normalize Notepad JSON and legacy Server v3 jobs for the AF3 runtime."""

    changed = loaded.encoding != "utf-8"
    for row in loaded.rows:
        if row.get("dialect") == "alphafoldserver" and row.get("version") == 3:
            row["version"] = 1
            changed = True
    if not changed:
        return loaded.source
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(loaded.payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def _collect_af3_json_inputs(source: Path) -> list[_LoadedAf3Json]:
    root = source.expanduser().resolve()
    if root.is_file():
        return [_load_af3_json(root)]
    if not root.is_dir():
        raise ValueError(f"AF3 JSON 文件或任务包目录不存在：{root}")
    paths = [
        path
        for path in sorted(root.glob("*.json"))
        if path.name.casefold() != "server_profile.json"
    ]
    if not paths:
        raise ValueError("AF3 任务包目录中没有可提交的 JSON 文件")
    return [_load_af3_json(path) for path in paths]


def collect_af3_task_json_paths(source: Path) -> list[Path]:
    """Return submit-ready JSON files from one file or one task-package folder."""

    return [loaded.source for loaded in _collect_af3_json_inputs(source)]


def _validate_fixed75_submission(inputs: list[_LoadedAf3Json]) -> None:
    """Fail locally before upload when a batch is not fixed-scaffold plus one VHH."""

    for loaded in inputs:
        for row_index, row in enumerate(loaded.rows, start=1):
            reference, message = fixed75_reference_mmcif_from_input_payload(row)
            if reference is None:
                raise ValueError(
                    f"{loaded.source.name} 第 {row_index} 项不能使用 75 aa 固定底座＋VHH评分："
                    f"{message}"
                )


def _fixed75_family_batch_items(
    inputs: list[_LoadedAf3Json],
) -> tuple[Fixed75VhhBatchItem, ...]:
    rows = [row for loaded in inputs for row in loaded.rows]
    if len(rows) > AF3_VHH_FAMILY_MAX_SOURCE_ITEMS:
        raise ValueError(f"一次 VHH 家族计划最多包含 {AF3_VHH_FAMILY_MAX_SOURCE_ITEMS} 条任务")
    seen_names: set[str] = set()
    items: list[Fixed75VhhBatchItem] = []
    for row in rows:
        name = row.get("name")
        if not isinstance(name, str) or not name or name != name.strip() or name in seen_names:
            raise ValueError("fixed75 VHH 家族批次中的任务名称必须非空且唯一")
        seen_names.add(name)
        sequence_rows = row.get("sequences")
        if not isinstance(sequence_rows, list):
            raise ValueError("fixed75 VHH 家族批次缺少蛋白实体")
        vhh_sequences: list[str] = []
        for sequence_row in sequence_rows:
            if not isinstance(sequence_row, dict):
                continue
            protein = sequence_row.get("protein")
            if not isinstance(protein, dict) or protein.get("id") == "R":
                continue
            sequence = protein.get("sequence")
            if isinstance(sequence, str):
                vhh_sequences.append("".join(sequence.split()).upper())
        if len(vhh_sequences) != 1:
            raise ValueError("fixed75 VHH 家族批次必须且仅包含一条非 R 蛋白链")
        items.append(Fixed75VhhBatchItem(item_id=name, vhh_sequence=vhh_sequences[0]))
    return tuple(items)


def _publish_family_plan_create_only(
    state_dir: Path,
    plan: FamilyBatchPlan,
) -> _PreparedVhhFamilyPlan:
    artifact = plan.canonical_json
    artifact_sha256 = hashlib.sha256(artifact).hexdigest()
    plan_root = state_dir / "control" / "plan"
    plan_root.mkdir(parents=True, exist_ok=True)
    if plan_root.is_symlink() or not plan_root.is_dir():
        raise ValueError("本地 VHH 家族计划目录不安全")
    path = plan_root / f"{artifact_sha256}.json"
    try:
        with path.open("xb") as stream:
            stream.write(artifact)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != artifact:
            raise ValueError("本地 VHH 家族计划工件发生冲突") from None
    manifest = plan.to_manifest()
    return _PreparedVhhFamilyPlan(
        local_path=path,
        artifact_sha256=artifact_sha256,
        plan_sha256=plan.plan_sha256,
        policy_version=str(manifest["policy_version"]),
        policy_sha256=str(manifest["policy_sha256"]),
        tool_sha256=str(manifest["tool_sha256"]),
    )


@dataclass(frozen=True)
class Af3ServerProfile:
    """Connection and launcher settings visible in the AlphaFold workspace."""

    host: str = ""
    port: int = 22
    username: str = ""
    authentication: AuthenticationMethod = "ssh_key"
    private_key_path: str = ""
    password: str = ""
    remote_workspace: str = "/srv/kyno-af3"
    directory_layout: str = "legacy"
    target_slug: str = ""
    scheduler: SchedulerKind = "direct"
    launcher_command: str = "/srv/kyno-af3/bin/submit_af3.sh"

    def persisted_dict(self) -> dict[str, object]:
        """Return the safe-to-save part of a profile; credentials are excluded."""

        return {
            "host": self.host.strip(),
            "port": int(self.port),
            "username": self.username.strip(),
            "authentication": self.authentication,
            "private_key_path": self.private_key_path.strip(),
            "remote_workspace": self.remote_workspace.strip(),
            "directory_layout": self.directory_layout.strip(),
            "target_slug": self.target_slug.strip(),
            "scheduler": self.scheduler,
            "launcher_command": self.launcher_command.strip(),
        }

    def resolved_workspace(self) -> str:
        return resolve_project_workspace(
            directory_layout=self.directory_layout,
            target_slug=self.target_slug,
            engine="alphafold3",
            saved_workspace=self.remote_workspace,
        )


def save_af3_server_profile(path: Path, profile: Af3ServerProfile) -> Path:
    """Save one reusable, non-secret server profile as UTF-8 JSON."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(profile.persisted_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def load_af3_server_profile(path: Path) -> Af3ServerProfile:
    """Load a profile while treating any legacy password field as unsafe input."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 AlphaFold 服务器配置：{path}") from exc
    if not isinstance(raw, dict):
        raise ValueError("AlphaFold 服务器配置必须是一个 JSON 对象")
    authentication = raw.get("authentication", "ssh_key")
    scheduler = raw.get("scheduler", "direct")
    if authentication not in {"ssh_key", "password"}:
        authentication = "ssh_key"
    if scheduler not in {"direct", "slurm"}:
        scheduler = "direct"
    try:
        port = int(raw.get("port", 22))
    except (TypeError, ValueError):
        port = 22
    return Af3ServerProfile(
        host=str(raw.get("host", "")),
        port=port,
        username=str(raw.get("username", "")),
        authentication=authentication,
        private_key_path=str(raw.get("private_key_path", "")),
        remote_workspace=str(raw.get("remote_workspace", "/srv/kyno-af3")),
        directory_layout=str(raw.get("directory_layout", "legacy")),
        target_slug=str(raw.get("target_slug", "")),
        scheduler=scheduler,
        launcher_command=str(raw.get("launcher_command", "/srv/kyno-af3/bin/submit_af3.sh")),
    )


def profile_readiness_message(profile: Af3ServerProfile) -> str:
    """Return the next missing setup item, or an empty string when ready."""

    if not profile.host.strip():
        return "请填写服务器 IP 地址或主机名。"
    if not 1 <= profile.port <= 65535:
        return "SSH 端口必须在 1–65535 之间。"
    if not profile.username.strip():
        return "请输入用户名。"
    if profile.authentication == "ssh_key" and not profile.private_key_path.strip():
        return "请选择 SSH 私钥文件。"
    if profile.authentication == "password" and not profile.password:
        return "请输入密码。"
    try:
        workspace = profile.resolved_workspace()
    except ValueError as exc:
        return str(exc)
    if not workspace.startswith("/"):
        return "远程工作目录请填写 Ubuntu 的绝对路径。"
    if not profile.launcher_command.strip():
        return "请填写服务器端 AF3 提交脚本的绝对路径。"
    return ""


def filter_af3_remote_jobs(
    jobs: list[Af3RemoteJob],
    *,
    query: str = "",
    statuses: set[str] | None = None,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[Af3RemoteJob], int, int]:
    """Use exactly the same project filtering rules as Boltz-2."""

    return filter_server_projects(
        jobs,
        query=query,
        statuses=statuses,
        page=page,
        page_size=page_size,
    )


class Af3RemoteService:
    """Server-project operations for an installed AlphaFold 3 launcher."""

    def __init__(
        self,
        session: Af3RemoteSession,
        *,
        state_dir: Path,
        family_plan_provider: Af3VhhFamilyPlanProvider | None = None,
    ) -> None:
        self.session = session
        self.state_dir = state_dir
        self.family_plan_provider = family_plan_provider

    def submit(
        self,
        profile: Af3ServerProfile,
        *,
        input_path: Path,
        mode: Literal["full", "inference"] = "full",
        run_parameters: Af3RunParameters | None = None,
        job_id: str | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
        scoring_profile: str = STANDARD_AF3_PROFILE,
    ) -> Af3RemoteJob:
        """Upload one JSON or one native-JSON directory as a single AF3 project."""

        candidate_source = input_path.expanduser().resolve()
        if candidate_source.is_dir():
            source = candidate_source
            loaded_inputs = _collect_af3_json_inputs(source)
        else:
            loaded_inputs = [_load_af3_json(candidate_source)]
            source = loaded_inputs[0].source
        source_files = [loaded.source for loaded in loaded_inputs]
        parameters = (run_parameters or Af3RunParameters()).validated()
        scoring_profile = normalize_af3_scoring_profile(scoring_profile)
        input_contract = "general"
        family_plan: FamilyBatchPlan | None = None
        if scoring_profile == FIXED75_VHH_PROFILE:
            _validate_fixed75_submission(loaded_inputs)
            input_contract = "fixed75-vhh"
            if parameters.msa_reuse_mode == "vhh-family":
                provider = self.family_plan_provider
                if provider is None:
                    provider = load_af3_vhh_family_plan_provider()
                    self.family_plan_provider = provider
                family_plan = provider.build(_fixed75_family_batch_items(loaded_inputs))
        if mode not in {"full", "inference"}:
            raise ValueError("AF3 运行模式必须是 full 或 inference")
        if profile.scheduler != "direct":
            raise ValueError("当前 AF3 服务器启动器只支持直接运行模式")
        workspace = posixpath.normpath(profile.resolved_workspace())
        launcher = profile.launcher_command.strip()
        if not workspace.startswith("/") or workspace == "/":
            raise ValueError("远程工作目录必须是安全的 Ubuntu 绝对路径")
        if not launcher.startswith("/"):
            raise ValueError("AF3 提交脚本必须是 Ubuntu 绝对路径")

        if job_id is None:
            safe_id = _new_job_id()
        else:
            safe_id = normalize_job_name(job_id)
        jobs_root = posixpath.join(workspace, "jobs")
        remote_job_dir = posixpath.join(jobs_root, safe_id)
        local_state_path = self.state_dir / f"{safe_id}.json"
        if local_state_path.exists():
            raise ValueError(f"任务名称已存在，请更换任务名称：{safe_id}")
        canonical_submission = profile.directory_layout.strip() == "canonical_v1"
        if canonical_submission:
            validate_submission_plan(
                self.session,
                target_slug=profile.target_slug.strip(),
                engine="alphafold3",
                task_name=safe_id,
                expected_job_dir=remote_job_dir,
            )
        self.state_dir.mkdir(parents=True, exist_ok=True)
        prepared_family_plan = (
            _publish_family_plan_create_only(self.state_dir, family_plan)
            if family_plan is not None
            else None
        )

        remote_input_dir = posixpath.join(remote_job_dir, "input")
        remote_input = (
            posixpath.join(remote_input_dir, source.name)
            if source.is_dir()
            else posixpath.join(remote_input_dir, source.name)
        )

        def report_upload(transferred: int, _file_total: int) -> None:
            if progress_callback is not None:
                progress_callback(
                    "upload",
                    min(total_bytes, max(0, transferred)),
                    total_bytes,
                )

        with tempfile.TemporaryDirectory(
            prefix=".kyno-af3-submit-", dir=self.state_dir
        ) as temporary:
            prepared_root = Path(temporary)
            upload_sources = [
                _prepare_af3_upload(
                    loaded,
                    (
                        prepared_root / source.name / loaded.source.name
                        if source.is_dir()
                        else prepared_root / loaded.source.name
                    ),
                )
                for loaded in loaded_inputs
            ]
            total_bytes = sum(path.stat().st_size for path in upload_sources) + (
                prepared_family_plan.local_path.stat().st_size
                if prepared_family_plan is not None
                else 0
            )

            _reserve_remote_job_directory(
                self.session,
                jobs_root=jobs_root,
                remote_job_dir=remote_job_dir,
                job_id=safe_id,
            )
            for path in (
                remote_input_dir,
                posixpath.join(remote_job_dir, "output"),
                posixpath.join(remote_job_dir, "logs"),
                posixpath.join(remote_job_dir, "tmp"),
            ):
                self.session.make_directories(path)
            remote_family_plan = ""
            if prepared_family_plan is not None:
                remote_family_plan_dir = posixpath.join(remote_job_dir, "control", "plan")
                self.session.make_directories(remote_family_plan_dir)
                remote_family_plan = posixpath.join(remote_family_plan_dir, "vhh_family_plan.json")
            if source.is_dir():
                self.session.make_directories(remote_input)

            if progress_callback is not None:
                progress_callback("upload", 0, total_bytes)

            transferred_offset = 0
            if prepared_family_plan is not None:
                self.session.upload_file(
                    prepared_family_plan.local_path,
                    remote_family_plan,
                    report_upload if progress_callback is not None else None,
                )
                transferred_offset = prepared_family_plan.local_path.stat().st_size
            for source_file, upload_source in zip(source_files, upload_sources, strict=True):
                destination = (
                    posixpath.join(remote_input, source_file.name)
                    if source.is_dir()
                    else remote_input
                )

                def report_file_upload(
                    transferred: int,
                    file_total: int,
                    *,
                    offset: int = transferred_offset,
                ) -> None:
                    report_upload(offset + transferred, file_total)

                self.session.upload_file(
                    upload_source,
                    destination,
                    report_file_upload if progress_callback is not None else None,
                )
                transferred_offset += upload_source.stat().st_size
            if progress_callback is not None:
                progress_callback("upload", total_bytes, total_bytes)

        if canonical_submission:
            stamp_existing_submission(
                self.session,
                target_slug=profile.target_slug.strip(),
                engine="alphafold3",
                task_name=safe_id,
                expected_job_dir=remote_job_dir,
            )

        control_tokens = ["--input-contract", input_contract]
        if prepared_family_plan is not None:
            control_tokens.extend(
                (
                    "--vhh-family-plan",
                    remote_family_plan,
                    "--vhh-family-plan-sha256",
                    prepared_family_plan.artifact_sha256,
                    "--vhh-family-body-sha256",
                    prepared_family_plan.plan_sha256,
                    "--vhh-family-policy-version",
                    prepared_family_plan.policy_version,
                    "--vhh-family-policy-sha256",
                    prepared_family_plan.policy_sha256,
                    "--vhh-family-tool-sha256",
                    prepared_family_plan.tool_sha256,
                )
            )
        command_tokens = [
            launcher,
            "--job-root",
            remote_job_dir,
            "--input",
            remote_input,
            "--mode",
            mode,
            *parameters.launcher_tokens(),
            *control_tokens,
        ]
        command = " ".join(shlex.quote(token) for token in command_tokens)
        result = self.session.run(command, timeout=30)
        exit_code = int(getattr(result, "exit_code", 1))
        stdout = str(getattr(result, "stdout", ""))
        stderr = str(getattr(result, "stderr", ""))
        if exit_code != 0 and "shard-size" in f"{stdout}\n{stderr}".casefold():
            legacy_tokens = [
                launcher,
                "--job-root",
                remote_job_dir,
                "--input",
                remote_input,
                "--mode",
                mode,
                *parameters.launcher_tokens(include_shard_size=False),
                *control_tokens,
            ]
            legacy_command = " ".join(shlex.quote(token) for token in legacy_tokens)
            result = self.session.run(legacy_command, timeout=30)
            exit_code = int(getattr(result, "exit_code", 1))
            stdout = str(getattr(result, "stdout", ""))
            stderr = str(getattr(result, "stderr", ""))
        if exit_code != 0:
            detail = stderr.strip() or stdout.strip() or "服务器没有返回详细错误"
            raise RuntimeError(f"AF3 服务器任务提交失败：{detail}")
        output_lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        scheduler_id = output_lines[-1] if output_lines else ""
        if not re.fullmatch(r"\d+", scheduler_id):
            raise RuntimeError("AF3 服务器没有返回有效的任务编号")

        job = ServerProject(
            job_id=safe_id,
            scheduler="direct",
            scheduler_id=scheduler_id,
            remote_job_dir=remote_job_dir,
            local_input=str(source),
            input_name=source.name,
            status="submitted",
            submitted_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            scoring_profile=scoring_profile,
        )
        serialized = json.dumps(asdict(job), ensure_ascii=False, indent=2) + "\n"
        self.session.write_text(posixpath.join(remote_job_dir, "job.json"), serialized)
        (self.state_dir / f"{job.job_id}.json").write_text(serialized, encoding="utf-8")
        return job

    def sync_jobs(self, profile: Af3ServerProfile) -> list[Af3RemoteJob]:
        workspace = profile.resolved_workspace().rstrip("/")
        if not workspace.startswith("/"):
            raise ValueError("远程工作目录必须是 Ubuntu 绝对路径")
        try:
            jobs = scan_server_projects(
                self.session,
                jobs_root=f"{workspace}/jobs",
                model_globs=(
                    "output/**/*_model.cif",
                    "output/**/*_model_*.cif",
                    "output/**/*.cif",
                    "output/**/*.zip",
                ),
                input_globs=("input/**/*.json",),
                log_paths=("logs/af3.log", "logs/alphafold.log", "logs/server.log"),
                known_submitted_at=load_persisted_submitted_times(self.state_dir),
                download_size_rules=AF3_DOWNLOAD_SIZE_RULES,
            )
        except RuntimeError as exc:
            raise RuntimeError(f"无法同步 AlphaFold 3 服务器任务：{exc}") from exc
        self.state_dir.mkdir(parents=True, exist_ok=True)
        for job in jobs:
            (self.state_dir / f"{job.job_id}.json").write_text(
                json.dumps(asdict(job), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return jobs

    def check_environment(self, profile: Af3ServerProfile) -> str:
        launcher = shlex.quote(profile.launcher_command.strip())
        workspace = shlex.quote(profile.resolved_workspace().rstrip("/"))
        result = self.session.run(
            f"test -x {launcher} && mkdir -p {workspace}/jobs && "
            f"test -w {workspace}/jobs && printf 'AlphaFold 提交脚本可用\\n'",
            timeout=30,
        )
        if getattr(result, "exit_code", 1) != 0:
            detail = (
                str(getattr(result, "stderr", "")).strip()
                or str(getattr(result, "stdout", "")).strip()
                or "服务器端 AlphaFold 提交脚本不可用"
            )
            raise RuntimeError(detail)
        return str(getattr(result, "stdout", "")).strip()

    def delete_job(self, profile: Af3ServerProfile, job: Af3RemoteJob) -> None:
        workspace = posixpath.normpath(profile.resolved_workspace())
        if not workspace.startswith("/") or workspace == "/":
            raise ValueError("远程工作目录必须是安全的 Ubuntu 绝对路径")
        if not job.job_id or job.job_id in {".", ".."} or "/" in job.job_id or "\\" in job.job_id:
            raise ValueError("任务名称包含不安全字符，已拒绝删除")
        jobs_root = posixpath.join(workspace, "jobs")
        expected = posixpath.join(jobs_root, job.job_id)
        if posixpath.normpath(job.remote_job_dir) != expected:
            raise ValueError("所选任务不属于当前服务器任务列表，已拒绝删除")
        command = (
            f"jobs_root={shlex.quote(jobs_root)}; "
            f"target={shlex.quote(expected)}; "
            'case "$target" in "$jobs_root"/*) '
            'test -d "$target" && rm -rf -- "$target" ;; '
            "*) exit 64 ;; esac"
        )
        result = self.session.run(command, timeout=60)
        if getattr(result, "exit_code", 1) != 0:
            raise RuntimeError(
                str(getattr(result, "stderr", "")).strip() or "服务器拒绝删除所选 AlphaFold 任务"
            )
        cache_path = self.state_dir / f"{job.job_id}.json"
        if cache_path.is_file():
            cache_path.unlink()

    def retry(self, job: Af3RemoteJob) -> Af3RemoteJob:
        """Requeue only failed shards of one persistent AF3 project."""

        if not re.fullmatch(r"[A-Za-z0-9_.-]+", job.job_id):
            raise ValueError("AF3 任务名称包含不安全字符，无法重试")
        workspace = posixpath.dirname(posixpath.dirname(job.remote_job_dir.rstrip("/")))
        queue = posixpath.join(workspace, "bin", "af3_queue.py")
        database = posixpath.join(workspace, "state", "queue.sqlite3")
        command = (
            f"{shlex.quote(queue)} --database {shlex.quote(database)} "
            f"retry --job-id {shlex.quote(job.job_id)}"
        )
        result = self.session.run(command, timeout=20)
        if getattr(result, "exit_code", 1) != 0:
            raise RuntimeError(
                str(getattr(result, "stderr", "")).strip() or "服务器拒绝重试 AF3 任务"
            )
        if not str(getattr(result, "stdout", "")).strip().endswith("1"):
            raise RuntimeError("该 AF3 项目没有可重试的失败分片")
        return ServerProject(**{**asdict(job), "status": "pending"})

    def cancel(self, job: Af3RemoteJob) -> Af3RemoteJob:
        """Stop one AF3 server job while preserving its current files."""

        if job.scheduler == "slurm" and job.scheduler_id:
            stop_command = f"scancel {shlex.quote(job.scheduler_id)}"
        else:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", job.job_id):
                raise ValueError("AF3 任务名称包含不安全字符，无法停止")
            workspace = posixpath.dirname(posixpath.dirname(job.remote_job_dir.rstrip("/")))
            queue = posixpath.join(workspace, "bin", "af3_queue.py")
            database = posixpath.join(workspace, "state", "queue.sqlite3")
            safe_container_id = re.sub(r"[^A-Za-z0-9_.-]", "-", job.job_id)[:80]
            container_names = [
                f"kyno-af3-{safe_container_id}",
                *(
                    f"kyno-af3-{safe_container_id}-msa-{lane}"
                    for lane in range(1, AF3_MSA_MAX_CONCURRENCY + 1)
                ),
            ]
            stop_containers = " ".join(
                f'(docker stop --time 30 {shlex.quote(name)} >/dev/null 2>&1) & pids="$pids $!";'
                for name in container_names
            )
            stop_command = (
                f"test -x {shlex.quote(queue)} || exit 69; "
                f"{shlex.quote(queue)} --database {shlex.quote(database)} "
                f"cancel --job-id {shlex.quote(job.job_id)}; code=$?; "
                "if [ $code -ne 0 ]; then exit $code; fi; "
                "pids=''; cleanup_failed=0; "
                f"{stop_containers} "
                'for pid in $pids; do wait "$pid" || cleanup_failed=1; done; '
                "if [ $cleanup_failed -ne 0 ]; then "
                "echo AF3_CANCEL_CLEANUP_WARNING >&2; fi; exit 0"
            )
        result = self.session.run(
            stop_command,
            timeout=60,
        )
        if getattr(result, "exit_code", 1) != 0:
            raise RuntimeError(str(getattr(result, "stderr", "")).strip() or "服务器拒绝停止任务")
        return ServerProject(
            **{
                **asdict(job),
                "status": "cancelled",
            }
        )

    def summarize_job(
        self,
        job: Af3RemoteJob,
        *,
        scoring_profile: str | None = None,
    ) -> dict[str, Any]:
        """Create or read a compact ranking for one completed AF3 project."""

        if job.status != "completed":
            raise ValueError("只有已完成的 AlphaFold 3 任务可以查看任务详情。")
        job_root = self._validated_remote_job_dir(job)
        scoring_profile = normalize_af3_scoring_profile(
            job.scoring_profile if scoring_profile is None else scoring_profile
        )
        default_summary_path = posixpath.join(job_root, "af3_batch_summary.json")
        summary_name = (
            f"af3_batch_summary_fixed75_vhh_v{FIXED75_SCORING_CONTRACT_VERSION}.json"
            if scoring_profile == "fixed75_vhh"
            else "af3_batch_summary.json"
        )
        summary_path = shlex.quote(posixpath.join(job_root, summary_name))
        script = render_remote_af3_summary_python()
        command = (
            f"if test -s {summary_path}; then cat {summary_path}; else "
            f"python3 -c {shlex.quote(script)} "
            f"{shlex.quote(posixpath.join(job_root, 'output'))} "
            f"{shlex.quote(job_root)} {shlex.quote(scoring_profile)}; "
            f"test {shlex.quote(default_summary_path)} = {summary_path} || "
            f"mv -f {shlex.quote(default_summary_path)} {summary_path}; fi"
        )
        result = self.session.run(command, timeout=120)
        if int(getattr(result, "exit_code", 1)) != 0:
            detail = (
                str(getattr(result, "stderr", "")).strip()
                or str(getattr(result, "stdout", "")).strip()
                or "服务器没有返回汇总错误详情"
            )
            raise RuntimeError(f"AlphaFold 3 任务详情生成失败：{detail}")
        stdout = str(getattr(result, "stdout", ""))
        try:
            payload = parse_remote_json_document(stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("服务器没有返回有效的 AlphaFold 3 任务详情") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("服务器返回的 AlphaFold 3 任务详情格式无效")
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise RuntimeError("该任务没有找到可汇总的 AlphaFold 3 summary_confidences JSON。")
        return payload

    def download_prediction_structure(
        self,
        job: Af3RemoteJob,
        *,
        relative_path: str,
        destination: Path,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> PredictionStructureDownloadReceipt:
        """Download one verified AF3 final model without overwriting local files."""

        if job.status != "completed":
            raise ValueError("只有已完成的 AlphaFold 3 任务可以下载单个预测结构")
        validated_path = validate_prediction_relative_path(relative_path).as_posix()
        summary = self.summarize_job(job)
        candidates = summary.get("candidates")
        published_paths = (
            {
                str(row.get("top_model_path", "")).strip()
                for row in candidates
                if isinstance(row, dict)
            }
            if isinstance(candidates, list)
            else set()
        )
        if validated_path not in published_paths:
            raise ValueError("所选结构不属于该任务当前发布的候选汇总")
        job_root = self._validated_remote_job_dir(job)
        artifact = inspect_remote_prediction_structure(
            self.session,
            engine="alphafold3",
            job_id=job.job_id,
            output_root=posixpath.join(job_root, "output"),
            relative_path=validated_path,
        )
        return download_verified_prediction_structure(
            self.session,
            artifact,
            destination,
            progress_callback=progress_callback,
        )

    @staticmethod
    def _validated_remote_job_dir(job: Af3RemoteJob) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", job.job_id):
            raise ValueError("AF3 任务名称包含不安全字符")
        root = posixpath.normpath(job.remote_job_dir.strip())
        if (
            not root.startswith("/")
            or root == "/"
            or posixpath.basename(root) != job.job_id
            or posixpath.basename(posixpath.dirname(root)) != "jobs"
        ):
            raise ValueError("AF3 任务目录不符合受管 jobs/<任务名> 结构")
        return root

    def build_download_archive_command(
        self,
        job: Af3RemoteJob,
        *,
        result_mode: Af3ResultMode = "balanced",
        include_logs: bool = False,
        remote_archive: str | None = None,
    ) -> str:
        """Build a safe, single-stream tar download for one managed AF3 job."""

        if result_mode not in {"complete", "balanced", "minimal"}:
            raise ValueError("AF3 下载内容必须是 complete、balanced 或 minimal")
        job_root = self._validated_remote_job_dir(job)
        archive = remote_archive or posixpath.join(
            job_root, "tmp", f".kyno-download-{uuid4().hex}.tar.gz"
        )
        expected_tmp = posixpath.join(job_root, "tmp")
        if posixpath.dirname(posixpath.normpath(archive)) != expected_tmp:
            raise ValueError("AF3 临时下载包必须位于任务 tmp 目录")

        selector = _af3_result_mode_find_selector(
            result_mode,
            include_logs=include_logs,
        )

        return (
            "set -eu; "
            f"job_root={shlex.quote(job_root)}; archive={shlex.quote(archive)}; "
            'test -d "$job_root/input" && test -d "$job_root/output"; '
            'test ! -L "$job_root"; mkdir -p "$job_root/tmp"; rm -f -- "$archive"; '
            f'cd "$job_root"; ( {selector} ) | '
            'tar --null --files-from=- -czf "$archive"; '
            'test -s "$archive"; stat -c %s "$archive"'
        )

    @staticmethod
    def _extract_download_archive(archive: Path, destination: Path) -> None:
        destination = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "r:gz") as handle:
            members = handle.getmembers()
            for member in members:
                target = (destination / member.name).resolve()
                try:
                    target.relative_to(destination)
                except ValueError as exc:
                    raise ValueError("AF3 下载包包含越界路径，已拒绝解包") from exc
                if member.issym() or member.islnk():
                    raise ValueError("AF3 下载包包含链接，已拒绝解包")
            handle.extractall(destination, members=members)

    def compact_remote_job(
        self,
        profile: Af3ServerProfile,
        job: Af3RemoteJob,
        *,
        result_mode: Af3ResultMode = "balanced",
    ) -> None:
        """Explicitly remove recomputable large AF3 artifacts after a verified download."""

        if result_mode == "complete":
            return
        if result_mode not in {"balanced", "minimal"}:
            raise ValueError("AF3 服务器瘦身模式无效")
        workspace = posixpath.normpath(profile.resolved_workspace())
        expected = posixpath.join(workspace, "jobs", job.job_id)
        job_root = self._validated_remote_job_dir(job)
        if not workspace.startswith("/") or workspace == "/" or job_root != expected:
            raise ValueError("所选 AF3 任务不属于当前服务器工作区")
        output = posixpath.join(job_root, "output")
        commands = [
            "set -eu",
            f"target={shlex.quote(job_root)}",
            f"output={shlex.quote(output)}",
            'test -d "$output" && test ! -L "$target"',
            'if find "$target" -type l -print -quit | grep -q .; then exit 66; fi',
            (
                'if find "$output/units" -mindepth 2 -maxdepth 2 -type f '
                "-name 'COMMIT.json' -print -quit 2>/dev/null | grep -q .; then "
                "echo 'atomic committed AF3 units are immutable; compaction refused' "
                ">&2; exit 75; fi"
            ),
            "find \"$output\" -type f -name '*_data.json' -delete",
            (
                'find "$output" -type f '
                "-path '*/seed-*_sample-*/*_confidences.json' "
                "! -name '*_summary_confidences.json' -delete"
            ),
        ]
        if result_mode == "minimal":
            commands.extend(
                [
                    (
                        'find "$output" -mindepth 2 -maxdepth 2 -type f '
                        "-name '*_confidences.json' "
                        "! -name '*_summary_confidences.json' -delete"
                    ),
                    (
                        "find \"$output\" -type d -name 'seed-*_sample-*' "
                        "-prune -exec rm -rf -- {} +"
                    ),
                ]
            )
        result = self.session.run("; ".join(commands), timeout=120)
        if getattr(result, "exit_code", 1) != 0:
            detail = str(getattr(result, "stderr", "")).strip() or "服务器拒绝执行 AF3 瘦身"
            raise RuntimeError(detail)
        self.session.write_text(
            posixpath.join(job_root, ".kyno_retention.json"),
            json.dumps(
                {
                    "result_mode": result_mode,
                    "compacted_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "policy": "explicit_after_verified_download",
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )

    def download(
        self,
        job: Af3RemoteJob,
        destination: Path,
        *,
        progress_callback: Callable[[str, int, int], None] | None = None,
        include_logs: bool = False,
        result_mode: Af3ResultMode = "balanced",
        scoring_profile: str | None = None,
    ) -> Path:
        effective_scoring_profile = normalize_af3_scoring_profile(
            job.scoring_profile if scoring_profile is None else scoring_profile
        )
        local_job_dir = destination / job.job_id
        destination.mkdir(parents=True, exist_ok=True)
        callback = (
            (lambda done, total: progress_callback("download", done, total))
            if progress_callback is not None
            else None
        )
        with tempfile.TemporaryDirectory(
            prefix=".kyno-af3-download-", dir=destination
        ) as temporary:
            native_task = Path(temporary) / "native"
            download_file = getattr(self.session, "download_file", None)
            if callable(download_file):
                job_root = self._validated_remote_job_dir(job)
                remote_archive = posixpath.join(
                    job_root, "tmp", f".kyno-download-{uuid4().hex}.tar.gz"
                )
                local_archive = Path(temporary) / "af3-results.tar.gz"
                command = self.build_download_archive_command(
                    job,
                    result_mode=result_mode,
                    include_logs=include_logs,
                    remote_archive=remote_archive,
                )
                try:
                    result = self.session.run(command, timeout=180)
                    if getattr(result, "exit_code", 1) != 0:
                        detail = (
                            str(getattr(result, "stderr", "")).strip()
                            or str(getattr(result, "stdout", "")).strip()
                            or "服务器无法创建 AF3 压缩下载包"
                        )
                        raise RuntimeError(detail)
                    download_file(remote_archive, local_archive, callback)
                    self._extract_download_archive(local_archive, native_task)
                finally:
                    self.session.run(f"rm -f -- {shlex.quote(remote_archive)}", timeout=30)
            else:
                # Compatibility path for third-party session implementations.
                self.session.download_tree(f"{job.remote_job_dir}/input", native_task / "input")
                self.session.download_tree(
                    f"{job.remote_job_dir}/output", native_task / "output", callback
                )
                if include_logs:
                    self.session.download_tree(
                        f"{job.remote_job_dir}/logs", native_task / "logs", callback
                    )
            publish_prediction_package(
                native_task,
                local_job_dir,
                source_tool="AlphaFold 3",
                include_logs=include_logs,
                af3_result_mode=result_mode,
                af3_scoring_profile=effective_scoring_profile,
            )
            if result_mode == "complete":
                complete_archive = local_job_dir / "complete_archive"
                complete_archive.mkdir()
                for root_name in ("input", "output", "logs"):
                    source = native_task / root_name
                    if source.is_dir():
                        shutil.copytree(source, complete_archive / root_name)
        return local_job_dir
