"""Local filesystem boundaries shared by sync, watcher and backup."""

from __future__ import annotations

import os
import stat
import sys
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import Iterator

from .models import HubConfig


def check_path(path: Path, stop: Path | None = None) -> None:
    """Reject link traversal, including NTFS junctions and alternate streams."""
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("absolute local path required")
    for part in path.parts[1:]:
        if (
            ":" in part
            or part.endswith((" ", "."))
            or re.fullmatch(r"(?i)(?:CON|NUL|AUX|PRN|COM[0-9]|LPT[0-9])(?:\..*)?", part)
        ):
            raise ValueError("unsafe path component")
    for current in (path, *path.parents):
        if current == stop:
            break
        try:
            st = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 1024:
            raise ValueError("linked path refused")
        if stat.S_ISREG(st.st_mode) and st.st_nlink != 1:
            raise ValueError("hard-linked file refused")


def in_git_tree(path: Path) -> bool:
    """Treat both ordinary repositories and linked worktrees as publishable."""
    for parent in (path, *path.parents):
        if parent.name.casefold() == ".git":
            return True
        try:
            (parent / ".git").lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        return True
    return False


def validate_config(config: HubConfig) -> None:
    root = config.output_dir
    check_path(root)
    if root.parent == root or in_git_tree(root):
        raise ValueError("unsafe archive root")
    if config.private_data_dir is not None:
        check_path(config.private_data_dir)
        if in_git_tree(config.private_data_dir):
            raise ValueError("unsafe private directory")
    ids = set()
    for spec in config.sources:
        if spec.id in ids:
            raise ValueError("duplicate source identifier")
        ids.add(spec.id)
        source = spec.root.absolute()
        if ".." in source.parts or str(source).startswith(("//", "\\\\")):
            raise ValueError("invalid source root")
        if source.is_relative_to(root) or root.is_relative_to(source):
            raise ValueError("overlapping archive and source")
    meta = root / ".ai-memory-hub"
    check_path(meta, root)
    if in_git_tree(meta):
        raise ValueError("unsafe archive metadata directory")


def inside(root: Path, relative: str) -> Path:
    if not relative or Path(relative).is_absolute() or PureWindowsPath(relative).anchor:
        raise ValueError("relative archive path required")
    path = root / relative
    if not path.is_relative_to(root) or ".." in Path(relative).parts:
        raise ValueError("archive path escape")
    check_path(path, root)
    return path


def atomic_write(path: Path, data: bytes) -> None:
    check_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, prefix=".amh-"
    ) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_write_text(path: Path, content: str) -> None:
    atomic_write(path, content.encode("utf-8"))


@contextmanager
def file_lock(path: Path, timeout_seconds: float = 15.0) -> Iterator[None]:
    """Kernel lock survives slow scans and releases even on process death."""
    check_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    with path.open("a+b") as handle:
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("archive busy") from None
                time.sleep(0.05)
        yield


def sync_lock(meta_dir: Path, timeout_seconds: float = 15.0):
    return file_lock(meta_dir / "sync.lock", timeout_seconds)
