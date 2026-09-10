"""Safe personal-release update discovery and installer download for KYNO."""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol, cast
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import certifi

_SEMANTIC_VERSION_PATTERN = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
)
_INSTALLER_NAME_PATTERN = re.compile(
    r"KYNO-Setup-((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))-x64\.exe"
)
_REPOSITORY = "w2386411651-lang/windows-release-channel"
_PERSONAL_APP_ID = "{F5DF6A23-2608-4797-B2C2-5EE390B37445}"
_SMARTSCREEN_DISCLOSURE = (
    "Unsigned personal-research distribution; Windows SmartScreen may warn "
    "on first install or update."
)
LATEST_RELEASE_API_URL = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_MAX_METADATA_BYTES = 1024 * 1024
_MAX_CHECKSUMS_BYTES = 4096
MAX_INSTALLER_BYTES = 1024 * 1024 * 1024
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_RELEASE_RECEIPT_FIELDS = frozenset(
    {
        "schema_version",
        "receipt_kind",
        "product",
        "version",
        "architecture",
        "app_id",
        "install_scope",
        "install_location",
        "input_executable_name",
        "input_executable_sha256",
        "input_executable_size_bytes",
        "input_executable_authenticode_status",
        "installation_marker_sha256",
        "installer_file",
        "installer_sha256",
        "installer_size_bytes",
        "installer_authenticode_status",
        "signed",
        "timestamp_present",
        "inno_setup_version",
        "inno_compiler_sha256",
        "source_template_sha256",
        "sha256sums_sha256",
        "smartscreen_disclosure",
        "created_utc",
    }
)


class PersonalUpdateError(ValueError):
    """Raised when a release or installer violates the personal-channel contract."""


class _ResponseHeaders(Protocol):
    def get(self, key: str, default: str | None = None) -> str | None: ...


class HttpResponse(Protocol):
    """Minimum response surface required by the injectable network boundary."""

    status: int
    headers: _ResponseHeaders

    def read(self, amount: int = -1) -> bytes: ...

    def geturl(self) -> str: ...


class UrlOpener(Protocol):
    """Injectable HTTPS opener used by offline tests and the production client."""

    def __call__(
        self,
        request: Request,
        *,
        timeout: float,
    ) -> AbstractContextManager[HttpResponse]: ...


class InstallerLauncher(Protocol):
    """Injectable process boundary for the separately confirmed install action."""

    def __call__(self, arguments: list[str], *, close_fds: bool) -> object: ...


def _stdlib_open(
    request: Request,
    *,
    timeout: float,
) -> AbstractContextManager[HttpResponse]:
    context = ssl.create_default_context(cafile=certifi.where())
    return cast(
        AbstractContextManager[HttpResponse],
        urlopen(  # noqa: S310 - URL and CA bundle are contract-validated.
            request,
            timeout=timeout,
            context=context,
        ),
    )


def _stdlib_launch(arguments: list[str], *, close_fds: bool) -> object:
    child_environment = os.environ.copy()
    child_environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return subprocess.Popen(
        arguments,
        close_fds=close_fds,
        env=child_environment,
    )


@dataclass(frozen=True, slots=True)
class PersonalInstallerAsset:
    """One immutable installer asset selected from a GitHub release."""

    name: str
    download_url: str
    size: int
    sha256: str
    installed_executable_sha256: str = ""


@dataclass(frozen=True, slots=True)
class PersonalRelease:
    """A stable personal-channel release and its sole supported installer."""

    version: str
    asset: PersonalInstallerAsset


@dataclass(frozen=True, slots=True)
class _ReleaseMetadata:
    version: str
    installer_name: str
    installer_url: str
    installer_size: int
    checksums_url: str
    checksums_size: int
    receipt_url: str
    receipt_size: int


def _semantic_version_tuple(version: str) -> tuple[int, int, int]:
    match = _SEMANTIC_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise PersonalUpdateError("version must use stable MAJOR.MINOR.PATCH semantics")
    return tuple(int(component) for component in match.groups())  # type: ignore[return-value]


def _json_object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PersonalUpdateError(f"duplicate JSON property is not allowed: {key}")
        result[key] = value
    return result


def _load_bounded_json_object(body: bytes, *, label: str) -> Mapping[str, object]:
    try:
        payload: object = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_json_object_without_duplicates,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PersonalUpdateError(f"{label} is invalid JSON") from exc
    if not isinstance(payload, Mapping):
        raise PersonalUpdateError(f"{label} must be an object")
    return payload


def compare_semantic_versions(left: str, right: str) -> int:
    """Compare two stable semantic versions without lexicographic mistakes."""

    left_parts = _semantic_version_tuple(left)
    right_parts = _semantic_version_tuple(right)
    return (left_parts > right_parts) - (left_parts < right_parts)


def fetch_latest_release(
    *,
    opener: UrlOpener = _stdlib_open,
    timeout: float = 15.0,
) -> PersonalRelease:
    """Fetch and validate the fixed repository's anonymous latest release."""

    if timeout <= 0:
        raise PersonalUpdateError("network timeout must be positive")
    request = Request(
        LATEST_RELEASE_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "KYNO-personal-updater",
        },
        method="GET",
    )
    with opener(request, timeout=timeout) as response:
        if response.status != 200 or response.geturl() != LATEST_RELEASE_API_URL:
            raise PersonalUpdateError("GitHub latest-release response is not approved")
        body = response.read(_MAX_METADATA_BYTES + 1)
    if len(body) > _MAX_METADATA_BYTES:
        raise PersonalUpdateError("GitHub latest-release metadata is too large")
    payload = _load_bounded_json_object(
        body,
        label="GitHub latest-release metadata",
    )
    metadata = _parse_release_metadata(payload)
    checksums_request = Request(
        metadata.checksums_url,
        headers={
            "Accept": "text/plain",
            "User-Agent": "KYNO-personal-updater",
        },
        method="GET",
    )
    with opener(checksums_request, timeout=timeout) as response:
        content_length = response.headers.get("Content-Length")
        if (
            response.status != 200
            or not _approved_download_response_url(
                response.geturl(),
                requested_url=metadata.checksums_url,
            )
            or content_length is None
            or not content_length.isascii()
            or not content_length.isdecimal()
            or int(content_length) != metadata.checksums_size
        ):
            raise PersonalUpdateError("GitHub SHA256SUMS response is not approved")
        sha256sums = response.read(_MAX_CHECKSUMS_BYTES + 1)
    if len(sha256sums) != metadata.checksums_size:
        raise PersonalUpdateError("GitHub SHA256SUMS length does not match release metadata")
    receipt_request = Request(
        metadata.receipt_url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "KYNO-personal-updater",
        },
        method="GET",
    )
    with opener(receipt_request, timeout=timeout) as response:
        content_length = response.headers.get("Content-Length")
        if (
            response.status != 200
            or not _approved_download_response_url(
                response.geturl(),
                requested_url=metadata.receipt_url,
            )
            or content_length is None
            or not content_length.isascii()
            or not content_length.isdecimal()
            or int(content_length) != metadata.receipt_size
        ):
            raise PersonalUpdateError("GitHub release receipt response is not approved")
        release_receipt = response.read(_MAX_METADATA_BYTES + 1)
    if len(release_receipt) != metadata.receipt_size:
        raise PersonalUpdateError("GitHub release receipt length does not match metadata")
    return _release_from_metadata(metadata, sha256sums, release_receipt)


def check_for_update(
    current_version: str,
    *,
    opener: UrlOpener = _stdlib_open,
    timeout: float = 15.0,
) -> PersonalRelease | None:
    """Return the validated latest release only when it is strictly newer."""

    release = fetch_latest_release(opener=opener, timeout=timeout)
    if compare_semantic_versions(current_version, release.version) >= 0:
        return None
    return release


def download_installer(
    asset: PersonalInstallerAsset,
    *,
    temp_root: Path | None = None,
    opener: UrlOpener = _stdlib_open,
    timeout: float = 60.0,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Download one installer to a unique temp directory and verify it before commit."""

    _validate_installer_asset(asset)
    if timeout <= 0:
        raise PersonalUpdateError("network timeout must be positive")
    root = Path(tempfile.gettempdir()) if temp_root is None else Path(temp_root)
    if not root.is_dir() or root.is_symlink():
        raise PersonalUpdateError("update temporary root must be an existing real directory")
    download_dir = Path(tempfile.mkdtemp(prefix="kyno-update-", dir=root))
    staging_path = download_dir / f".{asset.name}.part"
    final_path = download_dir / asset.name
    committed = False
    try:
        request = Request(
            asset.download_url,
            headers={
                "Accept": "application/octet-stream",
                "User-Agent": "KYNO-personal-updater",
            },
            method="GET",
        )
        digest = hashlib.sha256()
        actual_size = 0
        with opener(request, timeout=timeout) as response:
            content_length = response.headers.get("Content-Length")
            if (
                response.status != 200
                or not _approved_download_response_url(
                    response.geturl(),
                    requested_url=asset.download_url,
                )
                or content_length is None
                or not content_length.isascii()
                or not content_length.isdecimal()
                or int(content_length) != asset.size
            ):
                raise PersonalUpdateError("installer download response is not approved")
            if on_progress is not None:
                on_progress(0, asset.size)
            with staging_path.open("xb") as destination:
                while chunk := response.read(1024 * 1024):
                    actual_size += len(chunk)
                    if actual_size > asset.size or actual_size > MAX_INSTALLER_BYTES:
                        raise PersonalUpdateError("installer download exceeded its declared size")
                    digest.update(chunk)
                    destination.write(chunk)
                    if on_progress is not None:
                        on_progress(actual_size, asset.size)
                destination.flush()
                os.fsync(destination.fileno())
        if actual_size != asset.size:
            raise PersonalUpdateError("installer download length does not match release metadata")
        if digest.hexdigest() != asset.sha256:
            raise PersonalUpdateError("installer SHA-256 does not match SHA256SUMS")
        os.link(staging_path, final_path)
        staging_path.unlink()
        committed = True
        return final_path
    except PersonalUpdateError:
        raise
    except OSError as exc:
        raise PersonalUpdateError("installer could not be committed create-only") from exc
    finally:
        if not committed:
            for owned_path in (staging_path, final_path):
                try:
                    owned_path.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                download_dir.rmdir()
            except OSError:
                pass


def _validate_installer_asset(asset: PersonalInstallerAsset) -> None:
    name_match = _INSTALLER_NAME_PATTERN.fullmatch(asset.name)
    if name_match is None:
        raise PersonalUpdateError("installer asset name is invalid")
    expected_url = (
        f"https://github.com/{_REPOSITORY}/releases/download/"
        f"v{name_match.group(1)}/{asset.name}"
    )
    if (
        asset.download_url != expected_url
        or not isinstance(asset.size, int)
        or isinstance(asset.size, bool)
        or not 0 < asset.size <= MAX_INSTALLER_BYTES
        or re.fullmatch(r"[0-9a-f]{64}", asset.sha256) is None
    ):
        raise PersonalUpdateError("installer asset is invalid")


def _approved_download_response_url(final_url: str, *, requested_url: str) -> bool:
    if final_url == requested_url:
        return True
    parsed = urlsplit(final_url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "release-assets.githubusercontent.com"
        and parsed.username is None
        and parsed.password is None
        and parsed.port is None
        and bool(parsed.path)
    )


@contextmanager
def _locked_windows_installer(path: Path) -> Iterator[tuple[BinaryIO, int]]:
    if os.name != "nt":
        raise PersonalUpdateError("installer launch is supported only on Windows")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_information = kernel32.GetFileInformationByHandle
    get_information.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    get_information.restype = wintypes.BOOL
    get_final_path = kernel32.GetFinalPathNameByHandleW
    get_final_path.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    get_final_path.restype = wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    generic_read = 0x80000000
    file_share_read = 0x00000001
    open_existing = 3
    file_attribute_normal = 0x00000080
    file_flag_open_reparse_point = 0x00200000
    file_attribute_directory = 0x00000010
    file_attribute_reparse_point = 0x00000400
    raw_handle = create_file(
        str(path),
        generic_read,
        file_share_read,
        None,
        open_existing,
        file_attribute_normal | file_flag_open_reparse_point,
        None,
    )
    invalid_handle = wintypes.HANDLE(-1).value
    if raw_handle == invalid_handle or raw_handle is None:
        error_code = ctypes.get_last_error()
        raise PersonalUpdateError(
            f"installer could not be locked for verification (Windows error {error_code})"
        )
    handle = wintypes.HANDLE(raw_handle)
    handle_owned = True
    try:
        information = _ByHandleFileInformation()
        if not get_information(handle, ctypes.byref(information)):
            error_code = ctypes.get_last_error()
            raise PersonalUpdateError(
                f"installer handle could not be inspected (Windows error {error_code})"
            )
        if information.dwFileAttributes & (
            file_attribute_directory | file_attribute_reparse_point
        ):
            raise PersonalUpdateError("installer must be a regular non-reparse file")
        final_path_buffer = ctypes.create_unicode_buffer(32768)
        final_path_length = get_final_path(
            handle,
            final_path_buffer,
            len(final_path_buffer),
            0,
        )
        if final_path_length == 0 or final_path_length >= len(final_path_buffer):
            raise PersonalUpdateError("installer final path could not be verified")
        final_path_text = final_path_buffer.value
        if final_path_text.startswith("\\\\?\\UNC\\"):
            final_path_text = "\\\\" + final_path_text[8:]
        elif final_path_text.startswith("\\\\?\\"):
            final_path_text = final_path_text[4:]
        if os.path.normcase(os.path.abspath(final_path_text)) != os.path.normcase(
            os.path.abspath(path)
        ):
            raise PersonalUpdateError("installer handle resolved to an unexpected path")
        size = (int(information.nFileSizeHigh) << 32) | int(
            information.nFileSizeLow
        )
        file_descriptor = msvcrt.open_osfhandle(int(raw_handle), os.O_RDONLY)
        handle_owned = False
        with os.fdopen(file_descriptor, "rb", closefd=True) as locked_file:
            yield cast(BinaryIO, locked_file), size
    finally:
        if handle_owned:
            close_handle(handle)


def launch_installer(
    installer_path: Path,
    asset: PersonalInstallerAsset,
    *,
    launcher: InstallerLauncher = _stdlib_launch,
    bridge_path: Path | None = None,
    installed_executable_path: Path | None = None,
    parent_pid: int | None = None,
) -> None:
    """Reverify the installer and hand the update to an independent bridge."""

    _validate_installer_asset(asset)
    requested_path = Path(installer_path)
    if requested_path.is_symlink():
        raise PersonalUpdateError("installer path must not be a symbolic link")
    try:
        resolved_path = requested_path.resolve(strict=True)
    except OSError as exc:
        raise PersonalUpdateError("installer path is unavailable") from exc
    if resolved_path.name != asset.name:
        raise PersonalUpdateError("installer path is not an approved downloaded installer")
    name_match = _INSTALLER_NAME_PATTERN.fullmatch(asset.name)
    if name_match is None or _SHA256_PATTERN.fullmatch(
        asset.installed_executable_sha256
    ) is None:
        raise PersonalUpdateError("installer release does not bind the installed executable")
    target_version = name_match.group(1)
    current_executable = Path(
        sys.executable if installed_executable_path is None else installed_executable_path
    )
    bridge_source = Path(
        current_executable.with_name("KYNO-update-bridge.exe")
        if bridge_path is None
        else bridge_path
    )
    bridge_copy = resolved_path.parent / "KYNO-update-bridge.exe"
    install_log = resolved_path.with_suffix(".install.log")
    result_json = resolved_path.with_suffix(".update-result.json")
    process_id = os.getpid() if parent_pid is None else parent_pid
    if (
        not isinstance(process_id, int)
        or isinstance(process_id, bool)
        or process_id <= 0
    ):
        raise PersonalUpdateError("update parent PID must be a positive integer")
    bridge_staged = False
    bridge_started = False
    try:
        with _locked_windows_installer(resolved_path) as (locked_file, locked_size):
            digest = hashlib.sha256()
            actual_size = 0
            while chunk := locked_file.read(1024 * 1024):
                actual_size += len(chunk)
                if actual_size > asset.size:
                    raise PersonalUpdateError(
                        "installer changed after its initial verification"
                    )
                digest.update(chunk)
            if (
                locked_size != asset.size
                or actual_size != asset.size
                or digest.hexdigest() != asset.sha256
            ):
                raise PersonalUpdateError("installer changed after its initial verification")
            _copy_update_bridge_create_only(bridge_source, bridge_copy)
            bridge_staged = True
            launcher(
                [
                    str(bridge_copy),
                    "--parent-pid",
                    str(process_id),
                    "--installer",
                    str(resolved_path),
                    "--installer-size",
                    str(asset.size),
                    "--installer-sha256",
                    asset.sha256,
                    "--installed-executable",
                    str(current_executable.resolve(strict=True)),
                    "--installed-executable-sha256",
                    asset.installed_executable_sha256,
                    "--target-version",
                    target_version,
                    "--old-executable",
                    str(current_executable.resolve(strict=True)),
                    "--install-log",
                    str(install_log),
                    "--result-json",
                    str(result_json),
                ],
                close_fds=True,
            )
            bridge_started = True
    except PersonalUpdateError:
        raise
    except OSError as exc:
        raise PersonalUpdateError("update bridge process could not be started") from exc
    finally:
        if bridge_staged and not bridge_started:
            try:
                bridge_copy.unlink(missing_ok=True)
            except OSError:
                pass


def _copy_update_bridge_create_only(source: Path, destination: Path) -> None:
    """Copy the installed bridge beside the installer without following reparse points."""

    requested = Path(source)
    if requested.is_symlink():
        raise PersonalUpdateError("update bridge must not be a symbolic link")
    try:
        resolved = requested.resolve(strict=True)
        source_stat = resolved.stat()
    except OSError as exc:
        raise PersonalUpdateError("installed update bridge is unavailable") from exc
    if not resolved.is_file() or bool(
        getattr(source_stat, "st_file_attributes", 0) & 0x00000400
    ):
        raise PersonalUpdateError("installed update bridge must be a regular file")
    if destination.exists() or destination.is_symlink():
        raise PersonalUpdateError("temporary update bridge path already exists")
    digest = hashlib.sha256()
    try:
        with resolved.open("rb") as input_handle, destination.open("xb") as output_handle:
            while chunk := input_handle.read(1024 * 1024):
                digest.update(chunk)
                output_handle.write(chunk)
            output_handle.flush()
            os.fsync(output_handle.fileno())
        copied_size, copied_digest = 0, hashlib.sha256()
        with destination.open("rb") as copied_handle:
            while chunk := copied_handle.read(1024 * 1024):
                copied_size += len(chunk)
                copied_digest.update(chunk)
        if copied_size != source_stat.st_size or copied_digest.digest() != digest.digest():
            raise PersonalUpdateError("temporary update bridge verification failed")
    except FileExistsError as exc:
        raise PersonalUpdateError("temporary update bridge path already exists") from exc
    except PersonalUpdateError:
        destination.unlink(missing_ok=True)
        raise
    except OSError as exc:
        destination.unlink(missing_ok=True)
        raise PersonalUpdateError("update bridge could not be staged") from exc


def parse_latest_release(
    payload: Mapping[str, object],
    *,
    sha256sums: bytes,
    release_receipt: bytes,
) -> PersonalRelease:
    """Parse one already-decoded GitHub latest-release response."""

    metadata = _parse_release_metadata(payload)
    return _release_from_metadata(metadata, sha256sums, release_receipt)


def validate_release_receipt_bytes(
    release_receipt: bytes,
    *,
    version: str,
    installer_name: str,
    installer_size: int,
    installer_sha256: str,
    sha256sums: bytes,
) -> None:
    """Validate one installer receipt against independently frozen asset facts."""

    _semantic_version_tuple(version)
    if (
        installer_name != f"KYNO-Setup-{version}-x64.exe"
        or not isinstance(installer_size, int)
        or isinstance(installer_size, bool)
        or not 0 < installer_size <= MAX_INSTALLER_BYTES
        or _SHA256_PATTERN.fullmatch(installer_sha256) is None
    ):
        raise PersonalUpdateError("frozen installer facts are invalid")
    metadata = _ReleaseMetadata(
        version=version,
        installer_name=installer_name,
        installer_url="",
        installer_size=installer_size,
        checksums_url="",
        checksums_size=len(sha256sums),
        receipt_url="",
        receipt_size=len(release_receipt),
    )
    _validate_release_receipt(
        metadata,
        installer_sha256=installer_sha256,
        sha256sums=sha256sums,
        release_receipt=release_receipt,
    )


def _asset_mapping(
    payload: Mapping[str, object],
    name: str,
) -> Mapping[str, object]:
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise PersonalUpdateError("GitHub release must contain exactly three assets")
    matches = [
        asset for asset in assets if isinstance(asset, Mapping) and asset.get("name") == name
    ]
    if len(matches) != 1:
        raise PersonalUpdateError("GitHub release must contain exactly three assets")
    return matches[0]


def _parse_release_metadata(payload: Mapping[str, object]) -> _ReleaseMetadata:
    """Validate stable release identity and its exact three-asset closed set."""

    if payload.get("draft") is not False or payload.get("prerelease") is not False:
        raise PersonalUpdateError("GitHub latest release is not a stable publication")
    tag_name = payload.get("tag_name")
    if not isinstance(tag_name, str) or not tag_name.startswith("v"):
        raise PersonalUpdateError("GitHub release tag must be vMAJOR.MINOR.PATCH")
    version = tag_name[1:]
    if _SEMANTIC_VERSION_PATTERN.fullmatch(version) is None:
        raise PersonalUpdateError("GitHub release tag must be vMAJOR.MINOR.PATCH")
    installer_name = f"KYNO-Setup-{version}-x64.exe"
    expected_names = {installer_name, "SHA256SUMS.txt", "release_receipt.json"}
    assets = payload.get("assets")
    if not isinstance(assets, list) or len(assets) != 3:
        raise PersonalUpdateError("GitHub release must contain exactly three assets")
    names = [asset.get("name") for asset in assets if isinstance(asset, Mapping)]
    if len(names) != 3 or set(names) != expected_names:
        raise PersonalUpdateError("GitHub release must contain exactly three assets")

    release_prefix = f"https://github.com/{_REPOSITORY}/releases/download/v{version}/"
    installer = _asset_mapping(payload, installer_name)
    checksums = _asset_mapping(payload, "SHA256SUMS.txt")
    receipt = _asset_mapping(payload, "release_receipt.json")

    installer_size = _validated_asset(
        installer,
        expected_url=f"{release_prefix}{installer_name}",
        expected_media_type="application/vnd.microsoft.portable-executable",
        max_size=MAX_INSTALLER_BYTES,
        label="installer",
    )
    checksums_size = _validated_asset(
        checksums,
        expected_url=f"{release_prefix}SHA256SUMS.txt",
        expected_media_type="text/plain",
        max_size=_MAX_CHECKSUMS_BYTES,
        label="SHA256SUMS",
    )
    receipt_size = _validated_asset(
        receipt,
        expected_url=f"{release_prefix}release_receipt.json",
        expected_media_type="application/json",
        max_size=_MAX_METADATA_BYTES,
        label="release receipt",
    )
    return _ReleaseMetadata(
        version=version,
        installer_name=installer_name,
        installer_url=f"{release_prefix}{installer_name}",
        installer_size=installer_size,
        checksums_url=f"{release_prefix}SHA256SUMS.txt",
        checksums_size=checksums_size,
        receipt_url=f"{release_prefix}release_receipt.json",
        receipt_size=receipt_size,
    )


def _validated_asset(
    asset: Mapping[str, object],
    *,
    expected_url: str,
    expected_media_type: str,
    max_size: int,
    label: str,
) -> int:
    size = asset.get("size")
    if (
        asset.get("browser_download_url") != expected_url
        or asset.get("content_type") != expected_media_type
        or asset.get("state") != "uploaded"
        or not isinstance(size, int)
        or isinstance(size, bool)
        or not 0 < size <= max_size
    ):
        raise PersonalUpdateError(f"GitHub {label} asset violates the closed contract")
    return size


def _validate_release_receipt(
    metadata: _ReleaseMetadata,
    *,
    installer_sha256: str,
    sha256sums: bytes,
    release_receipt: bytes,
) -> str:
    receipt = _load_bounded_json_object(
        release_receipt,
        label="GitHub release receipt",
    )
    if set(receipt) != _RELEASE_RECEIPT_FIELDS:
        raise PersonalUpdateError("GitHub release receipt field set is invalid")
    exact_values: dict[str, object] = {
        "schema_version": 1,
        "receipt_kind": "kyno_windows_personal_installer_release",
        "product": "KYNO",
        "version": metadata.version,
        "architecture": "x64",
        "app_id": _PERSONAL_APP_ID,
        "install_scope": "current_user",
        "install_location": "%LOCALAPPDATA%\\Programs\\KYNO",
        "input_executable_name": "KYNO.exe",
        "input_executable_authenticode_status": "NotSigned",
        "installer_file": metadata.installer_name,
        "installer_sha256": installer_sha256,
        "installer_size_bytes": metadata.installer_size,
        "installer_authenticode_status": "NotSigned",
        "signed": False,
        "timestamp_present": False,
        "sha256sums_sha256": hashlib.sha256(sha256sums).hexdigest(),
        "smartscreen_disclosure": _SMARTSCREEN_DISCLOSURE,
    }
    for key, expected in exact_values.items():
        if receipt.get(key) != expected or type(receipt.get(key)) is not type(expected):
            raise PersonalUpdateError(f"GitHub release receipt does not bind {key}")
    positive_sizes = (
        receipt.get("input_executable_size_bytes"),
    )
    if any(
        not isinstance(value, int) or isinstance(value, bool) or value <= 0
        for value in positive_sizes
    ):
        raise PersonalUpdateError("GitHub release receipt has an invalid build size")
    for key in (
        "input_executable_sha256",
        "installation_marker_sha256",
        "inno_compiler_sha256",
        "source_template_sha256",
    ):
        value = receipt.get(key)
        if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
            raise PersonalUpdateError(f"GitHub release receipt has an invalid {key}")
    installed_executable_sha256 = receipt["input_executable_sha256"]
    assert isinstance(installed_executable_sha256, str)
    inno_version = receipt.get("inno_setup_version")
    if (
        not isinstance(inno_version, str)
        or _SEMANTIC_VERSION_PATTERN.fullmatch(inno_version) is None
    ):
        raise PersonalUpdateError("GitHub release receipt has an invalid Inno version")
    created_utc = receipt.get("created_utc")
    if (
        not isinstance(created_utc, str)
        or re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z",
            created_utc,
        )
        is None
    ):
        raise PersonalUpdateError("GitHub release receipt has an invalid UTC timestamp")
    return installed_executable_sha256


def _release_from_metadata(
    metadata: _ReleaseMetadata,
    sha256sums: bytes,
    release_receipt: bytes,
) -> PersonalRelease:
    expected_line = re.compile(
        rf"([0-9a-f]{{64}})  {re.escape(metadata.installer_name)}\n".encode("ascii")
    )
    checksums_match = expected_line.fullmatch(sha256sums)
    if checksums_match is None:
        raise PersonalUpdateError("SHA256SUMS must contain one exact installer line")
    if len(release_receipt) != metadata.receipt_size:
        raise PersonalUpdateError("release receipt length does not match release metadata")
    installer_sha256 = checksums_match.group(1).decode("ascii")
    installed_executable_sha256 = _validate_release_receipt(
        metadata,
        installer_sha256=installer_sha256,
        sha256sums=sha256sums,
        release_receipt=release_receipt,
    )
    return PersonalRelease(
        version=metadata.version,
        asset=PersonalInstallerAsset(
            name=metadata.installer_name,
            download_url=metadata.installer_url,
            size=metadata.installer_size,
            sha256=installer_sha256,
            installed_executable_sha256=installed_executable_sha256,
        ),
    )
