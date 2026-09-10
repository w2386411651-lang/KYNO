from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Self
from urllib.request import Request

import pytest

import il18_screen.windows_personal_update as updater_module
from il18_screen.windows_personal_update import (
    PersonalInstallerAsset,
    PersonalUpdateError,
    check_for_update,
    compare_semantic_versions,
    download_installer,
    fetch_latest_release,
    launch_installer,
    parse_latest_release,
)


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        final_url: str,
        content_length: int | None = None,
    ) -> None:
        self.status = 200
        self.headers = (
            {} if content_length is None else {"Content-Length": str(content_length)}
        )
        self._body = BytesIO(body)
        self._final_url = final_url

    def read(self, amount: int = -1) -> bytes:
        return self._body.read(amount)

    def geturl(self) -> str:
        return self._final_url

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _RecordingOpener:
    def __init__(self, *responses: _FakeResponse) -> None:
        self.responses = responses
        self.requests: list[Request] = []

    def __call__(self, request: Request, *, timeout: float) -> _FakeResponse:
        assert timeout > 0
        response_index = len(self.requests)
        self.requests.append(request)
        return self.responses[response_index]


def _release_payload(*, version: str = "0.5.4") -> dict[str, object]:
    asset_name = f"KYNO-Setup-{version}-x64.exe"
    installer_size = 123_456
    release_prefix = (
        "https://github.com/w2386411651-lang/"
        f"windows-release-channel/releases/download/v{version}/"
    )
    return {
        "draft": False,
        "prerelease": False,
        "tag_name": f"v{version}",
        "assets": [
            {
                "name": asset_name,
                "browser_download_url": (
                    f"{release_prefix}{asset_name}"
                ),
                "size": installer_size,
                "state": "uploaded",
                "content_type": "application/vnd.microsoft.portable-executable",
                "digest": f"sha256:{'a' * 64}",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": f"{release_prefix}SHA256SUMS.txt",
                "size": len(f"{'a' * 64}  {asset_name}\n".encode()),
                "state": "uploaded",
                "content_type": "text/plain",
                "digest": None,
            },
            {
                "name": "release_receipt.json",
                "browser_download_url": f"{release_prefix}release_receipt.json",
                "size": len(
                    _release_receipt(
                        version=version,
                        installer_size=installer_size,
                    )
                ),
                "state": "uploaded",
                "content_type": "application/json",
                "digest": None,
            },
        ],
    }


def _sha256sums(*, version: str = "0.5.4", digest: str = "a" * 64) -> bytes:
    return f"{digest}  KYNO-Setup-{version}-x64.exe\n".encode()


def _release_receipt(
    *,
    version: str = "0.5.4",
    digest: str = "a" * 64,
    installer_size: int = 123_456,
) -> bytes:
    sums = _sha256sums(version=version, digest=digest)
    return json.dumps(
        {
            "schema_version": 1,
            "receipt_kind": "kyno_windows_personal_installer_release",
            "product": "KYNO",
            "version": version,
            "architecture": "x64",
            "app_id": "{F5DF6A23-2608-4797-B2C2-5EE390B37445}",
            "install_scope": "current_user",
            "install_location": "%LOCALAPPDATA%\\Programs\\KYNO",
            "input_executable_name": "KYNO.exe",
            "input_executable_sha256": "0" * 64,
            "input_executable_size_bytes": installer_size + 1,
            "input_executable_authenticode_status": "NotSigned",
            "installation_marker_sha256": "1" * 64,
            "installer_file": f"KYNO-Setup-{version}-x64.exe",
            "installer_sha256": digest,
            "installer_size_bytes": installer_size,
            "installer_authenticode_status": "NotSigned",
            "signed": False,
            "timestamp_present": False,
            "inno_setup_version": "6.7.3",
            "inno_compiler_sha256": "2" * 64,
            "source_template_sha256": "3" * 64,
            "sha256sums_sha256": hashlib.sha256(sums).hexdigest(),
            "smartscreen_disclosure": (
                "Unsigned personal-research distribution; Windows SmartScreen may "
                "warn on first install or update."
            ),
            "created_utc": "2026-08-26T12:00:00Z",
        },
        sort_keys=True,
    ).encode("utf-8")


def test_latest_release_accepts_the_fixed_stable_installer_contract() -> None:
    release = parse_latest_release(
        _release_payload(),
        sha256sums=_sha256sums(),
        release_receipt=_release_receipt(),
    )

    assert release.version == "0.5.4"
    assert release.asset.name == "KYNO-Setup-0.5.4-x64.exe"
    assert release.asset.size == 123_456
    assert release.asset.sha256 == "a" * 64


@pytest.mark.parametrize("field", ["draft", "prerelease"])
def test_latest_release_rejects_nonstable_publications(field: str) -> None:
    payload = _release_payload()
    payload[field] = True

    with pytest.raises(PersonalUpdateError, match="stable"):
        parse_latest_release(
            payload,
            sha256sums=_sha256sums(),
            release_receipt=_release_receipt(),
        )


@pytest.mark.parametrize(
    "tag_name",
    ["0.5.4", "v0.5", "v01.2.3", "v1.2.3-beta", 504],
)
def test_latest_release_requires_a_strict_stable_semantic_version_tag(
    tag_name: object,
) -> None:
    payload = _release_payload()
    payload["tag_name"] = tag_name

    with pytest.raises(PersonalUpdateError, match="tag"):
        parse_latest_release(
            payload,
            sha256sums=_sha256sums(),
            release_receipt=_release_receipt(),
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "KYNO-Setup.exe"),
        (
            "browser_download_url",
            "http://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.4/KYNO-Setup-0.5.4-x64.exe",
        ),
        (
            "browser_download_url",
            "https://github.com/other/windows-release-channel/releases/download/"
            "v0.5.4/KYNO-Setup-0.5.4-x64.exe",
        ),
        ("size", 0),
        ("size", True),
    ],
)
def test_latest_release_rejects_an_installer_outside_the_closed_asset_contract(
    field: str,
    value: object,
) -> None:
    payload = _release_payload()
    assets = payload["assets"]
    assert isinstance(assets, list)
    asset = assets[0]
    assert isinstance(asset, dict)
    asset[field] = value

    with pytest.raises(PersonalUpdateError, match="asset"):
        parse_latest_release(
            payload,
            sha256sums=_sha256sums(),
            release_receipt=_release_receipt(),
        )


@pytest.mark.parametrize(
    "left,right,expected",
    [
        ("0.5.3", "0.5.4", -1),
        ("1.0.0", "0.99.99", 1),
        ("2.4.6", "2.4.6", 0),
    ],
)
def test_semantic_version_comparison_is_numeric(
    left: str,
    right: str,
    expected: int,
) -> None:
    assert compare_semantic_versions(left, right) == expected


def test_latest_release_fetch_uses_only_the_fixed_anonymous_api_endpoint() -> None:
    api_url = (
        "https://api.github.com/repos/w2386411651-lang/"
        "windows-release-channel/releases/latest"
    )
    body = json.dumps(_release_payload()).encode("utf-8")
    checksums_url = (
        "https://github.com/w2386411651-lang/windows-release-channel/"
        "releases/download/v0.5.4/SHA256SUMS.txt"
    )
    sums = _sha256sums()
    redirected_checksums_url = (
        "https://release-assets.githubusercontent.com/github-production-release-asset/"
        "approved/SHA256SUMS.txt?response-content-type=application%2Foctet-stream"
    )
    receipt_url = (
        "https://github.com/w2386411651-lang/windows-release-channel/"
        "releases/download/v0.5.4/release_receipt.json"
    )
    receipt = _release_receipt()
    opener = _RecordingOpener(
        _FakeResponse(body, final_url=api_url),
        _FakeResponse(
            sums,
            final_url=redirected_checksums_url,
            content_length=len(sums),
        ),
        _FakeResponse(
            receipt,
            final_url=(
                "https://release-assets.githubusercontent.com/"
                "github-production-release-asset/approved/release_receipt.json"
            ),
            content_length=len(receipt),
        ),
    )

    release = fetch_latest_release(opener=opener)

    assert release.version == "0.5.4"
    assert [request.full_url for request in opener.requests] == [
        api_url,
        checksums_url,
        receipt_url,
    ]
    assert all(request.get_header("Authorization") is None for request in opener.requests)


def test_latest_release_fetch_rejects_a_checksum_redirect_to_another_host() -> None:
    api_url = (
        "https://api.github.com/repos/w2386411651-lang/"
        "windows-release-channel/releases/latest"
    )
    body = json.dumps(_release_payload()).encode("utf-8")
    sums = _sha256sums()
    opener = _RecordingOpener(
        _FakeResponse(body, final_url=api_url),
        _FakeResponse(
            sums,
            final_url="https://example.com/SHA256SUMS.txt",
            content_length=len(sums),
        ),
    )

    with pytest.raises(PersonalUpdateError, match="SHA256SUMS response"):
        fetch_latest_release(opener=opener)


@pytest.mark.parametrize(
    "current_version,expected_update",
    [("0.5.3", True), ("0.5.4", False), ("0.6.0", False)],
)
def test_update_check_returns_only_a_strictly_newer_release(
    current_version: str,
    expected_update: bool,
) -> None:
    api_url = (
        "https://api.github.com/repos/w2386411651-lang/"
        "windows-release-channel/releases/latest"
    )
    body = json.dumps(_release_payload()).encode("utf-8")
    checksums_url = (
        "https://github.com/w2386411651-lang/windows-release-channel/"
        "releases/download/v0.5.4/SHA256SUMS.txt"
    )
    sums = _sha256sums()
    receipt_url = (
        "https://github.com/w2386411651-lang/windows-release-channel/"
        "releases/download/v0.5.4/release_receipt.json"
    )
    receipt = _release_receipt()
    opener = _RecordingOpener(
        _FakeResponse(body, final_url=api_url),
        _FakeResponse(sums, final_url=checksums_url, content_length=len(sums)),
        _FakeResponse(receipt, final_url=receipt_url, content_length=len(receipt)),
    )

    update = check_for_update(current_version, opener=opener)

    assert (update is not None) is expected_update


def test_release_uses_the_exact_sha256sums_line_instead_of_api_digest() -> None:
    payload = _release_payload()
    assets = payload["assets"]
    assert isinstance(assets, list)
    installer = assets[0]
    assert isinstance(installer, dict)
    installer.pop("digest")

    release = parse_latest_release(
        payload,
        sha256sums=_sha256sums(digest="c" * 64),
        release_receipt=_release_receipt(digest="c" * 64),
    )

    assert release.asset.sha256 == "c" * 64


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", "9.9.9"),
        ("app_id", "{00000000-0000-0000-0000-000000000000}"),
        ("installer_sha256", "b" * 64),
        ("installer_size_bytes", 123_455),
        ("sha256sums_sha256", "c" * 64),
        ("signed", True),
    ],
)
def test_release_receipt_must_bind_the_installer_and_personal_identity(
    field: str,
    value: object,
) -> None:
    payload = _release_payload()
    receipt_record = json.loads(_release_receipt())
    receipt_record[field] = value
    receipt = json.dumps(receipt_record, sort_keys=True).encode()
    assets = payload["assets"]
    assert isinstance(assets, list)
    receipt_asset = assets[2]
    assert isinstance(receipt_asset, dict)
    receipt_asset["size"] = len(receipt)

    with pytest.raises(PersonalUpdateError, match="receipt"):
        parse_latest_release(
            payload,
            sha256sums=_sha256sums(),
            release_receipt=receipt,
        )


def test_release_receipt_rejects_unknown_and_duplicate_fields() -> None:
    for receipt in (
        _release_receipt()[:-1] + b', "private_sequence": "SECRET"}',
        _release_receipt().replace(b"{", b'{"version":"9.9.9",', 1),
        _release_receipt().replace(b"{", b'{"\\u0076ersion":"9.9.9",', 1),
    ):
        payload = _release_payload()
        assets = payload["assets"]
        assert isinstance(assets, list)
        receipt_asset = assets[2]
        assert isinstance(receipt_asset, dict)
        receipt_asset["size"] = len(receipt)

        with pytest.raises(PersonalUpdateError):
            parse_latest_release(
                payload,
                sha256sums=_sha256sums(),
                release_receipt=receipt,
            )


def test_release_metadata_requires_the_exact_three_public_assets() -> None:
    payload = _release_payload()
    assets = payload["assets"]
    assert isinstance(assets, list)
    assets.pop()

    with pytest.raises(PersonalUpdateError, match="exactly three"):
        parse_latest_release(
            payload,
            sha256sums=_sha256sums(),
            release_receipt=_release_receipt(),
        )


def test_installer_download_is_verified_and_atomically_landed(
    tmp_path: Path,
) -> None:
    installer_bytes = b"offline installer fixture"
    digest = hashlib.sha256(installer_bytes).hexdigest()
    payload = _release_payload()
    assets = payload["assets"]
    assert isinstance(assets, list)
    installer_metadata = assets[0]
    assert isinstance(installer_metadata, dict)
    installer_metadata["size"] = len(installer_bytes)
    receipt = _release_receipt(
        digest=digest,
        installer_size=len(installer_bytes),
    )
    receipt_metadata = assets[2]
    assert isinstance(receipt_metadata, dict)
    receipt_metadata["size"] = len(receipt)
    release = parse_latest_release(
        payload,
        sha256sums=_sha256sums(digest=digest),
        release_receipt=receipt,
    )
    opener = _RecordingOpener(
        _FakeResponse(
            installer_bytes,
            final_url=release.asset.download_url,
            content_length=len(installer_bytes),
        )
    )

    installer_path = download_installer(
        release.asset,
        temp_root=tmp_path,
        opener=opener,
    )

    assert installer_path.name == "KYNO-Setup-0.5.4-x64.exe"
    assert installer_path.read_bytes() == installer_bytes
    assert installer_path.parent.parent == tmp_path
    assert list(installer_path.parent.iterdir()) == [installer_path]
    assert opener.requests[0].full_url == release.asset.download_url
    assert opener.requests[0].get_header("Authorization") is None


def test_installer_download_reports_monotonic_byte_progress(tmp_path: Path) -> None:
    installer_bytes = b"offline installer fixture"
    digest = hashlib.sha256(installer_bytes).hexdigest()
    payload = _release_payload()
    assets = payload["assets"]
    assert isinstance(assets, list)
    installer_metadata = assets[0]
    assert isinstance(installer_metadata, dict)
    installer_metadata["size"] = len(installer_bytes)
    receipt = _release_receipt(
        digest=digest,
        installer_size=len(installer_bytes),
    )
    receipt_metadata = assets[2]
    assert isinstance(receipt_metadata, dict)
    receipt_metadata["size"] = len(receipt)
    release = parse_latest_release(
        payload,
        sha256sums=_sha256sums(digest=digest),
        release_receipt=receipt,
    )
    opener = _RecordingOpener(
        _FakeResponse(
            installer_bytes,
            final_url=release.asset.download_url,
            content_length=len(installer_bytes),
        )
    )
    progress: list[tuple[int, int]] = []

    download_installer(
        release.asset,
        temp_root=tmp_path,
        opener=opener,
        on_progress=lambda received, total: progress.append((received, total)),
    )

    assert progress[0] == (0, len(installer_bytes))
    assert progress[-1] == (len(installer_bytes), len(installer_bytes))
    assert all(
        current[0] <= following[0]
        for current, following in zip(progress, progress[1:], strict=False)
    )
    assert {total for _, total in progress} == {len(installer_bytes)}


def test_installer_launch_is_an_explicit_injectable_action(tmp_path: Path) -> None:
    installer_path = tmp_path / "KYNO-Setup-0.5.4-x64.exe"
    installer_bytes = b"verified earlier by download_installer"
    installer_path.write_bytes(installer_bytes)
    current_executable = tmp_path / "installed" / "KYNO.exe"
    current_executable.parent.mkdir()
    current_executable.write_bytes(b"current KYNO")
    bridge_source = current_executable.with_name("KYNO-update-bridge.exe")
    bridge_source.write_bytes(b"independent bridge")
    target_executable_hash = hashlib.sha256(b"target KYNO").hexdigest()
    asset = PersonalInstallerAsset(
        name=installer_path.name,
        download_url=(
            "https://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.4/KYNO-Setup-0.5.4-x64.exe"
        ),
        size=len(installer_bytes),
        sha256=hashlib.sha256(installer_bytes).hexdigest(),
        installed_executable_sha256=target_executable_hash,
    )
    launches: list[tuple[list[str], bool]] = []

    def launcher(arguments: list[str], *, close_fds: bool) -> object:
        if os.name == "nt":
            with pytest.raises(PermissionError):
                installer_path.write_bytes(b"replacement during CreateProcess")
        launches.append((arguments, close_fds))
        return object()

    launch_installer(
        installer_path,
        asset,
        launcher=launcher,
        bridge_path=bridge_source,
        installed_executable_path=current_executable,
        parent_pid=4321,
    )

    assert launches == [
        (
            [
                str(tmp_path / "KYNO-update-bridge.exe"),
                "--parent-pid",
                "4321",
                "--installer",
                str(installer_path.resolve()),
                "--installer-size",
                str(len(installer_bytes)),
                "--installer-sha256",
                hashlib.sha256(installer_bytes).hexdigest(),
                "--installed-executable",
                str(current_executable.resolve()),
                "--installed-executable-sha256",
                target_executable_hash,
                "--target-version",
                "0.5.4",
                "--old-executable",
                str(current_executable.resolve()),
                "--install-log",
                str(installer_path.resolve().with_suffix(".install.log")),
                "--result-json",
                str(installer_path.resolve().with_suffix(".update-result.json")),
            ],
            True,
        )
    ]


def test_installer_launch_can_retry_after_bridge_process_start_fails(tmp_path: Path) -> None:
    installer_path = tmp_path / "KYNO-Setup-0.5.4-x64.exe"
    installer_bytes = b"verified installer"
    installer_path.write_bytes(installer_bytes)
    current_executable = tmp_path / "installed" / "KYNO.exe"
    current_executable.parent.mkdir()
    current_executable.write_bytes(b"current KYNO")
    bridge_source = current_executable.with_name("KYNO-update-bridge.exe")
    bridge_source.write_bytes(b"independent bridge")
    asset = PersonalInstallerAsset(
        name=installer_path.name,
        download_url=(
            "https://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.4/KYNO-Setup-0.5.4-x64.exe"
        ),
        size=len(installer_bytes),
        sha256=hashlib.sha256(installer_bytes).hexdigest(),
        installed_executable_sha256=hashlib.sha256(b"target KYNO").hexdigest(),
    )
    launches: list[list[str]] = []

    def launcher(arguments: list[str], *, close_fds: bool) -> object:
        launches.append(arguments)
        if len(launches) == 1:
            raise PermissionError("CreateProcess temporarily refused")
        return object()

    with pytest.raises(PersonalUpdateError, match="bridge process could not be started"):
        launch_installer(
            installer_path,
            asset,
            launcher=launcher,
            installed_executable_path=current_executable,
        )

    launch_installer(
        installer_path,
        asset,
        launcher=launcher,
        installed_executable_path=current_executable,
    )

    assert len(launches) == 2
    assert installer_path.read_bytes() == installer_bytes
    assert bridge_source.read_bytes() == b"independent bridge"
    assert (tmp_path / "KYNO-update-bridge.exe").read_bytes() == b"independent bridge"

    with pytest.raises(PersonalUpdateError, match="bridge path already exists"):
        launch_installer(
            installer_path,
            asset,
            launcher=launcher,
            installed_executable_path=current_executable,
        )
    assert len(launches) == 2
    assert (tmp_path / "KYNO-update-bridge.exe").read_bytes() == b"independent bridge"


def test_stdlib_https_uses_the_bundled_certifi_ca(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contexts: list[object] = []
    sentinel_context = object()

    monkeypatch.setattr(updater_module.certifi, "where", lambda: "bundled-ca.pem")
    monkeypatch.setattr(
        updater_module.ssl,
        "create_default_context",
        lambda *, cafile: contexts.append(cafile) or sentinel_context,
    )
    monkeypatch.setattr(
        updater_module,
        "urlopen",
        lambda request, *, timeout, context: (request, timeout, context),
    )

    request = Request("https://api.github.com/")
    result = updater_module._stdlib_open(request, timeout=12.0)

    assert contexts == ["bundled-ca.pem"]
    assert result == (request, 12.0, sentinel_context)


def test_default_installer_launcher_resets_pyinstaller_restart_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_popen(
        arguments: list[str],
        *,
        close_fds: bool,
        env: dict[str, str],
    ) -> object:
        captured["arguments"] = arguments
        captured["close_fds"] = close_fds
        captured["env"] = env
        return object()

    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)
    monkeypatch.setattr(updater_module.subprocess, "Popen", fake_popen)

    updater_module._stdlib_launch(["installer.exe", "/VERYSILENT"], close_fds=True)

    assert captured["arguments"] == ["installer.exe", "/VERYSILENT"]
    assert captured["close_fds"] is True
    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


def test_installer_launch_rejects_same_size_tampering_after_download(
    tmp_path: Path,
) -> None:
    installer_path = tmp_path / "KYNO-Setup-0.5.4-x64.exe"
    installer_path.write_bytes(b"approved-by-download")
    asset = PersonalInstallerAsset(
        name=installer_path.name,
        download_url=(
            "https://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.4/KYNO-Setup-0.5.4-x64.exe"
        ),
        size=len(b"approved-by-download"),
        sha256=hashlib.sha256(b"approved-by-download").hexdigest(),
        installed_executable_sha256="0" * 64,
    )
    installer_path.write_bytes(b"tampered-after-check")
    launches: list[list[str]] = []

    with pytest.raises(PersonalUpdateError, match="changed after"):
        launch_installer(
            installer_path,
            asset,
            launcher=lambda arguments, **_kwargs: launches.append(arguments),
        )

    assert launches == []


def test_installer_lock_allows_real_windows_create_process(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows CreateProcess acceptance is Windows-only")
    source = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
    installer_path = tmp_path / "KYNO-Setup-0.5.4-x64.exe"
    shutil.copy2(source, installer_path)
    installer_bytes = installer_path.read_bytes()
    current_executable = tmp_path / "installed" / "KYNO.exe"
    current_executable.parent.mkdir()
    shutil.copy2(source, current_executable)
    bridge_source = current_executable.with_name("KYNO-update-bridge.exe")
    shutil.copy2(source, bridge_source)
    asset = PersonalInstallerAsset(
        name=installer_path.name,
        download_url=(
            "https://github.com/w2386411651-lang/windows-release-channel/"
            "releases/download/v0.5.4/KYNO-Setup-0.5.4-x64.exe"
        ),
        size=len(installer_bytes),
        sha256=hashlib.sha256(installer_bytes).hexdigest(),
        installed_executable_sha256=hashlib.sha256(
            current_executable.read_bytes()
        ).hexdigest(),
    )
    processes: list[subprocess.Popen[bytes]] = []

    def launcher(arguments: list[str], *, close_fds: bool) -> object:
        process = subprocess.Popen(
            arguments,
            close_fds=close_fds,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        processes.append(process)
        return process

    launch_installer(
        installer_path,
        asset,
        launcher=launcher,
        bridge_path=bridge_source,
        installed_executable_path=current_executable,
    )
    stdout, stderr = processes[0].communicate(timeout=10)

    assert processes[0].returncode is not None, stderr.decode(errors="replace")
    assert stdout.strip() or processes[0].returncode != 0
