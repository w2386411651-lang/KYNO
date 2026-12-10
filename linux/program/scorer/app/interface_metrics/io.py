"""Bounded local IO, no network and no private content in errors."""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import stat
import tempfile


class Invalid(ValueError):
    """Public machine-readable reason, never include input content."""


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def checked_path(root, relative):
    """Disallow traversal, links/junctions, device paths and escaping writes."""
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise Invalid("invalid_relative_path")
    rel = PurePosixPath(relative)
    if rel.is_absolute() or any(p in ("..", ".", "") for p in relative.split("/")):
        raise Invalid("invalid_relative_path")
    root = Path(root).absolute()
    cur = root
    # The task root and its parents must also not redirect to another location.
    for part in reversed([root, *root.parents]):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise Invalid("symlink_or_junction_rejected")
    for piece in rel.parts:
        cur = cur / piece
        if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
            raise Invalid("symlink_or_junction_rejected")
        if cur.exists():
            s = cur.stat()
            if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                raise Invalid("special_file_rejected")
    if not cur.resolve().is_relative_to(root.resolve()):
        raise Invalid("path_outside_task")
    return cur


def verified_file(root, spec, limit):
    if not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
        raise Invalid("invalid_source_specification")
    expected = spec["sha256"]
    if not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise Invalid("invalid_source_sha256")
    p = checked_path(root, spec["path"])
    if not p.is_file():
        raise Invalid("source_file_missing")
    if p.stat().st_size > limit:
        raise Invalid("source_file_too_large")
    if sha(p) != expected:
        raise Invalid("source_sha256_changed")
    return p


def read_json(path, limit=16 * 1024 * 1024):
    if Path(path).stat().st_size > limit:
        raise Invalid("json_file_too_large")
    try:
        return json.loads(Path(path).read_bytes(), parse_constant=lambda _: (_ for _ in ()).throw(Invalid("nonfinite_json")))
    except (ValueError, UnicodeError):
        raise Invalid("invalid_json") from None


def atomic_bytes(path, data):
    path = Path(path)
    if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise Invalid("linked_output_rejected")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".pending_", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)  # Only the temporary file created in this function.


def atomic_json(path, value):
    atomic_bytes(path, encoded(value))


@contextmanager
def task_lock(runtime, task_root):
    """OS-owned lock releases on crash. Do not delete lock files (inode race)."""
    path = checked_path(runtime, "locks/" + digest(str(Path(task_root).resolve())) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_nlink != 1:
        raise Invalid("linked_lock_rejected")
    with path.open("a+b") as stream:
        if not path.stat().st_size:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            raise Invalid("task_already_running") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
