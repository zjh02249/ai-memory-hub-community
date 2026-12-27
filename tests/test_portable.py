from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import backup, portable
from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig
from ai_memory_hub.sync_engine import run_sync


class TestPortable(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.config = HubConfig(
            self.root / "vault",
            WatchConfig(),
            True,
            500,
            (),
            (),
            {},
            (SourceSpec("fixture", "codex", "Codex", "directory", self.source),),
        )
        self.raw = b"\xef\xbb\xbf# Original\r\nHistory.\r\n"
        (self.source / "a.md").write_bytes(self.raw)
        run_sync(self.config)
        (self.source / "a.md").write_text("# New\nNew version.", encoding="utf8")
        run_sync(self.config)
        self.directory = self.root / "backups"
        self.meta = self.config.output_dir / ".ai-memory-hub"
        self.private = self.root / "private"
        self.private.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(backup, "_private_root", return_value=self.private).start()
        patch.object(
            backup,
            "_secure_directory",
            side_effect=lambda p: p.mkdir(parents=True, exist_ok=True),
        ).start()

    def create(self):
        return portable.create_portable(self.config, self.directory)

    def rewrite(self, path, transform):
        with zipfile.ZipFile(path) as archive:
            data = {name: archive.read(name) for name in archive.namelist()}
        transform(data)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in data.items():
                archive.writestr(name, content)
        path.with_suffix(path.suffix + ".sha256").unlink(missing_ok=True)

    def test_roundtrip_preserves_exact_history_and_export(self):
        path = self.create()
        self.assertTrue(path.name.endswith(".amh.zip"))
        self.assertTrue(path.with_suffix(".zip.sha256").is_file())
        report = portable.verify_portable(path)
        manifest = json.loads((self.meta / "manifest.json").read_bytes())
        self.assertEqual(report["fingerprint"], manifest["checksum"])
        self.assertEqual(
            (report["entries"], report["versions"], report["objects"]), (1, 2, 2)
        )
        self.assertEqual(report["pending"], 0)
        shutil.rmtree(self.source)
        first = portable.restore_portable(path)
        second = portable.restore_portable(path)
        self.assertNotEqual(first, second)
        sha = hashlib.sha256(self.raw).hexdigest()
        self.assertEqual(
            (first / ".ai-memory-hub/objects" / sha[:2] / sha).read_bytes(), self.raw
        )
        self.assertEqual(
            (first / ".ai-memory-hub/manifest.json").read_bytes(),
            (self.meta / "manifest.json").read_bytes(),
        )
        self.assertEqual(
            len((first / "exports/versions.jsonl").read_text().splitlines()), 2
        )
        self.assertTrue((first / "INDEX.md").is_file())
        self.assertTrue((first / "HEALTH.md").is_file())

    def test_restore_one_version_from_portable_restore(self):
        from dataclasses import replace

        restored = portable.restore_portable(self.create(), self.config)
        data = json.loads((restored / ".ai-memory-hub/manifest.json").read_bytes())
        current = replace(self.config, output_dir=restored)
        extracted = backup.restore_version(current, data["versions"][0]["id"])
        self.assertEqual(extracted.read_bytes(), self.raw)
        self.assertFalse(extracted.is_relative_to(restored))
        self.assertNotEqual(extracted.parent.parent, restored.parent)
        conflict = replace(
            current,
            sources=(replace(current.sources[0], root=extracted.parent.parent),),
        )
        with self.assertRaises(ValueError):
            backup.restore_version(conflict, data["versions"][0]["id"])

    def test_pending_is_preserved_with_source_health(self):
        for name in ("b.md", "c.md"):
            (self.source / name).write_text("# Memory\nPreserved", encoding="utf8")
        run_sync(self.config)
        for file in self.source.iterdir():
            file.unlink()
        run_sync(self.config)
        report = portable.verify_portable(self.create())
        self.assertEqual(report["pending"], 3)
        self.assertEqual(report["entries"], 3)

    def test_runtime_and_unreferenced_files_are_excluded(self):
        (self.meta / "watcher.pid").write_text("123")
        (self.meta / "quarantine").mkdir()
        (self.meta / "quarantine/secret.bin").write_bytes(b"unique isolation")
        (self.config.output_dir / "extra.zip").write_bytes(b"do not include")
        with zipfile.ZipFile(self.create()) as archive:
            self.assertNotIn(".ai-memory-hub/watcher.pid", archive.namelist())
            self.assertNotIn(".ai-memory-hub/quarantine/secret.bin", archive.namelist())
            self.assertNotIn("extra.zip", archive.namelist())

    def test_damaged_original_or_mirror_blocks_creation(self):
        original = (self.meta / "manifest.mirror.json").read_bytes()
        (self.meta / "manifest.mirror.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.create()
        (self.meta / "manifest.mirror.json").write_bytes(original)
        obj = next((self.meta / "objects").glob("*/*"))
        obj.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(list(self.directory.glob("*.amh.zip")), [])

    def test_transaction_blocks_creation(self):
        (self.meta / "transaction.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.create()

    def test_overlap_blocks_creation(self):
        for directory in (
            self.source,
            self.source / "nested",
            self.config.output_dir,
            self.root,
        ):
            with self.subTest(directory=directory), self.assertRaises(ValueError):
                portable.create_portable(self.config, directory)

    def test_corrupt_member_is_rejected_before_restore(self):
        path = self.create()
        self.rewrite(path, lambda d: d.__setitem__("INDEX.md", b"corrupt"))
        with self.assertRaises(ValueError):
            portable.restore_portable(path)
        self.assertFalse((self.private / "restores").exists())

    def test_unindexed_and_unsafe_members_rejected(self):
        for name in (
            "extra.txt",
            "../escape",
            "index.MD",
            "INDEX.md/nested",
            "C:/escape",
        ):
            path = self.create()
            self.rewrite(path, lambda d: d.__setitem__(name, b"bad"))
            with self.subTest(name=name), self.assertRaises(ValueError):
                portable.verify_portable(path)

    def test_completion_marker_detects_corruption(self):
        path = self.create()
        path.with_suffix(".zip.sha256").write_text("0" * 64)
        with self.assertRaises(ValueError):
            portable.verify_portable(path)

    def test_standalone_verifier_needs_no_installation(self):
        path = self.create()
        script = self.root / "verify.py"
        with zipfile.ZipFile(path) as archive:
            script.write_bytes(archive.read("verify.py"))
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(script), str(path)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["objects"], 2)

    def test_failure_keeps_existing_package(self):
        path = self.create()
        content = path.read_bytes()
        with patch.object(
            portable.zipfile.ZipFile, "writestr", side_effect=OSError("full")
        ):
            with self.assertRaises(OSError):
                self.create()
        self.assertEqual(path.read_bytes(), content)
        self.assertEqual(list(self.directory.glob("*.incomplete")), [])

    def test_extraction_budget_rejected(self):
        path = self.create()
        with patch.object(portable.portable_verify, "MAX_TOTAL_BYTES", 1):
            with self.assertRaises(ValueError):
                portable.verify_portable(path)

    def test_readable_files_and_deleted_copy_survive(self):
        (self.source / "a.md").unlink()
        run_sync(self.config)
        run_sync(self.config)
        path = self.create()
        report = portable.verify_portable(path)
        self.assertEqual(report["entries"], 0)
        restored = portable.restore_portable(path)
        manifest = json.loads((self.meta / "manifest.json").read_bytes())
        deleted = [
            v["archive_rel_path"]
            for v in manifest["versions"]
            if v.get("archive_rel_path")
        ]
        self.assertTrue(deleted)
        for name in deleted:
            self.assertEqual(
                (restored / name).read_bytes(),
                (self.config.output_dir / name).read_bytes(),
            )

    def test_truncated_archive_rejected(self):
        path = self.create()
        path.write_bytes(path.read_bytes()[:-42])
        path.with_suffix(".zip.sha256").unlink()
        with self.assertRaises(ValueError):
            portable.verify_portable(path)

    def test_new_package_does_not_depend_on_old_package(self):
        first = self.create()
        (self.source / "a.md").write_text("# Third\nThird version", encoding="utf8")
        run_sync(self.config)
        second = self.create()
        first.unlink()
        first.with_suffix(".zip.sha256").unlink()
        self.assertEqual(portable.verify_portable(second)["versions"], 3)
        self.assertTrue(portable.restore_portable(second).is_dir())

    def test_insufficient_space_before_creation_or_restore(self):
        path = self.create()
        with patch.object(
            portable.shutil,
            "disk_usage",
            return_value=shutil._ntuple_diskusage(10, 10, 0),
        ):
            with self.assertRaises(OSError):
                self.create()
            with self.assertRaises(OSError):
                portable.restore_portable(path)
        self.assertTrue(path.is_file())
        self.assertFalse((self.private / "restores").exists())

    def test_failure_during_restore_removes_only_new_directory(self):
        path = self.create()
        previous = portable.restore_portable(path)
        original = portable.check_path

        def fail_on_output(file):
            if "restores" in file.parts and file.name == "INDEX.md":
                raise OSError("full")
            original(file)

        with patch.object(portable, "check_path", side_effect=fail_on_output):
            with self.assertRaises(OSError):
                portable.restore_portable(path)
        self.assertEqual(list((self.private / "restores").iterdir()), [previous])

    def test_destination_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            portable.create_portable(self.config, self.root / "other" / ".." / "vault")


if __name__ == "__main__":
    unittest.main()
