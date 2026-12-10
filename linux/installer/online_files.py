"""Pinned downloads and isolated CPU environments for the public Linux installer."""
import concurrent.futures
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import venv


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(cache, filename, record):
    """Only return a complete, SHA-256-verified file. Resume interrupted HTTP transfers."""
    pin = record["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", pin) or Path(filename).name != filename:
        raise ValueError("Invalid download manifest")
    directory = cache / pin
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / filename
    partial = directory / (filename + ".part")
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if final.is_file() and checksum(final) == pin:
            return final
        if final.exists():
            raise ValueError(f"Cached file failed SHA-256: {final}")
        expected = record.get("bytes")
        for attempt in range(3):
            offset = partial.stat().st_size if partial.exists() else 0
            if offset and offset == expected and checksum(partial) == pin:
                partial.replace(final)
                return final
            if partial.exists() and expected is not None and offset >= expected:
                partial.unlink()
                offset = 0
            headers = {"User-Agent": "KYNO-Linux-installer/1", "Accept-Encoding": "identity"}
            if offset:
                headers["Range"] = f"bytes={offset}-"
            try:
                with urlopen(Request(record["url"], headers=headers), timeout=90) as response:
                    if not response.geturl().startswith("https://"):
                        raise ValueError("Refusing an insecure download redirect")
                    append = offset > 0 and response.status == 206
                    if response.status == 206:
                        matched = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                        if not matched or int(matched[1]) != offset or (expected and int(matched[3]) != expected):
                            raise ValueError("Unexpected range response: " + filename)
                    with partial.open("ab" if append else "wb") as target:
                        received = 0
                        for block in iter(lambda: response.read(1024 * 1024), b""):
                            if expected is not None and target.tell() + len(block) > expected:
                                raise ValueError("Unexpected file length: " + filename)
                            target.write(block)
                            received += len(block)
                    announced = response.headers.get("Content-Length")
                    if announced and received != int(announced):
                        raise OSError("Interrupted download: " + filename)
                if expected is not None and partial.stat().st_size != expected:
                    raise OSError("Incomplete download: " + filename)
                if checksum(partial) != pin:
                    partial.unlink()
                    raise ValueError("Upstream file failed SHA-256: " + filename)
                partial.replace(final)
                return final
            except (OSError, URLError, HTTPException) as exc:
                if isinstance(exc, HTTPError):
                    if exc.code == 416 and partial.exists():
                        if checksum(partial) == pin:
                            partial.replace(final)
                            return final
                        partial.unlink()
                    elif exc.code < 500 and exc.code not in (408, 429):
                        raise
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)


def link_managed(link, destination):
    if link.is_symlink() and link.resolve() == destination.resolve():
        return
    if link.exists() and not link.is_symlink():
        raise ValueError(f"Existing path is not a KYNO link: {link}")
    link.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
        pending = Path(tmp) / "link"
        pending.symlink_to(os.path.relpath(destination, link.parent))
        os.replace(pending, link)


def environment(root, cache, manifest, profile):
    names = manifest["profiles"][profile]
    lock_id = hashlib.sha256(json.dumps([manifest["files"][name]["sha256"] for name in names]).encode()).hexdigest()
    store = root / "envs"
    store.mkdir(parents=True, exist_ok=True)
    link = store / (profile + "-" + lock_id[:16])
    marker = "KYNO_WHEELS.json"
    identity = {"profile": profile, "sha256": lock_id}
    if link.is_symlink() and (link / marker).is_file():
        if json.loads((link / marker).read_bytes()) == identity and (link / "bin/python").is_file():
            return link
        raise ValueError(f"Installed environment differs: {link}")
    print("Downloading verified CPU packages:", profile, flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        wheels = list(pool.map(lambda name: download(cache, name, manifest["files"][name]), names))
    # A venv contains absolute interpreter paths. Keep its original location and publish a link.
    path = Path(tempfile.mkdtemp(prefix=link.name + ".", dir=store))
    try:
        venv.EnvBuilder(with_pip=True, symlinks=True).create(path)
        python = str(path / "bin/python")
        cmd = [python, "-Im", "pip", "--isolated", "install", "--disable-pip-version-check", "--no-index",
               "--no-deps", "--no-cache-dir", "--no-compile", "--no-build-isolation"]
        if any(w.suffix != ".whl" for w in wheels):
            build_tools = [w for w in wheels if w.name.lower().startswith(("setuptools-", "wheel-", "packaging-"))]
            subprocess.run([*cmd, *build_tools], check=True)
        subprocess.run([*cmd, *wheels], check=True)
        subprocess.run([python, "-Im", "pip", "--isolated", "check"], check=True)
        (path / marker).write_text(json.dumps(identity))
        link_managed(link, path)
    except BaseException:
        shutil.rmtree(path)
        raise
    return link
