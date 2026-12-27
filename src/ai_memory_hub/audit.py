"""Read-only archive inspection. Never load_catalog, repair, lock or sync here."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import fields
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .config import load_config, template_path
from .discovery import scan_sources
from .ledger import digest, object_path, validate_catalog
from .models import HubConfig, ManifestEntry, SourceSpec
from .storage import check_path, inside, validate_config
from .views import views


class _Reader:
    def __init__(self) -> None:
        self.observed: dict[Path, tuple[int, int, int] | None] = {}
        self.cache: dict[Path, bytes] = {}
        self.changed = False

    @staticmethod
    def stamp(path: Path) -> tuple[int, int, int] | None:
        check_path(path)
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        return st.st_size, st.st_mtime_ns, st.st_ino

    def read(self, path: Path) -> bytes:
        if path in self.cache:
            return self.cache[path]
        before = self.stamp(path)
        self.observed[path] = before
        raw = path.read_bytes()
        if before != self.stamp(path):
            self.changed = True
        self.cache[path] = raw
        return raw

    def stable(self) -> bool:
        try:
            return not self.changed and all(
                self.stamp(path) == stamp for path, stamp in self.observed.items()
            )
        except (OSError, ValueError):
            return False


def _catalog(config: HubConfig, reader: _Reader) -> dict[str, Any]:
    validate_config(config)
    meta = config.output_dir / ".ai-memory-hub"
    journal = inside(meta, "transaction.json")
    reader.observed[journal] = reader.stamp(journal)
    if reader.observed[journal] is not None:
        raise ValueError("transaction_pending")
    try:
        raw = reader.read(inside(meta, "manifest.json"))
        data = json.loads(raw)
        validate_catalog(data, config.output_dir)
    except FileNotFoundError:
        raise ValueError("catalog_missing") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("catalog_invalid") from None
    if data.get("schema_version") == 2:
        try:
            mirror = reader.read(inside(meta, "manifest.mirror.json"))
        except FileNotFoundError:
            raise ValueError("catalog_mirror_missing") from None
        if mirror != raw:
            raise ValueError("catalog_mirror_mismatch")
    pending = data.get("pending", {})
    if not isinstance(pending, dict) or not set(pending).issubset(
        row["source_key"] for row in data["entries"]
    ):
        raise ValueError("pending_invalid")
    return data


def _failure(exc: Exception) -> str:
    known = {
        "transaction_pending",
        "catalog_missing",
        "catalog_invalid",
        "catalog_mirror_missing",
        "catalog_mirror_mismatch",
        "pending_invalid",
    }
    return str(exc) if str(exc) in known else "unreadable_or_invalid_archive"


def audit_archive(config: HubConfig) -> dict[str, Any]:
    """Check a stable archive without repairing files or touching the source roots."""
    reader = _Reader()
    counts: Counter[str] = Counter()
    result: dict[str, Any] = {
        "ok": False,
        "state": "invalid",
        "errors": [],
        "error_counts": {},
        "entries": 0,
        "versions": 0,
        "objects": 0,
        "pending": 0,
        "generated_files": 0,
        "navigation_links": 0,
    }
    try:
        data = _catalog(config, reader)
        result.update(
            entries=len(data["entries"]),
            versions=len(data.get("versions", [])),
            pending=len(data.get("pending", {})),
            fingerprint=data.get("checksum"),
        )
        if data["schema_version"] != 2:
            counts["legacy_archive_requires_migration"] += 1
        else:
            _audit_contents(config.output_dir, data, reader, result, counts)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        counts[_failure(exc)] += 1
    if not reader.stable():
        counts["changed_during_audit"] += 1
    result["errors"] = sorted(counts)
    result["error_counts"] = dict(counts)
    result["ok"] = not counts
    result["state"] = (
        "changed_during_audit"
        if "changed_during_audit" in counts
        else "transaction_pending"
        if "transaction_pending" in counts
        else "verified"
        if not counts
        else "invalid"
    )
    return result


def _audit_contents(
    root: Path,
    data: dict[str, Any],
    reader: _Reader,
    result: dict[str, Any],
    counts: Counter[str],
) -> None:
    versions = data["versions"]
    hashes = {row["raw_sha256"] for row in (*data["entries"], *versions)}
    result["objects"] = len(hashes)
    for sha in hashes:
        try:
            if digest(reader.read(object_path(root / ".ai-memory-hub", sha))) != sha:
                raise ValueError("digest")
        except (OSError, ValueError):
            counts["object_missing_or_damaged"] += 1
    version_keys = {(v.get("source_key"), v.get("raw_sha256")) for v in versions}
    docs: dict[str, bytes] = {}
    expected_files = dict(data["files"])
    for row in (*data["entries"], *versions):
        name = row.get("archive_rel_path")
        if name:
            if name in expected_files and expected_files[name] != row["render_sha256"]:
                counts["historical_render_reference_conflict"] += 1
            expected_files[name] = row["render_sha256"]
    for row in data["entries"]:
        if (row["source_key"], row["raw_sha256"]) not in version_keys:
            counts["current_version_missing"] += 1
        name = row["dest_rel_path"]
        if data["files"].get(name) != row["render_sha256"]:
            counts["current_render_reference_mismatch"] += 1
    for name, sha in expected_files.items():
        try:
            raw = reader.read(inside(root, name))
            docs[name] = raw
            if digest(raw) != sha:
                counts["generated_file_missing_or_damaged"] += 1
        except (OSError, ValueError):
            counts["generated_file_missing_or_damaged"] += 1
    result["generated_files"] = len(expected_files)
    try:
        derived = views(data, docs)
        for name, expected in derived.items():
            if docs.get(name) != expected:
                counts["derived_content_mismatch"] += 1
            if name.endswith(".md"):
                _navigation(root, name, expected, reader, result, counts)
    except (UnicodeError, ValueError, KeyError, TypeError, AttributeError):
        counts["derived_content_unverifiable"] += 1


def _navigation(
    root: Path,
    name: str,
    raw: bytes,
    reader: _Reader,
    result: dict[str, Any],
    counts: Counter[str],
) -> None:
    # Only inspect generated navigation, never arbitrary links from a memory body.
    for target in re.findall(r"\]\(([^\n)]*)\)", raw.decode("utf-8")):
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or not parsed.path:
            continue
        try:
            candidate = Path(
                os.path.abspath(root / Path(name).parent / unquote(parsed.path))
            )
            relative = candidate.relative_to(root).as_posix()
            path = inside(root, relative)
            stamp = reader.stamp(path)
            reader.observed.setdefault(path, stamp)
            if stamp is None or not path.is_file():
                raise ValueError("missing")
            result["navigation_links"] += 1
        except (OSError, ValueError):
            counts["navigation_missing_or_unsafe"] += 1


def coverage(config: HubConfig) -> dict[str, Any]:
    """Compare only configured candidates with the last committed archive."""
    reader = _Reader()
    errors: list[str] = []
    try:
        data = _catalog(config, reader)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"ok": False, "errors": [_failure(exc)], "sources": []}
    files, reports = scan_sources(config)
    entries = {row["source_key"]: row for row in data["entries"]}
    seen: set[str] = set()
    stats: dict[str, Counter[str]] = {spec.id: Counter() for spec in config.sources}
    for item in files:
        key = os.path.normcase(str(item.source_path))
        seen.add(key)
        row = entries.get(key)
        group = stats[item.source_id]
        if row is None:
            group["unarchived"] += 1
        try:
            raw = reader.read(item.source_path)
            if row is not None:
                group[
                    "content_matches"
                    if digest(raw) == row["raw_sha256"]
                    else "content_changed"
                ] += 1
        except (OSError, ValueError):
            group["read_errors"] += 1
    for key, row in entries.items():
        group = stats.setdefault(row["source_id"], Counter())
        group["archived"] += 1
        group["pending"] += key in data.get("pending", {})
        group["retained_missing"] += key not in seen
    specs = {s.id: s for s in config.sources}
    rows = []
    for report in reports:
        sid = report["id"]
        row = {
            **report,
            "tool": specs[sid].tool,
            "adapter": specs[sid].adapter,
            "enabled": specs[sid].enabled,
            "include_exts": list(specs[sid].include_exts),
            "max_depth": specs[sid].max_depth,
            "configured_exclusion_rules": len(specs[sid].exclude_dirs)
            + len(specs[sid].exclude_globs)
            + len(config.global_exclude_dirs)
            + len(config.global_exclude_globs),
            "archived": 0,
            "pending": 0,
            "retained_missing": 0,
            "unarchived": 0,
            "content_changed": 0,
            "content_matches": 0,
            "read_errors": 0,
            **stats[sid],
        }
        if report["status"] in ("missing", "unreachable", "pending"):
            errors.append("source_" + report["status"])
        if any(row[k] for k in ("unarchived", "content_changed", "read_errors")):
            errors.append("source_archive_difference")
        if row["retained_missing"]:
            errors.append("retained_sources_need_review")
        rows.append(row)
    unconfigured = sorted(set(stats) - set(specs))
    if unconfigured:
        errors.append("archived_source_not_configured")
    missing_defaults: list[str] = []
    changed_defaults: list[dict[str, Any]] = []
    try:
        defaults = load_config(template_path())
        missing_defaults = sorted(s.id for s in defaults.sources if s.id not in specs)
        for default in defaults.sources:
            if default.id not in specs:
                continue
            changed = [
                f.name
                for f in fields(SourceSpec)
                if getattr(default, f.name) != getattr(specs[default.id], f.name)
            ]
            if changed:
                changed_defaults.append({"id": default.id, "changed_fields": changed})
    except (OSError, ValueError, KeyError, TypeError):
        errors.append("default_config_unavailable")
    if not reader.stable():
        errors.append("changed_during_audit")
    return {
        "ok": not errors,
        "errors": sorted(set(errors)),
        "sources": rows,
        "archived_unconfigured_sources": unconfigured,
        "default_sources_not_configured": missing_defaults,
        "default_source_overrides": changed_defaults,
        "configured_sources": len(specs),
        "discovered_files": len(files),
        "tool_groups": len({s.tool for s in config.sources}),
        "scope": "configured_persistent_memory_only",
    }


def search(config: HubConfig, query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Search title, tags, tool and project metadata without emitting memory bodies."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("search limit must be between 1 and 1000")
    terms = query.casefold().split()
    if not terms:
        return []
    reader = _Reader()
    data = _catalog(config, reader)
    found = []
    for raw in data["entries"]:
        entry = ManifestEntry.from_dict(raw)
        haystack = " ".join(
            (
                entry.title,
                entry.tool,
                entry.tool_label,
                entry.project,
                entry.category,
                *entry.tags,
            )
        ).casefold()
        if all(term in haystack for term in terms):
            found.append(
                {
                    "id": entry.source_key,
                    "title": entry.title,
                    "tool": entry.tool,
                    "project": entry.project,
                    "category": entry.category,
                    "tags": list(entry.tags),
                    "archive_path": entry.dest_rel_path,
                    "raw_sha256": entry.raw_sha256,
                    "synced_at": entry.synced_at,
                    "pending": entry.source_key in data.get("pending", {}),
                }
            )
            if len(found) == limit:
                break
    if not reader.stable():
        raise ValueError("changed_during_audit")
    return found
