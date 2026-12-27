"""Explicit, fail-closed whole-package copy. No network client or automatic upload."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from . import snapshots
from .models import HubConfig
from .portable import verify_portable
from .portable_verify import MANIFEST, file_hash
from .storage import check_path, in_git_tree, validate_config


def transfer(
    config: HubConfig, path: Path, policy: Path, *, apply: bool = False
) -> dict[str, Any]:
    validate_config(config)
    path = path.absolute()
    check_path(path)
    check_path(policy.absolute())
    rules = json.loads(policy.read_bytes())
    dest = Path(rules["destination"])
    check_path(dest)
    if in_git_tree(dest):
        raise ValueError("unsafe private directory")
    if not dest.is_dir() or ".." in dest.parts or dest == dest.parent:
        raise ValueError("An existing dedicated directory is required")
    for item in (config.output_dir, path.parent, *(s.root for s in config.sources)):
        if dest.is_relative_to(item.resolve()) or item.resolve().is_relative_to(dest):
            raise ValueError("Overlapping destination")
    scope = rules["scope"]
    if (
        scope not in ("personal", "company")
        or rules.get("allow_full_plaintext") is not True
    ):
        raise ValueError("Whole plaintext package not approved")
    if not path.name.endswith(".amh.zip") or not Path(str(path) + ".sha256").is_file():
        raise ValueError("Incomplete snapshot")
    info = verify_portable(path)
    sha = file_hash(path)
    if sha != rules["sha256"]:
        raise ValueError("Package changed")
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read(MANIFEST))
        catalog = json.loads(archive.read("catalog.json"))
    # History and source status can disclose data even when current rows are empty.
    sources = {e.get("source_id") for e in manifest["entries"] + manifest["versions"]}
    sources.update(
        row.get("id") for row in catalog.get("source_health", {}).get("sources", [])
    )
    allowed = rules["source_scopes"]
    if (
        not sources
        or not all(sources)
        or set(allowed) != sources
        or any(allowed[s] != scope for s in sources)
    ):
        raise ValueError("Unclassified or mixed package")
    target = dest / path.name
    marker = Path(str(target) + ".sha256")
    for item in (target, marker):
        check_path(item)
        if item.exists():
            raise FileExistsError("Destination is occupied")
    result = {
        "copied": False,
        "scope": scope,
        "source_count": len(sources),
        "snapshot_id": info["snapshot_id"],
        "sha256": sha,
        "bytes": path.stat().st_size,
        "destination": str(dest),
        "remote_verified": False,
    }
    if not apply:
        return result
    if shutil.disk_usage(dest).free < path.stat().st_size + 1024 * 1024:
        raise OSError("Insufficient space")
    tmp = dest / (uuid.uuid4().hex + ".incomplete")
    # Reopening an approved path directly into a sync directory could expose
    # different bytes before a late checksum failure. First pin a private copy.
    with tempfile.TemporaryFile(
        dir=snapshots.private_snapshot_dir(config, create=True)
    ) as pinned:
        check_path(path)
        with path.open("rb") as source:
            shutil.copyfileobj(source, pinned)
        pinned.seek(0)
        check = hashlib.sha256()
        while block := pinned.read(1024 * 1024):
            check.update(block)
        if check.hexdigest() != sha:
            raise ValueError("Source changed after authorization")
        pinned.seek(0)
        check_path(dest)
        with tmp.open("xb") as output:
            shutil.copyfileobj(pinned, output)
            output.flush()
            os.fsync(output.fileno())
    if file_hash(tmp) != sha or verify_portable(tmp) != info:
        raise ValueError("Copied bytes do not match")
    if os.name == "nt":
        tmp.rename(target)  # No overwrite on Windows.
    else:
        os.link(tmp, target)
        tmp.unlink()
    with marker.open("x", encoding="ascii") as output_text:
        output_text.write(sha + "\n")
        output_text.flush()
        os.fsync(output_text.fileno())
    if verify_portable(target) != info or file_hash(target) != sha:
        raise ValueError("Destination verification failed")
    return {**result, "copied": True}
