import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig
from ai_memory_hub.sync_engine import run_sync


class Reliability(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.out = root / "vault"
        self.meta = self.out / ".ai-memory-hub"
        self.manifest = self.meta / "manifest.json"
        sources = tuple(
            SourceSpec(n, "shared", "Shared", "directory", root / n) for n in "ab"
        )
        self.config = HubConfig(self.out, WatchConfig(), True, 500, (), (), {}, sources)
        self.a, self.b = [s.root / "same.md" for s in sources]
        for file in (self.a, self.b):
            file.parent.mkdir()
            file.write_bytes(file.parent.name.encode() * 50)
        run_sync(self.config)

    def state(self):
        return json.loads(self.manifest.read_bytes())

    def test_same_name_survivor(self):
        survivor = next(
            x["dest_rel_path"] for x in self.state()["entries"] if x["source_id"] == "b"
        )
        self.a.unlink()
        run_sync(self.config)
        run_sync(self.config)
        row = json.loads((self.out / "exports/memories.jsonl").read_bytes())
        self.assertEqual(row["content"].strip(), "b" * 50)
        self.assertEqual(row["archive_path"], survivor)

    def test_offline(self):
        self.a.parent.rename(self.a.parent.with_name("offline"))
        for _ in range(3):
            self.assertEqual(run_sync(self.config).total_active, 2)

    def test_manifest_loss(self):
        self.a.unlink()
        self.manifest.write_bytes(b"{")
        try:
            report = run_sync(self.config)
        except ValueError:
            self.assertEqual(self.manifest.read_bytes(), b"{")
        else:
            self.assertEqual(report.total_active, 2)
            self.assertTrue(any((self.meta / "quarantine").rglob("*")))

    def test_versions_and_reappearance(self):
        before = self.a.read_bytes()
        after = b"\xef\xbb\xbf---\r\ncustom: private\r\n---\r\nbody"
        self.a.write_bytes(after)
        run_sync(self.config)
        self.a.unlink()
        run_sync(self.config)
        run_sync(self.config)
        self.a.write_bytes(before)
        run_sync(self.config)
        versions = [v for v in self.state()["versions"] if v["source_id"] == "a"]
        self.assertEqual(
            [v["event"] for v in versions],
            ["added", "updated", "archived", "reappeared"],
        )
        for raw in (before, after):
            h = hashlib.sha256(raw).hexdigest()
            self.assertEqual((self.meta / "objects" / h[:2] / h).read_bytes(), raw)

    def test_full_check_repairs_and_quarantines(self):
        e = self.state()["entries"][0]
        sha = e["raw_sha256"]
        doc = self.out / e["dest_rel_path"]
        obj = self.meta / "objects" / sha[:2] / sha
        original = obj.read_bytes()
        export = self.out / "exports/memories.jsonl"
        export.unlink()
        obj.write_bytes(b"bad")
        doc.write_bytes(b"broken")
        r = run_sync(self.config, full_check=True)
        self.assertFalse(r.errors)
        self.assertEqual(obj.read_bytes(), original)
        self.assertEqual(
            hashlib.sha256(doc.read_bytes()).hexdigest(), e["render_sha256"]
        )
        self.assertEqual(len(export.read_bytes().splitlines()), 2)
        self.assertEqual(
            {f.read_bytes() for f in (self.meta / "quarantine").glob("*.bin")},
            {b"bad", b"broken"},
        )

    def test_unrecoverable_history_warns(self):
        old = self.state()["entries"][0]["raw_sha256"]
        self.a.write_bytes(b"new-a")
        self.b.write_bytes(b"new-b")
        run_sync(self.config)
        (self.meta / "objects" / old[:2] / old).write_bytes(b"broken")
        report = run_sync(self.config, full_check=True)
        self.assertTrue(any("unrecoverable" in e for e in report.errors))
        self.assertIn(old, [v["raw_sha256"] for v in self.state()["versions"]])

    def test_journal_recovers_update_even_after_source_changes_again(self):
        from unittest.mock import patch

        self.a.write_bytes(b"intermediate")
        with patch(
            "ai_memory_hub.sync_engine.publish", side_effect=OSError("interrupted")
        ):
            with self.assertRaises(OSError):
                run_sync(self.config)
        self.a.write_bytes(b"next")
        self.assertFalse(run_sync(self.config).errors)
        self.assertFalse((self.meta / "transaction.json").exists())
        self.assertIn(
            hashlib.sha256(b"intermediate").hexdigest(),
            [v["raw_sha256"] for v in self.state()["versions"]],
        )

    def test_simultaneous_lock_and_recovery(self):
        from ai_memory_hub.storage import sync_lock

        with sync_lock(self.meta):
            with self.assertRaises(TimeoutError):
                with sync_lock(self.meta, 0):
                    self.fail()
        with sync_lock(self.meta, 0):
            pass

    def test_manifest_both_corrupt_and_escape_fail_closed(self):
        from ai_memory_hub.ledger import seal

        state = self.state()
        state["entries"][0]["dest_rel_path"] = "by-tool/../../outside.md"
        for p in [self.manifest, self.meta / "manifest.mirror.json"]:
            p.write_bytes(seal(state))
        with self.assertRaises(ValueError):
            run_sync(self.config)
        self.assertFalse((self.out.parent / "outside.md").exists())
        self.assertEqual(self.state(), state)

    def test_bulk_loss_and_read_failure_preserve_entries(self):
        from unittest.mock import patch

        for i in range(4):
            (self.a.parent / f"{i}.md").write_bytes(b"other")
        run_sync(self.config)
        for i in range(4):
            (self.a.parent / f"{i}.md").unlink()
        for _ in range(3):
            r = run_sync(self.config)
            self.assertEqual(r.total_active, 6)
            self.assertTrue(r.errors)
        with patch(
            "ai_memory_hub.sync_engine._read", side_effect=PermissionError("private")
        ):
            r = run_sync(self.config)
            self.assertEqual(r.total_active, 6)
            self.assertNotIn("private", str(r.errors))

    def test_v1_deleted_copy_is_preserved(self):
        state = self.state()
        old = {k: state[k] for k in ("entries", "entry_count", "changelog_history")}
        old["schema_version"] = 1
        for e in old["entries"]:
            for k in ("encoding", "source_mtime_ns", "render_sha256"):
                e.pop(k)
        self.manifest.write_text(json.dumps(old), encoding="utf8")
        (self.meta / "manifest.mirror.json").unlink()
        gone = self.out / "_archive/deleted/previous/gone.md"
        gone.parent.mkdir(parents=True)
        gone.write_bytes(b"legacy-render")
        run_sync(self.config)
        gone.write_bytes(b"overwritten")
        run_sync(self.config, full_check=True)
        self.assertEqual(gone.read_bytes(), b"legacy-render")
        self.assertEqual(len(self.state()["versions"]), 3)

    def test_resume_deleted_copy_before_retiring_original(self):
        from unittest.mock import patch

        self.a.unlink()
        run_sync(self.config)
        with patch(
            "ai_memory_hub.sync_engine.publish", side_effect=OSError("interrupted")
        ):
            with self.assertRaises(OSError):
                run_sync(self.config)
        run_sync(self.config)
        latest = self.state()["versions"][-1]
        self.assertEqual(latest["event"], "archived")
        self.assertTrue((self.out / latest["archive_rel_path"]).is_file())
        self.assertFalse((self.out / latest["dest_rel_path"]).exists())

    def test_verify_backup_does_not_depend_on_live_config(self):
        import contextlib
        import io
        from unittest.mock import patch
        from ai_memory_hub.cli import main

        with patch(
            "ai_memory_hub.cli.verify_backup", return_value={"verified": "ok"}
        ) as verify:
            with (
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = main(
                    [
                        "--config",
                        str(self.meta / "absent.json"),
                        "verify-backup",
                        "test.dpapi",
                    ]
                )
            self.assertEqual(code, 0)
            verify.assert_called_once()

    def test_error_redaction_with_specific_advice(self):
        import contextlib
        import io
        from unittest.mock import patch
        from ai_memory_hub.cli import main

        with patch("ai_memory_hub.cli.load_config", return_value=self.config):
            for problem, expected in [
                ("Archive transaction is pending recovery", "事务"),
                ("private path", "备份"),
            ]:
                with patch(
                    "ai_memory_hub.cli.create_backup", side_effect=ValueError(problem)
                ):
                    with contextlib.redirect_stderr(io.StringIO()) as buf:
                        self.assertEqual(main(["backup"]), 1)
                    self.assertIn(expected, buf.getvalue())
                    self.assertNotIn(problem, buf.getvalue())

    def test_historical_links_survive_path_reuse(self):
        from dataclasses import replace

        original = next(
            e["dest_rel_path"] for e in self.state()["entries"] if e["source_id"] == "a"
        )
        self.a.unlink()
        run_sync(self.config)
        run_sync(self.config)
        target = self.state()["versions"][-1]["archive_rel_path"]
        folder = self.out.parent / "other"
        folder.mkdir()
        (folder / "same.md").write_bytes(b"unrelated")
        spec = replace(self.config.sources[0], id="c", root=folder)
        run_sync(replace(self.config, sources=(*self.config.sources, spec)))
        for name in ("CHANGELOG.md", "INDEX.md"):
            page = (self.out / name).read_text("utf8")
            self.assertEqual(page.count("](" + original + ")"), 1)
            self.assertEqual(page.count("](" + target + ")"), 2)

    def test_legacy_and_current_catalog_conflict_is_not_silently_overwritten(self):
        stale = self.manifest.read_bytes()
        self.a.write_bytes(b"new version")
        run_sync(self.config)
        mirror = self.meta / "manifest.mirror.json"
        current = mirror.read_bytes()
        self.manifest.write_bytes(stale)
        with self.assertRaises(ValueError):
            run_sync(self.config)
        self.assertEqual(current, mirror.read_bytes())

    def test_overlap_and_linked_archive(self):
        from dataclasses import replace

        with self.assertRaises(ValueError):
            run_sync(replace(self.config, output_dir=self.a.parent / "archive"))
        self.assertFalse((self.a.parent / "archive").exists())

    def test_backup_error_hints_are_distinct(self):
        import contextlib
        import io
        from unittest.mock import patch
        from ai_memory_hub.cli import main

        with patch("ai_memory_hub.cli.load_config", return_value=self.config):
            for exc, hint in [
                (PermissionError("private path"), "权限"),
                (ValueError("Historical original is missing or damaged"), "历史原件"),
            ]:
                with (
                    patch("ai_memory_hub.cli.create_backup", side_effect=exc),
                    contextlib.redirect_stderr(io.StringIO()) as buf,
                ):
                    self.assertEqual(main(["backup"]), 1)
                    self.assertIn(hint, buf.getvalue())
                    self.assertNotIn("private path", buf.getvalue())

    def test_v1_missing_at_migration_gets_recoverable_deleted_render(self):
        from dataclasses import replace
        from ai_memory_hub.models import SourceSpec

        single = SourceSpec("a", "shared", "Shared", "single_file", self.a)
        config = replace(self.config, sources=(single, self.config.sources[1]))
        state = self.state()
        old = {k: state[k] for k in ("entries", "entry_count", "changelog_history")}
        old["schema_version"] = 1
        for row in old["entries"]:
            for field in ("encoding", "source_mtime_ns", "render_sha256"):
                row.pop(field)
        self.manifest.write_text(json.dumps(old), encoding="utf8")
        (self.meta / "manifest.mirror.json").unlink()
        self.a.unlink()
        result = run_sync(config)
        self.assertEqual(result.archived, 1)
        deleted = self.out / result.changes[0].archive_rel_path
        saved = deleted.read_bytes()
        deleted.unlink()
        run_sync(config, full_check=True)
        self.assertEqual(deleted.read_bytes(), saved)
