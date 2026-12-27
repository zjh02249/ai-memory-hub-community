from __future__ import annotations

import json
import os
import time
import uuid
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

from .discovery import scan_sources
from .ledger import (
    digest,
    encode,
    ensure_copy,
    load_catalog,
    object_path,
    seal,
    validate_catalog,
)
from .models import (
    ChangeRecord,
    DiscoveredFile,
    HubConfig,
    ManifestEntry,
    ParsedMemory,
    SourceSpec,
    SyncReport,
)
from .parser import parse_memory_file
from .renderer import (
    RENDER_VERSION,
    compute_dest_rel_path,
    format_mtime_iso,
    now_iso,
    render_memory_document,
)
from .storage import atomic_write, check_path, inside, sync_lock, validate_config
from .views import publish, views, write_health


def _resolve_dest_collision(
    dest_rel: str, used_dests: set[str], source_key: str
) -> str:
    candidate = dest_rel
    path = Path(dest_rel)
    number = 0
    while candidate.casefold() in used_dests:
        suffix = digest(f"{source_key}:{number}".encode())[:14]
        candidate = path.with_name(f"{path.stem}-{suffix}{path.suffix}").as_posix()
        number += 1
    used_dests.add(candidate.casefold())
    return candidate


def _read(item: DiscoveredFile, spec: SourceSpec) -> bytes:
    path = item.source_path
    if not path.is_relative_to(spec.root.absolute()):
        raise ValueError("source outside configured root")
    check_path(path)
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        raw = source.read()
        opened_after = os.fstat(source.fileno())
        check_path(path)
        after = path.stat()
    if (
        before.st_mtime_ns != item.mtime_ns
        or before.st_size != item.size_bytes
        or len(raw) != before.st_size
        or after.st_mtime_ns != before.st_mtime_ns
        or after.st_size != before.st_size
        or opened_after.st_size != before.st_size
        or opened_after.st_mtime_ns != before.st_mtime_ns
        or opened_after.st_ctime_ns != before.st_ctime_ns
        or not os.path.samestat(before, after)
    ):
        raise OSError("source changed during scan")
    return raw


def _entry(
    key: str, parsed: ParsedMemory, dest: str, stamp: str, doc: bytes
) -> ManifestEntry:
    item = parsed.discovered
    return ManifestEntry(
        source_key=key,
        source_id=item.source_id,
        tool=item.tool,
        tool_label=item.tool_label,
        source_path=str(item.source_path),
        dest_rel_path=dest,
        title=parsed.title,
        summary=parsed.summary,
        category=item.category,
        scope=item.scope,
        project=item.project,
        subcategory=item.subcategory,
        raw_sha256=parsed.raw_sha256,
        body_sha256=parsed.body_sha256,
        source_mtime_iso=format_mtime_iso(item.mtime_ns),
        synced_at=stamp,
        size_bytes=item.size_bytes,
        tags=parsed.tags,
        render_version=RENDER_VERSION,
        encoding=parsed.encoding,
        source_mtime_ns=item.mtime_ns,
        render_sha256=digest(doc),
    )


def _version(
    e: ManifestEntry, event: str, stamp: str, archive: str | None = None
) -> dict:
    return {
        **e.to_dict(),
        "event": event,
        "id": uuid.uuid4().hex,
        "timestamp": stamp,
        "archive_rel_path": archive,
    }


def _legacy(
    meta: Path, entry: ManifestEntry | None, name: str, stamp: str, actions: list[str]
) -> dict:
    raw = inside(meta.parent, name).read_bytes()
    sha = digest(raw)
    ensure_copy(meta, object_path(meta, sha), raw, actions)
    return {
        "id": uuid.uuid4().hex,
        "event": "legacy_rendered",
        "timestamp": stamp,
        "source_key": entry.source_key if entry else name,
        "source_id": entry.source_id if entry else "legacy",
        "dest_rel_path": name,
        "archive_rel_path": name if name.startswith("_archive/deleted/") else None,
        "render_sha256": sha,
        "raw_sha256": sha,
        "encoding": "rendered",
        "size_bytes": len(raw),
    }


def _render_saved(meta: Path, e: ManifestEntry, cfg: HubConfig) -> bytes:
    """Reconstruct only if the result matches the recorded rendering exactly."""
    if not e.render_sha256:
        return inside(meta.parent, e.dest_rel_path).read_bytes()
    raw = object_path(meta, e.raw_sha256).read_bytes()
    if digest(raw) != e.raw_sha256:
        raise ValueError("unverified original")
    item = DiscoveredFile(
        e.source_id,
        e.tool,
        e.tool_label,
        Path(e.source_path),
        e.dest_rel_path,
        e.category,
        e.scope,
        e.project,
        e.subcategory,
        e.size_bytes,
        e.source_mtime_ns,
    )
    parsed = parse_memory_file(item, cfg, raw=raw)
    doc = render_memory_document(
        replace(parsed, discovered=item, tags=e.tags), e.synced_at
    ).encode()
    if digest(doc) != e.render_sha256:
        raise ValueError("cannot reconstruct saved rendering")
    return doc


def _confirmed_missing(e: ManifestEntry, spec: SourceSpec | None, status: str) -> bool:
    if (
        spec is None
        or not spec.enabled
        or status in ("pending", "disabled", "unreachable", "duplicate")
    ):
        return False
    path = Path(e.source_path)
    if not path.is_relative_to(spec.root.absolute()):
        return False
    try:
        check_path(path)
        # Never infer deletion from a missing parent, omitted glob or inaccessible file.
        path.parent.stat()
        if status == "missing" and spec.adapter != "single_file":
            return False
        for _ in range(2):
            try:
                path.stat()
                return False
            except FileNotFoundError:
                if path.name in os.listdir(path.parent):
                    return False
    except (OSError, ValueError):
        return False
    return True


def _review_catalog(meta: Path) -> dict:
    """Read committed state without repairing files or creating a lock."""
    if inside(meta, "transaction.json").exists():
        raise ValueError("Pending review requires a committed catalog")
    primary = inside(meta, "manifest.json").read_bytes()
    mirror = inside(meta, "manifest.mirror.json").read_bytes()
    if primary != mirror:
        raise ValueError("Pending review requires matching catalogs")
    data = json.loads(primary)
    validate_catalog(data, meta.parent)
    if data["schema_version"] != 2:
        raise ValueError("Pending review requires a current catalog")
    return data


def _review_state(cfg: HubConfig, meta: Path, old: dict) -> dict:
    items, reports = scan_sources(cfg)
    rows = {row["id"]: row for row in reports}
    specs = {spec.id: spec for spec in cfg.sources}
    if any(row["status"] == "unreachable" for row in reports):
        raise ValueError("Pending review source is unreadable")
    found = {}
    for item in items:
        key = os.path.normcase(str(item.source_path))
        try:
            raw = _read(item, specs[item.source_id])
        except (OSError, ValueError):
            raise ValueError("Pending review source changed or is unreadable") from None
        found[key] = {
            "source_id": item.source_id,
            "mtime_ns": item.mtime_ns,
            "size": item.size_bytes,
            "sha256": digest(raw),
        }
    previous = {e.source_key: e for e in map(ManifestEntry.from_dict, old["entries"])}
    missing = {key: e for key, e in previous.items() if key not in found}
    if set(missing) != set(old.get("pending", {})):
        raise ValueError("Pending review changed; run sync and review again")
    reviewed = []
    for key, e in sorted(missing.items()):
        status = rows.get(e.source_id, {}).get("status", "disabled")
        if not _confirmed_missing(e, specs.get(e.source_id), status):
            raise ValueError("Pending review disappearance is unconfirmed")
        if not e.encoding:
            raise ValueError("Pending review requires archived originals")
        path = object_path(meta, e.raw_sha256)
        if digest(path.read_bytes()) != e.raw_sha256:
            raise ValueError("Pending review original is damaged")
        reviewed.append(
            {
                "source_key": key,
                "source_id": e.source_id,
                "source_path": e.source_path,
                "raw_sha256": e.raw_sha256,
                "category": e.category,
                "status": status,
            }
        )
    source_config = [
        {**asdict(spec), "root": str(spec.root.absolute())} for spec in cfg.sources
    ]
    identity = {
        "catalog": old["checksum"],
        "sources": source_config,
        "exclude_dirs": cfg.global_exclude_dirs,
        "exclude_globs": cfg.global_exclude_globs,
        "aliases": cfg.project_aliases,
        "archive_deleted": cfg.archive_deleted,
        "output_dir": str(cfg.output_dir),
        "found": found,
        "missing": reviewed,
        "reports": reports,
    }
    return {
        "event_id": digest(encode(identity)) if reviewed else None,
        "count": len(reviewed),
        "items": reviewed,
    }


def pending_review(config: HubConfig) -> dict:
    """Return a read-only token bound to the committed catalog and fresh sources."""
    validate_config(config)
    meta = config.output_dir / ".ai-memory-hub"
    old = _review_catalog(meta)
    review = _review_state(config, meta, old)
    if old != _review_catalog(meta):
        raise ValueError("Pending review catalog changed")
    return review


def run_sync(
    config: HubConfig,
    force: bool = False,
    *,
    full_check: bool = False,
    confirm_event: str | None = None,
) -> SyncReport:
    validate_config(config)
    meta = config.output_dir / ".ai-memory-hub"
    with sync_lock(meta):
        actions: list[str] = []
        if confirm_event is not None:
            review = pending_review(config)
            if not review["count"] or review["event_id"] != confirm_event:
                raise ValueError("Pending review token is stale")
        try:
            return _sync(config, meta, actions, force or full_check, confirm_event)
        except Exception as exc:
            write_health(
                meta,
                now_iso(),
                [],
                ["sync-failed:" + type(exc).__name__],
                actions,
                0,
                False,
            )
            raise


def _sync(
    cfg: HubConfig,
    meta: Path,
    actions: list[str],
    full: bool,
    confirm_event: str | None = None,
) -> SyncReport:
    t0 = time.monotonic()
    stamp = now_iso()
    old = load_catalog(meta, actions)
    resumed = "transaction-resumed" in actions
    full = full or resumed
    migration = old["schema_version"] == 1
    previous = {e.source_key: e for e in map(ManifestEntry.from_dict, old["entries"])}
    entries = previous.copy()
    versions = list(old.get("versions", []))
    seen = {v["source_key"] for v in versions}
    used = {e.dest_rel_path.casefold() for e in previous.values()}
    errors: list[str] = []
    changes: list[ChangeRecord] = []
    docs: dict[str, bytes] = {}
    old_files = old.get("files", {}).copy()
    observations = dict(old.get("observations", {}))
    if migration:
        deleted = inside(cfg.output_dir, "_archive/deleted")
        if deleted.exists():
            for path in deleted.rglob("*.md"):
                versions.append(
                    _legacy(
                        meta,
                        None,
                        path.relative_to(cfg.output_dir).as_posix(),
                        stamp,
                        actions,
                    )
                )
        for e in previous.values():
            path = inside(cfg.output_dir, e.dest_rel_path)
            if path.exists():
                old_files[e.dest_rel_path] = digest(path.read_bytes())
        for name in [
            "INDEX.md",
            "CHANGELOG.md",
            "exports/memories.jsonl",
            *(f"by-project/{e.project}.md" for e in previous.values()),
            *(
                f"by-category/{s}.md"
                for s in ("memories", "rollouts", "feedback", "rules")
            ),
        ]:
            if name not in old_files and inside(cfg.output_dir, name).exists():
                old_files[name] = digest(inside(cfg.output_dir, name).read_bytes())

    items, reports = scan_sources(cfg)
    specs = {spec.id: spec for spec in cfg.sources}
    rows = {r["id"]: r for r in reports}
    errors.extend(
        f"{r['id']}:unreachable" for r in reports if r["status"] == "unreachable"
    )
    projects = {item.project for item in items} | set(cfg.project_aliases)
    found = set()
    hashes = set()
    for item in items:
        key = os.path.normcase(str(item.source_path))
        found.add(key)
        prev = previous.get(key)
        try:
            raw = _read(item, specs[item.source_id])
        except (OSError, ValueError) as exc:
            rows[item.source_id]["status"] = "unreachable"
            errors.append(f"{item.source_id}:read-{type(exc).__name__}")
            continue
        parsed = parse_memory_file(item, cfg, projects, raw=raw)
        if parsed.raw_sha256 in hashes:
            rows[item.source_id]["duplicate_count"] += 1
        hashes.add(parsed.raw_sha256)
        same = prev is not None and prev.raw_sha256 == parsed.raw_sha256
        observations[key] = {"mtime_ns": item.mtime_ns, "size_bytes": item.size_bytes}
        ensure_copy(
            meta,
            object_path(meta, parsed.raw_sha256),
            raw,
            actions,
            expect=bool(same and prev and prev.encoding),
        )
        dest = (
            prev.dest_rel_path
            if prev
            else _resolve_dest_collision(compute_dest_rel_path(parsed), used, key)
        )
        inside(cfg.output_dir, dest)
        ts = prev.synced_at if same and prev else stamp
        # Preserve the captured content's timestamp and its rendering. Latest
        # filesystem metadata belongs to observations, not a new content version.
        if same and prev and prev.encoding:
            parsed = replace(
                parsed,
                discovered=replace(parsed.discovered, mtime_ns=prev.source_mtime_ns),
            )
        doc = render_memory_document(parsed, ts).encode()
        e = _entry(key, parsed, dest, ts, doc)
        docs[dest] = doc
        entries[key] = e
        if prev == e:
            continue
        if (
            prev
            and not prev.encoding
            and inside(cfg.output_dir, dest).exists()
            and old_files.get(dest) != e.render_sha256
        ):
            versions.append(_legacy(meta, prev, dest, stamp, actions))
        event = "updated" if prev else ("reappeared" if key in seen else "added")
        if prev and not prev.encoding and same:
            event = "migrated"
        versions.append(_version(e, event, stamp))
        if event != "migrated":
            changes.append(
                ChangeRecord(
                    "updated" if prev else "added",
                    e.tool,
                    e.tool_label,
                    e.title,
                    e.project,
                    e.category,
                    dest,
                    e.source_path,
                    stamp,
                )
            )

    missing = [e for k, e in previous.items() if k not in found]
    if confirm_event is not None and (
        errors or {e.source_key for e in missing} != set(old.get("pending", {}))
    ):
        raise ValueError("Pending review source changed or is unreadable")
    counts = Counter(e.source_id for e in missing)
    pending = {}
    # Preserve review across partial return, loss of access and older v2 catalogs.
    prior_pending = old.get("pending", {})
    guarded = set(old.get("protected_missing", ()))
    old_counts = Counter(
        e.source_id for e in previous.values() if e.source_key in prior_pending
    )
    for e in previous.values():
        if e.source_key in prior_pending and (
            old_counts[e.source_id] >= 3
            or len(prior_pending) >= 10
            or prior_pending[e.source_key] >= 2
        ):
            guarded.add(e.source_key)
    protected = []
    for e in missing:
        spec = specs.get(e.source_id)
        status = rows.get(e.source_id, {}).get("status", "disabled")
        if not _confirmed_missing(e, spec, status):
            if e.source_key in guarded:
                protected.append(e.source_key)
                pending[e.source_key] = 2
            errors.append(f"{e.source_id}:retained-unconfirmed")
            continue
        n = old.get("pending", {}).get(e.source_key, 0) + 1
        confirmed = confirm_event is not None and e.source_key in old.get("pending", {})
        if not confirmed and (
            e.source_key in guarded or counts[e.source_id] >= 3 or len(missing) >= 10
        ):
            protected.append(e.source_key)
            errors.append(f"{e.source_id}:bulk-retained")
            pending[e.source_key] = min(n, 2)
            continue
        if not confirmed and n < 2 and spec and spec.adapter != "single_file":
            pending[e.source_key] = n
            continue
        archive = None
        if cfg.archive_deleted:
            archive = f"_archive/deleted/{uuid.uuid4().hex}/{e.dest_rel_path}"
            docs[archive] = _render_saved(meta, e, cfg)
        if e.encoding:
            versions.append(_version(e, "archived", stamp, archive))
        else:
            legacy = _legacy(meta, e, e.dest_rel_path, stamp, actions)
            legacy["archive_rel_path"] = archive
            versions.append(legacy)
        entries.pop(e.source_key)
        observations.pop(e.source_key, None)
        changes.append(
            ChangeRecord(
                "archived",
                e.tool,
                e.tool_label,
                e.title,
                e.project,
                e.category,
                e.dest_rel_path,
                e.source_path,
                stamp,
                archive,
            )
        )

    for e in entries.values():
        if e.dest_rel_path not in docs:
            docs[e.dest_rel_path] = _render_saved(meta, e, cfg)
            if migration:
                versions.append(_legacy(meta, e, e.dest_rel_path, stamp, actions))
    if full or migration:
        for sha in {v["raw_sha256"] for v in versions}:
            path = object_path(meta, sha)
            if not path.exists() or digest(path.read_bytes()) != sha:
                errors.append("unrecoverable-history:" + sha[:12])
        for v in versions:
            name = v.get("archive_rel_path")
            if v["event"] == "legacy_rendered" and name:
                legacy_path = object_path(meta, v["raw_sha256"])
                if (
                    legacy_path.exists()
                    and digest(legacy_path.read_bytes()) == v["raw_sha256"]
                ):
                    docs[name] = legacy_path.read_bytes()
                elif resumed:
                    raise ValueError("cannot replay legacy rendering")
            if name and v["event"] == "archived":
                try:
                    docs[name] = _render_saved(meta, ManifestEntry.from_dict(v), cfg)
                except (ValueError, OSError):
                    if resumed:
                        raise ValueError("cannot replay deleted document") from None
                    errors.append("unrecoverable-deleted-render")
    sorted_entries = sorted(
        entries.values(),
        key=lambda e: (e.tool, e.category, e.project, e.dest_rel_path.casefold()),
    )
    history = [c.to_dict() for c in reversed(changes)] + old["changelog_history"]

    data = {
        "schema_version": 2,
        "render_version": RENDER_VERSION,
        "entry_count": len(entries),
        "updated_at": stamp if migration or changes else old["updated_at"],
        "entries": [e.to_dict() for e in sorted_entries],
        "versions": versions,
        "changelog_history": history,
        "pending": pending,
        "observations": observations,
    }
    if protected:
        data["protected_missing"] = sorted(protected)
    reviewed_events = list(old.get("reviewed_events", []))
    if confirm_event is not None:
        reviewed_events.append(
            {
                "event_id": confirm_event,
                "timestamp": stamp,
                "items": [
                    {
                        "source_key": e.source_key,
                        "source_id": e.source_id,
                        "raw_sha256": e.raw_sha256,
                    }
                    for e in missing
                    if e.source_key in old.get("pending", {})
                ],
            }
        )
    if reviewed_events:
        data["reviewed_events"] = reviewed_events
    docs.update(views(data, docs))
    data["files"] = {
        name: digest(raw)
        for name, raw in docs.items()
        if not name.startswith("_archive/")
    }
    if resumed:
        old_files = {**old.get("previous_files", {}), **old_files}
    journal = inside(meta, "transaction.json")
    if confirm_event is not None:
        # Recheck after reading and rendering, immediately before publishing.
        # A stale confirmation never retires any previously active document.
        current_review = _review_state(cfg, meta, old)
        if current_review["event_id"] != confirm_event or old != _review_catalog(meta):
            raise ValueError("Pending review token is stale")
    changed = (
        migration
        or data
        != {k: v for k, v in old.items() if k not in ("checksum", "previous_files")}
        or journal.exists()
    )
    if changed:
        data["previous_files"] = old_files
        raw_catalog = seal(data)
        validate_catalog(data, cfg.output_dir)
        atomic_write(journal, raw_catalog)
    else:
        data["previous_files"] = old_files
    publish(meta, data, docs, actions)
    if changed:
        data.pop("previous_files")
        raw_catalog = seal(data)
        atomic_write(meta / "manifest.json", raw_catalog)
        atomic_write(meta / "manifest.mirror.json", raw_catalog)
        journal.unlink()
    finished = now_iso()
    totals = Counter(c.action for c in changes)
    report = SyncReport(
        stamp,
        finished,
        int(1000 * (time.monotonic() - t0)),
        len(entries),
        totals["added"],
        totals["updated"],
        totals["archived"],
        len(entries) - totals["added"] - totals["updated"],
        tuple(sorted(set(errors))),
        tuple(changes),
        str(cfg.output_dir),
    )
    atomic_write(meta / "last_run.json", encode(report.to_dict()))
    write_health(
        meta,
        finished,
        reports,
        list(report.errors),
        actions,
        len(pending),
        full or migration,
    )
    return report
