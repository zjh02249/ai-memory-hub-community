"""Explicit, local-only onboarding. A catalog entry is never an active source."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .audit import audit_archive
from .config import (
    SetupError,
    config_from_data,
    default_config_path,
    expand_path,
    require_sources,
    template_path,
)
from .storage import check_path, in_git_tree
from .sync_engine import run_sync


def _template() -> dict[str, Any]:
    raw = json.loads(template_path().read_bytes())
    sources = raw["sources"]
    if not sources or any(item.get("enabled") is not False for item in sources):
        raise SetupError("Expected a catalog with every source disabled.")
    return raw


def catalog() -> list[dict[str, str]]:
    """Describe templates without probing the user's filesystem."""
    return [
        {key: item[key] for key in ("id", "tool_label", "root", "category")}
        for item in _template()["sources"]
    ]


def _folder_spec(path: Path) -> dict[str, Any]:
    return {
        "id": "my-notes",
        "tool": "notes",
        "tool_label": "My notes",
        "adapter": "directory",
        "root": str(path),
        "category": "memory",
        "scope": "global",
        "include_exts": [".md", ".txt"],
        "enabled": True,
    }


def _chosen_path(value: str, label: str) -> Path:
    path = expand_path(value)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or path == path.parent
        or path == Path.home()
    ):
        raise SetupError(
            f"Choose a dedicated absolute {label} path, not an entire drive or home directory."
        )
    try:
        check_path(path)
    except ValueError:
        raise SetupError(
            f"Choose a local {label} path without links or redirects."
        ) from None
    return path


def initialize(
    requested: list[str],
    folder: str | None,
    output: str | None,
    config: str | None,
) -> tuple[Path, Path, int]:
    data = _template()
    choices = {spec["id"]: spec for spec in data["sources"]}
    if not requested and folder is None:
        raise SetupError(
            "Choose --source ID or --folder PATH. Run 'ai-memory-hub catalog' to list the IDs."
        )
    if set(requested) - choices.keys():
        raise SetupError(
            "Unknown source ID. Run 'ai-memory-hub catalog' to check the spelling."
        )
    if len(set(requested)) != len(requested):
        raise SetupError("Choose each source only once.")

    dest = _chosen_path(
        config if config is not None else str(default_config_path()), "configuration"
    )
    root = _chosen_path(output if output is not None else data["output_dir"], "archive")
    if dest.exists():
        raise SetupError(
            "Configuration already exists. Edit it locally or specify a new --config path."
        )
    for location in (dest, root):
        if in_git_tree(location):
            raise SetupError(
                "Keep the configuration and archive outside Git working trees."
            )
    if dest.is_relative_to(root) or root.is_relative_to(dest):
        raise SetupError("Keep the configuration outside the archive.")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise SetupError(
            "Choose an empty archive directory. Existing data was not changed."
        )

    chosen = [dict(choices[name], enabled=True) for name in requested]
    if folder is not None:
        extra = _chosen_path(folder, "notes")
        if not extra.is_dir():
            raise SetupError("The notes folder must already exist.")
        chosen.append(_folder_spec(extra))
    data.update(output_dir=str(root), sources=chosen)
    cfg = config_from_data(data, dest)
    for spec in cfg.sources:
        if dest.is_relative_to(spec.root) or spec.root.is_relative_to(dest):
            raise SetupError(
                "Keep local configuration separate from all selected sources."
            )
    try:
        require_sources(cfg)
    except ValueError:
        raise SetupError(
            "Choose a separate archive outside all selected sources."
        ) from None
    # Never silently replace an existing configuration, including concurrent init.
    contents = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    check_path(dest)
    fd = os.open(
        dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(contents)
    return dest, root, len(chosen)


def demo() -> dict[str, Any]:
    """Create two synthetic revisions in a temporary, disposable library."""
    with tempfile.TemporaryDirectory(prefix="memory-hub-demo-") as sandbox:
        base = Path(sandbox).resolve()
        folder = base / "notes"
        folder.mkdir()
        note = folder / "example.md"
        data = _template()
        data.update(output_dir=str(base / "archive"), sources=[_folder_spec(folder)])
        cfg = config_from_data(data, base / "unused.json")
        for line in ("Use short examples.", "Prefer short examples with a result."):
            note.write_text("# Writing preference\n\n" + line + "\n", encoding="utf-8")
            report = run_sync(cfg, force=True)
            if report.errors:
                raise SetupError("The isolated demonstration could not complete.")
        check = audit_archive(cfg)
        if not check["ok"] or check["entries"] != 1 or check["versions"] != 2:
            raise SetupError("The demonstration archive did not pass verification.")
        return {key: check[key] for key in ("entries", "versions", "objects", "ok")}
