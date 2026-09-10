"""Authoritative server path rules shared by KYNO prediction engines."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Literal, cast

DirectoryLayout = Literal["legacy", "canonical_v1"]
EngineSlug = Literal["alphafold3", "boltz2", "esmfold2"]

SERVER_ROOT = "/srv/kyno"
VHH_PROJECTS_ROOT = f"{SERVER_ROOT}/projects/vhh"
PATH_CONTRACT_VERSION = 1


@dataclass(frozen=True)
class EnginePathSpec:
    display_name: str
    task_suffix: str
    service_slug: str
    project_dir: str


ENGINE_REGISTRY: dict[EngineSlug, EnginePathSpec] = {
    "alphafold3": EnginePathSpec(
        display_name="AlphaFold 3",
        task_suffix="af3",
        service_slug="alphafold3",
        project_dir="alphafold3",
    ),
    "boltz2": EnginePathSpec(
        display_name="Boltz-2",
        task_suffix="b2",
        service_slug="boltz2",
        project_dir="boltz2",
    ),
    "esmfold2": EnginePathSpec(
        display_name="ESMFold2",
        task_suffix="esm",
        service_slug="esmfold2",
        project_dir="esmfold2",
    ),
}

_TARGET_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")


def normalize_directory_layout(value: object) -> DirectoryLayout:
    layout = str(value).strip()
    if layout not in {"legacy", "canonical_v1"}:
        raise ValueError("服务器目录模式必须是 legacy 或 canonical_v1")
    return cast(DirectoryLayout, layout)


def normalize_engine_slug(value: object) -> EngineSlug:
    engine = str(value).strip()
    if engine not in ENGINE_REGISTRY:
        raise ValueError("模型目录必须使用 alphafold3、boltz2 或 esmfold2")
    return engine


def normalize_target_slug(value: object) -> str:
    target = str(value).strip()
    if not _TARGET_SLUG.fullmatch(target) or target in {".", ".."}:
        raise ValueError(
            "靶点代号必须是 1–64 位小写字母、数字、点、下划线或连字符，"
            "且不能包含路径分隔符"
        )
    return target


def canonical_project_workspace(target_slug: object, engine: object) -> str:
    target = normalize_target_slug(target_slug)
    engine_slug = normalize_engine_slug(engine)
    project_dir = ENGINE_REGISTRY[engine_slug].project_dir
    return posixpath.join(VHH_PROJECTS_ROOT, target, project_dir)


def canonical_service_dir(engine: object) -> str:
    engine_slug = normalize_engine_slug(engine)
    return posixpath.join(SERVER_ROOT, "services", ENGINE_REGISTRY[engine_slug].service_slug)


def canonical_runtime_dir(engine: object) -> str:
    engine_slug = normalize_engine_slug(engine)
    return posixpath.join(SERVER_ROOT, "runtime", ENGINE_REGISTRY[engine_slug].service_slug)


def resolve_project_workspace(
    *,
    directory_layout: object,
    target_slug: object,
    engine: object,
    saved_workspace: object,
) -> str:
    """Resolve a workspace without guessing a target or rewriting legacy settings."""

    layout = normalize_directory_layout(directory_layout)
    workspace = str(saved_workspace).strip()
    if workspace:
        workspace = posixpath.normpath(workspace)
    if layout == "legacy":
        return workspace

    canonical = canonical_project_workspace(target_slug, engine)
    if workspace and workspace != canonical:
        raise ValueError(
            "规范目录与已保存工作目录冲突；请先完成服务器迁移，"
            "再清空旧路径或填写规范路径"
        )
    return canonical
