"""Build the Linux scoring installer from a public KYNO source checkout using the standard library."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import zipfile

TAG = "linux-score-v0.4.1-1"
DATE = "20261211"
STAMP = (2026, 12, 11, 0, 0, 0)
INSTALL_FILES = ("online_installer.py", "install.py", "online_files.py", "online_tools.py",
                 "online_wheels.json", "online_assets.json")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def make_program(source):
    program = source / "program"
    files = {}
    for item in sorted(program.rglob("*")):
        name = item.relative_to(program).as_posix()
        if item.is_symlink():
            raise ValueError(f"Unexpected symlink: {name}")
        if item.is_file() and (item.suffix in (".py", ".json", ".service") or name in ("bin/kyno", "bin/kyno-score")):
            files[name] = item.read_bytes()
    if not {"bin/kyno", "bin/kyno-score.py", "scorer/app/run.py", "defaults/server.json"} <= files.keys():
        raise ValueError("Incomplete Linux source tree")
    hashes = {name: sha(data) for name, data in files.items()}
    release = DATE + "-" + sha(canonical(hashes))[:16]
    files["RELEASE.json"] = canonical(dict(release=release, files=hashes, distribution="scoring", scorer="0.4.1"))
    with io.BytesIO() as stream:
        with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tf:
            for name, data in sorted(files.items()):
                member = tarfile.TarInfo(name)
                member.mode = 0o755 if name in ("bin/kyno", "bin/kyno-score") else 0o644
                member.size = len(data)
                tf.addfile(member, io.BytesIO(data))
        packed = stream.getvalue()
    receipt = dict(release=release, archive=f"kyno-server-{release}.tar.gz", bytes=len(packed),
                   sha256=sha(packed), files=len(files))
    return packed, receipt


def make(source, destination):
    program, receipt = make_program(source)
    files = {"program.tar.gz": program}
    for name in INSTALL_FILES:
        target = "__main__.py" if name == "online_installer.py" else name
        files[target] = (source / "installer" / name).read_text(encoding="utf-8").encode()
    recipe = sha(files["online_tools.py"] + files["online_files.py"])
    files["program.json"] = json.dumps(dict(receipt, tag=TAG, recipe_sha256=recipe), sort_keys=True).encode()
    destination.mkdir(parents=True, exist_ok=True)
    installer = destination / "kyno-linux.pyz"
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        pending = Path(tmp) / installer.name
        with zipfile.ZipFile(pending, "w") as zf:
            for name, data in sorted(files.items()):
                item = zipfile.ZipInfo(name, STAMP)
                item.create_system = 3
                item.external_attr = 0o100644 << 16
                zf.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        pin = sha(pending.read_bytes())
        if not installer.exists() or sha(installer.read_bytes()) != pin:
            pending.replace(installer)
        sums = Path(tmp) / "SHA256SUMS.txt"
        sums.write_bytes(f"{pin}  {installer.name}\n".encode("ascii"))
        sums.replace(destination / sums.name)
    return dict(installer=installer.name, bytes=installer.stat().st_size, sha256=pin, tag=TAG, files=receipt["files"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist-linux"))
    print(json.dumps(make(Path(__file__).resolve().parent, parser.parse_args().output), indent=2))
