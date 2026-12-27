"""Local current-user DPAPI backups. No source files are ever written."""

from __future__ import annotations

import ctypes
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from .models import HubConfig
from .ledger import digest, encode
from .storage import check_path, in_git_tree, sync_lock, validate_config

CHUNK_BYTES = 1024 * 1024
MAX_INDEX_BYTES = 32 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RISK = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*[\"']?[^\s\"']{12,}",
    re.I,
)


def _dpapi(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise OSError("Encrypted local backups require Windows DPAPI")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    operation = api.CryptUnprotectData if decrypt else api.CryptProtectData
    operation.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(Blob),
    ]
    operation.restype = ctypes.c_int
    if not operation(
        ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)
    ):
        raise OSError("DPAPI operation failed")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(result.data, 0, result.size)
        kernel.LocalFree(result.data)
        ctypes.memset(buffer, 0, len(data))


def _no_links(path: Path) -> None:
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError("Links and Windows reparse points are not allowed")


def _private_root(config: HubConfig | None = None) -> Path:
    if os.name != "nt":
        raise OSError("Private storage requires Windows")
    if config is not None and config.private_data_dir is not None:
        root = config.private_data_dir
        check_path(root)
        if root == root.parent:
            raise ValueError("A dedicated private directory is required")
        if not root.exists():
            raise FileNotFoundError("Configured private directory is missing")
        if not root.is_dir():
            raise NotADirectoryError("Private directory is occupied")
        resolved = root.resolve()
        if resolved.is_relative_to(config.output_dir.resolve()):
            raise ValueError("Private storage overlaps the archive")
        for spec in config.sources:
            source = spec.root.resolve()
            if resolved.is_relative_to(source) or source.is_relative_to(resolved):
                raise ValueError("Private storage overlaps a source")
    else:
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x001C, None, 0, buffer):
            raise OSError("Cannot locate local application data")
        root = Path(buffer.value) / "AI-Memory-Hub-Community"
        _no_links(root)
    if in_git_tree(root):
        raise ValueError("unsafe private directory")
    if ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) != 3:
        raise ValueError("Backup location must be on a local fixed disk")
    for variable in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        synced = os.environ.get(variable)
        if synced and root.is_relative_to(Path(synced).resolve()):
            raise ValueError("Cloud-synchronized backup location is not allowed")
    if config is None or config.private_data_dir is None:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _secure_directory(root: Path) -> None:
    _no_links(root)
    if in_git_tree(root):
        raise ValueError("unsafe private directory")
    root.mkdir(parents=True, exist_ok=True)
    # Replace the ACL as a whole, including unexpected explicit grants.
    script = """
$ErrorActionPreference = 'Stop'
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
foreach ($identity in @($sid, [Security.Principal.SecurityIdentifier]'S-1-5-18')) {
    $rule = New-Object Security.AccessControl.FileSystemAccessRule($identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
[IO.Directory]::SetAccessControl($env:AMH_PRIVATE_DIRECTORY, $acl)
"""
    environment = dict(os.environ, AMH_PRIVATE_DIRECTORY=str(root))
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        env=environment,
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _safe_relative(name: str) -> Path:
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Unsafe backup path")
    parts = name.split("/")
    if PurePosixPath(name).is_absolute() or any(
        part in ("", ".", "..")
        or part.rstrip(" .") != part
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", part)
        or any(ord(char) < 32 or char in '<>"|?*' for char in part)
        for part in parts
    ):
        raise ValueError("Unsafe backup path")
    return Path(*parts)


def is_snapshot_file(relative: Path) -> bool:
    """Reserve only the generated pairs in the library's top-level backups folder."""
    return relative.parent == Path("backups") and bool(
        re.fullmatch(r"archive-[0-9a-f]{32}\.amh\.zip(?:\.sha256)?", relative.name, re.I)
    )


def _files(root: Path) -> list[Path]:
    _no_links(root)
    result = []

    def fail_scan(error: OSError) -> None:
        raise OSError("Archive scan failed") from error

    for base, directories, files in os.walk(root, followlinks=False, onerror=fail_scan):
        directories[:] = sorted(
            d for d in directories if d not in (".git", ".omx", "__pycache__")
        )
        for directory in directories:
            _no_links(Path(base) / directory)
        for name in sorted(files):
            path = Path(base) / name
            _no_links(path)
            rel = path.relative_to(root)
            if is_snapshot_file(rel):
                continue
            if rel.parts[0] == ".ai-memory-hub" and (
                name.endswith((".lock", ".pid", ".tmp", ".log", ".log.old"))
            ):
                continue
            if not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("Archive contains a non-regular file")
            _safe_relative(rel.as_posix())
            result.append(path)
    return result


def _manifest_summary(
    manifest: dict[str, Any], hashes: dict[str, str]
) -> dict[str, int]:
    _validate_manifest(manifest)
    versions = manifest.get("versions", [])
    if not isinstance(versions, list) or not isinstance(manifest.get("entries"), list):
        raise ValueError("Invalid archive manifest")
    objects = {
        name: value
        for name, value in hashes.items()
        if name.startswith(".ai-memory-hub/objects/")
    }
    for name, value in objects.items():
        if name != f".ai-memory-hub/objects/{value[:2]}/{value}":
            raise ValueError("Original object hash mismatch")
    for version in versions:
        digest = version.get("raw_sha256", "")
        if (
            not _SHA.fullmatch(digest)
            or hashes.get(f".ai-memory-hub/objects/{digest[:2]}/{digest}") != digest
        ):
            raise ValueError("Historical original is missing or damaged")
    for version in versions:
        name = version.get("archive_rel_path")
        if name and hashes.get(name) != version.get("render_sha256"):
            raise ValueError("Archived file is missing or damaged")
    if (
        manifest.get("schema_version") == 2
        and ".ai-memory-hub/manifest.mirror.json" in hashes
    ):
        if (
            hashes[".ai-memory-hub/manifest.mirror.json"]
            != hashes[".ai-memory-hub/manifest.json"]
        ):
            raise ValueError("Archive catalog checksum mismatch")
    for name, expected in manifest.get("files", {}).items():
        _safe_relative(name)
        if hashes.get(name) != expected:
            raise ValueError("Archived file is missing or damaged")
    return {
        "files": len(hashes),
        "objects": len(objects),
        "versions": len(versions),
        "entries": len(manifest["entries"]),
    }


def _validate_manifest(manifest: dict[str, Any]) -> None:
    schema = manifest.get("schema_version")
    if schema not in (1, 2) or not isinstance(manifest.get("entries"), list):
        raise ValueError("Invalid archive manifest")
    if len(manifest["entries"]) != manifest.get("entry_count"):
        raise ValueError("Invalid archive entry count")
    if schema == 2:
        if digest(
            encode({k: v for k, v in manifest.items() if k != "checksum"})
        ) != manifest.get("checksum"):
            raise ValueError("Archive catalog checksum mismatch")
        versions = manifest.get("versions")
        if not isinstance(versions, list) or len({v["id"] for v in versions}) != len(
            versions
        ):
            raise ValueError("Invalid archive versions")


def _read_member(archive: zipfile.ZipFile, name: str, limit: int) -> bytes:
    info = archive.getinfo(name)
    if info.file_size > limit or info.compress_type != zipfile.ZIP_STORED:
        raise ValueError("Invalid encrypted backup member")
    return _dpapi(archive.read(info), decrypt=True)


def _unpack(path: Path, destination: Path | None = None) -> dict[str, int | str]:
    _no_links(path)
    try:
        with zipfile.ZipFile(path) as archive:
            raw_index = _read_member(archive, "index.dpapi", MAX_INDEX_BYTES + 65536)
            if len(raw_index) > MAX_INDEX_BYTES:
                raise ValueError("Backup index is too large")
            index = json.loads(raw_index)
            if index.get("format") != "amh-dpapi-1" or not isinstance(
                index.get("files"), list
            ):
                raise ValueError("Unsupported backup format")
            hashes: dict[str, str] = {}
            expected = {"index.dpapi"}
            manifest = None
            normalized = set()
            for number, item in enumerate(index["files"]):
                rel = _safe_relative(item["path"])
                if rel.as_posix().casefold() in normalized:
                    raise ValueError("Duplicate backup path")
                normalized.add(rel.as_posix().casefold())
                count = item["chunks"]
                size = item["size"]
                if (
                    not isinstance(count, int)
                    or not isinstance(size, int)
                    or size < 0
                    or count != max(1, (size + CHUNK_BYTES - 1) // CHUNK_BYTES)
                ):
                    raise ValueError("Invalid backup file size")
                hasher = hashlib.sha256()
                actual = 0
                metadata = bytearray()
                target = destination / rel if destination else None
                if target:
                    _no_links(target)
                    target.parent.mkdir(parents=True, exist_ok=True)
                handle = target.open("xb") if target else None
                try:
                    for chunk in range(count):
                        name = f"data/{number}/{chunk}"
                        expected.add(name)
                        content = _read_member(archive, name, CHUNK_BYTES + 65536)
                        if len(content) > CHUNK_BYTES:
                            raise ValueError("Invalid backup chunk")
                        hasher.update(content)
                        actual += len(content)
                        if handle:
                            handle.write(content)
                        if rel.as_posix() == ".ai-memory-hub/manifest.json":
                            metadata.extend(content)
                            if len(metadata) > MAX_INDEX_BYTES:
                                raise ValueError("Manifest is too large")
                finally:
                    if handle:
                        handle.close()
                if actual != size or hasher.hexdigest() != item["sha256"]:
                    raise ValueError("Backup content hash mismatch")
                hashes[rel.as_posix()] = hasher.hexdigest()
                if metadata:
                    manifest = json.loads(metadata)
            if (
                len(archive.infolist()) != len(expected)
                or set(archive.namelist()) != expected
                or manifest is None
            ):
                raise ValueError("Backup index is incomplete")
            return {
                **_manifest_summary(manifest, hashes),
                "encryption": "Windows DPAPI current user",
                "verified": "ok",
            }
    except (zipfile.BadZipFile, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid or damaged backup") from exc


def create_backup(config: HubConfig) -> Path:
    validate_config(config)
    root = _private_root(config) / "backups"
    _no_links(root)
    protected = [config.output_dir, *(source.root for source in config.sources)]
    if any(
        root.resolve().is_relative_to(p.resolve())
        or p.resolve().is_relative_to(root.resolve())
        for p in protected
    ):
        raise ValueError("Backup destination overlaps archive or source")
    root.mkdir(parents=True, exist_ok=True)
    _secure_directory(root)
    target = root / f"archive-{uuid.uuid4().hex}.amh.dpapi"
    temporary = target.with_suffix(".incomplete")
    try:
        with (
            sync_lock(config.output_dir / ".ai-memory-hub"),
            zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_STORED) as archive,
        ):
            if (config.output_dir / ".ai-memory-hub/transaction.json").exists():
                raise ValueError("Archive transaction is pending recovery")
            index: dict[str, Any] = {"format": "amh-dpapi-1", "files": []}
            hashes: dict[str, str] = {}
            for number, path in enumerate(_files(config.output_dir)):
                hasher = hashlib.sha256()
                size = 0
                chunks = 0
                with path.open("rb") as source:
                    while True:
                        content = source.read(CHUNK_BYTES)
                        if not content and chunks:
                            break
                        archive.writestr(f"data/{number}/{chunks}", _dpapi(content))
                        hasher.update(content)
                        size += len(content)
                        chunks += 1
                        if not content:
                            break
                rel = path.relative_to(config.output_dir).as_posix()
                hashes[rel] = hasher.hexdigest()
                index["files"].append(
                    {
                        "path": rel,
                        "sha256": hasher.hexdigest(),
                        "size": size,
                        "chunks": chunks,
                    }
                )
            manifest = json.loads(
                (config.output_dir / ".ai-memory-hub/manifest.json").read_text("utf8")
            )
            _manifest_summary(manifest, hashes)
            encoded = json.dumps(index, ensure_ascii=False).encode("utf8")
            if len(encoded) > MAX_INDEX_BYTES:
                raise ValueError("Backup index is too large")
            archive.writestr("index.dpapi", _dpapi(encoded))
        verify_backup(temporary)
        temporary.rename(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def verify_backup(path: Path) -> dict[str, int | str]:
    return _unpack(Path(path))


def _restore_directory(
    config: HubConfig | None = None, *, single_version: bool = False
) -> Path:
    # A restored library may itself be inside restores. Isolate version extracts
    # in a sibling tree so no destination or ACL change touches that library.
    root = _private_root(config) / ("version-restores" if single_version else "restores")
    _no_links(root)
    if config:
        protected = [config.output_dir, *(source.root for source in config.sources)]
        if any(
            root.resolve().is_relative_to(p.resolve())
            or p.resolve().is_relative_to(root.resolve())
            for p in protected
        ):
            raise ValueError("Restore location overlaps archive or source")
    root.mkdir(parents=True, exist_ok=True)
    _secure_directory(root)
    target = root / uuid.uuid4().hex
    target.mkdir()
    return target


def restore_backup(path: Path, config: HubConfig | None = None) -> Path:
    verify_backup(path)
    target = _restore_directory(config)
    try:
        _unpack(Path(path), target)
        return target
    except Exception:
        shutil.rmtree(target)
        raise


def restore_version(config: HubConfig, version_id: str) -> Path:
    validate_config(config)
    with sync_lock(config.output_dir / ".ai-memory-hub"):
        if (config.output_dir / ".ai-memory-hub/transaction.json").exists():
            raise ValueError("Archive transaction is pending recovery")
        manifest = json.loads(
            (config.output_dir / ".ai-memory-hub/manifest.json").read_text("utf8")
        )
        _validate_manifest(manifest)
        matches = [v for v in manifest.get("versions", []) if v.get("id") == version_id]
        if len(matches) != 1:
            raise ValueError("Historical version was not uniquely found")
        version = matches[0]
        digest = version.get("raw_sha256", "")
        if not _SHA.fullmatch(digest):
            raise ValueError("Invalid historical object hash")
        source = config.output_dir / ".ai-memory-hub/objects" / digest[:2] / digest
        _no_links(source)
        directory = _restore_directory(config, single_version=True)
        target = directory / (
            "legacy-rendered.md"
            if version.get("event") == "legacy_rendered"
            else "original.bin"
        )
        try:
            with source.open("rb") as incoming, target.open("xb") as outgoing:
                hasher = hashlib.sha256()
                while content := incoming.read(CHUNK_BYTES):
                    hasher.update(content)
                    outgoing.write(content)
            if hasher.hexdigest() != digest:
                raise ValueError("Historical original hash mismatch")
            return target
        except Exception:
            shutil.rmtree(directory)
            raise


def sensitive_risk_report(config: HubConfig) -> dict[str, int | str]:
    """Heuristic counts only. It neither prints nor returns matched text or paths."""
    validate_config(config)
    checked = flagged = originals = 0
    with sync_lock(config.output_dir / ".ai-memory-hub"):
        for path in _files(config.output_dir):
            found = False
            tail = b""
            with path.open("rb") as source:
                while chunk := source.read(CHUNK_BYTES):
                    combined = tail + chunk
                    found |= bool(_RISK.search(combined))
                    tail = combined[-512:]
            checked += 1
            flagged += int(found)
            originals += int(
                found and "objects" in path.relative_to(config.output_dir).parts
            )
    return {
        "files_checked": checked,
        "objects_with_possible_secrets": originals,
        "files_with_possible_secrets": flagged,
        "assessment": "heuristic counts, manual review may still be needed",
    }
