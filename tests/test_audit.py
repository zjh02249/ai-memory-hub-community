import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub.audit import audit_archive, coverage, search
from ai_memory_hub.ledger import seal
from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig
from ai_memory_hub.sync_engine import run_sync


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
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
            (SourceSpec("sample", "sample", "Sample", "directory", self.source),),
        )
        for i in range(3):
            (self.source / f"{i}.md").write_text(
                f"# 中文记忆 {i}\n\nprivate-body-{i}", encoding="utf-8"
            )
        run_sync(self.cfg)

    def state(self):
        return json.loads((self.meta / "manifest.json").read_bytes())

    def snapshot(self):
        return {
            str(p): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def test_clean_and_all_operations_leave_files_unchanged(self):
        before = self.snapshot()
        report = audit_archive(self.cfg)
        self.assertTrue(report["ok"], report)
        self.assertEqual(
            (report["entries"], report["versions"], report["objects"]), (3, 3, 3)
        )
        self.assertEqual(coverage(self.cfg)["sources"][0]["unarchived"], 0)
        matches = search(self.cfg, "中文", 2)
        self.assertEqual(len(matches), 2)
        self.assertNotIn("private-body", json.dumps(matches))
        self.assertNotIn("summary", matches[0])
        self.assertEqual(before, self.snapshot())

    def test_pending_missing_is_not_archive_damage(self):
        for p in self.source.glob("*.md"):
            p.unlink()
        run_sync(self.cfg)
        report = audit_archive(self.cfg)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["pending"], 3)
        row = coverage(self.cfg)["sources"][0]
        self.assertEqual((row["retained_missing"], row["pending"]), (3, 3))

    def test_missing_object_and_corrupt_mirror_do_not_repair(self):
        sha = self.state()["entries"][0]["raw_sha256"]
        (self.meta / "objects" / sha[:2] / sha).unlink()
        before = self.snapshot()
        self.assertIn("object_missing_or_damaged", audit_archive(self.cfg)["errors"])
        self.assertEqual(before, self.snapshot())
        (self.meta / "manifest.mirror.json").write_bytes(b"broken")
        self.assertIn("catalog_mirror_mismatch", audit_archive(self.cfg)["errors"])
        self.assertEqual((self.meta / "manifest.mirror.json").read_bytes(), b"broken")

    def test_export_and_navigation_semantics_survive_resealed_manifest(self):
        state = self.state()
        export = self.out / "exports/memories.jsonl"
        export.write_bytes(export.read_bytes().splitlines()[0] + b"\n")
        from ai_memory_hub.ledger import digest

        state["files"]["exports/memories.jsonl"] = digest(export.read_bytes())
        data = seal(state)
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(data)
        self.assertIn("derived_content_mismatch", audit_archive(self.cfg)["errors"])

    def test_transaction_is_explicit_and_read_only(self):
        (self.meta / "transaction.json").write_bytes(b"pending")
        before = self.snapshot()
        report = audit_archive(self.cfg)
        self.assertEqual(report["state"], "transaction_pending")
        self.assertFalse(report["ok"])
        self.assertEqual(before, self.snapshot())

    def test_concurrent_change_is_indeterminate(self):
        from ai_memory_hub import audit

        original = audit._Reader.stable

        def changed(reader):
            self.assertTrue(original(reader))
            return False

        with patch.object(audit._Reader, "stable", changed):
            report = audit_archive(self.cfg)
        self.assertEqual(report["state"], "changed_during_audit")
        self.assertFalse(report["ok"])

    def test_coverage_detects_unarchived_changed_and_missing_sources(self):
        (self.source / "new.md").write_text("# new", encoding="utf-8")
        (self.source / "0.md").write_text("# changed", encoding="utf-8")
        report = coverage(self.cfg)
        row = report["sources"][0]
        self.assertEqual((row["unarchived"], row["content_changed"]), (1, 1))
        self.assertFalse(report["ok"])

    def test_unknown_archive_does_not_create_anything(self):
        from dataclasses import replace

        output = self.root / "new-archive"
        self.assertFalse(audit_archive(replace(self.cfg, output_dir=output))["ok"])
        self.assertFalse(output.exists())

    def test_search_rejects_limits_and_corrupt_catalog(self):
        with self.assertRaises(ValueError):
            search(self.cfg, "中文", 0)
        self.assertEqual(search(self.cfg, ""), [])
        (self.meta / "manifest.json").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            search(self.cfg, "中文")

    def test_read_error_has_no_sensitive_content(self):
        from ai_memory_hub import audit

        with patch.object(
            audit._Reader, "read", side_effect=PermissionError("private secret")
        ):
            report = audit_archive(self.cfg)
        self.assertFalse(report["ok"])
        self.assertNotIn("private secret", json.dumps(report))

    def test_archived_render_is_verified(self):
        (self.source / "0.md").unlink()
        run_sync(self.cfg)
        run_sync(self.cfg)
        archived = next(v for v in self.state()["versions"] if v["event"] == "archived")
        self.assertTrue(audit_archive(self.cfg)["ok"])
        (self.out / archived["archive_rel_path"]).write_bytes(b"broken")
        self.assertIn(
            "generated_file_missing_or_damaged", audit_archive(self.cfg)["errors"]
        )

    def test_coverage_reports_default_override_without_paths(self):
        from dataclasses import replace

        changed_source = replace(self.cfg.sources[0], max_depth=2)
        defaults = replace(self.cfg, sources=(changed_source,))
        with patch("ai_memory_hub.audit.load_config", return_value=defaults):
            report = coverage(self.cfg)
        self.assertEqual(
            report["default_source_overrides"],
            [{"id": "sample", "changed_fields": ["max_depth"]}],
        )
        self.assertNotIn(str(self.source), json.dumps(report))

    def test_source_unreachable_and_default_absent_reported(self):
        from ai_memory_hub import audit

        with patch.object(
            audit,
            "scan_sources",
            return_value=([], [{"id": "sample", "status": "unreachable", "count": 0}]),
        ):
            with patch.object(audit, "load_config", side_effect=FileNotFoundError):
                report = coverage(self.cfg)
        self.assertFalse(report["ok"])
        self.assertIn("source_unreachable", report["errors"])
        self.assertIn("default_config_unavailable", report["errors"])

    def test_missing_navigation_target_is_reported(self):
        (self.out / "HEALTH.md").unlink()
        self.assertIn("navigation_missing_or_unsafe", audit_archive(self.cfg)["errors"])

    def test_unsafe_catalog_path_refused_without_reading_outside(self):
        state = self.state()
        state["files"]["../outside.md"] = "0" * 64
        raw = seal(state)
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(raw)
        before = self.snapshot()
        report = audit_archive(self.cfg)
        self.assertIn("catalog_invalid", report["errors"])
        self.assertEqual(before, self.snapshot())

    def test_reader_detects_file_change_after_read(self):
        from ai_memory_hub.audit import _Reader

        reader = _Reader()
        path = self.source / "0.md"
        reader.read(path)
        path.write_bytes(b"changed-length")
        self.assertFalse(reader.stable())

    def test_catalog_version_relation_checked(self):
        state = self.state()
        state["versions"].pop()
        raw = seal(state)
        for name in ("manifest.json", "manifest.mirror.json"):
            (self.meta / name).write_bytes(raw)
        self.assertIn("current_version_missing", audit_archive(self.cfg)["errors"])


if __name__ == "__main__":
    unittest.main()
