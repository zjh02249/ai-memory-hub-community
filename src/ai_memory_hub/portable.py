"""Self-contained plaintext snapshots, preserving the native archive layout."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from . import backup, portable_verify
from .ledger import encode
from .models import HubConfig
from .storage import check_path, in_git_tree, sync_lock, validate_config

README = """AI Memory Hub 明文完整快照

本文件包未加密，包含私人记忆、历史及来源路径。按原有授权范围存放。
解压到全新目录后打开 INDEX.md。原件位于 .ai-memory-hub/objects。
历史映射见 .ai-memory-hub/manifest.json 和 exports/versions.jsonl。
legacy_rendered 表示仅存旧阅读件，无法补造已丢失的原始字节。
使用 Python 3.10 或更高版本离线运行
  python verify.py <本备份包.amh.zip>
校验无需安装 AI Memory Hub。哈希只验证完整性，不提供保密性和身份认证。
用同版本 AI Memory Hub 的恢复入口可生成独立目录。不要覆盖现有资料。
快照保留待复查记录。包内 catalog.json 记载范围与来源异常。
完整校验成功表示已归档资料完整，不证明所有工具的源文件均已采集。
换机后先离线查看，再预览并重新绑定来源。不要直接对旧源路径启动监听。
"""


def _snapshot_files(config: HubConfig, manifest: dict) -> list[tuple[str, Path]]:
    names = set(manifest.get("files", {}))
    names.update((portable_verify.MANIFEST, portable_verify.MIRROR))
    for item in [*manifest["entries"], *manifest["versions"]]:
        sha = item.get("raw_sha256", "")
        if not isinstance(sha, str) or not portable_verify.SHA.fullmatch(sha):
            raise ValueError("Invalid original hash")
        names.add(f".ai-memory-hub/objects/{sha[:2]}/{sha}")
        if item.get("archive_rel_path"):
            names.add(item["archive_rel_path"])
    result = []
    for name in sorted(names):
        portable_verify.safe_name(name)
        if backup.is_snapshot_file(Path(name)):
            raise ValueError("Archive catalog references a portable backup")
        path = config.output_dir / Path(name)
        check_path(path)
        if not path.is_file():
            raise ValueError("Required archive file is missing")
        result.append((name, path))
    return result


def publish_file(source: Path, target: Path) -> None:
    """Publish a completed file on the same volume, never replacing another file."""
    check_path(source)
    check_path(target)
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        source.unlink()


def create_portable(config: HubConfig, directory: Path) -> Path:
    validate_config(config)
    directory = Path(directory).absolute()
    check_path(directory)
    if ".." in directory.parts or in_git_tree(directory):
        raise ValueError("Unsafe backup destination")
    protected = [config.output_dir, *(s.root.absolute() for s in config.sources)]
    if any(
        directory.is_relative_to(p) or p.is_relative_to(directory) for p in protected
    ):
        raise ValueError("Backup destination overlaps archive or source")
    directory.mkdir(parents=True, exist_ok=True)
    identity = uuid.uuid4().hex
    target = directory / f"archive-{identity}.amh.zip"
    temporary = target.with_suffix(".incomplete")
    marker = target.with_suffix(".zip.sha256")
    meta = config.output_dir / ".ai-memory-hub"
    own_target = own_temporary = own_marker = False
    try:
        with sync_lock(meta):
            if (meta / "transaction.json").exists():
                raise ValueError("Archive transaction is pending recovery")
            check_path(meta / "manifest.json")
            if (
                meta / "manifest.json"
            ).stat().st_size > portable_verify.MAX_INDEX_BYTES:
                raise ValueError("Manifest is too large")
            raw_manifest = (meta / "manifest.json").read_bytes()
            manifest = json.loads(raw_manifest)
            backup._validate_manifest(manifest)
            if manifest.get("schema_version") != 2:
                raise ValueError("Portable snapshots require a version 2 catalog")
            files = _snapshot_files(config, manifest)
            source_health = {}
            health_path = meta / "health.json"
            check_path(health_path)
            if health_path.exists():
                if health_path.stat().st_size > portable_verify.MAX_INDEX_BYTES:
                    raise ValueError("Source health report is too large")
                source_health = json.loads(health_path.read_bytes())
            health_text = (
                "# 快照健康与来源\n\n[总览](INDEX.md) · [历史](HISTORY.md)\n\n"
                f"归档截止时间 {manifest.get('updated_at', '未知')}\n\n"
                f"待复查记录 {len(manifest.get('pending', {}))} 条。"
                f"来源异常 {len(source_health.get('errors', []))} 项。\n\n"
                "这是打包时的状态。完整来源观察与异常明细见 catalog.json 的 source_health。"
                "备份完整性与来源覆盖范围分别验证，解压后不会启动监听。\n"
            )
            extras = {
                "README-恢复说明.txt": README.encode(),
                "verify.py": Path(portable_verify.__file__).read_bytes(),
                "HEALTH.md": health_text.encode(),
                "exports/versions.jsonl": b"".join(
                    encode(v) + b"\n" for v in manifest["versions"]
                ),
            }
            if set(extras) & {name for name, _ in files}:
                raise ValueError("Portable metadata conflicts with archive files")
            sizes = sum(p.stat().st_size for _, p in files) + sum(
                map(len, extras.values())
            )
            if (
                sizes > portable_verify.MAX_TOTAL_BYTES
                or len(files) + len(extras) + 2 > portable_verify.MAX_FILES
            ):
                raise ValueError("Snapshot exceeds portable budget")
            if shutil.disk_usage(directory).free < sizes + 16 * 1024 * 1024:
                raise OSError("Insufficient space for portable snapshot")
            inventory = []
            hashes = {}
            with zipfile.ZipFile(
                temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6
            ) as archive:
                own_temporary = True
                for name, source in files:
                    hasher = hashlib.sha256()
                    size = 0
                    before = source.stat()
                    with (
                        source.open("rb") as incoming,
                        archive.open(name, "w", force_zip64=True) as outgoing,
                    ):
                        while block := incoming.read(backup.CHUNK_BYTES):
                            size += len(block)
                            if size > before.st_size:
                                raise ValueError("Archive changed during snapshot")
                            hasher.update(block)
                            outgoing.write(block)
                    after = source.stat()
                    if size != before.st_size or (
                        before.st_size,
                        before.st_mtime_ns,
                    ) != (after.st_size, after.st_mtime_ns):
                        raise ValueError("Archive changed during snapshot")
                    hashes[name] = hasher.hexdigest()
                    inventory.append(
                        {"path": name, "size": size, "sha256": hashes[name]}
                    )
                portable_verify.validate_manifest(manifest, hashes)
                if (meta / "manifest.json").read_bytes() != raw_manifest:
                    raise ValueError("Archive changed during snapshot")
                for name, content in extras.items():
                    archive.writestr(name, content)
                    hashes[name] = hashlib.sha256(content).hexdigest()
                    inventory.append(
                        {"path": name, "size": len(content), "sha256": hashes[name]}
                    )
                catalog = encode(
                    {
                        "format": portable_verify.FORMAT,
                        "snapshot_id": identity,
                        "created_at": datetime.now().astimezone().isoformat(),
                        "archive_updated_at": manifest.get("updated_at"),
                        "fingerprint": manifest["checksum"],
                        "encryption": "none",
                        "scope": "all committed archive entries and historical originals",
                        "source_health": source_health,
                        "files": inventory,
                    }
                )
                if len(catalog) > portable_verify.MAX_INDEX_BYTES:
                    raise ValueError("Backup catalog is too large")
                archive.writestr("catalog.json", catalog)
                checks = "".join(
                    f"{sha}  {name}\n" for name, sha in sorted(hashes.items())
                )
                checks += f"{hashlib.sha256(catalog).hexdigest()}  catalog.json\n"
                archive.writestr("checksums.sha256", checks.encode())
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        portable_verify.verify(temporary)
        checksum = portable_verify.file_hash(temporary)
        publish_file(temporary, target)
        own_target = True
        with marker.open("x", encoding="ascii") as handle:
            own_marker = True
            handle.write(checksum + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return target
    except BaseException:
        if own_marker:
            marker.unlink(missing_ok=True)
        if own_target:
            target.unlink(missing_ok=True)
        raise
    finally:
        if own_temporary:
            temporary.unlink(missing_ok=True)


def verify_portable(path: Path) -> dict[str, int | str]:
    path = Path(path).absolute()
    check_path(path)
    check_path(path.with_suffix(path.suffix + ".sha256"))
    return portable_verify.verify(path)


def restore_portable(path: Path, config: HubConfig | None = None) -> Path:
    path = Path(path).absolute()
    verify_portable(path)
    target = None
    try:
        with zipfile.ZipFile(path) as archive:
            _, inventory, _ = portable_verify.inspect_archive(archive)
            total = sum(i.file_size for i in archive.infolist())
            private = backup._private_root(config)
            if shutil.disk_usage(private).free < total + 16 * 1024 * 1024:
                raise OSError("Insufficient space for restore")
            target = backup._restore_directory(config)
            for info in archive.infolist():
                destination = target / Path(info.filename)
                check_path(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                hasher = hashlib.sha256()
                actual = 0
                with archive.open(info) as source, destination.open("xb") as outgoing:
                    while block := source.read(backup.CHUNK_BYTES):
                        actual += len(block)
                        if actual > info.file_size:
                            raise ValueError("Backup size mismatch")
                        hasher.update(block)
                        outgoing.write(block)
                if actual != info.file_size or (
                    info.filename in inventory
                    and hasher.hexdigest() != inventory[info.filename]["sha256"]
                ):
                    raise ValueError("Backup changed during restore")
        return target
    except BaseException:
        if target:
            shutil.rmtree(target)
        raise
