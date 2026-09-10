"""Prepare the public request used by the ESMFold2 VHH design workflow."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Literal, TypedDict

from .numbering import NumberingResult

DesignScope = Literal["cdr3", "all_cdrs"]
HotspotRankingPolicy = Literal["weighted_hotspot_coverage_then_iptm"]

_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")
_JOB_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,79}")
_DISPLAY_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,80}")
_CDR_NAMES = ("CDR1", "CDR2", "CDR3")


class _HotspotPolicyPayload(TypedDict):
    core_hotspots: list[str]
    peripheral_hotspots: list[str]
    contact_distance_angstrom: float
    minimum_core_hits: int
    minimum_total_hits: int
    core_weight: float
    peripheral_weight: float
    ranking_policy: HotspotRankingPolicy


@dataclass(frozen=True)
class EsmVhhDesignCampaign:
    """One bounded sweep of independent sequence-optimization trajectories."""

    seed_start: int = 0
    seed_count: int = 16
    batch_size: int = 6
    top_k: int = 20
    use_scaling_critics: bool = False

    def validate(self) -> None:
        integer_fields = {
            "seed_start": self.seed_start,
            "seed_count": self.seed_count,
            "batch_size": self.batch_size,
            "top_k": self.top_k,
        }
        if any(type(value) is not int for value in integer_fields.values()):
            raise ValueError("设计批次参数必须为整数")
        if self.seed_start < 0 or self.seed_start > 2_147_483_647:
            raise ValueError("起始随机种子超出范围")
        if not 1 <= self.seed_count <= 128:
            raise ValueError("随机种子数量需为 1–128")
        if not 1 <= self.batch_size <= 6:
            raise ValueError("每个种子的并行候选数需为 1–6")
        if not 1 <= self.top_k <= self.seed_count * self.batch_size:
            raise ValueError("入选数量不能超过本批次生成候选总数")
        if type(self.use_scaling_critics) is not bool:
            raise ValueError("评审模型开关必须是布尔值")


@dataclass(frozen=True)
class EsmVhhHotspotPolicy:
    """Closed epitope-gating policy shared by optimization and final ranking."""

    core_hotspots: tuple[str, ...]
    peripheral_hotspots: tuple[str, ...]
    contact_distance_angstrom: float = 5.0
    minimum_core_hits: int = 1
    minimum_total_hits: int = 3
    core_weight: float = 2.0
    peripheral_weight: float = 1.0
    ranking_policy: HotspotRankingPolicy = "weighted_hotspot_coverage_then_iptm"

    def validated_payload(self, target_sequence: str) -> _HotspotPolicyPayload:
        core = _validate_hotspots(self.core_hotspots, target_sequence)
        peripheral = _validate_hotspots(self.peripheral_hotspots, target_sequence)
        if not core or not peripheral or set(core) & set(peripheral):
            raise ValueError("核心与外围表位必须非空且互不重叠")
        if (
            self.contact_distance_angstrom != 5.0
            or self.core_weight != 2.0
            or self.peripheral_weight != 1.0
            or self.ranking_policy != "weighted_hotspot_coverage_then_iptm"
        ):
            raise ValueError("当前热点门控合同固定为5Å、核心2权重、外围1权重和热点优先排名")
        if (
            type(self.minimum_core_hits) is not int
            or type(self.minimum_total_hits) is not int
            or not 1 <= self.minimum_core_hits <= len(core)
            or not self.minimum_core_hits
            <= self.minimum_total_hits
            <= len(core) + len(peripheral)
        ):
            raise ValueError("热点硬门槛超出核心/外围热点数量范围")
        return {
            "core_hotspots": core,
            "peripheral_hotspots": peripheral,
            "contact_distance_angstrom": 5.0,
            "minimum_core_hits": self.minimum_core_hits,
            "minimum_total_hits": self.minimum_total_hits,
            "core_weight": 2.0,
            "peripheral_weight": 1.0,
            "ranking_policy": self.ranking_policy,
        }


def _normalize_sequence(value: str, *, label: str, minimum: int, maximum: int) -> str:
    sequence = "".join(value.split()).upper().removesuffix("*")
    if not minimum <= len(sequence) <= maximum:
        raise ValueError(f"{label}长度需为 {minimum}–{maximum} aa")
    invalid = sorted(set(sequence) - _AMINO_ACIDS)
    if invalid:
        raise ValueError(f"{label}含有不支持的氨基酸字符")
    return sequence


def _validated_cdr_regions(
    numbering: NumberingResult, sequence_length: int
) -> dict[str, list[int]]:
    if (
        numbering.status != "numbered"
        or numbering.backend.casefold() != "anarcii"
        or numbering.scheme.casefold() != "imgt"
        or numbering.chain_type != "H"
    ):
        raise ValueError("VHH 必须先通过 ANARCII/IMGT 重链编号")
    regions: dict[str, list[int]] = {}
    previous_end = 0
    for name in _CDR_NAMES:
        bounds = numbering.regions.get(name)
        if (
            not isinstance(bounds, tuple)
            or len(bounds) != 2
            or any(type(value) is not int for value in bounds)
        ):
            raise ValueError(f"ANARCII 编号缺少 {name}")
        start, end = bounds
        if not 1 <= start <= end <= sequence_length or start <= previous_end:
            raise ValueError("ANARCII CDR 区域与 VHH 序列不一致")
        regions[name] = [start, end]
        previous_end = end
    return regions


def _validate_hotspots(hotspots: tuple[str, ...], target_sequence: str) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in hotspots:
        token = raw.strip().upper()
        match = re.fullmatch(r"([ACDEFGHIKLMNPQRSTVWY])([1-9][0-9]*)", token)
        if match is None:
            raise ValueError("表位需写成氨基酸字母加序号，例如 L150")
        position = int(match.group(2))
        if position > len(target_sequence) or target_sequence[position - 1] != match.group(1):
            raise ValueError("表位编号与靶蛋白序列不一致")
        if token not in seen:
            normalized.append(token)
            seen.add(token)
    return normalized


def create_vhh_design_request(
    *,
    job_name: str,
    target_name: str,
    target_sequence: str,
    scaffold_name: str,
    scaffold_sequence: str,
    numbering: NumberingResult,
    design_scope: DesignScope,
    target_hotspots: tuple[str, ...] = (),
    hotspot_policy: EsmVhhHotspotPolicy | None = None,
    campaign: EsmVhhDesignCampaign | None = None,
) -> dict[str, object]:
    """Create one canonical sequence-design request from user-facing inputs."""

    normalized_job_name = job_name.strip().casefold()
    if _JOB_NAME.fullmatch(normalized_job_name) is None:
        raise ValueError("任务名需为 3–80 位小写字母、数字、下划线或连字符")
    target_label = target_name.strip()
    scaffold_label = scaffold_name.strip()
    if _DISPLAY_NAME.fullmatch(target_label) is None or _DISPLAY_NAME.fullmatch(
        scaffold_label
    ) is None:
        raise ValueError("靶点名和框架名需为 1–80 个可显示字符")

    target = _normalize_sequence(target_sequence, label="靶蛋白", minimum=20, maximum=1500)
    scaffold = _normalize_sequence(scaffold_sequence, label="VHH框架", minimum=90, maximum=160)
    regions = _validated_cdr_regions(numbering, len(scaffold))
    if design_scope == "cdr3":
        selected_regions: tuple[str, ...] = ("CDR3",)
    elif design_scope == "all_cdrs":
        selected_regions = _CDR_NAMES
    else:
        raise ValueError("未知的 VHH 设计范围")

    designable_positions = sorted(
        position
        for region in selected_regions
        for position in range(regions[region][0], regions[region][1] + 1)
    )
    prompt = list(scaffold)
    for position in designable_positions:
        prompt[position - 1] = "#"

    selected_campaign = campaign or EsmVhhDesignCampaign()
    selected_campaign.validate()
    target_payload: dict[str, object] = {
        "name": target_label,
        "sequence": target,
        "sequence_sha256": hashlib.sha256(target.encode("ascii")).hexdigest(),
    }
    schema_version = 1
    if hotspot_policy is None:
        target_payload["hotspots"] = _validate_hotspots(target_hotspots, target)
    else:
        validated_policy = hotspot_policy.validated_payload(target)
        grouped_hotspots = [
            *validated_policy["core_hotspots"],
            *validated_policy["peripheral_hotspots"],
        ]
        if target_hotspots and _validate_hotspots(target_hotspots, target) != grouped_hotspots:
            raise ValueError("热点总表必须按核心后外围的顺序与热点策略完全一致")
        schema_version = 2
        target_payload["hotspots"] = grouped_hotspots
        target_payload["hotspot_policy"] = validated_policy
    return {
        "schema_version": schema_version,
        "task_kind": "vhh_binder_design",
        "job_name": normalized_job_name,
        "target": target_payload,
        "binder": {
            "name": scaffold_label,
            "scaffold_sequence": scaffold,
            "scaffold_sha256": hashlib.sha256(scaffold.encode("ascii")).hexdigest(),
            "design_prompt": "".join(prompt),
            "design_scope": design_scope,
            "designable_positions": designable_positions,
            "numbering": {
                "provider": "ANARCII",
                "scheme": "imgt",
                "chain_type": "H",
                "regions": regions,
            },
        },
        "campaign": asdict(selected_campaign),
        "protocol": {
            "name": "biohub-esmfold2-gradient-inversion",
            "optimization_steps": 150,
            "target_chain_count": 1,
            "binder_chain_count": 1,
        },
    }


__all__ = [
    "DesignScope",
    "EsmVhhDesignCampaign",
    "EsmVhhHotspotPolicy",
    "HotspotRankingPolicy",
    "create_vhh_design_request",
]
