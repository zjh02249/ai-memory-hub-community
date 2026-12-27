import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub.cli import main
from ai_memory_hub.config import load_config
from ai_memory_hub.portable import create_portable
from ai_memory_hub.portable_verify import file_hash
from ai_memory_hub.snapshots import make_snapshot
from ai_memory_hub.sync_engine import run_sync
from ai_memory_hub.transfer import transfer


class ToolsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = root = Path(tmp.name)
        src = root / "notes"
        src.mkdir()
        self.note = src / "a.md"
        self.note.write_text("# example\n\nsecret body", encoding="utf-8")
        self.policy = root / "policy.json"
        self.output = root / "other"
        self.output.mkdir()
        self.config = root / "settings.json"
        self.config.write_text(
            json.dumps(
                {
                    "output_dir": str(root / "vault"),
                    "sources": [{"id": "mine", "tool": "a", "root": str(src)}],
                }
            )
        )
        self.cfg = load_config(self.config)
        run_sync(self.cfg)
        self.snaps = root / "snaps"
        self.snaps.mkdir()
        storage = patch("ai_memory_hub.snapshots.private_snapshot_dir", return_value=self.snaps)
        storage.start()
        self.addCleanup(storage.stop)
        self.path = self.snaps / make_snapshot(self.cfg)["name"]
        self.allow = {
            "destination": str(self.output),
            "sha256": file_hash(self.path),
            "scope": "personal",
            "source_scopes": {"mine": "personal"},
            "allow_full_plaintext": True,
        }
        self.policy.write_text(json.dumps(self.allow))

    def test_guarded_archive_roundtrip_tracks_reappearance(self):
        from dataclasses import replace

        from ai_memory_hub.audit import audit_archive
        from ai_memory_hub.portable import restore_portable
        from ai_memory_hub.sync_engine import pending_review

        src = self.note.parent
        for i in range(26):
            (src / f"{i}.md").write_text(str(i))
        run_sync(self.cfg)
        for i in range(26):
            (src / f"{i}.md").unlink()
        run_sync(self.cfg)
        batch = pending_review(self.cfg)
        self.assertEqual(batch["count"], 26)
        saved = make_snapshot(self.cfg)
        with (
            patch("ai_memory_hub.backup._private_root", return_value=self.snaps),
            patch(
                "ai_memory_hub.backup._restore_directory",
                return_value=self.base / "restored",
            ),
        ):
            restored = restore_portable(self.snaps / saved["name"], self.cfg)
        isolated = replace(self.cfg, output_dir=restored)
        audit = audit_archive(isolated)
        self.assertTrue(audit["ok"], audit)
        self.assertEqual(audit["pending"], 26)
        self.assertEqual(
            run_sync(
                isolated, confirm_event=pending_review(isolated)["event_id"]
            ).archived,
            26,
        )
        self.assertEqual(audit_archive(isolated)["objects"], 27)
        self.assertEqual(audit_archive(self.cfg)["pending"], 26)
        self.assertEqual(make_snapshot(isolated)["pending"], 0)

    def test_copy_explicit_with_preview(self):
        result = transfer(self.cfg, self.path, self.policy)
        self.assertFalse(result["copied"])
        self.assertFalse(list(self.output.iterdir()))
        result = transfer(self.cfg, self.path, self.policy, apply=True)
        self.assertTrue(result["copied"])
        self.assertEqual(file_hash(self.output / self.path.name), self.allow["sha256"])
        with self.assertRaises(FileExistsError):
            transfer(self.cfg, self.path, self.policy, apply=True)

    def test_replaced_package_cannot_leak_to_destination(self):
        import shutil

        copy = shutil.copyfileobj

        def raced(source, out, *args, **kw):
            # Switch the input just before the approved bytes are frozen.
            if hasattr(source, "name") and source.name == str(self.path):
                out.write(b"other")
            else:
                copy(source, out, *args, **kw)

        with patch("ai_memory_hub.transfer.shutil.copyfileobj", side_effect=raced):
            with self.assertRaises(ValueError):
                transfer(self.cfg, self.path, self.policy, apply=True)
        self.assertFalse(list(self.output.iterdir()))

    def test_fail_closed(self):
        for changes in (
            {"sha256": "0" * 64},
            {"source_scopes": {}},
            {"source_scopes": {"mine": "company"}},
            {"scope": "unknown"},
            {"allow_full_plaintext": False},
            {"destination": str(self.cfg.output_dir)},
            {"destination": str(self.note.parent)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.policy.write_text(json.dumps({**self.allow, **changes}))
                transfer(self.cfg, self.path, self.policy, apply=True)
        self.assertFalse(list(self.output.iterdir()))

    def test_mtime_does_not_create_another_snapshot(self):
        os.utime(self.note, (10000000, 10000000))
        run_sync(self.cfg)
        self.assertFalse(make_snapshot(self.cfg)["created"])
        Path(str(self.path) + ".sha256").unlink()
        self.assertTrue(make_snapshot(self.cfg)["created"])

    def test_transfer_never_writes_to_a_git_worktree(self):
        root = self.base / "checkout"
        target = root / "out"
        target.mkdir(parents=True)
        (root / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        self.policy.write_text(json.dumps({**self.allow, "destination": str(target)}))
        for apply in (False, True):
            with self.assertRaisesRegex(ValueError, "unsafe private"):
                transfer(self.cfg, self.path, self.policy, apply=apply)
        with self.assertRaisesRegex(ValueError, "Unsafe backup destination"):
            create_portable(self.cfg, target)
        self.assertEqual(list(target.iterdir()), [])

    def test_restore_explicit_offline_only(self):
        from contextlib import redirect_stderr

        missing = self.base / "absent.json"
        args = ["--config", str(missing), "restore-snapshot", str(self.path)]
        with (
            patch(
                "ai_memory_hub.cli.restore_portable", return_value=self.base
            ) as restore,
            redirect_stderr(StringIO()) as err,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(main(args), 1)
            restore.assert_not_called()
            self.assertEqual(main([*args, "--offline"]), 0)
            self.assertIn("离线", err.getvalue())
            restore.assert_called_once()

    def test_legacy_restore_reports_offline_fallback_without_the_private_path(self):
        from contextlib import redirect_stderr

        missing = self.base / "my-private-settings.json"
        args = ["--config", str(missing), "restore", str(self.path)]
        with (
            patch("ai_memory_hub.cli.restore_backup", return_value=self.base) as restore,
            redirect_stderr(StringIO()) as err,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(main(args), 1)
            restore.assert_not_called()
            err.truncate(0)
            err.seek(0)
            self.assertEqual(main([*args, "--offline"]), 0)
            restore.assert_called_once()
            self.assertIn("离线恢复", err.getvalue())
            self.assertIn("保护范围", err.getvalue())
            self.assertNotIn(str(missing), err.getvalue())

    def test_bad_config_or_denied_access_never_silently_downgrades(self):
        from contextlib import redirect_stderr

        args = ["restore-snapshot", str(self.path)]
        for failure in (ValueError("malformed"), PermissionError("denied")):
            with (
                patch("ai_memory_hub.cli.load_config", side_effect=failure) as load,
                patch("ai_memory_hub.cli.restore_portable") as restore,
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(main(args), 1)
                load.assert_called_once()
                restore.assert_not_called()

    def test_status_includes_manual_snapshot(self):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(
                main(["--config", str(self.config), "status", "--json"]), 0
            )
        data = json.loads(out.getvalue())
        self.assertFalse(data["portable_enabled"])
        self.assertEqual(data["portable_last_verified"]["name"], self.path.name)

    def test_cli(self):
        for cmd in (
            ["pending"],
            ["audit"],
            ["search", "example"],
            ["snapshot"],
            ["snapshot-list"],
            ["verify-snapshot", str(self.path)],
            ["copy-snapshot", str(self.path), "--policy", str(self.policy)],
        ):
            out = StringIO()
            with self.subTest(cmd=cmd), redirect_stdout(out):
                self.assertEqual(main(["--config", str(self.config), *cmd]), 0)
                self.assertTrue(json.loads(out.getvalue()))
                self.assertNotIn("secret body", out.getvalue())
