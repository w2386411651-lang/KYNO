"""Offline format checks. Only the reviewer needs jsonschema."""
import json
from pathlib import Path


def cases(examples):
    ok, missing, failed = examples
    for row in examples:
        yield True, row
    for key in ok:
        yield False, {k: v for k, v in ok.items() if k != key}
    for key, values in {
        "value": [None, "0", False, True, {}, []],
        "reason": ["incomplete", "", None],
        "status": ["valid", "pending", "failed", "not_available", None],
        "schema": [2, True, "1"],
        "metric": ["unregistered", "pDockQ2", "", None],
        "record_id": ["", None, "A" * 97, "two names", "abc\n"],
        "scope_id": ["../folder", "original/example", 0, False, "X\n"],
        "source": ["example@", "example", "@2", "z@v1\n", "a@x@y", "me@/data"],
        "path": ["/example"], "command": ["dummy"], "raw_log": ["/private"],
    }.items():
        for val in values:
            yield False, {**ok, key: val}
    for row, other in ((missing, failed), (failed, missing)):
        for key in ("reason", "value"):
            yield False, {k: v for k, v in row.items() if k != key}
        yield False, dict(row, value=0)
        yield False, dict(row, reason="unknown")
        yield False, dict(row, reason=other["reason"])
    yield True, dict(missing, reason="incomplete")
    yield True, dict(missing, reason="not_applicable")
    yield True, dict(failed, reason="invalid_output")
    yield True, dict(ok, value=0.1234567)
    yield True, dict(ok, source="S.ample-2@dev+1.1", scope_id="a" * 96, record_id="B" * 96)
    yield False, [ok]


if __name__ == "__main__":
    from jsonschema import Draft202012Validator

    spec = json.loads((Path(__file__).resolve().parents[1] / "metric-result.schema.json").read_text("utf-8"))
    Draft202012Validator.check_schema(spec)
    validator = Draft202012Validator(spec)
    samples = list(cases(spec["examples"]))
    for index, (valid, record) in enumerate(samples, 1):
        if validator.is_valid(record) != valid:
            raise SystemExit(f"Wrong verdict for sample {index}: {record!r}")
    print(f"Passed {len(samples)} format checks.")
