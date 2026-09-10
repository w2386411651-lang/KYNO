"""Create privacy-bounded KYNO desktop releases and installed runtime layouts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
import uuid
import zipfile
from collections.abc import Collection
from pathlib import Path
from typing import Any


class DistributionError(ValueError):
    """Raised when a desktop release cannot satisfy its closed contract."""


PUBLIC_CONFIG_FILES = ("fab_analysis.yaml",)

RUNTIME_WORKSPACE_DIRECTORIES = (
    "workspace/inbox/af3",
    "workspace/inbox/boltz",
    "workspace/runs",
    "workspace/archive",
    "workspace/scratch",
    "workspace/settings",
    "workspace/shared/candidates",
    "workspace/shared/examples",
    "workspace/shared/private",
    "workspace/shared/processed",
    "workspace/shared/reference_prepared",
    "workspace/shared/references",
)

_VERSION_PATTERN = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']\s*$', re.MULTILINE)
_SEMANTIC_VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_PACKAGE_FAMILY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{3,255}$")
_PERSONAL_INSTALL_MARKER_NAME = "kyno_installation.json"
_PERSONAL_INSTALL_MARKER = {
    "distribution_mode": "per-user-installer",
    "schema_version": 1,
}
_PROTEIN_TOKEN_PATTERN = re.compile(r"(?<![A-Z])[ACDEFGHIKLMNPQRSTVWY]{80,}(?![A-Z])")
_TEXT_SUFFIXES = frozenset(
    {".csv", ".json", ".md", ".ps1", ".py", ".toml", ".txt", ".xml", ".yaml", ".yml"}
)
_PRIVATE_CREDENTIAL_PATTERNS = (
    re.compile(r"(?i)[A-Z]:\\Users\\[^\\\r\n]+\\\.ssh\\"),
    re.compile(r"(?i)/home/[^/\s]+/\.ssh/"),
    re.compile(r"(?i)id_(?:ed25519|rsa|ecdsa)"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_PRIVATE_MACHINE_PATTERNS = (
    re.compile(r"(?i)[A-Z]:\\Users\\[^\\\r\n]+\\"),
    re.compile(
        r"(?<![0-9])(?:"
        r"10\.(?:[0-9]{1,3}\.){2}[0-9]{1,3}|"
        r"192\.168\.[0-9]{1,3}\.[0-9]{1,3}|"
        r"172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.[0-9]{1,3}"
        r")(?![0-9])"
    ),
)


def release_defaults_root(*, module_file: Path | None = None) -> Path:
    """Resolve bundled defaults in source and PyInstaller executions."""

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(str(bundle_root)) / "assets" / "release_defaults"
    source = Path(__file__) if module_file is None else module_file
    return source.resolve().parents[2] / "assets" / "release_defaults"


def _copy_create_only(source: Path, destination: Path) -> None:
    if destination.exists():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp-{uuid.uuid4().hex}")
    shutil.copy2(source, temporary)
    try:
        try:
            os.link(temporary, destination)
        except FileExistsError:
            pass
    finally:
        if temporary.exists():
            temporary.unlink()


def initialize_runtime_root(runtime_root: Path, defaults_root: Path) -> Path:
    """Seed a per-user runtime without replacing any user-owned file."""

    root = runtime_root.expanduser().resolve()
    defaults = defaults_root.resolve()
    config_defaults = defaults / "config"
    for name in PUBLIC_CONFIG_FILES:
        source = config_defaults / name
        if not source.is_file():
            raise DistributionError(f"required public configuration is missing: {name}")

    for relative in RUNTIME_WORKSPACE_DIRECTORIES:
        (root / relative).mkdir(parents=True, exist_ok=True)
    (root / "config").mkdir(parents=True, exist_ok=True)
    for name in PUBLIC_CONFIG_FILES:
        _copy_create_only(config_defaults / name, root / "config" / name)
    return root


def _layout_candidates(cwd: Path, executable_dir: Path) -> tuple[Path, ...]:
    candidates: list[Path] = []
    for starting_point in (cwd, executable_dir):
        for candidate in (starting_point, *starting_point.parents):
            resolved = candidate.expanduser().resolve()
            if resolved not in candidates:
                candidates.append(resolved)
    return tuple(candidates)


def _current_package_family_name() -> str | None:
    """Return the current MSIX package family name, if this process is packaged."""

    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    appmodel_error_no_package = 15700
    error_insufficient_buffer = 122
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = kernel32.GetCurrentPackageFamilyName
    function.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR)
    function.restype = wintypes.LONG
    length = wintypes.DWORD(0)
    result = int(function(ctypes.byref(length), None))
    if result == appmodel_error_no_package:
        return None
    if result != error_insufficient_buffer or length.value == 0:
        raise DistributionError("Windows package identity could not be resolved")
    buffer = ctypes.create_unicode_buffer(length.value)
    result = int(function(ctypes.byref(length), buffer))
    if result != 0 or not buffer.value:
        raise DistributionError("Windows package identity could not be resolved")
    return buffer.value


def _migrate_legacy_settings_create_only(legacy_root: Path, runtime_root: Path) -> None:
    """Copy only known settings into package-owned state; never copy research data."""

    legacy = legacy_root.expanduser().resolve()
    destination_root = runtime_root.expanduser().resolve()
    relative_files = (
        *(Path("config") / name for name in PUBLIC_CONFIG_FILES),
        Path("workspace/settings/application_settings.json"),
    )
    for relative in relative_files:
        source = legacy / relative
        if not source.is_file() or source.is_symlink():
            continue
        resolved_source = source.resolve()
        if not resolved_source.is_relative_to(legacy):
            continue
        _copy_create_only(resolved_source, destination_root / relative)


def _has_personal_install_marker(
    executable_dir: Path,
    *,
    expected_version: str | None = None,
) -> bool:
    """Recognize legacy and version-bound per-user installer markers."""

    marker = executable_dir.expanduser().resolve() / _PERSONAL_INSTALL_MARKER_NAME
    if not marker.exists():
        return False
    if not marker.is_file() or marker.is_symlink():
        raise DistributionError("personal installation marker is invalid")
    try:
        encoded = marker.read_bytes()
        if len(encoded) > 1024:
            raise DistributionError("personal installation marker is invalid")
        payload = json.loads(encoded.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DistributionError("personal installation marker is invalid") from exc
    if payload == _PERSONAL_INSTALL_MARKER:
        return True
    if not isinstance(payload, dict):
        raise DistributionError("personal installation marker is invalid")
    version = payload.get("version")
    if (
        not isinstance(version, str)
        or _SEMANTIC_VERSION_PATTERN.fullmatch(version) is None
        or payload
        != {
            "distribution_mode": "per-user-installer",
            "schema_version": 2,
            "version": version,
        }
        or (expected_version is not None and version != expected_version)
    ):
        raise DistributionError("personal installation marker is invalid")
    return True


def is_personal_installer_runtime(
    executable_dir: Path,
    *,
    expected_version: str | None = None,
) -> bool:
    """Return whether this executable belongs to the per-user installer channel."""

    return _has_personal_install_marker(
        executable_dir,
        expected_version=expected_version,
    )


def resolve_runtime_root(
    *,
    cwd: Path | None = None,
    executable_dir: Path | None = None,
    frozen: bool | None = None,
    local_app_data: Path | None = None,
    defaults_root: Path | None = None,
    package_family_name: str | None = None,
) -> Path:
    """Resolve a legacy portable layout or initialize an installed per-user layout."""

    working_directory = (cwd or Path.cwd()).expanduser()
    binary_directory = (executable_dir or Path(sys.executable).resolve().parent).expanduser()
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    local_root = local_app_data
    if local_root is None:
        configured = os.environ.get("LOCALAPPDATA", "").strip()
        local_root = Path(configured) if configured else Path.home() / "AppData" / "Local"
    family_name = ""
    if is_frozen:
        if package_family_name is None:
            family_name = _current_package_family_name() or ""
        else:
            family_name = package_family_name.strip()
    if family_name:
        if _PACKAGE_FAMILY_NAME_PATTERN.fullmatch(family_name) is None:
            raise DistributionError("Windows package family name is invalid")
        packaged_root = local_root / "Packages" / family_name / "LocalState" / "KYNO"
        _migrate_legacy_settings_create_only(local_root / "KYNO", packaged_root)
        return initialize_runtime_root(
            packaged_root,
            defaults_root or release_defaults_root(),
        )

    if is_frozen and _has_personal_install_marker(binary_directory):
        return initialize_runtime_root(
            local_root / "KYNO",
            defaults_root or release_defaults_root(),
        )

    for candidate in _layout_candidates(working_directory, binary_directory):
        if (candidate / "workspace").is_dir() and (candidate / "config").is_dir():
            return candidate

    if not is_frozen:
        raise FileNotFoundError(
            "找不到 KYNO 项目目录；源码运行需要包含 config 与 workspace 的项目根目录"
        )
    return initialize_runtime_root(
        local_root / "KYNO",
        defaults_root or release_defaults_root(),
    )


def read_application_version(source_root: Path) -> str:
    """Read and cross-check the two existing application version sources."""

    root = source_root.resolve()
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        project_version = str(project["project"]["version"])
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        raise DistributionError(
            "pyproject.toml does not declare a valid application version"
        ) from exc
    try:
        module_text = (root / "src" / "il18_screen" / "__init__.py").read_text(
            encoding="utf-8"
        )
    except OSError as exc:
        raise DistributionError("the application version module is missing") from exc
    match = _VERSION_PATTERN.search(module_text)
    if match is None:
        raise DistributionError("the application version module is invalid")
    module_version = match.group(1)
    if project_version != module_version:
        raise DistributionError(
            f"application version sources disagree: {project_version} != {module_version}"
        )
    if _SEMANTIC_VERSION_PATTERN.fullmatch(project_version) is None:
        raise DistributionError("application version must use MAJOR.MINOR.PATCH")
    return project_version


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _relative_files(root: Path) -> tuple[Path, ...]:
    return tuple(
        sorted(
            (path for path in root.rglob("*") if path.is_file()),
            key=lambda path: path.relative_to(root).as_posix(),
        )
    )


def _verify_public_text(
    path: Path,
    text: str,
    *,
    approved_public_sequence_sha256: Collection[str],
) -> None:
    for pattern in _PRIVATE_CREDENTIAL_PATTERNS:
        if pattern.search(text):
            raise DistributionError(f"private credential path found in {path.as_posix()}")
    for pattern in _PRIVATE_MACHINE_PATTERNS:
        if pattern.search(text):
            raise DistributionError(f"private machine identity found in {path.as_posix()}")
    approved = frozenset(value.casefold() for value in approved_public_sequence_sha256)
    for match in _PROTEIN_TOKEN_PATTERN.finditer(text.upper()):
        sequence_sha256 = hashlib.sha256(match.group(0).encode("ascii")).hexdigest()
        if sequence_sha256.casefold() not in approved:
            raise DistributionError(f"unapproved protein sequence found in {path.as_posix()}")


def verify_public_release_tree(
    root: Path,
    *,
    approved_public_sequence_sha256: Collection[str],
) -> None:
    """Reject machine identities, credentials and unapproved long sequences."""

    release_root = root.resolve()
    for path in _relative_files(release_root):
        relative = path.relative_to(release_root).as_posix()
        if path.suffix.casefold() not in _TEXT_SUFFIXES:
            binary = path.read_bytes()
            if any(
                pattern.search(binary.decode("latin-1"))
                for pattern in _PRIVATE_CREDENTIAL_PATTERNS
            ):
                raise DistributionError(f"private credential path found in {relative}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise DistributionError(f"release text is not valid UTF-8: {relative}") from exc
        _verify_public_text(
            Path(relative),
            text,
            approved_public_sequence_sha256=approved_public_sequence_sha256,
        )


def _portable_readme(version: str) -> str:
    return (
        f"KYNO Portable v{version}\n\n"
        "Double-click KYNO.exe to start. Keep the complete folder together.\n"
        "User settings are stored below workspace/settings. Research inputs and results should\n"
        "remain in the separate nanobody workspace selected by the user.\n\n"
        "This package contains no server password, SSH private key, private research sequence,\n"
        "AlphaFold model/database, Boltz model/runtime, FoldX, Rosetta or PyMOL. Server features\n"
        "require a separately authorized account and independently deployed runtime.\n"
    )


def build_portable_release(
    *,
    source_root: Path,
    defaults_root: Path,
    executable: Path,
    destination: Path,
    channel: str,
    authenticode_status: str,
    allow_unsigned_beta: bool,
    approved_public_sequence_sha256: Collection[str],
) -> dict[str, Any]:
    """Materialize one create-only, privacy-checked Windows portable release."""

    version = read_application_version(source_root)
    normalized_channel = channel.strip().casefold()
    if normalized_channel not in {"beta", "stable"}:
        raise DistributionError("release channel must be beta or stable")
    signature_valid = authenticode_status == "Valid"
    if normalized_channel == "stable" and not signature_valid:
        raise DistributionError("a stable release requires valid Authenticode")
    if normalized_channel == "beta" and not signature_valid and not allow_unsigned_beta:
        raise DistributionError("an unsigned beta requires explicit allow_unsigned_beta")
    if not executable.is_file():
        raise DistributionError(f"KYNO executable is missing: {executable}")
    if destination.exists():
        raise DistributionError(f"release destination already exists: {destination}")

    parent = destination.resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".{destination.name}.staging-{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        initialize_runtime_root(staging, defaults_root)
        shutil.copy2(executable, staging / "KYNO.exe")
        for name in ("LICENSE", "THIRD_PARTY_TOOLS.md"):
            source = source_root / name
            if not source.is_file():
                raise DistributionError(f"required release notice is missing: {name}")
            shutil.copy2(source, staging / name)
        (staging / "README_PORTABLE.txt").write_text(
            _portable_readme(version),
            encoding="utf-8",
        )
        verify_public_release_tree(
            staging,
            approved_public_sequence_sha256=approved_public_sequence_sha256,
        )
        files = [
            {
                "path": path.relative_to(staging).as_posix(),
                "size_bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
            for path in _relative_files(staging)
        ]
        manifest: dict[str, Any] = {
            "schema_version": 1,
            "release_kind": "kyno-windows-portable",
            "product": "KYNO",
            "version": version,
            "channel": normalized_channel,
            "platform": "windows-x86_64",
            "authenticode": {
                "status": authenticode_status,
                "valid": signature_valid,
            },
            "contains_research_data": False,
            "contains_credentials": False,
            "files": files,
        }
        manifest["release_identity_sha256"] = hashlib.sha256(
            _canonical_json(manifest)
        ).hexdigest()
        (staging / "release_manifest.json").write_bytes(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
            + b"\n"
        )
        verify_public_release_tree(
            staging,
            approved_public_sequence_sha256=approved_public_sequence_sha256,
        )
        staging.replace(destination)
        return manifest
    except Exception:
        if staging.is_dir() and staging.parent == parent and staging.name.startswith(
            f".{destination.name}.staging-"
        ):
            shutil.rmtree(staging)
        raise


def create_deterministic_zip(source: Path, destination: Path) -> str:
    """Write a stable ZIP from one release tree and return its SHA-256."""

    root = source.resolve()
    if not root.is_dir():
        raise DistributionError(f"release tree is missing: {root}")
    if destination.exists():
        raise DistributionError(f"ZIP destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        destination,
        mode="x",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for path in _relative_files(root):
            relative = path.relative_to(root).as_posix()
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(
                info,
                path.read_bytes(),
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
    return _sha256(destination)
