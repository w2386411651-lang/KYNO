"""Safe user-chosen task names shared by KYNO prediction engines."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime

_MAX_JOB_NAME_LENGTH = 64

_JOB_NAME_PATTERN = re.compile(
    r"^(?P<rcsb>[0-9][a-z0-9]{3})_"
    r"(?P<date>\d{8})_"
    r"(?P<scope>mda|mdb|md\d+(?:-\d+)?)_"
    r"(?P<engine>af3|b2)"
    r"(?:_(?P<purpose>[a-z0-9]+(?:-[a-z0-9]+)*))?$"
)


@dataclass(frozen=True)
class JobNameParts:
    rcsb: str
    run_date: date
    scope: str
    engine: str
    purpose: str


def _lower_token(value: str) -> str:
    return value.strip().lower()


def _purpose_token(value: str) -> str:
    token = re.sub(r"[\s_]+", "-", _lower_token(value))
    return re.sub(r"-+", "-", token).strip("-")


def build_job_name(
    *,
    rcsb: str,
    run_date: date,
    scope: str,
    engine: str,
    purpose: str = "",
) -> str:
    """Build `<rcsb>_<yyyymmdd>_<scope>_<engine>[_<purpose>]`."""

    parts = [
        _lower_token(rcsb),
        run_date.strftime("%Y%m%d"),
        _lower_token(scope),
        _lower_token(engine),
    ]
    purpose_token = _purpose_token(purpose)
    if purpose_token:
        parts.append(purpose_token)
    name = "_".join(parts)
    parse_job_name(name)
    return name


def parse_job_name(name: str) -> JobNameParts:
    """Parse one canonical new-task name or fail closed."""

    match = _JOB_NAME_PATTERN.fullmatch(name)
    if match is None:
        raise ValueError(
            "任务名称必须是小写的 "
            "<rcsb>_<yyyymmdd>_<mda|mdb|md编号或范围>_<af3|b2>[_<用途>]"
        )
    try:
        parsed_date = datetime.strptime(match.group("date"), "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("任务名称中的日期不是有效的 YYYYMMDD 日期") from exc
    scope = match.group("scope")
    if scope.startswith("md") and scope not in {"mda", "mdb"}:
        bounds = scope[2:].split("-", maxsplit=1)
        start = int(bounds[0])
        end = int(bounds[-1])
        if start < 1 or end < start:
            raise ValueError("任务名称中的 MD 编号或范围无效")
    return JobNameParts(
        rcsb=match.group("rcsb"),
        run_date=parsed_date,
        scope=scope,
        engine=match.group("engine"),
        purpose=match.group("purpose") or "",
    )


def normalize_job_name(name: str, *, max_length: int = _MAX_JOB_NAME_LENGTH) -> str:
    """Return one deterministic, path-safe name without imposing project semantics.

    Users may choose any meaningful label.  KYNO only normalizes case and unsafe
    filename characters.  When meaningful non-ASCII text cannot be represented
    safely on every supported runtime, a stable digest prevents two labels from
    silently collapsing to the same server directory.
    """

    if max_length < 16:
        raise ValueError("任务名称最大长度不能小于 16 个字符")
    source = unicodedata.normalize("NFKC", str(name)).strip()
    if not source:
        raise ValueError("任务名称不能为空")

    folded = source.casefold()
    rendered: list[str] = []
    lost_meaning = False
    for character in folded:
        if character.isascii() and character.isalnum():
            rendered.append(character)
            continue
        if character in "._-":
            rendered.append(character)
            continue
        if character.isspace() or character.isascii():
            rendered.append("-")
            continue

        transliterated = (
            unicodedata.normalize("NFKD", character)
            .encode("ascii", "ignore")
            .decode("ascii")
            .casefold()
        )
        safe_transliteration = re.sub(r"[^a-z0-9]+", "-", transliterated)
        if safe_transliteration:
            rendered.append(safe_transliteration)
        else:
            rendered.append("-")
            if character.isalnum():
                lost_meaning = True

    safe = "".join(rendered)
    safe = re.sub(r"-+", "-", safe)
    safe = re.sub(r"_+", "_", safe)
    safe = re.sub(r"\.+", ".", safe).strip("._-")
    digest = hashlib.sha256(folded.encode("utf-8")).hexdigest()[:8]
    needs_digest = lost_meaning or not safe or len(safe) > max_length
    if needs_digest:
        suffix = f"-{digest}"
        prefix_limit = max_length - len(suffix)
        prefix = (safe or "job")[:prefix_limit].rstrip("._-") or "job"
        safe = f"{prefix}{suffix}"

    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?", safe):
        raise ValueError("任务名称无法转换为安全的服务器名称")
    return safe


def validate_job_name_for_engine(name: str, engine: str) -> str:
    """Backward-compatible engine check plus user-name normalization."""

    expected_engine = _lower_token(engine)
    if expected_engine not in {"af3", "b2"}:
        raise ValueError("任务引擎必须是 af3 或 b2")
    return normalize_job_name(name)
