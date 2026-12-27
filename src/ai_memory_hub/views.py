"""Derived, reproducible views. Only remove files owned by a prior catalog."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from .ledger import digest, encode, ensure_copy, quarantine
from .models import ChangeRecord, ManifestEntry
from .renderer import (
    CATEGORY_BUCKET,
    jsonl_from_render,
    render_category_view,
    render_changelog,
    render_index,
    render_project_view,
)
from .storage import atomic_write, atomic_write_text, inside


def views(data: dict, docs: dict[str, bytes]) -> dict[str, bytes]:
    entries = [ManifestEntry.from_dict(e) for e in data["entries"]]
    stamp = data["updated_at"]
    # Resolve older events to their own deletion snapshot even after a name is reused.
    targets = {e.source_path: e.dest_rel_path for e in entries}
    events = []
    for row in data["changelog_history"]:
        path = row["source_path"]
        if row["action"] == "archived":
            targets[path] = row.get("archive_rel_path") or "HISTORY.md"
        events.append({**row, "dest_rel_path": targets.get(path, "HISTORY.md")})
    recent = [ChangeRecord(**row) for row in events[:15]]
    projects = defaultdict(list)
    categories = defaultdict(list)
    lines = []
    for e in entries:
        projects[e.project].append(e)
        categories[e.category].append(e)
        lines.append(jsonl_from_render(e, docs[e.dest_rel_path].decode()) + "\n")
    result = {
        "INDEX.md": render_index(entries, recent, stamp),
        "CHANGELOG.md": render_changelog(events, stamp),
        "exports/memories.jsonl": "".join(lines),
    }
    for proj, items in projects.items():
        if not proj or "/" in proj or "\\" in proj:
            raise ValueError("invalid project")
        result[f"by-project/{proj}.md"] = render_project_view(proj, items, stamp)
    for cat, bucket in CATEGORY_BUCKET.items():
        result[f"by-category/{bucket}.md"] = render_category_view(
            cat, categories[cat], stamp
        )
    rows = [
        "# 版本记录",
        "",
        "[总览](INDEX.md) · 按采集时间倒序。使用 restore-version 加版本 ID 隔离恢复。legacy_rendered 仅保留旧渲染件。",
        "",
    ]
    for v in reversed(data["versions"]):
        rows.append(
            f"- {v['timestamp']} · {v['source_id']} · {v['event']} · {v.get('dest_rel_path', '')} · {v['encoding']} · `{v['id']}`"
        )
    result["HISTORY.md"] = "\n".join(rows) + "\n"
    return {path: text.encode() for path, text in result.items()}


def publish(
    meta: Path, data: dict, files: dict[str, bytes], actions: list[str]
) -> None:
    previous = data.get("previous_files", {})
    for name, raw in files.items():
        path = inside(meta.parent, name)
        ensure_copy(
            meta,
            path,
            raw,
            actions,
            previous=previous.get(name, ""),
            expect=name in previous,
        )
    active = {name.casefold() for name in files}
    for name, sha in previous.items():
        if name.casefold() in active or not name.startswith(
            ("by-project/", "by-tool/")
        ):
            continue
        path = inside(meta.parent, name)
        if path.exists():
            if digest(path.read_bytes()) != sha:
                quarantine(meta, path, actions)
            path.unlink()


def read_health(meta: Path) -> dict:
    try:
        result = json.loads(inside(meta, "health.json").read_bytes())
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def write_health(
    meta: Path,
    stamp: str,
    reports: list[dict],
    errors: list[str],
    actions: list[str],
    pending: int,
    full: bool,
) -> None:
    old = read_health(meta)
    prior = {
        row["id"]: row
        for row in old.get("sources", [])
        if isinstance(row, dict) and "id" in row
    }
    for row in reports:
        prev = prior.get(row["id"], {})
        ok = row["status"] in ("ok", "empty", "duplicate")
        row["last_success"] = stamp if ok else prev.get("last_success")
        row["first_seen"] = prev.get("first_seen") or (stamp if ok else None)
        if not ok and prev.get("last_success") and row["status"] == "missing":
            row["previously_available"] = True
        row["last_error"] = (
            stamp if row["status"] == "unreachable" else prev.get("last_error")
        )
    if not reports:
        reports = list(prior.values())
    waiting = any(code.endswith(":bulk-retained") for code in errors)
    blocking = any(not code.endswith(":bulk-retained") for code in errors)
    last_change = old.get("last_change")
    try:
        last_change = json.loads(inside(meta, "manifest.json").read_bytes())[
            "updated_at"
        ]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    incidents = old.get("incidents", 0)
    if not isinstance(incidents, int):
        incidents = 0
    health = {
        "pending_review": waiting,
        "incidents": incidents + int(bool(errors) and errors != old.get("errors")),
        "last_change": last_change,
        "checked_at": stamp,
        "last_success": old.get("last_success") if errors else stamp,
        "last_full_check": stamp
        if full and not blocking
        else old.get("last_full_check"),
        "errors": errors,
        "sources": reports,
        "pending_deletions": pending,
        "actions": dict(Counter(actions)),
        "last_error": {"at": stamp, "errors": errors}
        if errors
        else old.get("last_error"),
        "last_repair": {"at": stamp, "actions": dict(Counter(actions))}
        if actions
        else old.get("last_repair"),
    }
    atomic_write(meta / "health.json", encode(health))
    labels = {
        "ok": "已收",
        "missing": "未找到",
        "unreachable": "不可达",
        "empty": "空",
        "pending": "待确认",
        "duplicate": "重复",
        "disabled": "禁用",
    }
    lines = [
        "# 归档健康与来源",
        "",
        "[总览](INDEX.md) · [版本记录](HISTORY.md)",
        "",
        f"检查时间 {stamp} · 最近成功 {health['last_success']} · 最近完整校验 {health['last_full_check']}",
        f"最近归档变化 {last_change or '暂无'} · 待复查 {pending} · 当前异常 {len(errors)}",
        (
            "批量缺失保护中。原件保留，其他来源继续处理。用 pending 查看批次，核查后可按批次转入历史。"
            if waiting
            else ""
        ),
        "本机明文快照及其最近校验时间请查看 status。外部副本和换机恢复须另行验证。",
        f"最近异常 {health['last_error'] or '无'}",
        f"最近处理 {health['last_repair'] or '无'}",
        "",
        "仅发现已配置的工具布局和指定项目。未扫描聊天、数据库、缓存或全盘。重复数包含被去重的路径及相同字节的后续出处。",
        "",
        "| 来源 | 状态 | 发现 | 重复 | 空文件 | 首次发现 | 最近可读 | 最近异常 |",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    for row in reports:
        lines.append(
            f"| {row['id']} | {labels.get(row['status'], row['status'])} | {row['count']} | {row.get('duplicate_count', 0)} | {row.get('empty_file_count', 0)} | {row.get('first_seen') or '-'} | {row.get('last_success') or '-'} | {row.get('last_error') or '-'} |"
        )
    atomic_write_text(meta.parent / "HEALTH.md", "\n".join(lines) + "\n")
