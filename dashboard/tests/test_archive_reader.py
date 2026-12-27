"""Synthetic end-to-end archives for the embedded read-only bridge."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "src"))
from ai_memory_hub.config import load_config  # noqa: E402
from ai_memory_hub.ledger import seal  # noqa: E402
from ai_memory_hub.sync_engine import run_sync  # noqa: E402

SCRIPT = PROJECT / "dashboard" / "src" / "archive_reader.py"
spec = importlib.util.spec_from_file_location("archive_reader", SCRIPT)
reader_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader_module)


class ArchiveReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.notes = self.base / "notes"
        self.notes.mkdir()
        self.note = self.notes / "example.md"
        self.first = "# Example\n\nFirst fictional revision.\n"
        self.second = "# Example\n\nSecond fictional revision with 星光 and Straße.\n"
        self.note.write_bytes(self.first.encode("utf-8"))
        self.root = self.base / "archive"
        config = self.base / "config.json"
        config.write_text(
            json.dumps(
                {
                    "output_dir": str(self.root),
                    "sources": [
                        {"id": "notes", "tool": "example", "root": str(self.notes)}
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.config = load_config(config)
        run_sync(self.config)
        self.note.write_bytes(self.second.encode("utf-8"))
        run_sync(self.config)
        self.meta = self.root / ".ai-memory-hub"
        self.reader = reader_module.ArchiveReader(self.root)
        self.index = self.reader.dispatch("index")
        self.assertTrue(self.index["ok"], self.index)
        self.entry = self.index["entries"][0]

    def state(self):
        return json.loads((self.meta / "manifest.json").read_bytes())

    def rewrite(self, data):
        raw = seal(data)
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(raw)

    def blob(self):
        sha = self.state()["entries"][0]["raw_sha256"]
        return self.meta / "objects" / sha[:2] / sha

    def test_complete_index_and_revisions(self):
        self.assertEqual(self.index["versionCount"], 2)
        self.assertEqual(len(self.entry["versions"]), 2)
        self.assertRegex(self.entry["id"], r"^[a-f0-9]{64}$")
        payload = json.dumps(self.index)
        self.assertNotIn(str(self.base), payload)
        self.assertNotIn("source_path", payload)
        bodies = {
            self.reader.read(self.entry["id"], v["id"])["body"]
            for v in self.entry["versions"]
        }
        self.assertEqual(bodies, {self.first, self.second})
        self.assertEqual(
            self.reader.read(self.entry["id"], "current")["body"], self.second
        )

    def test_search_unicode_casefold_and_no_match(self):
        for query in ("星光", "STRASSE", "second"):
            with self.subTest(query=query):
                result = self.reader.dispatch("search " + query.encode().hex())
                self.assertEqual(
                    result, {"ok": True, "ids": [self.entry["id"]], "skipped": 0}
                )
        self.assertEqual(self.reader.search("unrelated")["ids"], [])
        self.assertEqual(self.reader.dispatch("search 20")["error"], "invalid_query")

    def test_refresh_failure_clears_old_index(self):
        (self.meta / "manifest.mirror.json").write_bytes(b"{}")
        self.assertEqual(self.reader.dispatch("refresh")["error"], "catalog_mismatch")
        self.assertIsNone(self.reader.index)
        self.assertEqual(
            self.reader.dispatch("read " + self.entry["id"] + " current")["error"],
            "index_required",
        )
        self.assertEqual(self.reader.cache_size, 0)

    def test_checksum_and_schema_validation(self):
        state = self.state()
        state["entries"][0]["title"] = "changed"
        raw = json.dumps(state).encode()
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(raw)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "catalog_checksum")
        state["schema_version"] = 1
        self.rewrite(state)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "unsupported_schema")

    def test_pending_transaction_refuses_read_and_index(self):
        (self.meta / "transaction.json").write_text("{} signing", encoding="utf-8")
        for command in (
            "index",
            "refresh",
            "search 61",
            "read " + self.entry["id"] + " current",
        ):
            self.assertEqual(self.reader.dispatch(command)["error"], "archive_busy")

    def test_corrupt_object_and_cached_object_are_rejected(self):
        self.reader.read(self.entry["id"], "current")
        self.assertGreater(self.reader.cache_size, 0)
        self.blob().write_bytes(b"X" * len(self.second.encode()))
        result = self.reader.dispatch("read " + self.entry["id"] + " current")
        self.assertEqual(result["error"], "object_checksum")
        self.assertEqual(
            self.reader.search("second"), {"ok": True, "ids": [], "skipped": 1}
        )

    def test_reference_and_version_ownership(self):
        for args in (
            ("../manifest.json", "current"),
            (self.entry["id"], "../manifest.json"),
            ("0" * 64, "current"),
            (self.entry["id"], "0" * 64),
        ):
            self.assertEqual(
                self.reader.dispatch("read " + " ".join(args))["error"], "not_found"
            )
        state = self.state()
        state["entries"][0]["raw_sha256"] = "../outside"
        self.rewrite(state)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "invalid_catalog")

    def test_missing_current_version_is_rejected(self):
        state = self.state()
        state["versions"] = []
        self.rewrite(state)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "invalid_catalog")

    def test_file_limits_and_cache_budget(self):
        with patch.object(reader_module, "MAX_OBJECT", 4):
            self.assertEqual(
                self.reader.dispatch("read " + self.entry["id"] + " current")["error"],
                "too_large",
            )
            self.assertEqual(self.reader.search("second")["skipped"], 1)
        with patch.object(reader_module, "MAX_CACHE", 4):
            self.assertEqual(
                self.reader.read(self.entry["id"], "current")["body"], self.second
            )
            self.assertEqual(self.reader.cache_size, 0)
        with patch.object(reader_module, "MAX_SEARCH", 4):
            self.assertEqual(self.reader.search("second")["skipped"], 1)
        with patch.object(reader_module, "MAX_MANIFEST", 4):
            self.assertEqual(self.reader.dispatch("refresh")["error"], "too_large")

    def test_gb18030_and_utf16(self):
        for encoding in ("gb18030", "utf-16"):
            with self.subTest(encoding=encoding):
                content = "# 编码示例\n\n虚构记忆内容。"
                self.note.write_bytes(content.encode(encoding))
                run_sync(self.config)
                self.assertTrue(self.reader.dispatch("refresh")["ok"])
                response = self.reader.read(self.entry["id"], "current")
                self.assertEqual(response["body"], content)
                self.assertEqual(response["encoding"], encoding)

    def test_hardlinks_and_reparse_flags_are_refused(self):
        blob = self.blob()
        linked = self.base / "outside"
        os.link(blob, linked)
        self.assertEqual(
            self.reader.dispatch("read " + self.entry["id"] + " current")["error"],
            "unsafe_path",
        )
        linked.unlink()
        original = Path.lstat

        def flagged(path):
            info = original(path)
            if path == self.meta:
                from types import SimpleNamespace

                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=1024)
            return info

        with patch.object(Path, "lstat", flagged):
            self.assertEqual(self.reader.dispatch("refresh")["error"], "unsafe_path")

    def test_relative_unc_and_parent_paths_are_refused(self):
        for path in (
            Path("relative"),
            Path("//server/share/archive"),
            self.root / ".." / "archive",
        ):
            with self.subTest(path_kind=path.is_absolute()):
                result = reader_module.ArchiveReader(path).dispatch("index")
                self.assertEqual(result["error"], "unsafe_path")

    def test_errors_never_echo_private_exception_text(self):
        with patch.object(
            reader_module, "read_file", side_effect=PermissionError("private-detail")
        ):
            result = self.reader.dispatch("refresh")
        self.assertEqual(result, {"ok": False, "error": "permission_denied"})

    def test_search_deduplicates_shared_content(self):
        (self.notes / "copy.md").write_bytes(self.second.encode("utf-8"))
        run_sync(self.config)
        self.reader.dispatch("refresh")
        with patch.object(self.reader, "_body", wraps=self.reader._body) as read:
            response = self.reader.search("second")
            self.assertEqual(len(response["ids"]), 2)
            self.assertEqual(read.call_count, 1)

    def test_invalid_commands_and_duplicate_json(self):
        for command in ("search xyz", "search ff"):
            self.assertEqual(self.reader.dispatch(command)["error"], "invalid_query")
        raw = b'{"schema_version":2,"schema_version":2}'
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(raw)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "invalid_catalog")

    def test_disallowed_codec_is_never_loaded(self):
        state = self.state()
        state["entries"][0]["encoding"] = "unicode-escape"
        self.rewrite(state)
        self.assertEqual(self.reader.dispatch("refresh")["error"], "invalid_catalog")

    def test_bom_and_replacement_encoding(self):
        for raw, expected, encoding in (
            (b"\xef\xbb\xbf# Example\n", "# Example\n", "utf-8-sig"),
            (b"# Example\n\xff", "# Example\n\ufffd", "utf-8-replace"),
        ):
            with self.subTest(encoding=encoding):
                self.note.write_bytes(raw)
                run_sync(self.config)
                self.assertTrue(self.reader.dispatch("refresh")["ok"])
                result = self.reader.read(self.entry["id"], "current")
                self.assertEqual(result["body"], expected)
                self.assertEqual(result["encoding"], encoding)

    def test_process_rejects_oversized_and_invalid_utf8_input(self):
        command = "x" * (reader_module.MAX_COMMAND + 1) + "\nindex\nquit\n"
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-u", str(SCRIPT), str(self.root)],
            input=command.encode(),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(replies[0]["error"], "invalid_command")
        self.assertTrue(replies[1]["ok"])
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-u", str(SCRIPT), str(self.root)],
            input=b"\xff\n",
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout)["error"], "invalid_command")

    def test_process_protocol_and_no_writes(self):
        def snapshot():
            return {
                str(p.relative_to(self.root)): hashlib.sha256(
                    p.read_bytes()
                ).hexdigest()
                for p in self.root.rglob("*")
                if p.is_file()
            }

        before = snapshot()
        commands = (
            "index\nread "
            + self.entry["id"]
            + " current\nsearch "
            + "星光".encode().hex()
            + "\nunknown\nquit\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-u", str(SCRIPT), str(self.root)],
            input=commands.encode(),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(replies), 4)
        self.assertEqual(replies[1]["body"], self.second)
        self.assertEqual(replies[2]["ids"], [self.entry["id"]])
        self.assertEqual(replies[3]["error"], "invalid_command")
        self.assertEqual(before, snapshot())


if __name__ == "__main__":
    unittest.main()
