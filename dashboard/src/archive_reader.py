"""Read-only, standard-library bridge for a single explicitly selected archive.

The caller owns process isolation and presents returned text without executing it.
Nothing is written to the archive or to a persistent cache.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from collections import OrderedDict
from io import TextIOWrapper
from pathlib import Path
from typing import cast

MAX_MANIFEST = 32 * 1024 * 1024
MAX_OBJECT = 8 * 1024 * 1024
MAX_CACHE = 32 * 1024 * 1024
MAX_SEARCH = 128 * 1024 * 1024
MAX_COMMAND = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
ENCODINGS = {"utf-8", "utf-8-sig", "utf-16", "gb18030", "utf-8-replace"}


class ReaderError(ValueError):
    """An intentionally fixed, non-sensitive protocol error code."""


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def identifier(value: str) -> str:
    return digest(value.encode("utf-8"))


def check_path(path: Path) -> None:
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ReaderError("unsafe_path")
    for part in path.parts[1:]:
        if (
            part in (".", "..")
            or ":" in part
            or part.endswith((" ", "."))
            or re.fullmatch(r"(?i)(CON|NUL|AUX|PRN|COM[0-9]|LPT[0-9])(?:\..*)?", part)
        ):
            raise ReaderError("unsafe_path")
    for current in (path, *path.parents):
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ReaderError("unsafe_path")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ReaderError("unsafe_path")


def read_file(path: Path, limit: int) -> bytes:
    check_path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ReaderError("unsafe_path")
    if before.st_size > limit:
        raise ReaderError("too_large")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not os.path.samestat(before, opened) or opened.st_nlink != 1:
            raise ReaderError("archive_changed")
        content = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
    check_path(path)
    if (
        len(content) > limit
        or len(content) != before.st_size
        or after.st_size != before.st_size
        or after.st_mtime_ns != before.st_mtime_ns
        or not os.path.samestat(before, path.lstat())
    ):
        raise ReaderError("archive_changed")
    return content


def no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReaderError("invalid_catalog")
        result[key] = value
    return result


def string(row: dict, key: str, default: str = "") -> str:
    value = row.get(key, default)
    if not isinstance(value, str) or len(value) > 65536:
        raise ReaderError("invalid_catalog")
    # Lone surrogates must never escape as invalid UTF-8 on the pipe.
    value.encode("utf-8")
    return value


def reference(row: dict) -> tuple[str, str, int]:
    if not isinstance(row, dict):
        raise ReaderError("invalid_catalog")
    sha = string(row, "raw_sha256")
    encoding = string(row, "encoding")
    size = row.get("size_bytes")
    if not HEX.fullmatch(sha) or encoding not in ENCODINGS:
        raise ReaderError("invalid_catalog")
    if type(size) is not int or size < 0:
        raise ReaderError("invalid_catalog")
    return sha, encoding, size


class ArchiveReader:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.meta = self.root / ".ai-memory-hub"
        self.index: dict | None = None
        self.entries: dict[str, tuple[str, str, int]] = {}
        self.versions: dict[tuple[str, str], tuple[str, str, int]] = {}
        self.cache: OrderedDict[tuple[str, str], tuple[str, int]] = OrderedDict()
        self.cache_size = 0

    def _clear(self) -> None:
        self.index = None
        self.entries.clear()
        self.versions.clear()
        self.cache.clear()
        self.cache_size = 0

    def _committed(self) -> None:
        check_path(self.meta)
        try:
            (self.meta / "transaction.json").lstat()
        except FileNotFoundError:
            return
        raise ReaderError("archive_busy")

    def refresh(self) -> dict:
        self._clear()
        self._committed()
        path = self.meta / "manifest.json"
        raw = read_file(path, MAX_MANIFEST)
        if read_file(self.meta / "manifest.mirror.json", MAX_MANIFEST) != raw:
            raise ReaderError("catalog_mismatch")
        data = json.loads(raw, object_pairs_hook=no_duplicates)
        if not isinstance(data, dict) or data.get("schema_version") != 2:
            raise ReaderError("unsupported_schema")
        sealed = json.dumps(
            {k: v for k, v in data.items() if k != "checksum"},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if digest(sealed) != data.get("checksum"):
            raise ReaderError("catalog_checksum")
        rows, history = data.get("entries"), data.get("versions")
        if (
            not isinstance(rows, list)
            or not isinstance(history, list)
            or len(rows) > 50000
            or len(history) > 250000
            or type(data.get("entry_count")) is not int
            or len(rows) != data["entry_count"]
        ):
            raise ReaderError("invalid_catalog")
        entries: dict[str, tuple[str, str, int]] = {}
        versions: dict[tuple[str, str], tuple[str, str, int]] = {}
        by_entry: dict[str, list[dict]] = {}
        known: set[str] = set()
        for version in history:
            ref = reference(version)
            source = string(version, "source_key")
            version_id = string(version, "id")
            if not source or not version_id or version_id in known:
                raise ReaderError("invalid_catalog")
            known.add(version_id)
            eid, vid = identifier(source), identifier(version_id)
            versions[eid, vid] = ref
            by_entry.setdefault(eid, []).append(
                {
                    "id": vid,
                    "timestamp": string(version, "timestamp"),
                    "event": string(version, "event"),
                    "size": ref[2],
                }
            )
        result = []
        for row in rows:
            ref = reference(row)
            source = string(row, "source_key")
            eid = identifier(source)
            if not source or eid in entries:
                raise ReaderError("invalid_catalog")
            tags = row.get("tags", [])
            if not isinstance(tags, list) or len(tags) > 1024:
                raise ReaderError("invalid_catalog")
            for tag in tags:
                string({"tag": tag}, "tag")
            history_rows = by_entry.get(eid, [])
            if not any(versions[eid, v["id"]] == ref for v in history_rows):
                raise ReaderError("invalid_catalog")
            entries[eid] = ref
            result.append(
                {
                    "id": eid,
                    "title": string(row, "title"),
                    "summary": string(row, "summary"),
                    "tool": string(row, "tool_label", string(row, "tool")),
                    "category": string(row, "category"),
                    "project": string(row, "project"),
                    "tags": tags,
                    "size": ref[2],
                    "updatedAt": string(row, "source_mtime_iso"),
                    "versions": sorted(
                        reversed(history_rows),
                        key=lambda v: v["timestamp"],
                        reverse=True,
                    ),
                }
            )
        self._committed()
        if read_file(path, MAX_MANIFEST) != raw:
            raise ReaderError("archive_changed")
        index = {
            "ok": True,
            "updatedAt": string(data, "updated_at"),
            "versionCount": len(history),
            "entries": result,
        }
        self.entries, self.versions, self.index = entries, versions, index
        return index

    def _body(self, ref: tuple[str, str, int]) -> tuple[str, str]:
        sha, encoding, size = ref
        if size > MAX_OBJECT:
            raise ReaderError("too_large")
        raw = read_file(self.meta / "objects" / sha[:2] / sha, MAX_OBJECT)
        if len(raw) != size or digest(raw) != sha:
            raise ReaderError("object_checksum")
        key = sha, encoding
        cached = self.cache.get(key)
        if cached is not None:
            self.cache.move_to_end(key)
            return cached[0], encoding
        if encoding == "utf-8-replace":
            body = raw.decode("utf-8", errors="replace")
        else:
            body = raw.decode(encoding, errors="strict")
        cost = max(1, len(body) * 4)
        while self.cache and self.cache_size + cost > MAX_CACHE:
            _, (_, previous) = self.cache.popitem(last=False)
            self.cache_size -= previous
        if cost <= MAX_CACHE:
            self.cache[key] = body, cost
            self.cache_size += cost
        return body, encoding

    def read(self, entry_id: str, version_id: str) -> dict:
        self._committed()
        if self.index is None:
            raise ReaderError("index_required")
        if not HEX.fullmatch(entry_id) or entry_id not in self.entries:
            raise ReaderError("not_found")
        if version_id == "current":
            ref = self.entries[entry_id]
        elif HEX.fullmatch(version_id) and (entry_id, version_id) in self.versions:
            ref = self.versions[entry_id, version_id]
        else:
            raise ReaderError("not_found")
        body, encoding = self._body(ref)
        self._committed()
        return {"ok": True, "body": body, "encoding": encoding}

    def search(self, query: str) -> dict:
        self._committed()
        if self.index is None:
            raise ReaderError("index_required")
        if not query.strip() or len(query) > 1024:
            raise ReaderError("invalid_query")
        query = query.casefold()
        matches: list[str] = []
        seen: dict[tuple[str, str, int], bool | None] = {}
        skipped, consumed = 0, 0
        for eid, ref in self.entries.items():
            if ref not in seen:
                if ref[2] > MAX_OBJECT or consumed + ref[2] > MAX_SEARCH:
                    seen[ref] = None
                else:
                    consumed += ref[2]
                    try:
                        seen[ref] = query in self._body(ref)[0].casefold()
                    except (ReaderError, OSError, UnicodeError):
                        seen[ref] = None
            if seen[ref] is None:
                skipped += 1
            elif seen[ref]:
                matches.append(eid)
        self._committed()
        return {"ok": True, "ids": matches, "skipped": skipped}

    def dispatch(self, command: str) -> dict:
        try:
            if command == "refresh" or (command == "index" and self.index is None):
                return self.refresh()
            if command == "index":
                self._committed()
                assert self.index is not None
                return self.index
            parts = command.split(" ")
            if len(parts) == 3 and parts[0] == "read":
                return self.read(parts[1], parts[2])
            if len(parts) == 2 and parts[0] == "search":
                try:
                    query = bytes.fromhex(parts[1]).decode("utf-8")
                except (ValueError, UnicodeError):
                    raise ReaderError("invalid_query") from None
                return self.search(query)
            raise ReaderError("invalid_command")
        except ReaderError as exc:
            return {"ok": False, "error": str(exc)}
        except FileNotFoundError:
            return {"ok": False, "error": "missing_file"}
        except PermissionError:
            return {"ok": False, "error": "permission_denied"}
        except UnicodeError:
            return {"ok": False, "error": "invalid_encoding"}
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return {"ok": False, "error": "invalid_catalog"}
        except OSError:
            return {"ok": False, "error": "read_failed"}


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    cast(TextIOWrapper, sys.stdin).reconfigure(encoding="utf-8", errors="strict")
    cast(TextIOWrapper, sys.stdout).reconfigure(encoding="utf-8", errors="strict")
    reader = ArchiveReader(Path(sys.argv[1]))
    while True:
        try:
            line = sys.stdin.readline(MAX_COMMAND + 1)
        except UnicodeError:
            print('{"ok":false,"error":"invalid_command"}', flush=True)
            break
        if not line:
            break
        if len(line) > MAX_COMMAND:
            try:
                while line and not line.endswith("\n"):
                    line = sys.stdin.readline(MAX_COMMAND + 1)
            except UnicodeError:
                print('{"ok":false,"error":"invalid_command"}', flush=True)
                break
            response = {"ok": False, "error": "invalid_command"}
        else:
            command = line.rstrip("\r\n")
            if command == "quit":
                break
            response = reader.dispatch(command)
        print(
            json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
