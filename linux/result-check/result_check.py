"""Read-only KYNO result report checker. No network, writes or scoring."""
import argparse
import json
import re
import sys
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path

SCHEMA = Path(__file__).with_name("metric-result.schema.json")
MAX_ROW = 65536
MAX_ISSUES = 10


class InvalidRecord(Exception):
    """Public error code without input text."""


def unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise InvalidRecord("duplicate_field")
    return record


def reject_constant(_):
    raise InvalidRecord("nonfinite_number")


def check(raw, spec, states):
    """Return the reported state, independently of file validity."""
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                         parse_float=Decimal, parse_constant=reject_constant)
    except (ValueError, InvalidOperation, RecursionError):
        raise InvalidRecord("invalid_json") from None
    props = spec["properties"]
    if not isinstance(row, dict) or not spec["required"] <= row.keys() <= props.keys():
        raise InvalidRecord("invalid_fields")
    if isinstance(row["schema"], bool) or row["schema"] != props["schema"]["const"]:
        raise InvalidRecord("unknown_schema")
    if row["metric"] not in props["metric"]["enum"]:
        raise InvalidRecord("unknown_metric")
    for key, pattern in spec["patterns"].items():
        if not isinstance(row[key], str) or not pattern.fullmatch(row[key]):
            raise InvalidRecord("invalid_" + key)
    state = row["status"]
    if not isinstance(state, str) or state not in states:
        raise InvalidRecord("unknown_status")
    rule = states[state]
    if "reason" in rule:
        if row["value"] is not None or row.get("reason") not in rule["reason"]["enum"]:
            raise InvalidRecord("expected_null_and_reason")
    elif type(row["value"]) not in (int, Decimal) or "reason" in row:
        raise InvalidRecord("expected_number_without_reason")
    return state


def load_rules():
    spec = json.loads(SCHEMA.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    spec["required"] = set(spec["required"])
    ident = re.compile(spec["$defs"]["id"]["pattern"])
    spec["patterns"] = {"record_id": ident, "scope_id": ident, "source": re.compile(spec["properties"]["source"]["pattern"])}
    states = {item["properties"]["status"]["const"]: item["properties"] for item in spec["oneOf"]}
    if spec["properties"]["schema"]["const"] != 1 or set(states) != set(spec["properties"]["status"]["enum"]):
        raise ValueError("Unsupported format")
    return spec, states


def summarize(stream, spec, states):
    counts = dict.fromkeys([*states, "invalid"], 0)
    issues = []
    line = 0
    while raw := stream.readline(MAX_ROW + 1):
        line += 1
        try:
            if len(raw) > MAX_ROW:
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(MAX_ROW)
                raise InvalidRecord("record_too_long")
            if line == 1:
                raw = raw.removeprefix(b"\xef\xbb\xbf")
            state = check(raw, spec, states)
        except InvalidRecord as error:
            state = "invalid"
            if len(issues) < MAX_ISSUES:
                issues.append({"line": line, "error": str(error)})
        counts[state] += 1
    return {"records": line, "counts": counts, "format_valid": bool(line and not counts["invalid"]), "issues": issues}


def main():
    parser = argparse.ArgumentParser(description="Check existing KYNO result records offline. No scores are computed.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("report", nargs="?", help="UTF-8 JSON Lines file or - for standard input")
    source.add_argument("--example", action="store_true", help="check the three built-in examples")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    args = parser.parse_args()
    error = "schema_unavailable"
    try:
        spec, states = load_rules()
        with ExitStack() as resources:
            if args.example:
                stream = BytesIO(b"\n".join(json.dumps(r).encode() for r in spec["examples"]))
            else:
                error = "report_unavailable"
                stream = sys.stdin.buffer if args.report == "-" else resources.enter_context(open(args.report, "rb"))
            report = summarize(stream, spec, states)
        code = 0 if report["format_valid"] else 1
        if not report["records"]:
            report["error"] = "empty_report"
    except (OSError, ValueError, KeyError, TypeError, InvalidRecord, RecursionError, re.error):
        report, code = {"format_valid": False, "error": error}, 2
    if args.json:
        print(json.dumps(report))
    elif "error" in report:
        print(report["error"], file=sys.stderr)
    else:
        print("Format", "valid" if not code else "invalid", "|", report["records"], "records")
        print("  ".join(f"{key} {n}" for key, n in report["counts"].items()))
        for issue in report["issues"]:
            print("Line", issue["line"], issue["error"])
        remaining = report["counts"]["invalid"] - len(report["issues"])
        if remaining:
            print(remaining, "more invalid records")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
