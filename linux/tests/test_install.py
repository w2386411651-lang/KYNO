"""Regression checks for the public installer's download and activation boundaries."""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "online_files.py").exists() else HERE.parent / "installer"))
if os.name != "posix":
    raise unittest.SkipTest("Linux installer")
from online_files import download, link_managed


class Response(io.BytesIO):
    def __init__(self, data, size=None, content_range=None):
        super().__init__(data)
        self.status = 206 if content_range else 200
        self.headers = {"Content-Length": str(len(data) if size is None else size)}
        if content_range:
            self.headers["Content-Range"] = content_range

    def geturl(self):
        return "https://example.invalid/asset"


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.payload = b"public-test"
        self.record = dict(sha256=hashlib.sha256(self.payload).hexdigest(), bytes=len(self.payload),
                           url="https://example.invalid/asset")

    def test_resume_then_reuse_without_network(self):
        partial = self.payload[:4]
        rest = self.payload[4:]
        responses = [Response(partial, len(self.payload)), Response(rest, content_range="bytes 4-10/11")]
        with patch("online_files.time.sleep"), patch("online_files.urlopen", side_effect=responses) as http:
            path = download(self.cache, "asset", self.record)
            self.assertEqual(http.call_args.args[0].get_header("Range"), "bytes=4-")
        with patch("online_files.urlopen", side_effect=AssertionError("unexpected network request")):
            self.assertEqual(path, download(self.cache, "asset", self.record))
            self.assertEqual(path.read_bytes(), self.payload)

    def test_server_ignoring_range_replaces_partial(self):
        directory = self.cache / self.record["sha256"]
        directory.mkdir()
        (directory / "asset.part").write_bytes(b"bad")
        with patch("online_files.urlopen", return_value=Response(self.payload)):
            self.assertEqual(download(self.cache, "asset", self.record).read_bytes(), self.payload)

    def test_corrupt_or_misaligned_response_is_never_published(self):
        for reply in (Response(b"xxxxxxxxxxx"), Response(self.payload, content_range="bytes 2-10/11")):
            with patch("online_files.urlopen", return_value=reply), self.assertRaises(ValueError):
                download(self.cache, "asset", self.record)
            self.assertFalse((self.cache / self.record["sha256"] / "asset").exists())

    def test_empty_upstream_file(self):
        record = dict(self.record, sha256=hashlib.sha256(b"").hexdigest(), bytes=0)
        with patch("online_files.urlopen", return_value=Response(b"")):
            self.assertEqual(download(self.cache, "empty.py", record).read_bytes(), b"")

    def test_switching_managed_links_protects_existing_files(self):
        current = self.cache / "current"
        current.write_bytes(b"site-owned")
        with self.assertRaises(ValueError):
            link_managed(current, self.cache / "release")
        self.assertEqual(current.read_bytes(), b"site-owned")
        link = self.cache / "managed"
        link_managed(link, self.cache / "r1")
        link_managed(link, self.cache / "r2")
        self.assertEqual(link.resolve(), self.cache / "r2")


if __name__ == "__main__":
    unittest.main()
