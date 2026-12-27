import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import sync_engine as engine
from ai_memory_hub.ledger import digest, seal
from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig


class Events(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.out = self.root / "archive"
        self.meta = self.out / ".ai-memory-hub"
        self.cfg = HubConfig(
            self.out,
            WatchConfig(),
            True,
            500,
            (),
            (),
            {},
            (SourceSpec("one", "tool", "Tool", "directory", self.source),),
        )
        for name in ("a", "b", "c", "survivor"):
            (self.source / (name + ".md")).write_bytes(name.encode())
        engine.run_sync(self.cfg)

    def state(self):
        return json.loads((self.meta / "manifest.json").read_bytes())

    def lose_three(self):
        for name in ("a", "b", "c"):
            (self.source / (name + ".md")).unlink()
        engine.run_sync(self.cfg)
        engine.run_sync(self.cfg)
        return engine.pending_review(self.cfg)

    def unchanged_catalog(self, event):
        before = (self.meta / "manifest.json").read_bytes()
        with self.assertRaises(ValueError):
            engine.run_sync(self.cfg, confirm_event=event)
        self.assertEqual(before, (self.meta / "manifest.json").read_bytes())
        self.assertEqual(
            0, sum(v["event"] == "archived" for v in self.state()["versions"])
        )

    def test_review_read_only_and_confirmation_preserves_history(self):
        review = self.lose_three()
        self.assertEqual(review["count"], 3)
        self.assertTrue(review["event_id"])
        before = {
            p.relative_to(self.out): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.out.rglob("*")
            if p.is_file()
        }
        self.assertEqual(review, engine.pending_review(self.cfg))
        after = {
            p.relative_to(self.out): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.out.rglob("*")
            if p.is_file()
        }
        self.assertEqual(before, after)
        originals = {row["raw_sha256"] for row in self.state()["entries"]}
        result = engine.run_sync(self.cfg, confirm_event=review["event_id"])
        self.assertEqual(result.archived, 3)
        self.assertEqual(result.total_active, 1)
        self.assertFalse(result.errors)
        current = self.state()
        self.assertEqual(current["pending"], {})
        self.assertEqual(current["reviewed_events"][-1]["event_id"], review["event_id"])
        for sha in originals:
            self.assertEqual(
                sha, digest((self.meta / "objects" / sha[:2] / sha).read_bytes())
            )
        versions = current["versions"]
        with self.assertRaises(ValueError):
            engine.run_sync(self.cfg, confirm_event=review["event_id"])
        self.assertEqual(versions, self.state()["versions"])
        (self.source / "a.md").write_bytes(b"a")
        engine.run_sync(self.cfg)
        self.assertEqual("reappeared", self.state()["versions"][-1]["event"])

    def test_reappearance_invalidates_review(self):
        review = self.lose_three()
        (self.source / "a.md").write_bytes(b"a")
        self.unchanged_catalog(review["event_id"])

    def test_partial_return_does_not_clear_protection(self):
        self.lose_three()
        (self.source / "a.md").write_bytes(b"a")
        for _ in range(3):
            report = engine.run_sync(self.cfg)
            self.assertEqual(0, report.archived)
            self.assertIn("one:bulk-retained", report.errors)
        self.assertEqual(2, engine.pending_review(self.cfg)["count"])

    def test_new_missing_file_invalidates_review(self):
        review = self.lose_three()
        (self.source / "survivor.md").unlink()
        self.unchanged_catalog(review["event_id"])

    def test_same_stat_content_change_invalidates_review(self):
        review = self.lose_three()
        survivor = self.source / "survivor.md"
        before = survivor.stat()
        survivor.write_bytes(b"SURVIVOR")
        os.utime(survivor, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.unchanged_catalog(review["event_id"])

    def test_configuration_change_invalidates_review(self):
        review = self.lose_three()
        self.cfg = replace(self.cfg, global_exclude_globs=("*.tmp",))
        self.unchanged_catalog(review["event_id"])

    def test_read_error_invalidates_review(self):
        review = self.lose_three()
        with patch.object(engine, "_read", side_effect=PermissionError("blocked")):
            self.unchanged_catalog(review["event_id"])

    def test_pending_original_damage_blocks_confirmation(self):
        review = self.lose_three()
        sha = review["items"][0]["raw_sha256"]
        (self.meta / "objects" / sha[:2] / sha).write_bytes(b"corrupt")
        self.unchanged_catalog(review["event_id"])

    def test_confirmation_rechecks_before_publish(self):
        review = self.lose_three()
        original_views = engine.views

        def changed_after_read(data, docs):
            (self.source / "a.md").write_bytes(b"returned")
            return original_views(data, docs)

        with patch.object(engine, "views", side_effect=changed_after_read):
            self.unchanged_catalog(review["event_id"])

    def test_mtime_only_preserves_versions_and_rendering(self):
        before = self.state()
        docs = {
            name: ((self.out / name).read_bytes(), (self.out / name).stat().st_mtime_ns)
            for name in before["files"]
        }
        source = self.source / "survivor.md"
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000_000))
        report = engine.run_sync(self.cfg)
        after = self.state()
        self.assertEqual(report.updated, 0)
        self.assertEqual(before["versions"], after["versions"])
        self.assertEqual(before["entries"], after["entries"])
        self.assertEqual(
            after["observations"][os.path.normcase(str(source))]["mtime_ns"],
            source.stat().st_mtime_ns,
        )
        for name, saved in docs.items():
            self.assertEqual(
                saved,
                ((self.out / name).read_bytes(), (self.out / name).stat().st_mtime_ns),
            )
        source.write_bytes(b"SURVIVOR")
        self.assertEqual(engine.run_sync(self.cfg).updated, 1)
        source.write_bytes(b"survivor")
        self.assertEqual(engine.run_sync(self.cfg).updated, 1)

    def test_pending_review_refuses_mirror_conflict_without_repair(self):
        self.lose_three()
        original = self.state()
        altered = dict(original, updated_at="2001-01-01T00:00:00+00:00")
        raw = seal(altered)
        (self.meta / "manifest.mirror.json").write_bytes(raw)
        with self.assertRaises(ValueError):
            engine.pending_review(self.cfg)
        self.assertEqual(raw, (self.meta / "manifest.mirror.json").read_bytes())

    def test_unrelated_addition_is_saved_while_pending(self):
        self.lose_three()
        (self.source / "new.md").write_bytes(b"new")
        report = engine.run_sync(self.cfg)
        self.assertEqual(report.added, 1)
        self.assertEqual(report.total_active, 5)
        self.assertEqual(len(self.state()["pending"]), 3)

    def test_changed_during_read_is_retained(self):
        original = engine._read
        before = self.state()["versions"]

        def unstable(item, spec):
            if item.source_path.name == "survivor.md":
                item.source_path.write_bytes(b"changed after discovery")
            return original(item, spec)

        with patch.object(engine, "_read", side_effect=unstable):
            report = engine.run_sync(self.cfg)
        self.assertTrue(report.errors)
        self.assertEqual(before, self.state()["versions"])
        self.assertEqual(engine.run_sync(self.cfg).updated, 1)

    def test_bulk_confirm_replays_transaction_once(self):
        review = self.lose_three()
        with patch.object(engine, "publish", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                engine.run_sync(self.cfg, confirm_event=review["event_id"])
        self.assertTrue((self.meta / "transaction.json").exists())
        with self.assertRaises(ValueError):
            engine.pending_review(self.cfg)
        engine.run_sync(self.cfg)
        state = self.state()
        self.assertEqual(len(state["entries"]), 1)
        self.assertEqual(sum(v["event"] == "archived" for v in state["versions"]), 3)
        self.assertEqual(len(state["reviewed_events"]), 1)
        self.assertFalse((self.meta / "transaction.json").exists())
        for version in state["versions"]:
            if version["event"] == "archived":
                self.assertTrue((self.out / version["archive_rel_path"]).is_file())

    def test_confirmation_without_deleted_reading_copy_keeps_originals(self):
        self.cfg = replace(self.cfg, archive_deleted=False)
        review = self.lose_three()
        engine.run_sync(self.cfg, confirm_event=review["event_id"])
        for version in self.state()["versions"]:
            sha = version["raw_sha256"]
            self.assertEqual(
                sha, digest((self.meta / "objects" / sha[:2] / sha).read_bytes())
            )
        self.assertEqual(len(self.state()["versions"]), 7)

    def test_global_threshold_across_sources_preserves_all_then_confirms(self):
        sources = []
        lost = []
        for n in range(5):
            folder = self.root / f"extra{n}"
            folder.mkdir()
            sources.append(SourceSpec(str(n), "other", "Other", "directory", folder))
            for number in range(2):
                path = folder / f"{number}.md"
                path.write_bytes(b"shared content")
                lost.append(path)
        self.cfg = replace(self.cfg, sources=(*self.cfg.sources, *sources))
        engine.run_sync(self.cfg)
        for path in lost:
            path.unlink()
        report = engine.run_sync(self.cfg)
        self.assertEqual(report.archived, 0)
        self.assertEqual(report.total_active, 14)
        review = engine.pending_review(self.cfg)
        self.assertEqual(review["count"], 10)
        self.assertEqual(
            engine.run_sync(self.cfg, confirm_event=review["event_id"]).archived, 10
        )

    def test_offline_root_cannot_be_confirmed(self):
        review = self.lose_three()
        self.source.rename(self.root / "offline")
        self.unchanged_catalog(review["event_id"])

    def test_bad_confirmation_without_new_catalog_does_not_initialize(self):
        cfg = replace(self.cfg, output_dir=self.root / "uninitialized")
        with self.assertRaises(FileNotFoundError):
            engine.pending_review(cfg)
        self.assertFalse(cfg.output_dir.exists())


if __name__ == "__main__":
    unittest.main()
