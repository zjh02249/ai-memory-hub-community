from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SourceSpec:
    id: str
    tool: str
    tool_label: str
    adapter: str
    root: Path
    category: str = "memory"
    scope: str = "global"
    include_exts: tuple[str, ...] = (".md",)
    exclude_dirs: tuple[str, ...] = ()
    exclude_globs: tuple[str, ...] = ()
    max_depth: int | None = None
    enabled: bool = True


@dataclass(frozen=True)
class WatchConfig:
    poll_interval_seconds: float = 2.0
    debounce_seconds: float = 1.5
    reconcile_interval_seconds: float = 60.0
    portable_snapshots: bool = False
    portable_snapshot_location: str = "private"

    def __post_init__(self) -> None:
        if self.portable_snapshot_location not in ("private", "archive"):
            raise ValueError("portable_snapshot_location must be private or archive")


@dataclass(frozen=True)
class HubConfig:
    output_dir: Path
    watch: WatchConfig
    archive_deleted: bool
    max_changelog_entries: int
    global_exclude_dirs: tuple[str, ...]
    global_exclude_globs: tuple[str, ...]
    project_aliases: dict[str, tuple[str, ...]]
    sources: tuple[SourceSpec, ...]
    config_path: Path | None = None
    private_data_dir: Path | None = None


@dataclass(frozen=True)
class DiscoveredFile:
    source_id: str
    tool: str
    tool_label: str
    source_path: Path
    relative_key: str
    category: str
    scope: str
    project: str
    subcategory: str = ""
    size_bytes: int = 0
    mtime_ns: int = 0


@dataclass(frozen=True)
class ParsedMemory:
    discovered: DiscoveredFile
    title: str
    summary: str
    body: str
    raw_sha256: str
    body_sha256: str
    original_frontmatter: dict[str, Any] = field(default_factory=dict)
    tags: tuple[str, ...] = ()
    is_markdown: bool = True
    source_ext: str = ".md"
    encoding: str = "utf-8"


@dataclass(frozen=True)
class ManifestEntry:
    source_key: str
    source_id: str
    tool: str
    tool_label: str
    source_path: str
    dest_rel_path: str
    title: str
    summary: str
    category: str
    scope: str
    project: str
    subcategory: str
    raw_sha256: str
    body_sha256: str
    source_mtime_iso: str
    synced_at: str
    size_bytes: int
    tags: tuple[str, ...] = ()
    render_version: int = 1
    encoding: str = ""
    source_mtime_ns: int = 0
    render_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_key": self.source_key,
            "source_id": self.source_id,
            "tool": self.tool,
            "tool_label": self.tool_label,
            "source_path": self.source_path,
            "dest_rel_path": self.dest_rel_path,
            "title": self.title,
            "summary": self.summary,
            "category": self.category,
            "scope": self.scope,
            "project": self.project,
            "subcategory": self.subcategory,
            "raw_sha256": self.raw_sha256,
            "body_sha256": self.body_sha256,
            "source_mtime_iso": self.source_mtime_iso,
            "synced_at": self.synced_at,
            "size_bytes": self.size_bytes,
            "tags": list(self.tags),
            "render_version": self.render_version,
            "encoding": self.encoding,
            "source_mtime_ns": self.source_mtime_ns,
            "render_sha256": self.render_sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ManifestEntry:
        return cls(
            source_key=str(data["source_key"]),
            source_id=str(data["source_id"]),
            tool=str(data["tool"]),
            tool_label=str(data.get("tool_label", data["tool"])),
            source_path=str(data["source_path"]),
            dest_rel_path=str(data["dest_rel_path"]),
            title=str(data["title"]),
            summary=str(data.get("summary", "")),
            category=str(data.get("category", "memory")),
            scope=str(data.get("scope", "global")),
            project=str(data.get("project", "_global")),
            subcategory=str(data.get("subcategory", "")),
            raw_sha256=str(data["raw_sha256"]),
            body_sha256=str(data.get("body_sha256", data["raw_sha256"])),
            source_mtime_iso=str(data.get("source_mtime_iso", "")),
            synced_at=str(data.get("synced_at", "")),
            size_bytes=int(data.get("size_bytes", 0)),
            tags=tuple(data.get("tags", ())),
            render_version=int(data.get("render_version", 1)),
            encoding=str(data.get("encoding", "")),
            source_mtime_ns=int(data.get("source_mtime_ns", 0)),
            render_sha256=str(data.get("render_sha256", "")),
        )


@dataclass(frozen=True)
class ChangeRecord:
    action: str  # "added" | "updated" | "archived" | "moved"
    tool: str
    tool_label: str
    title: str
    project: str
    category: str
    dest_rel_path: str
    source_path: str
    timestamp: str
    archive_rel_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "tool": self.tool,
            "tool_label": self.tool_label,
            "title": self.title,
            "project": self.project,
            "category": self.category,
            "dest_rel_path": self.dest_rel_path,
            "source_path": self.source_path,
            "timestamp": self.timestamp,
            "archive_rel_path": self.archive_rel_path,
        }


@dataclass(frozen=True)
class SyncReport:
    started_at: str
    finished_at: str
    duration_ms: int
    total_active: int
    added: int
    updated: int
    archived: int
    unchanged: int
    errors: tuple[str, ...]
    changes: tuple[ChangeRecord, ...]
    output_dir: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "total_active": self.total_active,
            "added": self.added,
            "updated": self.updated,
            "archived": self.archived,
            "unchanged": self.unchanged,
            "errors": list(self.errors),
            "changes": [c.to_dict() for c in self.changes],
            "output_dir": self.output_dir,
        }
