from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .discovery import snapshot_signature
from .models import HubConfig, SyncReport
from .renderer import now_iso
from .storage import check_path, atomic_write_text, file_lock, validate_config
from .sync_engine import run_sync
from .snapshots import make_snapshot
from .views import read_health

FULL_CHECK_INTERVAL_SECONDS = 86400.0
SNAPSHOT_INTERVAL_SECONDS = 3600.0


def _delay(attempt: int, ceiling: float) -> float:
    return min(5.0 * (2 ** min(attempt, 6)), ceiling)


class WatcherLogger:
    def __init__(
        self, log_path: Path, max_bytes: int = 1_000_000, quiet: bool = False
    ) -> None:
        self.log_path = log_path
        self.max_bytes = max_bytes
        self.quiet = quiet

    def log(self, message: str) -> None:
        line = f"[{now_iso()}] {message}"
        if not self.quiet:
            print(line, flush=True)
        try:
            check_path(self.log_path)
            check_path(self.log_path.with_suffix(".log.old"))
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size > self.max_bytes:
                os.replace(self.log_path, self.log_path.with_suffix(".log.old"))
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except (OSError, ValueError):
            pass


def process_identity(pid: int) -> str | None:
    """Return an OS creation identifier, avoiding false status on reused PIDs."""
    if pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (
            ctypes.POINTER(wintypes.FILETIME),
        ) * 4
        kernel.GetExitCodeProcess.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        )
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            times = [wintypes.FILETIME() for _ in range(4)]
            if (
                not kernel.GetExitCodeProcess(handle, ctypes.byref(code))
                or code.value != 259
            ):
                return None
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        return text.rsplit(")", 1)[1].split()[19]
    except OSError:
        return None


def is_pid_running(pid: int) -> bool:
    return process_identity(pid) is not None


def read_watcher_status(output_dir: Path) -> dict[str, object]:
    try:
        data = json.loads(
            (output_dir / ".ai-memory-hub/watcher.pid").read_text("utf-8")
        )
        pid = int(data["pid"])
        identity = process_identity(pid)
        owned = bool(
            identity
            and identity == data.get("process_identity")
            and data.get("instance_id")
        )
        return {
            "running": owned,
            "pid": pid,
            "started_at": data.get("started_at"),
            "config_path": data.get("config_path"),
            "identity_verified": owned,
        }
    except (OSError, ValueError, TypeError, KeyError):
        return {
            "running": False,
            "pid": None,
            "started_at": None,
            "identity_verified": False,
        }


def run_watcher(
    config: HubConfig,
    *,
    poll_interval: float | None = None,
    debounce_seconds: float | None = None,
    stop_event: threading.Event | None = None,
    on_sync: Callable[[SyncReport], None] | None = None,
    quiet: bool = False,
) -> None:
    validate_config(config)
    poll = max(
        0.1,
        float(
            poll_interval
            if poll_interval is not None
            else config.watch.poll_interval_seconds
        ),
    )
    debounce = max(
        0.0,
        float(
            debounce_seconds
            if debounce_seconds is not None
            else config.watch.debounce_seconds
        ),
    )
    reconcile = max(0.1, float(config.watch.reconcile_interval_seconds))
    meta_dir = config.output_dir / ".ai-memory-hub"
    meta_dir.mkdir(parents=True, exist_ok=True)
    with file_lock(meta_dir / "watcher.lock", timeout_seconds=0):
        pid_path = meta_dir / "watcher.pid"
        if pid_path.exists():
            try:
                previous = json.loads(pid_path.read_text("utf-8"))
                if not previous.get("instance_id") and is_pid_running(
                    int(previous.get("pid", 0))
                ):
                    raise RuntimeError("legacy watcher is still running")
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        _watch_loop(
            config,
            poll,
            debounce,
            reconcile,
            stop_event or threading.Event(),
            on_sync,
            quiet,
        )


def _finish_io(action: Callable[[], None], label: str, logger: WatcherLogger) -> None:
    """Allow brief Windows sharing conflicts while stopping, without hiding failures."""
    for delay in (0.0, 0.05, 0.15, 0.3):
        if delay:
            time.sleep(delay)
        try:
            action()
            return
        except PermissionError:
            continue
        except (OSError, ValueError, TypeError):
            break
    logger.log(f"Could not finalize {label}.")


def _unlink_owned(path: Path, instance_id: str) -> None:
    # A retry must never act on a replacement instance's record.
    check_path(path)
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except FileNotFoundError:
        return
    if isinstance(data, dict) and data.get("instance_id") == instance_id:
        path.unlink(missing_ok=True)


def _watch_loop(
    config: HubConfig,
    poll: float,
    debounce: float,
    reconcile: float,
    event: threading.Event,
    on_sync: Callable[[SyncReport], None] | None,
    quiet: bool,
) -> None:
    meta_dir = config.output_dir / ".ai-memory-hub"
    pid_path = meta_dir / "watcher.pid"
    stop_path = meta_dir / "watcher.stop.json"
    logger = WatcherLogger(meta_dir / "watcher.log", quiet=quiet)
    instance_id = uuid.uuid4().hex
    payload = {
        "pid": os.getpid(),
        "started_at": now_iso(),
        "instance_id": instance_id,
        "process_identity": process_identity(os.getpid()),
        "repo_dir": str(Path(__file__).resolve().parents[2]),
        "executable": str(Path(sys.executable).resolve()),
        "output_dir": str(config.output_dir.resolve()),
        "config_path": str(config.config_path.resolve())
        if config.config_path
        else None,
        "poll_interval_seconds": poll,
        "debounce_seconds": debounce,
    }
    atomic_write_text(pid_path, json.dumps(payload, indent=2))
    health: dict[str, object] = {
        "instance_id": instance_id,
        "state": "starting",
        "last_success": None,
        "last_full_check": None,
        "last_error": None,
    }
    previous = read_health(meta_dir)
    for field in ("last_success", "last_full_check", "last_change"):
        health[field] = previous.get(field)
    previous_errors = tuple(previous.get("errors", ()))
    incidents_value = previous.get("incidents")
    incidents = incidents_value if isinstance(incidents_value, int) else 0
    snapshot_at = 0.0
    snapshot_failures = 0
    attempts = 0
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[sig] = signal.signal(sig, lambda *_: event.set())
    last_synced_sig: dict[str, tuple[int, int]] | None = None
    pending_sig = None
    pending_since = 0.0
    next_reconcile = 0.0
    next_full = 0.0
    retry_at = 0.0
    retry_pending = False
    try:
        logger.log("Watcher started.")
        while not event.is_set():
            try:
                if stop_path.exists():
                    request = json.loads(stop_path.read_text("utf-8-sig"))
                    if (
                        isinstance(request, dict)
                        and request.get("instance_id") == instance_id
                    ):
                        _finish_io(
                            lambda: _unlink_owned(stop_path, instance_id),
                            "stop request",
                            logger,
                        )
                        break
            except (OSError, ValueError, TypeError):
                logger.log("Invalid stop request ignored.")
            now = time.monotonic()
            try:
                current_sig: dict[str, tuple[int, int]] | None
                snapshot_ok = True
                try:
                    current_sig = snapshot_signature(config)
                except Exception as exc:
                    snapshot_ok = False
                    current_sig = last_synced_sig
                    health["last_scan_error"] = {
                        "at": now_iso(),
                        "kind": type(exc).__name__,
                    }
                    logger.log(
                        f"Snapshot failed ({type(exc).__name__}); scheduled reconciliation remains active."
                    )
                if snapshot_ok and current_sig != last_synced_sig:
                    if current_sig != pending_sig:
                        pending_sig, pending_since = current_sig, now
                    changed = now - pending_since >= debounce
                else:
                    pending_sig = None
                    changed = False
                due = (
                    now >= next_reconcile
                    or now >= next_full
                    or changed
                    or retry_pending
                )
                if due and now >= retry_at:
                    full = now >= next_full
                    report = run_sync(config, full_check=full)
                    # Acknowledge only what was observed before this sync. Changes
                    # during the run must trigger another pass.
                    if snapshot_ok:
                        last_synced_sig = current_sig
                    pending_sig = None
                    next_reconcile = time.monotonic() + reconcile
                    pending = any(
                        code.endswith(":bulk-retained") for code in report.errors
                    )
                    retry_pending = any(
                        not code.endswith(":bulk-retained") for code in report.errors
                    )
                    retry_at = (
                        time.monotonic() + _delay(attempts, reconcile)
                        if retry_pending
                        else 0.0
                    )
                    attempts = attempts + 1 if retry_pending else 0
                    if full and not retry_pending:
                        next_full = time.monotonic() + FULL_CHECK_INTERVAL_SECONDS
                        health["last_full_check"] = now_iso()
                    if report.errors and report.errors != previous_errors:
                        incidents += 1
                    previous_errors = report.errors
                    if report.added or report.updated or report.archived:
                        health["last_change"] = report.finished_at
                    health.update(
                        state="degraded"
                        if report.errors or not snapshot_ok
                        else "healthy",
                        last_scan=report.finished_at,
                        pending_review=pending,
                        incidents=incidents,
                        error_count=len(report.errors),
                        retrying=retry_pending,
                    )
                    if report.errors:
                        health["last_error"] = {
                            "at": now_iso(),
                            "kind": "SyncReportErrors",
                            "count": len(report.errors),
                        }
                    else:
                        health["last_success"] = now_iso()
                    health["collection_state"] = health["state"]
                    if health.get("snapshot_error"):
                        health["state"] = "degraded"
                    atomic_write_text(
                        meta_dir / "watcher-health.json", json.dumps(health, indent=2)
                    )
                    logger.log(
                        f"Sync done active={report.total_active} errors={len(report.errors)} full={full}"
                    )
                    if on_sync:
                        on_sync(report)
            except Exception as exc:
                retry_pending = True
                retry_at = time.monotonic() + _delay(attempts, reconcile)
                attempts += 1
                health["state"] = health["collection_state"] = "degraded"
                health["last_error"] = {"at": now_iso(), "kind": type(exc).__name__}
                logger.log(
                    f"Watcher operation failed ({type(exc).__name__}); retry scheduled."
                )
                try:
                    atomic_write_text(
                        meta_dir / "watcher-health.json", json.dumps(health, indent=2)
                    )
                except OSError:
                    logger.log("Health report write failed.")
            if config.watch.portable_snapshots and time.monotonic() >= snapshot_at:
                try:
                    result = make_snapshot(config)
                except Exception as backup_error:
                    snapshot_at = time.monotonic() + min(
                        60 * 2 ** min(snapshot_failures, 4), 900
                    )
                    snapshot_failures += 1
                    health["snapshot_error"] = {
                        "at": now_iso(),
                        "kind": type(backup_error).__name__,
                    }
                    logger.log("Portable snapshot failed. Collection remains active.")
                else:
                    snapshot_failures = 0
                    snapshot_at = time.monotonic() + SNAPSHOT_INTERVAL_SECONDS
                    health.pop("snapshot_error", None)
                    health["snapshot"] = result
                health["state"] = (
                    "degraded"
                    if health.get("snapshot_error")
                    else health.get("collection_state", "starting")
                )
                try:
                    atomic_write_text(
                        meta_dir / "watcher-health.json", json.dumps(health, indent=2)
                    )
                except (OSError, ValueError):
                    logger.log("Snapshot status write failed.")
            event.wait(poll)
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        health["state"] = "stopped"
        _finish_io(
            lambda: atomic_write_text(
                meta_dir / "watcher-health.json", json.dumps(health, indent=2)
            ),
            "shutdown status",
            logger,
        )
        _finish_io(lambda: _unlink_owned(pid_path, instance_id), "PID record", logger)
        logger.log("Watcher stopped.")
