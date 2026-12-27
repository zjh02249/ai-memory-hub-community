"""Independently verifiable snapshots. Never prune as a side effect."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backup import _private_root, _secure_directory
from .ledger import digest, encode, validate_catalog
from .models import HubConfig
from .portable import create_portable, publish_file, verify_portable
from .renderer import now_iso
from .storage import atomic_write, check_path, file_lock, in_git_tree, inside, validate_config


def private_snapshot_dir(config: HubConfig, *, create: bool = False) -> Path:
    validate_config(config)
    # Scope locks, the last verified marker and retention to a single library.
    key = digest(os.fsencode(os.path.normcase(str(config.output_dir.resolve()))))[:20]
    root = _private_root(config) / "portable" / key
    check_path(root)
    if in_git_tree(root):
        raise ValueError("unsafe private directory")
    if root.exists() and not root.is_dir():
        raise NotADirectoryError("Private snapshot path is occupied")
    for item in (config.output_dir, *(s.root for s in config.sources)):
        source = item.resolve()
        if root.is_relative_to(source) or source.is_relative_to(root):
            raise ValueError("Overlapping snapshot directory")
    if create:
        _secure_directory(root)
    return root


def snapshot_dir(config: HubConfig, *, create: bool = False) -> Path:
    if config.watch.portable_snapshot_location == "private":
        return private_snapshot_dir(config, create=create)
    validate_config(config)
    root = inside(config.output_dir, "backups")
    if in_git_tree(root):
        raise ValueError("unsafe backup directory")
    if root.exists() and not root.is_dir():
        raise NotADirectoryError("Snapshot path is occupied")
    resolved = root.resolve()
    for spec in config.sources:
        source = spec.root.resolve()
        if resolved.is_relative_to(source) or source.is_relative_to(resolved):
            raise ValueError("Snapshot directory overlaps a source")
    if create:
        root.mkdir(exist_ok=True)
        check_path(root)
    return root


def _index(config: HubConfig, control: Path) -> Path:
    # Keep the original private index valid if the destination is switched back.
    name = (
        "latest.archive.json"
        if config.watch.portable_snapshot_location == "archive"
        else "latest.json"
    )
    return inside(control, name)


def latest(config: HubConfig) -> dict[str, Any]:
    try:
        data = json.loads(_index(config, private_snapshot_dir(config)).read_bytes())
        if (
            isinstance(data, dict)
            and isinstance(data.get("snapshot_id"), str)
            and re.fullmatch("[a-f0-9]{32}", data["snapshot_id"])
            and data.get("name") == f"archive-{data['snapshot_id']}.amh.zip"
            and isinstance(data.get("fingerprint"), str)
            and re.fullmatch("[a-f0-9]{64}", data["fingerprint"])
            and isinstance(data.get("created_at"), str)
            and isinstance(data.get("verified_at"), str)
            and data.get("verified") == "ok"
        ):
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        return {
            "last_warning": {
                "reason": "unreadable_index",
                "kind": type(exc).__name__,
                "at": now_iso(),
            }
        }
    return {"last_warning": {"reason": "invalid_index", "at": now_iso()}}


def _current(config: HubConfig) -> tuple[str, str]:
    meta = config.output_dir / ".ai-memory-hub"
    raw = inside(meta, "manifest.json").read_bytes()
    data = json.loads(raw)
    validate_catalog(data, config.output_dir)
    if (
        inside(meta, "transaction.json").exists()
        or inside(meta, "manifest.mirror.json").read_bytes() != raw
    ):
        raise ValueError("Snapshot requires a consistent committed archive")
    # Ignore stat-only observations, but preserve every historical and lifecycle event.
    key = digest(
        encode({k: v for k, v in data.items() if k not in ("checksum", "observations")})
    )
    return str(data["checksum"]), key


def _completed(path: Path) -> dict[str, int | str]:
    if not path.with_suffix(".zip.sha256").is_file():
        raise ValueError("Incomplete snapshot")
    return verify_portable(path)


def publish_pair(staged: Path, root: Path) -> Path:
    """Move a verified pair from private staging, publishing the marker last."""
    info = _completed(staged)
    if staged.name != f"archive-{info['snapshot_id']}.amh.zip":
        raise ValueError("Unexpected snapshot filename")
    check_path(root)
    if in_git_tree(root):
        raise ValueError("unsafe backup directory")
    target = inside(root, staged.name)
    marker = inside(root, staged.name + ".sha256")
    if target.exists() or marker.exists():
        raise FileExistsError("Snapshot destination is occupied")
    original = staged.stat()
    publish_file(staged, target)
    try:
        publish_file(staged.with_suffix(".zip.sha256"), marker)
    except BaseException:
        check_path(target)
        if target.exists() and os.path.samestat(target.stat(), original):
            target.unlink()
        raise
    return target


def _create(config: HubConfig, root: Path) -> Path:
    if config.watch.portable_snapshot_location == "private":
        return create_portable(config, root)
    # Stay on the same volume for atomic publication. A sync client watching the
    # archive should see neither half-written data nor our lock and index.
    with tempfile.TemporaryDirectory(
        prefix=".amh-stage-", dir=config.output_dir.parent
    ) as name:
        stage = Path(name)
        _secure_directory(stage)
        staged = create_portable(config, stage)
        return publish_pair(staged, root)


def make_snapshot(config: HubConfig, *, force: bool = False) -> dict[str, Any]:
    control = private_snapshot_dir(config, create=True)
    with file_lock(control / "snapshot.lock", timeout_seconds=0):
        root = (
            control
            if config.watch.portable_snapshot_location == "private"
            else snapshot_dir(config, create=True)
        )
        index = _index(config, control)
        checksum, key = _current(config)
        previous = latest(config)
        name = previous.get("name", "")
        warning = previous.get("last_warning")
        if Path(name).name == name and name.endswith(".amh.zip"):
            try:
                info = _completed(inside(root, name))
            except (OSError, ValueError, KeyError, TypeError):
                # Preserve the damaged file. The current catalog is still available.
                info = {}
            if (
                info
                and info.get("fingerprint") == previous.get("fingerprint")
                and info["snapshot_id"] == previous.get("snapshot_id")
            ):
                if not force and previous.get("content_key") == key:
                    state = {**previous, "verified_at": now_iso(), "created": False}
                    atomic_write(index, encode(state))
                    return state
            else:
                warning = {
                    "at": now_iso(),
                    "reason": "damaged_previous_snapshot",
                    "name": name,
                }
        path = _create(config, root)
        info = _completed(path)
        state = {
            **info,
            "content_key": key if checksum == info["fingerprint"] else None,
            "name": path.name,
            "bytes": path.stat().st_size,
            "created_at": now_iso(),
            "verified_at": now_iso(),
            "created": True,
        }
        if isinstance(warning, dict):
            state["last_warning"] = {
                "replacement_verified_at": state["verified_at"],
                **warning,
            }
        atomic_write(index, encode(state))
        return state


def keep_names(points: list[tuple[str, datetime]]) -> set[str]:
    """Pin the latest seven plus one per recent calendar week and month."""
    rows = sorted(points, key=lambda row: row[1], reverse=True)
    keep = {name for name, _ in rows[:7]}
    weeks: set[tuple[int, int]] = set()
    months: set[tuple[int, int]] = set()
    for name, stamp in rows:
        week = stamp.isocalendar()[:2]
        month = (stamp.year, stamp.month)
        if len(weeks) < 4 and week not in weeks:
            weeks.add(week)
            keep.add(name)
        if len(months) < 6 and month not in months:
            months.add(month)
            keep.add(name)
    return keep


def retention_preview(config: HubConfig) -> dict[str, Any]:
    root = snapshot_dir(config)
    points = []
    invalid = []
    sizes = {}
    for path in sorted(root.glob("*.amh.zip")):
        try:
            check_path(path)
            _completed(path)
            st = path.stat()
            sizes[path.name] = st.st_size
            points.append(
                (
                    path.name,
                    datetime.fromtimestamp(st.st_mtime, timezone.utc).astimezone(),
                )
            )
        except (OSError, ValueError, TypeError, KeyError):
            invalid.append(path.name)
    keep = keep_names(points)
    keep.add(latest(config).get("name", ""))
    candidates = sorted(set(sizes) - keep)
    return {
        "directory": str(root),
        "verified": len(points),
        "verified_bytes": sum(sizes.values()),
        "invalid": invalid,
        "candidates": candidates,
        "preview_only": True,
        "reclaimable_bytes": sum(sizes[name] for name in candidates),
    }
