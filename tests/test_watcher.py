from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from ai_memory_hub.models import HubConfig, SourceSpec, SyncReport, WatchConfig
from ai_memory_hub.watcher import run_watcher


class TestWatcher(unittest.TestCase):
    def test_watcher_auto_syncs_new_and_updated_memories(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_dir = root / "mem"
            src_dir.mkdir()
            (src_dir / "first.md").write_text("# First\n\nInitial note.\n", encoding="utf-8")

            cfg = HubConfig(
                output_dir=root / "vault",
                watch=WatchConfig(poll_interval_seconds=0.1, debounce_seconds=0.15),
                archive_deleted=True,
                max_changelog_entries=100,
                global_exclude_dirs=(".git",),
                global_exclude_globs=("*.tmp",),
                project_aliases={},
                sources=(
                    SourceSpec(
                        id="test-mem",
                        tool="codex",
                        tool_label="Codex",
                        adapter="directory",
                        root=src_dir,
                        category="memory",
                        scope="global",
                        include_exts=(".md",),
                    ),
                ),
            )

            reports: list[SyncReport] = []
            stop_event = threading.Event()
            sync_event = threading.Event()

            def _on_sync(rep: SyncReport) -> None:
                reports.append(rep)
                sync_event.set()

            thread = threading.Thread(
                target=run_watcher,
                kwargs={
                    "config": cfg,
                    "poll_interval": 0.1,
                    "debounce_seconds": 0.15,
                    "stop_event": stop_event,
                    "on_sync": _on_sync,
                    "quiet": True,
                },
                daemon=True,
            )
            thread.start()

            try:
                # Wait for startup sync
                self.assertTrue(sync_event.wait(timeout=5.0))
                self.assertEqual(reports[0].added, 1)

                # Add a second file and verify auto-sync triggers
                sync_event.clear()
                time.sleep(0.05)
                (src_dir / "second.md").write_text("# Second\n\nAuto detected.\n", encoding="utf-8")
                self.assertTrue(sync_event.wait(timeout=5.0))
                self.assertEqual(reports[-1].added, 1)
                self.assertEqual(reports[-1].total_active, 2)
                self.assertTrue((cfg.output_dir / "by-tool" / "codex" / "memories" / "second.md").exists())
            finally:
                stop_event.set()
                thread.join(timeout=5.0)
                self.assertFalse(thread.is_alive())

class TestWatcherScheduling(unittest.TestCase):
    def config(self, root, reconcile=0.2):
        return HubConfig(root / 'vault', WatchConfig(0.1, 0, reconcile), True, 100, (), (), {}, ())

    def report(self):
        return SyncReport('', '', 0, 0, 0, 0, 0, 0, (), (), '')

    def run_mocked(self, cfg, sync, snapshot=None, duration=0.65):
        from unittest.mock import patch
        event = threading.Event()
        failures = []
        def target():
            try:
                run_watcher(cfg, stop_event=event, quiet=True)
            except Exception as exc:
                failures.append(exc)
        with patch('ai_memory_hub.watcher.run_sync', side_effect=sync), patch('ai_memory_hub.watcher.snapshot_signature', side_effect=snapshot or (lambda _: {})):
            thread = threading.Thread(target=target)
            thread.start()
            time.sleep(duration)
            event.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])

    def test_periodic_reconcile_runs_without_signature_change(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def sync(*args, **kwargs):
                calls.append(kwargs.get('full_check', False))
                return self.report()
            self.run_mocked(self.config(Path(td)), sync)
            self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(calls[0])

    def test_startup_failure_retries_and_redacts_exception(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = []
            def sync(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise OSError('private source body must never appear')
                return self.report()
            self.run_mocked(self.config(root), sync, duration=1.5)
            self.assertGreaterEqual(len(calls), 2)
            self.assertNotIn('private source body', (root/'vault/.ai-memory-hub/watcher.log').read_text('utf8'))

    def test_change_during_sync_is_not_acknowledged(self):
        with tempfile.TemporaryDirectory() as td:
            state = [0]
            calls = []
            def sync(*args, **kwargs):
                calls.append(1)
                state[0] = 1
                return self.report()
            self.run_mocked(self.config(Path(td), 60), sync, snapshot=lambda _: {'x': (state[0], 1)})
            self.assertGreaterEqual(len(calls), 2)

    def test_daily_check_is_scheduled(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def sync(*args, **kwargs):
                calls.append(kwargs.get('full_check', False))
                return self.report()
            with patch('ai_memory_hub.watcher.FULL_CHECK_INTERVAL_SECONDS', 0.2):
                self.run_mocked(self.config(Path(td), 60), sync)
            self.assertGreaterEqual(sum(calls), 3)

    def test_singleton_restart_and_stop_request_identity(self):
        import json
        from unittest.mock import patch
        from ai_memory_hub.watcher import read_watcher_status
        with tempfile.TemporaryDirectory() as td:
            cfg = self.config(Path(td))
            event = threading.Event()
            ready = threading.Event()
            def sync(*args, **kwargs):
                ready.set()
                return self.report()
            with patch('ai_memory_hub.watcher.run_sync', side_effect=sync), patch('ai_memory_hub.watcher.snapshot_signature', return_value={}):
                thread = threading.Thread(target=run_watcher, args=(cfg,), kwargs={'quiet': True, 'stop_event': event})
                thread.start()
                try:
                    self.assertTrue(ready.wait(3))
                    status = read_watcher_status(cfg.output_dir)
                    self.assertTrue(status['running'])
                    with self.assertRaises(TimeoutError):
                        run_watcher(cfg, quiet=True)
                    meta = cfg.output_dir / '.ai-memory-hub'
                    pid = json.loads((meta/'watcher.pid').read_text())
                    (meta/'watcher.stop.json').write_text(json.dumps({'instance_id': 'unrelated'}))
                    time.sleep(0.25)
                    self.assertTrue(thread.is_alive())
                    (meta/'watcher.stop.json').write_text(json.dumps({'instance_id': pid['instance_id']}))
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
                    self.assertFalse((meta/'watcher.pid').exists())
                finally:
                    event.set()
                    thread.join(3)
                self.run_mocked(cfg, sync, duration=0.25)

    def test_shutdown_retries_transient_writes_and_rechecks_pid_owner(self):
        import json
        from unittest.mock import patch
        from ai_memory_hub import watcher

        for replace_owner in (False, True):
            with self.subTest(replace_owner=replace_owner), tempfile.TemporaryDirectory() as td:
                cfg = self.config(Path(td))
                meta = cfg.output_dir / ".ai-memory-hub"
                pid = meta / "watcher.pid"
                health = meta / "watcher-health.json"
                stop = threading.Event()
                stop.set()
                write, unlink = watcher.atomic_write_text, Path.unlink
                failures = set()

                def transient_write(path, data):
                    if path == health and "write" not in failures:
                        failures.add("write")
                        raise PermissionError("private detail")
                    write(path, data)

                def transient_unlink(path, *args, **kw):
                    if path == pid and "unlink" not in failures:
                        failures.add("unlink")
                        if replace_owner:
                            path.write_text(json.dumps({"instance_id": "other"}))
                        raise PermissionError("private detail")
                    unlink(path, *args, **kw)

                with (
                    patch.object(watcher, "atomic_write_text", side_effect=transient_write),
                    patch.object(Path, "unlink", transient_unlink),
                ):
                    run_watcher(cfg, stop_event=stop, quiet=True)
                self.assertEqual(failures, {"write", "unlink"})
                self.assertEqual(json.loads(health.read_bytes())["state"], "stopped")
                self.assertEqual(pid.exists(), replace_owner)
                if replace_owner:
                    self.assertEqual(json.loads(pid.read_bytes())["instance_id"], "other")

    def test_shutdown_write_failure_does_not_leave_pid_or_leak_error(self):
        from unittest.mock import patch
        from ai_memory_hub import watcher

        with tempfile.TemporaryDirectory() as td:
            cfg = self.config(Path(td))
            meta = cfg.output_dir / ".ai-memory-hub"
            stop = threading.Event()
            stop.set()
            write = watcher.atomic_write_text

            def deny_health(path, data):
                if path.name == "watcher-health.json":
                    raise PermissionError("private detail")
                write(path, data)

            with patch.object(watcher, "atomic_write_text", side_effect=deny_health):
                run_watcher(cfg, stop_event=stop, quiet=True)
            self.assertFalse((meta / "watcher.pid").exists())
            log = (meta / "watcher.log").read_text("utf8")
            self.assertIn("shutdown status", log)
            self.assertNotIn("private detail", log)

    def test_reused_pid_does_not_report_running(self):
        import json
        import os
        from ai_memory_hub.watcher import read_watcher_status
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'.ai-memory-hub').mkdir()
            (root/'.ai-memory-hub/watcher.pid').write_text(json.dumps({'pid': os.getpid(), 'instance_id': 'stale', 'process_identity': 'wrong'}))
            self.assertFalse(read_watcher_status(root)['running'])


    def test_snapshot_failure_preserves_periodic_sync(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def sync(*args, **kwargs):
                calls.append(kwargs.get('full_check', False))
                return self.report()
            def broken_snapshot(_):
                raise PermissionError('private inaccessible source')
            self.run_mocked(self.config(Path(td)), sync, snapshot=broken_snapshot)
            self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(calls[0])
            log = (Path(td)/'vault/.ai-memory-hub/watcher.log').read_text('utf8')
            self.assertNotIn('private inaccessible', log)


if __name__ == "__main__":
    unittest.main()
