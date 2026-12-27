"""Sealed local catalog, content-addressed originals and recovery journal."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from .models import ManifestEntry
from .storage import atomic_write, inside


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(data: Any) -> bytes:
    return json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def object_path(meta: Path, sha: str) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("invalid object digest")
    return inside(meta, f"objects/{sha[:2]}/{sha}")


def quarantine(meta: Path, path: Path, actions: list[str]) -> None:
    if path.exists():
        name = uuid.uuid4().hex
        dest = inside(meta, f"quarantine/{name}.bin")
        raw = path.read_bytes()
        atomic_write(dest, raw)
        atomic_write(
            dest.with_suffix(".json"),
            encode(
                {
                    "path": path.relative_to(meta.parent).as_posix(),
                    "sha256": digest(raw),
                }
            ),
        )
        actions.append("quarantined")


def ensure_copy(
    meta: Path,
    path: Path,
    raw: bytes,
    actions: list[str],
    *,
    previous: str = "",
    expect: bool = False,
) -> None:
    try:
        existing = path.read_bytes()
    except FileNotFoundError:
        if expect:
            actions.append("missing-restored")
    else:
        if existing == raw:
            return
        if digest(existing) != previous:
            quarantine(meta, path, actions)
            actions.append("repaired")
    atomic_write(path, raw)


def validate_catalog(data: dict, root: Path) -> None:
    schema = data["schema_version"]
    if schema not in (1, 2) or len(data["entries"]) != data["entry_count"]:
        raise ValueError("invalid catalog")
    if schema == 2:
        if (
            digest(encode({k: v for k, v in data.items() if k != "checksum"}))
            != data["checksum"]
        ):
            raise ValueError("catalog checksum mismatch")
        ids = set()
        for version in data["versions"]:
            if version["id"] in ids or not re.fullmatch(
                "[0-9a-f]{64}", version["raw_sha256"]
            ):
                raise ValueError("invalid version")
            ids.add(version["id"])
            archive = version.get("archive_rel_path")
            if archive:
                if not archive.startswith("_archive/deleted/") or not archive.endswith(
                    ".md"
                ):
                    raise ValueError("invalid deleted path")
                inside(root, archive)
        for name in (*data["files"], *data.get("previous_files", {})):
            if not (
                name
                in {"INDEX.md", "CHANGELOG.md", "HISTORY.md", "exports/memories.jsonl"}
                or (
                    name.startswith(("by-project/", "by-tool/", "by-category/"))
                    and name.endswith(".md")
                )
            ):
                raise ValueError("invalid generated path")
            if ".." in Path(name).parts or "\\" in name:
                raise ValueError("invalid generated path")
    keys, dests = set(), set()
    for row in data["entries"]:
        entry = ManifestEntry.from_dict(row)
        dest = entry.dest_rel_path
        if (
            entry.source_key != os.path.normcase(entry.source_path)
            or not Path(entry.source_path).is_absolute()
            or entry.source_key in keys
            or dest.casefold() in dests
            or not dest.startswith("by-tool/")
            or not dest.endswith(".md")
            or not re.fullmatch("[0-9a-f]{64}", entry.raw_sha256)
        ):
            raise ValueError("invalid entry identity")
        inside(root, dest)
        keys.add(entry.source_key)
        dests.add(dest.casefold())


def load_catalog(meta: Path, actions: list[str]) -> dict:
    primary = inside(meta, "manifest.json")
    mirror = inside(meta, "manifest.mirror.json")
    journal = inside(meta, "transaction.json")
    if not any(p.exists() for p in (primary, mirror, journal)):
        if (meta / "last_run.json").exists() or (meta.parent / "by-tool").exists():
            raise ValueError("missing catalog")
        return {
            "schema_version": 1,
            "entry_count": 0,
            "entries": [],
            "changelog_history": [],
        }
    for path in (journal, primary, mirror):
        if not path.exists():
            continue
        raw = path.read_bytes()
        try:
            data = json.loads(raw)
            validate_catalog(data, meta.parent)
            if data["schema_version"] == 1 and (path != primary or mirror.exists()):
                raise ValueError("catalog downgrade")
        except (ValueError, KeyError, TypeError, AttributeError):
            if path == journal:
                raise ValueError("damaged recovery journal") from None
            continue
        if path == journal:
            actions.append("transaction-resumed")
        elif path == mirror:
            ensure_copy(meta, primary, raw, actions, expect=True)
            actions.append("manifest-restored")
        elif data["schema_version"] == 2:
            if mirror.exists() and (secondary := mirror.read_bytes()) != raw:
                try:
                    second = json.loads(secondary)
                    validate_catalog(second, meta.parent)
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
                else:
                    if second != data:
                        raise ValueError("conflicting catalogs")
            ensure_copy(meta, mirror, raw, actions, expect=True)
        return data
    raise ValueError("unrecoverable catalog")


def seal(data: dict) -> bytes:
    data.pop("checksum", None)
    data["checksum"] = digest(encode(data))
    return encode(data)
