"""Install, verify or activate one content-addressed KYNO server code release."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tarfile
import tempfile


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def release_manifest(raw):
    manifest = json.loads(raw)
    entries = manifest["files"]
    encoded = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
    release = manifest["release"]
    if not re.fullmatch(r"[0-9]{8}-[0-9a-f]{16}", release) or not release.endswith(hashlib.sha256(encoded).hexdigest()[:16]):
        raise ValueError("Invalid release identifier")
    for name, checksum in entries.items():
        path = PurePosixPath(name)
        if (path.is_absolute() or ".." in path.parts or name != path.as_posix() or name == "RELEASE.json"
                or not re.fullmatch("[a-f0-9]{64}", checksum)):
            raise ValueError("Invalid file entry in release")
    return release, entries


def verify(folder):
    raw = (folder / "RELEASE.json").read_bytes()
    release, entries = release_manifest(raw)
    if folder.is_symlink() or folder.name != release:
        raise ValueError("Release path mismatch")
    files = set()
    for path in folder.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Unexpected release member")
        if path.is_file():
            files.add(path.relative_to(folder).as_posix())
    if files != entries.keys() | {"RELEASE.json"}:
        raise ValueError("Installed file set differs")
    for name, pin in entries.items():
        if digest(folder / name) != pin:
            raise ValueError("Installed file differs: " + name)
    commands = ["bin/kyno", "bin/kyno-score"]
    if json.loads(raw).get("distribution") != "scoring":
        commands.append("gateway/bin/kyno-submit")
    for name in commands:
        if not os.access(folder / name, os.X_OK):
            raise ValueError("Not executable: " + name)
    return release


def unpack(root, archive, pin):
    if digest(archive) != pin:
        raise ValueError("Archive SHA-256 differs from release receipt")
    with tarfile.open(archive, "r:gz") as tar:
        meta = tar.getmember("RELEASE.json")
        if not meta.isfile() or meta.size > 2_000_000:
            raise ValueError("Invalid manifest")
        raw = tar.extractfile(meta).read()
        release, entries = release_manifest(raw)
        target = root / "releases" / release
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                staged = Path(tmp) / release
                staged.mkdir()
                seen = set()
                for member in tar:
                    if member.name not in (entries.keys() | {"RELEASE.json"}) or member.name in seen or not member.isfile():
                        raise ValueError("Unlisted or duplicate release file")
                    seen.add(member.name)
                    p = staged / member.name
                    p.parent.mkdir(exist_ok=True, parents=True)
                    p.write_bytes(tar.extractfile(member).read())
                    p.chmod(0o755 if member.name in ("bin/kyno", "bin/kyno-score", "gateway/bin/kyno-submit") else 0o644)
                verify(staged)
                staged.rename(target)
        verify(target)
        if (target / "RELEASE.json").read_bytes() != raw:
            raise ValueError("Installed release manifest differs")
    return target


def configure(root, release):
    config = root / "config/server.json"
    if not config.exists():
        config.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=config.parent, delete=False) as tmp:
            path = Path(tmp.name)
            tmp.write((release / "defaults/server.json").read_bytes())
        path.chmod(0o640)
        try:
            os.link(path, config)
        finally:
            path.unlink()


def activate(root, folder):
    settings = json.loads((root / "config/server.json").read_bytes())["paths"]
    scoring_only = json.loads((folder / "RELEASE.json").read_bytes()).get("distribution") == "scoring"
    for key in (("score_python",) if scoring_only else ("score_python", "abag_python", "external_tools")):
        if not (root / settings[key]).exists():
            raise ValueError("Runtime not installed: " + key)
    for key in ("watch_state", "score_state"):
        (root / settings[key]).mkdir(mode=0o750, parents=True, exist_ok=True)
    link = root / "current"
    if link.exists() and not link.is_symlink():
        raise ValueError("Existing current entry is not a release link")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        pending = Path(tmp) / "current"
        pending.symlink_to(folder.relative_to(root))
        os.replace(pending, link)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "activate", "verify"))
    parser.add_argument("prefix", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    root = args.prefix.resolve()
    root.mkdir(exist_ok=True, parents=True)
    with (root / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "verify":
            if digest(args.archive) != args.sha256:
                raise ValueError("Archive checksum mismatch")
            with tarfile.open(args.archive) as tar:
                release, _ = release_manifest(tar.extractfile("RELEASE.json").read())
            folder = root / "releases" / release
            verify(folder)
        else:
            folder = unpack(root, args.archive, args.sha256)
            configure(root, folder)
        if args.action == "activate":
            activate(root, folder)
        print(json.dumps({"action": args.action, "release": folder.name}))


if __name__ == "__main__":
    main()
