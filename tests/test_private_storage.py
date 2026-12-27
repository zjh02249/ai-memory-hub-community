import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import backup, snapshots
from ai_memory_hub.cli import main
from ai_memory_hub.config import load_config
from ai_memory_hub.portable import restore_portable
from ai_memory_hub.sync_engine import run_sync


class PrivateStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.notes = self.base / "notes"
        self.notes.mkdir()
        (self.notes / "example.md").write_text("example")
        self.vault = self.base / "archive"
        self.private = self.base / "private"
        self.private.mkdir()
        self.settings = self.base / "settings.json"

    def config(self, **extra):
        self.settings.write_text(
            json.dumps(
                {
                    "output_dir": str(self.vault),
                    "sources": [
                        {"id": "notes", "tool": "test", "root": str(self.notes)}
                    ],
                    "watch": {
                        "portable_snapshots": True,
                        "portable_snapshot_location": "archive",
                    },
                    **extra,
                }
            )
        )
        return load_config(self.settings)

    def test_default_and_invalid_private_locations(self):
        self.assertIsNone(self.config().private_data_dir)
        for value in (
            None,
            True,
            {},
            "",
            "relative",
            str(self.base / ".." / "elsewhere"),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.config(private_data_dir=value)

    def mock_local_appdata(self, *args):
        args[-1].value = str(self.base)
        return 0

    @unittest.skipUnless(os.name == "nt", "Requires Windows local storage")
    def test_default_root_is_separate_from_existing_application(self):
        previous = self.base / "AI-Memory-Hub"
        previous.mkdir()
        marker = previous / "existing.txt"
        marker.write_bytes(b"existing fixture")
        expected = self.base / "AI-Memory-Hub-Community"
        with (
            patch.object(
                backup.ctypes.windll.shell32, "SHGetFolderPathW",
                side_effect=self.mock_local_appdata,
            ),
            patch.object(backup.ctypes.windll.kernel32, "GetDriveTypeW", return_value=3),
        ):
            self.assertEqual(backup._private_root(), expected)
            self.assertEqual(backup._private_root(self.config()), expected)
        self.assertTrue(expected.is_dir())
        self.assertEqual(list(expected.iterdir()), [])
        self.assertEqual(list(previous.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"existing fixture")

    @unittest.skipUnless(os.name == "nt", "Requires Windows local storage")
    def test_occupied_default_root_never_uses_existing_application(self):
        previous = self.base / "AI-Memory-Hub"
        previous.mkdir()
        expected = self.base / "AI-Memory-Hub-Community"
        expected.write_bytes(b"occupied fixture")
        with (
            patch.object(
                backup.ctypes.windll.shell32, "SHGetFolderPathW",
                side_effect=self.mock_local_appdata,
            ),
            patch.object(backup.ctypes.windll.kernel32, "GetDriveTypeW", return_value=3),
            self.assertRaises(FileExistsError),
        ):
            backup._private_root()
        self.assertEqual(expected.read_bytes(), b"occupied fixture")
        self.assertEqual(list(previous.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Requires Windows local storage")
    def test_failed_default_location_does_not_create_directories(self):
        before = set(self.base.iterdir())
        with (
            patch.object(backup.ctypes.windll.shell32, "SHGetFolderPathW", return_value=1),
            self.assertRaises(OSError),
        ):
            backup._private_root()
        self.assertEqual(set(self.base.iterdir()), before)

    @unittest.skipUnless(os.name == "nt", "Requires Windows local storage")
    def test_missing_or_overlapping_dir_never_falls_back(self):
        cfg = self.config(private_data_dir=str(self.private))
        self.assertEqual(cfg.private_data_dir, self.private)
        self.vault.mkdir()
        for bad in (self.notes, self.vault, self.base, self.base.parent.anchor):
            with self.subTest(folder=bad), self.assertRaises(ValueError):
                backup._private_root(replace(cfg, private_data_dir=Path(bad)))
        self.private.rmdir()
        with self.assertRaises(FileNotFoundError):
            snapshots.private_snapshot_dir(cfg, create=True)
        with redirect_stdout(StringIO()) as log:
            self.assertEqual(
                main(["--config", str(self.settings), "status", "--json"]), 1
            )
        self.assertEqual(
            "FileNotFoundError",
            json.loads(log.getvalue())["portable_dir_error"]["kind"],
        )
        self.assertFalse(self.private.exists())

    @unittest.skipUnless(os.name == "nt", "Requires Windows local storage")
    def test_control_files_and_restores_use_configured_root(self):
        cfg = self.config(private_data_dir=str(self.private))
        self.assertEqual(cfg.private_data_dir, self.private)
        run_sync(cfg)
        with patch.object(
            backup.ctypes.windll.shell32,
            "SHGetFolderPathW",
            side_effect=AssertionError("unexpected AppData access"),
        ):
            saved = snapshots.make_snapshot(cfg)
            control = snapshots.private_snapshot_dir(cfg)
            self.assertTrue(control.is_relative_to(self.private))
            self.assertEqual(
                {"latest.archive.json", "snapshot.lock"},
                {p.name for p in control.iterdir()},
            )
            package = self.vault / "backups" / saved["name"]
            self.assertTrue(package.is_file())
            self.assertFalse(
                snapshots.make_snapshot(load_config(self.settings))["created"]
            )
            restored = restore_portable(package, cfg)
            self.assertTrue(restored.is_relative_to(self.private / "restores"))
            self.assertTrue((restored / "INDEX.md").is_file())
            extracted = backup._restore_directory(
                replace(cfg, output_dir=restored), single_version=True
            )
            self.assertTrue(extracted.is_relative_to(self.private / "version-restores"))
            self.assertTrue(
                backup.create_backup(cfg).is_relative_to(self.private / "backups")
            )
