from __future__ import annotations

import json
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub import snapshots
from ai_memory_hub.models import HubConfig, SourceSpec, SyncReport, WatchConfig
from ai_memory_hub.sync_engine import run_sync
from ai_memory_hub.watcher import run_watcher


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        source = self.base / "notes"
        source.mkdir()
        self.note = source / "abc.md"
        self.note.write_text("a", encoding="utf-8")
        self.cfg = HubConfig(
            self.base / "library",
            WatchConfig(),
            True,
            0,
            (),
            (),
            {},
            (SourceSpec("test", "codex", "Codex", "directory", source),),
        )
        run_sync(self.cfg)
        self.folder = self.base / "copies"
        self.folder.mkdir()
        private = patch.object(snapshots, "private_snapshot_dir", return_value=self.folder)
        private.start()
        self.addCleanup(private.stop)

    def test_stable_archive_reuses_verified_copy_after_restart(self):
        first = snapshots.make_snapshot(self.cfg)
        self.assertTrue(first["created"])
        run_sync(self.cfg)
        again = snapshots.make_snapshot(self.cfg)
        self.assertFalse(again["created"])
        self.assertEqual(first["name"], again["name"])
        self.note.write_text("new", encoding="utf8")
        run_sync(self.cfg)
        newer = snapshots.make_snapshot(self.cfg)
        self.assertNotEqual(first["name"], newer["name"])
        self.assertTrue((self.folder / first["name"]).exists())
        (self.folder / newer["name"]).write_bytes(b"corrupt")
        recovery = snapshots.make_snapshot(self.cfg)
        self.assertTrue(recovery["created"])
        self.assertEqual(
            "damaged_previous_snapshot", recovery["last_warning"]["reason"]
        )
        result = snapshots.retention_preview(self.cfg)
        self.assertEqual(1, len(result["invalid"]))
        self.assertEqual([], result["candidates"])

    def test_malformed_index_keeps_warning(self):
        first = snapshots.make_snapshot(self.cfg)
        bad = [
            {"name": "../invalid.amh.zip"},
            {**first, "snapshot_id": "not-an-id"},
            {**first, "fingerprint": "invalid"},
            {**first, "name": "archive-" + "0" * 32 + ".amh.zip"},
        ]
        for row in bad:
            with self.subTest(name=row["name"]):
                (self.folder / "latest.json").write_text(
                    json.dumps(row), encoding="utf-8"
                )
                self.assertEqual(
                    snapshots.latest(self.cfg)["last_warning"]["reason"],
                    "invalid_index",
                )
                self.assertEqual(
                    snapshots.make_snapshot(self.cfg)["last_warning"]["reason"],
                    "invalid_index",
                )
        self.assertTrue((self.folder / first["name"]).exists())

    def test_bad_index_and_changed_archive_are_not_silent(self):
        first = snapshots.make_snapshot(self.cfg)
        (self.folder / first["name"]).write_bytes(b"bad")
        self.note.write_text("second")
        run_sync(self.cfg)
        repaired = snapshots.make_snapshot(self.cfg)
        self.assertEqual(
            repaired["last_warning"]["reason"], "damaged_previous_snapshot"
        )
        (self.folder / "latest.json").write_bytes(b"junk")
        self.assertEqual(
            snapshots.make_snapshot(self.cfg)["last_warning"]["reason"],
            "unreadable_index",
        )

    def test_failed_write_preserves_last_success_and_skips_incomplete(self):
        first = snapshots.make_snapshot(self.cfg)
        with patch(
            "ai_memory_hub.snapshots.create_portable",
            side_effect=OSError("unsafe text"),
        ):
            with self.assertRaises(OSError):
                snapshots.make_snapshot(self.cfg, force=True)
        self.assertTrue((self.folder / first["name"]).exists())
        self.assertEqual(snapshots.latest(self.cfg)["name"], first["name"])
        (self.folder / "other.dpapi").touch()
        (self.folder / "test.amh.zip.incomplete").touch()
        self.assertEqual(1, snapshots.retention_preview(self.cfg)["verified"])

    def test_retention_preserves_newest_and_calendar_points(self):
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        points = [(str(d), now - timedelta(days=d)) for d in range(200)]
        keep = snapshots.keep_names(points)
        self.assertTrue(set(map(str, range(7))) <= keep)
        self.assertTrue(keep & {str(d) for d in range(26, 57)})
        self.assertLessEqual(len(keep), 17)
        self.assertNotIn("199", keep)
        self.assertEqual(set(), snapshots.keep_names([]))

    def test_protection_does_not_trigger_retry_loop_or_skip_daily_check(self):
        report = SyncReport("", "", 0, 1, 0, 0, 0, 1, ("test:bulk-retained",), (), "")
        calls = []
        stop = threading.Event()
        t = [100.0]

        def tick(_):
            t[0] += 1.0
            if t[0] > 171:
                stop.set()

        def sync(*_, **opts):
            calls.append((t[0], opts["full_check"]))
            return report

        with (
            patch.object(stop, "wait", side_effect=tick),
            patch("ai_memory_hub.watcher.time.monotonic", side_effect=lambda: t[0]),
            patch(
                "ai_memory_hub.watcher.snapshot_signature",
                side_effect=lambda cfg: {"test": (int(t[0] > 115), 1)},
            ),
            patch("ai_memory_hub.watcher.run_sync", side_effect=sync),
        ):
            run_watcher(self.cfg, stop_event=stop, quiet=True)
        self.assertEqual([True, False], [v for _, v in calls])
        self.assertLess(calls[1][0], 125)
        health = json.loads(
            (self.cfg.output_dir / ".ai-memory-hub/watcher-health.json").read_bytes()
        )
        self.assertEqual(health["pending_review"], True)
        self.assertEqual(health["incidents"], 1)

    def test_snapshot_error_isolated_and_retried_with_no_source_change(self):
        stop = threading.Event()
        t = [10.0]

        def tick(_):
            t[0] += 10.0
            if t[0] > 150:
                stop.set()

        cfg = replace(
            self.cfg,
            watch=replace(
                self.cfg.watch, portable_snapshots=True, reconcile_interval_seconds=7200
            ),
        )
        with (
            patch.object(stop, "wait", side_effect=tick),
            patch("ai_memory_hub.watcher.time.monotonic", side_effect=lambda: t[0]),
            patch(
                "ai_memory_hub.watcher.make_snapshot",
                side_effect=[
                    OSError("private"),
                    {"name": "new", "verified_at": "now", "fingerprint": "ok"},
                ],
            ) as backup,
        ):
            run_watcher(cfg, stop_event=stop, quiet=True)
        self.assertEqual(backup.call_count, 2)
        state = (cfg.output_dir / ".ai-memory-hub/watcher-health.json").read_text(
            "utf8"
        )
        self.assertNotIn("private", state)
        self.assertEqual(json.loads(state)["snapshot"]["name"], "new")
