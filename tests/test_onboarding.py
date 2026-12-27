"""Community first-run and privacy boundaries, with only synthetic files."""

import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub.cli import main
from ai_memory_hub.config import default_config_path, load_config, template_path


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        profile = patch.dict(
            os.environ, {"USERPROFILE": str(self.home), "HOME": str(self.home)}
        )
        profile.start()
        self.addCleanup(profile.stop)
        self.notes = self.home / "Example notes 示例"
        self.notes.mkdir()
        self.config = self.home / ".ai-memory-hub-community" / "config.json"
        self.archive = self.home / "AI-Memory-Archive"
        self.assertEqual(default_config_path(), self.config)

    def invoke(self, *args, code=0):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(list(args))
        self.assertEqual(result, code, stderr.getvalue())
        return stderr.getvalue() if code else stdout.getvalue()

    def test_catalog_has_no_filesystem_probe_or_active_defaults(self):
        template = json.loads(template_path().read_bytes())
        self.assertFalse(template["watch"]["portable_snapshots"])
        self.assertEqual(template["project_aliases"], {})
        self.assertTrue(all(s["enabled"] is False for s in template["sources"]))
        with patch("ai_memory_hub.cli.scan_sources") as scan:
            rows = json.loads(self.invoke("catalog", "--json"))
            scan.assert_not_called()
        self.assertEqual(len(rows), len({s["id"] for s in rows}))
        self.assertEqual(len(rows), 27)
        self.assertTrue(all(s["root"].startswith("~/") for s in rows))
        self.assertFalse(self.config.exists())
        self.assertFalse(self.archive.exists())

    def test_demo_never_reads_config_or_creates_user_data(self):
        with patch("ai_memory_hub.cli.load_config", side_effect=AssertionError):
            report = json.loads(self.invoke("demo", "--json"))
        self.assertEqual(
            report, {"entries": 1, "versions": 2, "objects": 2, "ok": True}
        )
        self.assertEqual(list(self.home.iterdir()), [self.notes])

    def test_missing_config_does_not_start_a_scan(self):
        with (
            patch("ai_memory_hub.cli.run_sync") as sync,
            patch("ai_memory_hub.cli.run_watcher") as watch,
        ):
            for command in ("sync", "check", "watch"):
                self.assertIn("init", self.invoke(command, code=1))
            sync.assert_not_called()
            watch.assert_not_called()
        self.assertFalse(self.archive.exists())

    def test_no_implicit_all_or_mistyped_selection(self):
        for args in (
            [],
            ["--source", "all"],
            ["--source", "not-a-template"],
            ["--source", "codex-global-agents"] * 2,
        ):
            self.invoke("init", *args, code=1)
            self.assertFalse(self.config.exists())
        self.assertFalse(self.archive.exists())

    def test_only_explicitly_selected_templates_are_written(self):
        self.invoke(
            "init", "--source", "codex-global-agents", "--source", "claude-global-rules"
        )
        cfg = load_config()
        self.assertEqual(
            [s.id for s in cfg.sources], ["codex-global-agents", "claude-global-rules"]
        )
        self.assertTrue(all(s.enabled for s in cfg.sources))
        self.assertEqual(cfg.output_dir, self.archive)
        self.assertFalse(self.archive.exists())

    def test_repeated_setup_does_not_overwrite(self):
        self.invoke("init-local-config", "--folder", str(self.notes))
        before = self.config.read_bytes()
        self.assertIn(
            "exists", self.invoke("init", "--source", "codex-global-agents", code=1)
        )
        self.assertEqual(self.config.read_bytes(), before)

    def test_safe_custom_paths_and_flags(self):
        custom = self.home / "settings" / "example.json"
        output = self.home / "new vault"
        self.invoke(
            "--config",
            str(custom),
            "--output",
            str(output),
            "init",
            "--folder",
            str(self.notes),
        )
        self.assertEqual(load_config(custom).output_dir, output)
        self.assertFalse(self.config.exists())
        self.assertFalse(output.exists())

    def test_refuses_nested_directories_and_nonempty_archive(self):
        nonempty = self.home / "occupied"
        nonempty.mkdir()
        existing = nonempty / "keep"
        existing.write_bytes(b"unchanged")
        for target in (
            self.home,
            self.notes,
            self.notes / "nested",
            nonempty,
            self.config.parent,
            Path("relative"),
        ):
            self.invoke(
                "init", "--folder", str(self.notes), "--output", str(target), code=1
            )
            self.assertFalse(self.config.exists())
        self.assertEqual(existing.read_bytes(), b"unchanged")

    def test_refuses_home_or_drive_wide_collection(self):
        for name in (self.home, self.home.parent.parent.anchor, self.home / "absent"):
            self.invoke("init", "--folder", str(name), code=1)
        self.assertFalse(self.config.exists())

    def test_rejects_git_metadata_file_and_directory(self):
        repo = self.home / "repo"
        repo.mkdir()
        marker = repo / ".git"
        output = repo / "nested" / "vault"
        for is_dir in (False, True):
            if is_dir:
                marker.mkdir()
            else:
                marker.write_bytes(b"gitdir: elsewhere")
            self.invoke(
                "init", "--folder", str(self.notes), "--output", str(output), code=1
            )
            self.invoke(
                "--config",
                str(repo / "test.json"),
                "init",
                "--folder",
                str(self.notes),
                code=1,
            )
            self.assertFalse(output.exists())
            self.assertFalse(self.config.exists())
            if not is_dir:
                marker.unlink()

    def test_override_cannot_put_data_in_a_working_tree(self):
        self.invoke("init", "--folder", str(self.notes))
        repo = self.home / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        output = repo / "nested" / "vault"
        self.invoke("--output", str(output), "sync", code=1)
        self.assertFalse(output.exists())

    def test_no_sources_and_string_false_are_rejected(self):
        self.invoke("init", "--folder", str(self.notes))
        data = json.loads(self.config.read_bytes())
        for flag in (False, "false", 0, None):
            data["sources"][0]["enabled"] = flag
            self.config.write_text(json.dumps(data), encoding="utf-8")
            for command in ("sync", "check", "watch"):
                with patch("ai_memory_hub.cli.run_watcher") as watch:
                    self.invoke(command, code=1)
                    watch.assert_not_called()
            self.assertFalse(self.archive.exists())

    def test_config_cannot_redirect_archive_or_private_state_into_a_checkout(self):
        self.invoke("init", "--folder", str(self.notes))
        repo = self.home / "checkout"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        output = repo / "subdir" / "data"
        clean = json.loads(self.config.read_bytes())
        for key in ("output_dir", "private_data_dir"):
            self.config.write_text(
                json.dumps({**clean, key: str(output)}), encoding="utf-8"
            )
            self.invoke("sync", code=1)
            self.assertFalse(output.exists())

    def test_preview_and_sync_only_read_selected_notes(self):
        sample = b"# Local example\n\nKeep this unchanged.\n"
        (self.notes / "keep.md").write_bytes(sample)
        (self.notes / "ignore.jsonl").write_bytes(b"{}")
        (self.notes / "passwords.md").write_bytes(b"not for collection")
        (self.notes / ".ssh").mkdir()
        (self.notes / ".ssh" / "private.md").write_bytes(b"not for collection")
        self.invoke("init", "--folder", str(self.notes), "--output", str(self.archive))
        preview = json.loads(self.invoke("sources", "--json"))
        self.assertEqual(preview["total_files"], 1)
        self.assertFalse(self.archive.exists())
        self.invoke("sync", "--json")
        self.assertTrue((self.archive / "INDEX.md").is_file())
        self.assertEqual((self.notes / "keep.md").read_bytes(), sample)
        result = json.loads(self.invoke("audit"))
        self.assertEqual(result["entries"], 1)
        self.assertTrue(result["ok"])
        coverage = json.loads(self.invoke("coverage"))
        self.assertTrue(coverage["ok"])
        self.assertEqual(coverage["configured_sources"], 1)
        self.assertEqual(coverage["discovered_files"], 1)
        self.assertFalse((self.archive / "backups").exists())

    def test_both_offline_restore_commands_reject_nested_git_private_storage(self):
        self.invoke("init", "--folder", str(self.notes))
        data = json.loads(self.config.read_bytes())
        repo = self.home / "checkout"
        dest = repo / "state"
        dest.mkdir(parents=True)
        (repo / ".git").mkdir()
        data["private_data_dir"] = str(dest)
        self.config.write_text(json.dumps(data), encoding="utf-8")
        for command, target in (("restore", "restore_backup"), ("restore-snapshot", "restore_portable")):
            with patch("ai_memory_hub.cli." + target) as restore:
                self.invoke(command, str(self.home / "fixture.bin"), "--offline", code=1)
                restore.assert_not_called()
        self.assertFalse(list(dest.iterdir()))
        if os.name == "nt":
            from ai_memory_hub.backup import _private_root

            with self.assertRaisesRegex(ValueError, "unsafe private"):
                _private_root(load_config())


if __name__ == "__main__":
    unittest.main()
