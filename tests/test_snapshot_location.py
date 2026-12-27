import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import backup, snapshots
from ai_memory_hub.cli import main
from ai_memory_hub.config import load_config
from ai_memory_hub.portable import create_portable, verify_portable
from ai_memory_hub.portable_verify import file_hash
from ai_memory_hub.sync_engine import run_sync
from ai_memory_hub.transfer import transfer


class SnapshotLocationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.notes = self.base / "notes"
        self.notes.mkdir()
        self.note = self.notes / "a.md"
        self.note.write_text("one")
        self.config = self.base / "settings.json"
        self.vault = self.base / "vault"
        self.dest = self.vault / "backups"
        self.private = self.base / "private"
        for mocked in (
            patch.object(snapshots, "_private_root", return_value=self.private),
            patch.object(
                snapshots,
                "_secure_directory",
                side_effect=lambda p: p.mkdir(parents=True, exist_ok=True),
            ),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.cfg = self.settings(portable_snapshot_location="archive")
        run_sync(self.cfg)

    def test_nested_git_directory_blocks_snapshot_writes(self):
        self.dest.mkdir(exist_ok=True)
        (self.dest / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "unsafe backup"):
            snapshots.make_snapshot(self.cfg)
        self.assertEqual([p.name for p in self.dest.iterdir()], [".git"])
        private = snapshots.private_snapshot_dir(self.cfg, create=True)
        (private / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsafe private"):
            snapshots.private_snapshot_dir(self.cfg, create=True)

    def settings(self, **watch):
        self.config.write_text(
            json.dumps(
                {
                    "output_dir": str(self.vault),
                    "sources": [{"id": "a", "tool": "notes", "root": str(self.notes)}],
                    "watch": {"portable_snapshots": True, **watch},
                }
            )
        )
        return load_config(self.config)

    def test_completed_pairs_only_reused_and_no_recursion(self):
        first = snapshots.make_snapshot(self.cfg)
        package = self.dest / first["name"]
        self.assertEqual(verify_portable(package)["snapshot_id"], first["snapshot_id"])
        self.assertEqual(
            {package, Path(str(package) + ".sha256")}, set(self.dest.iterdir())
        )
        self.assertFalse(list(self.private.rglob("*.zip")))
        self.assertFalse(snapshots.make_snapshot(load_config(self.config))["created"])
        self.note.write_text("two")
        run_sync(self.cfg)
        new = snapshots.make_snapshot(self.cfg)
        self.assertNotEqual(first["name"], new["name"])
        with zipfile.ZipFile(self.dest / new["name"]) as archive:
            self.assertFalse(any(x.startswith("backups/") for x in archive.namelist()))
        self.assertEqual(2, snapshots.retention_preview(self.cfg)["verified"])
        self.assertFalse(list(self.base.glob(".amh-stage-*")))
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(
                main(["--config", str(self.config), "status", "--json"]), 0
            )
        self.assertEqual(str(self.dest), json.loads(out.getvalue())["portable_dir"])

    def test_legacy_walk_excludes_just_managed_packages(self):
        saved = snapshots.make_snapshot(self.cfg)
        other = self.dest / "notes.txt"
        other.write_text("keep me")
        files = backup._files(self.vault)
        self.assertIn(other, files)
        self.assertNotIn(self.dest / saved["name"], files)
        self.assertNotIn(self.dest / (saved["name"] + ".sha256"), files)

    def test_default_stays_private_and_indexes_do_not_cross(self):
        default = self.settings()
        old = snapshots.make_snapshot(default)
        self.assertTrue((snapshots.snapshot_dir(default) / old["name"]).is_file())
        self.assertFalse(self.dest.exists())
        self.assertEqual({}, snapshots.latest(self.cfg))
        fresh = snapshots.make_snapshot(self.cfg)
        self.assertTrue((self.dest / fresh["name"]).is_file())
        self.assertNotIn("last_warning", fresh)
        self.assertEqual(old["name"], snapshots.latest(default)["name"])
        self.assertEqual(1, snapshots.retention_preview(default)["verified"])

    def test_reject_invalid_location_and_arbitrary_nested_targets(self):
        for invalid in ("", "Archive", None, True, [], "../copy", str(self.notes)):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.settings(portable_snapshot_location=invalid)
        for directory in (self.vault, self.dest, self.notes):
            with self.assertRaises(ValueError):
                create_portable(self.cfg, directory)

    def test_failure_never_falls_back_to_private_or_advances_index(self):
        old = snapshots.make_snapshot(self.cfg)
        before = set(self.dest.iterdir())
        with patch("ai_memory_hub.snapshots.create_portable", side_effect=OSError):
            with self.assertRaises(OSError):
                snapshots.make_snapshot(self.cfg, force=True)
        self.assertEqual(before, set(self.dest.iterdir()))
        self.assertEqual(old["name"], snapshots.latest(self.cfg)["name"])
        self.assertFalse(list(self.private.rglob("*.zip")))
        self.assertFalse(list(self.base.glob(".amh-stage-*")))

    def test_occupied_target_refused_without_overwrite(self):
        self.dest.mkdir()
        with patch("ai_memory_hub.portable.uuid.uuid4") as identity:
            identity.return_value.hex = "a" * 32
            occupied = self.dest / ("archive-" + "a" * 32 + ".amh.zip.sha256")
            occupied.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                snapshots.make_snapshot(self.cfg)
        self.assertEqual(b"existing", occupied.read_bytes())
        self.assertEqual([occupied], list(self.dest.iterdir()))
        self.assertFalse(snapshots.latest(self.cfg))

    def test_interrupted_marker_publication_keeps_only_previous_pair(self):
        old = snapshots.make_snapshot(self.cfg)
        before = set(self.dest.iterdir())
        publish = snapshots.publish_file

        def interrupt(source, target):
            if target.suffix == ".sha256":
                raise OSError("marker unavailable")
            publish(source, target)

        with patch.object(snapshots, "publish_file", side_effect=interrupt):
            with self.assertRaises(OSError):
                snapshots.make_snapshot(self.cfg, force=True)
        self.assertEqual(before, set(self.dest.iterdir()))
        self.assertEqual(old["name"], snapshots.latest(self.cfg)["name"])
        self.assertFalse(list(self.base.glob(".amh-stage-*")))

    def test_transfer_pins_bytes_outside_archive(self):
        package = self.dest / snapshots.make_snapshot(self.cfg)["name"]
        output = self.base / "external"
        output.mkdir()
        rules = self.base / "policy.json"
        rules.write_text(
            json.dumps(
                {
                    "destination": str(output),
                    "sha256": file_hash(package),
                    "scope": "personal",
                    "source_scopes": {"a": "personal"},
                    "allow_full_plaintext": True,
                }
            )
        )
        with patch(
            "ai_memory_hub.transfer.tempfile.TemporaryFile",
            wraps=tempfile.TemporaryFile,
        ) as pinned:
            result = transfer(self.cfg, package, rules, apply=True)
        self.assertTrue(result["copied"])
        self.assertTrue(pinned.call_args.kwargs["dir"].is_relative_to(self.private))

    def test_linked_destination_refused(self):
        if os.name == "nt":
            subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "New-Item -ItemType Junction -Path $env:AMH_LINK -Target $env:AMH_NOTES -ErrorAction Stop",
                ],
                env=dict(
                    os.environ, AMH_LINK=str(self.dest), AMH_NOTES=str(self.notes)
                ),
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                check=True,
            )
            self.addCleanup(self.dest.rmdir)
        else:
            self.dest.symlink_to(self.notes, target_is_directory=True)
        with self.assertRaises(ValueError):
            snapshots.make_snapshot(self.cfg)
        self.assertEqual([self.note], list(self.notes.iterdir()))
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(
                main(["--config", str(self.config), "status", "--json"]), 1
            )
        data = json.loads(out.getvalue())
        self.assertIsNone(data["portable_dir"])
        self.assertEqual("ValueError", data["portable_dir_error"]["kind"])

    def test_blocked_directory_reported_even_after_previous_success(self):
        saved = snapshots.make_snapshot(self.cfg)
        self.dest.rename(self.vault / "saved")
        self.dest.write_text("occupied")
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(
                main(["--config", str(self.config), "status", "--json"]), 1
            )
        data = json.loads(out.getvalue())
        self.assertEqual("NotADirectoryError", data["portable_dir_error"]["kind"])
        self.assertEqual(saved["name"], data["portable_last_verified"]["name"])
        with self.assertRaises(NotADirectoryError):
            snapshots.retention_preview(self.cfg)
        self.assertEqual("occupied", self.dest.read_text())

    def test_access_denied_reports_error_without_sensitive_details(self):
        with patch(
            "ai_memory_hub.cli.snapshot_dir",
            side_effect=PermissionError("private path"),
        ):
            for flags in (["--json"], []):
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(
                        main(["--config", str(self.config), "status", *flags]), 1
                    )
                self.assertIn("PermissionError", out.getvalue())
                self.assertNotIn("private path", out.getvalue())

    def test_missing_previously_used_directory_is_reported(self):
        snapshots.make_snapshot(self.cfg)
        self.dest.rename(self.vault / "saved")
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(
                main(["--config", str(self.config), "status", "--json"]), 1
            )
        self.assertEqual(
            "FileNotFoundError",
            json.loads(out.getvalue())["portable_dir_error"]["kind"],
        )
        self.assertFalse(self.dest.exists())
