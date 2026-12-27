from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .models import HubConfig, SourceSpec, WatchConfig
from .storage import validate_config


class SetupError(ValueError):
    """A fixed, safe-to-display hint for a local setup problem."""


def default_config_path() -> Path:
    return Path.home() / ".ai-memory-hub-community" / "config.json"


def template_path() -> Path:
    return Path(__file__).with_name("sources.default.json")


def require_sources(config: HubConfig) -> None:
    if not any(s.enabled and s.adapter != "pending" for s in config.sources):
        raise SetupError(
            "No sources enabled. Run 'ai-memory-hub catalog' and enable a source in your existing configuration."
        )
    validate_config(config)


def expand_path(raw: str) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw))
    return Path(expanded)


def _parse_source(item: dict[str, Any]) -> SourceSpec:
    enabled = item.get("enabled", True)
    if not isinstance(enabled, bool):
        raise SetupError("Source enabled must be a JSON boolean (true or false).")
    raw_root = item.get("root")
    if not isinstance(raw_root, str) or not raw_root.strip():
        raise SetupError("Each source needs a non-empty root.")
    source_root = expand_path(raw_root)
    if (
        not source_root.is_absolute()
        or ".." in source_root.parts
        or source_root == source_root.parent
    ):
        raise SetupError(
            "Source roots must be absolute local paths below a drive root."
        )
    exts = tuple(
        ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        for ext in item.get("include_exts", [".md"])
    )
    return SourceSpec(
        id=str(item["id"]),
        tool=str(item["tool"]),
        tool_label=str(item.get("tool_label", item["tool"])),
        adapter=str(item.get("adapter", "directory")),
        root=source_root,
        category=str(item.get("category", "memory")),
        scope=str(item.get("scope", "global")),
        include_exts=exts,
        exclude_dirs=tuple(item.get("exclude_dirs", ())),
        exclude_globs=tuple(item.get("exclude_globs", ())),
        max_depth=item.get("max_depth"),
        enabled=enabled,
    )


def load_config(
    config_path: str | Path | None = None,
    output_dir_override: str | Path | None = None,
) -> HubConfig:
    path = (
        Path(config_path).expanduser().absolute()
        if config_path
        else default_config_path()
    )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise SetupError(
            "No configuration found. Try 'ai-memory-hub demo' or run 'ai-memory-hub catalog' and 'ai-memory-hub init --source ID'."
        ) from None
    return config_from_data(data, path, output_dir_override)


def config_from_data(
    data: dict[str, Any],
    path: Path,
    output_dir_override: str | Path | None = None,
) -> HubConfig:
    if not isinstance(data, dict) or not isinstance(data.get("sources", []), list):
        raise SetupError("Expected a JSON configuration object with a sources list.")

    watch_raw = data.get("watch", {})
    portable = watch_raw.get("portable_snapshots", False)
    if not isinstance(portable, bool):
        raise ValueError("portable_snapshots must be a boolean")
    watch = WatchConfig(
        portable_snapshots=portable,
        portable_snapshot_location=watch_raw.get(
            "portable_snapshot_location", "private"
        ),
        poll_interval_seconds=float(watch_raw.get("poll_interval_seconds", 2.0)),
        debounce_seconds=float(watch_raw.get("debounce_seconds", 1.5)),
        reconcile_interval_seconds=float(
            watch_raw.get("reconcile_interval_seconds", 60.0)
        ),
    )

    output_raw = (
        str(output_dir_override)
        if output_dir_override is not None
        else data.get("output_dir", "~/AI-Memory-Archive")
    )
    if not isinstance(output_raw, str) or not output_raw.strip():
        raise SetupError("Choose a dedicated archive directory.")
    output_dir = expand_path(output_raw)
    if not output_dir.is_absolute() or ".." in output_dir.parts:
        raise SetupError("The archive directory must be an absolute path.")
    private_data_dir = None
    if "private_data_dir" in data:
        location = data["private_data_dir"]
        if not isinstance(location, str) or not location.strip():
            raise ValueError("private_data_dir must be an absolute local directory")
        private_data_dir = expand_path(location)
        if not private_data_dir.is_absolute() or ".." in private_data_dir.parts:
            raise ValueError("private_data_dir must be an absolute local directory")

    aliases: dict[str, tuple[str, ...]] = {}
    for canonical, raw_list in data.get("project_aliases", {}).items():
        aliases[str(canonical)] = tuple(str(x).lower() for x in raw_list)

    sources = tuple(_parse_source(item) for item in data.get("sources", []))

    return HubConfig(
        output_dir=output_dir,
        watch=watch,
        archive_deleted=bool(data.get("archive_deleted", True)),
        max_changelog_entries=int(data.get("max_changelog_entries", 500)),
        global_exclude_dirs=tuple(str(x) for x in data.get("global_exclude_dirs", ())),
        global_exclude_globs=tuple(
            str(x) for x in data.get("global_exclude_globs", ())
        ),
        project_aliases=aliases,
        sources=sources,
        config_path=path,
        private_data_dir=private_data_dir,
    )
