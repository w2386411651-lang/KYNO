"""Exercise the portable read-only command with synthetic reports."""
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "result_check.py"
SAMPLES = json.loads((ROOT / "metric-result.schema.json").read_text("utf-8"))["examples"]
cases = runpy.run_path(str(Path(__file__).with_name("check_metric_result.py")))["cases"]


class CheckReport(unittest.TestCase):
    def cli(self, *args, data=b"", code=0):
        reply = subprocess.run([sys.executable, "-IB", str(SCRIPT), *args, "--json"],
                               input=data, capture_output=True, timeout=15, check=False)
        self.assertEqual(reply.returncode, code, reply.stderr + reply.stdout)
        self.assertEqual(reply.stderr, b"")
        return json.loads(reply.stdout)

    def test_real_file_matches_input_stream(self):
        raw = b"\xef\xbb\xbf" + b"".join(json.dumps(s).encode() + b"\r\n" for s in SAMPLES)
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp, "example #1 %.jsonl")
            report.write_bytes(raw)
            result = self.cli(str(report))
            self.assertEqual(result, self.cli("-", data=raw))
            self.assertEqual(report.read_bytes(), raw)
            self.assertEqual(list(report.parent.iterdir()), [report])
        self.assertEqual(result["counts"], {"ok": 1, "not_available": 1, "failed": 1, "invalid": 0})
        self.assertEqual(result["records"], 3)
        self.assertTrue(result["format_valid"])

    def test_reject_mismatched_states(self):
        for expected in (True, False):
            rows = [json.dumps(row) for valid, row in cases(SAMPLES) if valid == expected]
            reply = self.cli("-", data="\n".join(rows).encode(), code=0 if expected else 1)
            self.assertEqual(reply["format_valid"], expected)
            self.assertEqual(reply["records"], len(rows))
            self.assertEqual(reply["counts"]["invalid"], 0 if expected else len(rows))

    def test_recover_after_invalid_rows(self):
        ok = json.dumps(SAMPLES[0]).encode()
        rows = [b"", b"{", b"\xff", ok.rstrip(b"}") + b',"status":"ok"}',
                *(ok.replace(b'"value": 0', b'"value": ' + x) for x in (b"NaN", b"-Infinity", b"Infinity")),
                b"private-value" * 12000, ok]
        result = self.cli("-", data=b"\n".join(rows), code=1)
        self.assertEqual(result["counts"]["ok"], 1)
        self.assertEqual(result["counts"]["invalid"], 8)
        self.assertEqual([r["line"] for r in result["issues"]], list(range(1, 9)))
        self.assertEqual(result["issues"][3]["error"], "duplicate_field")
        self.assertEqual(result["issues"][-1]["error"], "record_too_long")
        self.assertNotIn("private-value", str(result))

    def test_issue_limit_does_not_limit_totals(self):
        data = b"not json\n" * 100 + json.dumps(SAMPLES[2]).encode()
        result = self.cli("-", data=data, code=1)
        self.assertEqual(result["counts"]["invalid"], 100)
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(len(result["issues"]), 10)

    def test_empty_and_missing_are_different(self):
        self.assertEqual(self.cli("-", code=1)["error"], "empty_report")
        with tempfile.TemporaryDirectory() as folder:
            result = self.cli(str(Path(folder, "no-such-file")), code=2)
            self.assertEqual(result["error"], "report_unavailable")
            self.assertNotIn(folder, str(result))

    def test_standalone_copy_and_missing_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            copied = Path(folder, SCRIPT.name)
            copied.write_bytes(SCRIPT.read_bytes())
            args = [sys.executable, "-IB", str(copied), "--example", "--json"]
            result = subprocess.run(args, cwd=folder, capture_output=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout)["error"], "schema_unavailable")
            schema = ROOT / "metric-result.schema.json"
            Path(folder, schema.name).write_bytes(schema.read_bytes())
            output = subprocess.check_output(args, cwd=folder, timeout=10)
            self.assertEqual(json.loads(output)["records"], 3)
            self.assertIn(b"Format valid", subprocess.check_output(args[:-1], cwd=folder, timeout=10))
            self.assertEqual(len(list(Path(folder).iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
