"""End-to-end tests against a locally compiled executable and disposable notes."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlsplit

from ai_memory_hub.config import load_config
from ai_memory_hub.sync_engine import run_sync


def file_hashes(root: Path) -> dict:
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@unittest.skipUnless(
    os.environ.get("MEMORY_ATLAS_EXE"),
    "Set MEMORY_ATLAS_EXE after building the dashboard",
)
class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / "vault"
        self.notes = self.root / "notes"
        self.notes.mkdir()
        self.original = self.notes / "example.md"
        self.settings = self.root / "settings.json"
        self.settings.write_text(
            json.dumps(
                {
                    "output_dir": str(self.vault),
                    "sources": [
                        {"id": "example", "tool": "Notes", "root": str(self.notes)}
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.cfg = load_config(self.settings)
        for text in ["# Old\n\nFirst revision.", "# 星图\n\n锚点 · second revision."]:
            self.original.write_text(text, encoding="utf-8")
            run_sync(self.cfg)

    def start(self, *args):
        exe = Path(os.environ["MEMORY_ATLAS_EXE"])
        self.assertTrue(exe.is_absolute() and exe.is_file())
        self.proc = subprocess.Popen(
            [exe, "--headless", *args],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.cleanup_server)
        launch = self.proc.stdout.readline(256).decode("ascii").strip()
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+/#([0-9a-f]{64})", launch):
            self.fail("No loopback handoff")
        self.address = urlsplit(launch)
        self.origin = "http://" + self.address.netloc

    def cleanup_server(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=6)
        self.proc.stdout.close()

    def request(self, target, body="", status=200, method="POST", **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.address.port, timeout=10)
        try:
            hdr = (
                {
                    "Content-Type": "text/plain;charset=UTF-8",
                    "X-Hub-Session": self.address.fragment,
                    "Origin": self.origin,
                    **headers,
                }
                if method == "POST"
                else {}
            )
            conn.request(method, target, body.encode("utf-8"), hdr)
            res = conn.getresponse()
            content = res.read()
            self.assertEqual(res.status, status)
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            self.assertIn(
                "frame-ancestors 'none'", res.getheader("Content-Security-Policy")
            )
            self.assertNotIn(self.address.fragment.encode(), content)
            return (
                json.loads(content) if status == 200 and method == "POST" else content
            )
        finally:
            conn.close()

    def close(self):
        self.assertTrue(self.request("/api/close")["ok"])
        self.assertEqual(self.proc.wait(timeout=6), 0)

    def test_explicit_archive_is_read_only_and_versions_are_accessible(self):
        before = file_hashes(self.root)
        self.start("--archive", self.vault, "--python", sys.executable)
        index = self.request("/api/index")
        self.assertTrue(index["ok"])
        self.assertEqual(index["versionCount"], 2)
        item = index["entries"][0]
        self.assertNotIn("source_path", item)
        self.assertNotIn("source_key", item)
        body = self.request("/api/read", item["id"] + " current")
        self.assertEqual(body["body"], self.original.read_bytes().decode("utf-8"))
        older = self.request("/api/read", item["id"] + " " + item["versions"][-1]["id"])
        self.assertIn("First revision", older["body"])
        self.assertEqual(self.request("/api/search", "锚点")["ids"], [item["id"]])
        self.assertFalse(self.request("/api/search", "First revision")["ids"])
        self.assertEqual(self.request("/api/refresh"), index)
        self.close()
        self.assertEqual(before, file_hashes(self.root))

    def test_no_selection_is_demo_and_requests_need_the_session(self):
        self.start()
        self.assertEqual(self.request("/api/index"), {"ok": True, "demo": True})
        self.request("/api/index", status=403, Origin="https://example.invalid")
        self.request("/api/index", status=403, **{"X-Hub-Session": "invalid"})
        self.request("/api/read", "../sample", status=400)
        self.request("/api/index", status=404, method="GET")
        self.request("/settings.json", status=404, method="GET")
        for path in [
            "/",
            "/app.js",
            "/atlas.js",
            "/style.css",
            "/demo.js",
            "/mark.svg",
        ]:
            asset = self.request(path, method="GET")
            self.assertTrue(asset)
            self.assertNotIn(str(self.root).encode(), asset)
        self.close()

    def test_refresh_does_not_reuse_index_on_incomplete_transaction(self):
        self.start(self.vault, "--python", sys.executable)
        eid = self.request("/api/index")["entries"][0]["id"]
        transaction = self.vault / ".ai-memory-hub" / "transaction.json"
        transaction.write_bytes(b"{}")
        self.assertEqual(
            self.request("/api/refresh"), {"ok": False, "error": "archive_busy"}
        )
        transaction.unlink()
        self.assertEqual(
            self.request("/api/read", eid + " current")["error"], "index_required"
        )
        self.assertTrue(self.request("/api/refresh")["ok"])
        self.close()


if __name__ == "__main__":
    unittest.main()
