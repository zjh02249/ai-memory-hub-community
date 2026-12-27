"""Standalone, standard-library verification for AMH plaintext snapshots."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

FORMAT = "amh-plain-1"
MAX_INDEX_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024 * 1024
MAX_FILES = 100_000
CHUNK_BYTES = 1024 * 1024
MANIFEST = ".ai-memory-hub/manifest.json"
MIRROR = ".ai-memory-hub/manifest.mirror.json"
SHA = re.compile(r"[0-9a-f]{64}\Z")


def encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def safe_name(name: str) -> None:
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Unsafe backup path")
    if PurePosixPath(name).is_absolute() or any(
        part in ("", ".", "..")
        or part.rstrip(" .") != part
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", part)
        or any(ord(c) < 32 or c in '<>"|?*' for c in part)
        for part in name.split("/")
    ):
        raise ValueError("Unsafe backup path")


def file_hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(CHUNK_BYTES):
            result.update(block)
    return result.hexdigest()


def validate_manifest(
    manifest: dict[str, Any], hashes: dict[str, str]
) -> dict[str, int | str]:
    if manifest.get("schema_version") != 2 or not isinstance(
        manifest.get("entries"), list
    ):
        raise ValueError("Portable snapshots require a version 2 catalog")
    fingerprint = hashlib.sha256(
        encoded({k: v for k, v in manifest.items() if k != "checksum"})
    ).hexdigest()
    if fingerprint != manifest.get("checksum"):
        raise ValueError("Archive catalog checksum mismatch")
    entries = manifest["entries"]
    versions = manifest.get("versions")
    if len(entries) != manifest.get("entry_count") or not isinstance(versions, list):
        raise ValueError("Invalid archive catalog")
    if len({v["id"] for v in versions}) != len(versions):
        raise ValueError("Duplicate historical version")
    if hashes.get(MANIFEST) != hashes.get(MIRROR) or not hashes.get(MANIFEST):
        raise ValueError("Archive mirror mismatch")
    keys = {entry["source_key"] for entry in entries}
    if (
        len(keys) != len(entries)
        or not set(manifest.get("pending", {})).issubset(keys)
        or not set(manifest.get("protected_missing", [])).issubset(keys)
    ):
        raise ValueError("Invalid pending or current entry identity")
    history = {
        (version.get("source_key"), version["raw_sha256"]) for version in versions
    }
    for entry in entries:
        if (entry["source_key"], entry["raw_sha256"]) not in history or manifest[
            "files"
        ].get(entry["dest_rel_path"]) != entry["render_sha256"]:
            raise ValueError("Current entry lacks matching history or reading copy")
    for item in [*entries, *versions]:
        sha = item.get("raw_sha256", "")
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise ValueError("Invalid original hash")
        if hashes.get(f".ai-memory-hub/objects/{sha[:2]}/{sha}") != sha:
            raise ValueError("Historical original is missing or damaged")
        deleted = item.get("archive_rel_path")
        if deleted and hashes.get(deleted) != item.get("render_sha256"):
            raise ValueError("Deleted reading copy is missing or damaged")
    for name, sha in manifest.get("files", {}).items():
        safe_name(name)
        if hashes.get(name) != sha:
            raise ValueError("Archived file is missing or damaged")
    objects = {
        name: sha
        for name, sha in hashes.items()
        if name.startswith(".ai-memory-hub/objects/")
    }
    for name, sha in objects.items():
        if name != f".ai-memory-hub/objects/{sha[:2]}/{sha}":
            raise ValueError("Original object hash mismatch")
    return {
        "entries": len(entries),
        "versions": len(versions),
        "objects": len(objects),
        "pending": len(manifest.get("pending", {})),
        "fingerprint": fingerprint,
    }


def inspect_archive(
    archive: zipfile.ZipFile,
) -> tuple[dict[str, Any], dict[str, dict], dict[str, int | str]]:
    infos = archive.infolist()
    if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
        raise ValueError("Backup exceeds extraction budget")
    normalized: set[str] = set()
    for info in infos:
        safe_name(info.filename)
        key = info.filename.casefold()
        mode = info.external_attr >> 16
        if (
            key in normalized
            or info.is_dir()
            or info.flag_bits & 1
            or stat.S_ISLNK(mode)
        ):
            raise ValueError("Duplicate or invalid backup member")
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise ValueError("Non-regular backup member")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("Unsupported compression")
        normalized.add(key)
    for name in normalized:
        if any(
            str(p) in normalized for p in PurePosixPath(name).parents if str(p) != "."
        ):
            raise ValueError("Conflicting backup paths")
    if archive.getinfo("catalog.json").file_size > MAX_INDEX_BYTES:
        raise ValueError("Backup catalog is too large")
    catalog = json.loads(archive.read("catalog.json"))
    if catalog.get("encryption") != "none":
        raise ValueError("Unexpected encryption mode")
    if catalog.get("format") != FORMAT or not isinstance(catalog.get("files"), list):
        raise ValueError("Unsupported backup format")
    if not re.fullmatch(r"[0-9a-f]{32}", catalog.get("snapshot_id", "")):
        raise ValueError("Invalid snapshot identity")
    expected: dict[str, dict] = {}
    for item in catalog["files"]:
        name, size, sha = item["path"], item["size"], item["sha256"]
        safe_name(name)
        if (
            name in expected
            or type(size) is not int
            or size < 0
            or not isinstance(sha, str)
            or not SHA.fullmatch(sha)
        ):
            raise ValueError("Invalid backup inventory")
        expected[name] = item
    if set(archive.namelist()) != set(expected) | {"catalog.json", "checksums.sha256"}:
        raise ValueError("Backup inventory is incomplete")
    hashes: dict[str, str] = {}
    manifest = None
    version_export = None
    for name, item in expected.items():
        info = archive.getinfo(name)
        if info.file_size != item["size"]:
            raise ValueError("Backup size mismatch")
        capture = name in (MANIFEST, "exports/versions.jsonl")
        if capture and info.file_size > MAX_INDEX_BYTES:
            raise ValueError("Backup metadata is too large")
        hasher = hashlib.sha256()
        raw = bytearray()
        actual = 0
        with archive.open(info) as source:
            while block := source.read(CHUNK_BYTES):
                actual += len(block)
                if actual > item["size"]:
                    raise ValueError("Backup size mismatch")
                hasher.update(block)
                if capture:
                    raw.extend(block)
        if actual != item["size"] or hasher.hexdigest() != item["sha256"]:
            raise ValueError("Backup content hash mismatch")
        hashes[name] = hasher.hexdigest()
        if name == MANIFEST:
            manifest = json.loads(raw)
        if name == "exports/versions.jsonl":
            version_export = [json.loads(line) for line in raw.splitlines()]
    if not isinstance(manifest, dict) or version_export != manifest.get("versions"):
        raise ValueError("Historical export is incomplete")
    for required in (
        "README-恢复说明.txt",
        "verify.py",
        "INDEX.md",
        "exports/memories.jsonl",
    ):
        if required not in hashes:
            raise ValueError("Required portable content is missing")
    expected_checks = "".join(
        f"{sha}  {name}\n" for name, sha in sorted(hashes.items())
    ).encode()
    expected_checks += f"{hashlib.sha256(archive.read('catalog.json')).hexdigest()}  catalog.json\n".encode()
    if (
        archive.getinfo("checksums.sha256").file_size > MAX_INDEX_BYTES
        or archive.read("checksums.sha256") != expected_checks
    ):
        raise ValueError("Backup checksum list mismatch")
    summary = validate_manifest(manifest, hashes)
    if catalog.get("fingerprint") != summary["fingerprint"]:
        raise ValueError("Backup fingerprint mismatch")
    return (
        catalog,
        expected,
        {
            **summary,
            "snapshot_id": catalog["snapshot_id"],
            "verified": "ok",
            "encryption": "none",
            "files": len(infos),
        },
    )


def verify(path: Path) -> dict[str, int | str]:
    try:
        marker = path.with_suffix(path.suffix + ".sha256")
        if marker.exists():
            if marker.stat().st_size > 256 or marker.read_text(
                "ascii"
            ).strip() != file_hash(path):
                raise ValueError("Backup completion checksum mismatch")
        with zipfile.ZipFile(path) as archive:
            return inspect_archive(archive)[2]
    except (
        zipfile.BadZipFile,
        KeyError,
        TypeError,
        AttributeError,
        UnicodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Invalid or damaged portable backup") from exc


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("Usage: python verify.py <snapshot.amh.zip>")
        print(json.dumps(verify(Path(sys.argv[1])), ensure_ascii=False))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
