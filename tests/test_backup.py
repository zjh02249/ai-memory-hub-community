from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import backup
from ai_memory_hub.models import HubConfig, WatchConfig


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class TestBackup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        self.meta = self.vault / ".ai-memory-hub"
        self.meta.mkdir(parents=True)
        self.config = HubConfig(self.vault, WatchConfig(), True, 500, (), (), {}, ())
        self.raw = b"\xef\xbb\xbf# Test\r\nOriginal bytes.\r\n"
        self.sha = hashlib.sha256(self.raw).hexdigest()
        obj = self.meta / "objects" / self.sha[:2] / self.sha
        obj.parent.mkdir(parents=True)
        obj.write_bytes(self.raw)
        self.manifest = {
            "schema_version": 1,
            "entry_count": 0,
            "entries": [],
            "versions": [
                {
                    "id": "version-one",
                    "raw_sha256": self.sha,
                    "source_key": "fixture",
                    "event": "added",
                }
            ],
        }
        (self.meta / "manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf8"
        )
        (self.vault / "INDEX.md").write_text("# Navigation", encoding="utf8")
        self.private = self.root / "private"
        self.private.mkdir()
        self.root_patch = patch.object(
            backup, "_private_root", return_value=self.private
        )
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def test_roundtrip_history_and_runtime_exclusion(self):
        (self.meta / "watcher.pid").write_text("123", encoding="utf8")
        other = self.vault / ".omx"
        other.mkdir()
        (other / "state.json").write_text("do not archive", encoding="utf8")
        path = backup.create_backup(self.config)
        self.assertNotIn(self.raw, path.read_bytes())
        self.assertNotIn(b"Original bytes", path.read_bytes())
        report = backup.verify_backup(path)
        self.assertEqual(report["versions"], 1)
        self.assertEqual(report["objects"], 1)
        restored = backup.restore_backup(path)
        self.assertNotEqual(restored, self.vault)
        self.assertEqual(
            (
                restored / ".ai-memory-hub/objects" / self.sha[:2] / self.sha
            ).read_bytes(),
            self.raw,
        )
        self.assertFalse((restored / ".ai-memory-hub/watcher.pid").exists())
        self.assertFalse((restored / ".omx").exists())
        self.assertNotEqual(backup.restore_backup(path), restored)
        restored_version = backup.restore_version(self.config, "version-one")
        self.assertEqual(restored_version.read_bytes(), self.raw)

    def test_corrupt_object_blocks_backup_and_restore_version(self):
        (self.meta / "objects" / self.sha[:2] / self.sha).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            backup.create_backup(self.config)
        with self.assertRaises(ValueError):
            backup.restore_version(self.config, "version-one")

    def test_tampered_backup_is_rejected(self):
        path = backup.create_backup(self.config)
        with zipfile.ZipFile(path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        name = next(name for name in members if name.startswith("data/"))
        data = bytearray(members[name])
        data[len(data) // 2] ^= 255
        members[name] = bytes(data)
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        with self.assertRaises((ValueError, OSError)):
            backup.verify_backup(path)

    def test_unsafe_names_are_rejected(self):
        for name in (
            "../escape",
            "/absolute",
            "C:/escape",
            "a\\b",
            "a/../b",
            "a:stream",
            "CON",
            "a. ",
            "a//b",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                backup._safe_relative(name)

    def test_chunked_large_file(self):
        content = b"abc123" * 400000
        (self.vault / "large.md").write_bytes(content)
        path = backup.create_backup(self.config)
        restored = backup.restore_backup(path)
        self.assertEqual((restored / "large.md").read_bytes(), content)

    def test_missing_version_is_explicit(self):
        with self.assertRaises(ValueError):
            backup.restore_version(self.config, "missing")

    def test_legacy_backup_and_rendered_version(self):
        self.manifest["versions"][0]["event"] = "legacy_rendered"
        (self.meta / "manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf8"
        )
        self.assertEqual(
            backup.restore_version(self.config, "version-one").name,
            "legacy-rendered.md",
        )
        self.manifest.pop("versions")
        (self.meta / "manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf8"
        )
        self.assertEqual(
            backup.verify_backup(backup.create_backup(self.config))["versions"], 0
        )

    def test_risk_report_contains_only_counts(self):
        (self.vault / "sample.md").write_text(
            "api_key = abcdefghijklmnopqrst", encoding="utf8"
        )
        result = backup.sensitive_risk_report(self.config)
        self.assertEqual(result["files_with_possible_secrets"], 1)
        self.assertNotIn("abcdefghijklmnopqrst", json.dumps(result))
        self.assertNotIn("sample.md", json.dumps(result))

    def test_empty_and_exact_chunk_files(self):
        (self.vault / "empty.md").write_bytes(b"")
        (self.vault / "exact.md").write_bytes(b"x" * backup.CHUNK_BYTES)
        restored = backup.restore_backup(backup.create_backup(self.config))
        self.assertEqual((restored / "empty.md").read_bytes(), b"")
        self.assertEqual((restored / "exact.md").stat().st_size, backup.CHUNK_BYTES)

    def test_catalog_checksum_is_validated(self):
        from ai_memory_hub.ledger import seal

        self.manifest["schema_version"] = 2
        (self.meta / "manifest.json").write_bytes(seal(self.manifest))
        self.assertEqual(
            backup.verify_backup(backup.create_backup(self.config))["versions"], 1
        )
        self.manifest["checksum"] = "0" * 64
        (self.meta / "manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf8"
        )
        with self.assertRaises(ValueError):
            backup.create_backup(self.config)
        with self.assertRaises(ValueError):
            backup.restore_version(self.config, "version-one")

    def test_missing_derived_file_blocks_backup(self):
        self.manifest["files"] = {"missing.md": "0" * 64}
        (self.meta / "manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf8"
        )
        with self.assertRaises(ValueError):
            backup.create_backup(self.config)

    def test_uncommitted_transaction_blocks_backup(self):
        (self.meta / "transaction.json").write_text("{}", encoding="utf8")
        with self.assertRaises(ValueError):
            backup.create_backup(self.config)
        with self.assertRaises(ValueError):
            backup.restore_version(self.config, "version-one")

    def test_scan_error_is_not_silently_ignored(self):
        def failing_walk(*args, **kwargs):
            kwargs["onerror"](PermissionError("fixture"))
            return iter(())

        with patch.object(backup.os, "walk", side_effect=failing_walk):
            with self.assertRaises(OSError):
                backup._files(self.vault)
