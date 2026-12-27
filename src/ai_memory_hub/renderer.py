from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .discovery import sanitize_segment
from .models import ChangeRecord, ManifestEntry, ParsedMemory

RENDER_VERSION = 1

CATEGORY_BUCKET = {
    "memory": "memories",
    "feedback": "feedback",
    "rule": "rules",
    "rollout": "rollouts",
}

CATEGORY_TITLES = {
    "memory": "长期记忆 (Memories)",
    "feedback": "偏好与反馈 (Feedback)",
    "rule": "全局规则与指令 (Rules)",
    "rollout": "会话提炼摘要 (Rollouts)",
}

ACTION_LABELS = {
    "added": "新增",
    "updated": "更新",
    "archived": "已归档(源已删)",
    "moved": "路径变更",
}


def yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def format_mtime_iso(mtime_ns: int) -> str:
    dt = datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc).astimezone()
    return dt.isoformat(timespec="seconds")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def compute_dest_rel_path(parsed: ParsedMemory) -> str:
    d = parsed.discovered
    bucket = CATEGORY_BUCKET.get(d.category, "memories")

    raw_parts = [p for p in Path(d.relative_key).parts if p not in ("", ".", "..")]
    safe_parts = [sanitize_segment(p) for p in raw_parts[:-1]]
    orig_name = raw_parts[-1] if raw_parts else d.source_path.name
    # Preserve filename readability (keep Chinese & spaces cleaned)
    stem = Path(orig_name).stem
    ext = Path(orig_name).suffix.lower()
    clean_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip() or "memory"

    if ext == ".md":
        final_name = f"{clean_stem}.md"
    elif ext == ".mdc":
        final_name = f"{clean_stem}.mdc.md"
    elif ext:
        final_name = f"{clean_stem}{ext}.md"
    else:
        final_name = f"{clean_stem}.md"

    # Avoid double-nesting rollout_summaries/ under rollouts/
    if bucket == "rollouts" and safe_parts and safe_parts[0].lower() == "rollout_summaries":
        safe_parts = safe_parts[1:]

    parts = ["by-tool", sanitize_segment(d.tool), bucket, *safe_parts, final_name]
    return "/".join(parts)


def render_memory_document(parsed: ParsedMemory, synced_at: str) -> str:
    d = parsed.discovered
    mtime_iso = format_mtime_iso(d.mtime_ns)

    fm_lines = [
        "---",
        f"title: {yaml_quote(parsed.title)}",
        f"tool: {yaml_quote(d.tool)}",
        f"tool_label: {yaml_quote(d.tool_label)}",
        f"category: {yaml_quote(d.category)}",
        f"scope: {yaml_quote(d.scope)}",
        f"project: {yaml_quote(d.project)}",
    ]
    if d.subcategory:
        fm_lines.append(f"subcategory: {yaml_quote(d.subcategory)}")
    fm_lines.extend(
        [
            f"source_id: {yaml_quote(d.source_id)}",
            f"source_path: {yaml_quote(str(d.source_path))}",
            f"source_mtime: {yaml_quote(mtime_iso)}",
            f"source_sha256: {yaml_quote(parsed.raw_sha256)}",
            f"body_sha256: {yaml_quote(parsed.body_sha256)}",
            f"synced_at: {yaml_quote(synced_at)}",
        ]
    )

    orig_desc = parsed.original_frontmatter.get("description")
    if isinstance(orig_desc, str) and orig_desc.strip():
        fm_lines.append(f"description: {yaml_quote(orig_desc.strip())}")

    orig_type = parsed.original_frontmatter.get("type")
    if isinstance(orig_type, str) and orig_type.strip():
        fm_lines.append(f"origin_type: {yaml_quote(orig_type.strip())}")

    fm_lines.append("tags:")
    for tag in parsed.tags:
        fm_lines.append(f"  - {yaml_quote(tag)}")
    fm_lines.append("---")
    fm_lines.append("")

    body = parsed.body.rstrip("\n")
    if not parsed.is_markdown:
        lang = parsed.source_ext.lstrip(".") or "text"
        body = f"# {parsed.title}\n\n```{lang}\n{body}\n```"

    return "\n".join(fm_lines) + body + "\n"


def md_link(label: str, rel_target: str, from_subdir: str = "") -> str:
    prefix = "../" * (len(Path(from_subdir).parts) if from_subdir else 0)
    encoded = "/".join(quote(part, safe="-_.~") for part in rel_target.split("/"))
    safe_label = label.replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")
    return f"[{safe_label}]({prefix}{encoded})"


def _find_duplicate_groups(entries: list[ManifestEntry]) -> list[list[ManifestEntry]]:
    by_body: dict[str, list[ManifestEntry]] = defaultdict(list)
    for e in entries:
        if e.size_bytes > 20:
            by_body[e.body_sha256].append(e)
    dups = [group for group in by_body.values() if len(group) > 1]
    dups.sort(key=lambda g: (-len(g), g[0].title.lower()))
    return dups


def render_index(
    entries: list[ManifestEntry],
    recent_changes: list[ChangeRecord],
    generated_at: str,
) -> str:
    by_tool: dict[str, list[ManifestEntry]] = defaultdict(list)
    by_project: dict[str, list[ManifestEntry]] = defaultdict(list)
    by_category: dict[str, list[ManifestEntry]] = defaultdict(list)

    for e in entries:
        by_tool[e.tool].append(e)
        by_project[e.project].append(e)
        by_category[e.category].append(e)

    duplicates = _find_duplicate_groups(entries)
    project_count = sum(1 for p in by_project if p != "_global")

    lines = [
        "---",
        'title: "AI Memory Hub 总览"',
        f"updated_at: {yaml_quote(generated_at)}",
        f"total_memories: {len(entries)}",
        f"total_tools: {len(by_tool)}",
        f"total_projects: {project_count}",
        "tags:",
        '  - "ai-memory-index"',
        "---",
        "",
        "# AI Memory Hub — 个人 AI 记忆总览",
        "",
        f"> 最后整理时间：`{generated_at}` ｜ 活跃记忆：**{len(entries)}** 条 ｜ 工具来源：**{len(by_tool)}** 个 ｜ 识别项目：**{project_count}** 个",
        "",
        "本目录由 `ai-memory-hub` 自动只读采集并按规则整理，兼容 **Obsidian** 直接作为 Vault 打开，并同步导出标准化 `exports/memories.jsonl` 便于未来迁移至任意记忆系统。",
        "",
        "[归档健康与来源](HEALTH.md) · [历史版本](HISTORY.md)",
        "",
        "## 按工具分布",
        "",
        "| 工具 | 总数 | 长期记忆 | 反馈偏好 | 全局规则 | 会话摘要 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]

    for tool in sorted(by_tool):
        items = by_tool[tool]
        label = items[0].tool_label
        c_mem = sum(1 for x in items if x.category == "memory")
        c_fb = sum(1 for x in items if x.category == "feedback")
        c_rule = sum(1 for x in items if x.category == "rule")
        c_roll = sum(1 for x in items if x.category == "rollout")
        lines.append(f"| **{label}** (`{tool}`) | {len(items)} | {c_mem} | {c_fb} | {c_rule} | {c_roll} |")

    lines.extend(["", "## 按项目导航", "", "| 项目 | 记忆数 | 涉及工具 | 聚合视图 |", "| --- | ---: | --- | --- |"])
    sorted_projects = sorted(
        by_project.keys(),
        key=lambda p: (p == "_global", -len(by_project[p]), p.lower()),
    )
    for proj in sorted_projects:
        items = by_project[proj]
        tools_str = ", ".join(sorted({x.tool_label for x in items}))
        display = "全局与跨项目 (_global)" if proj == "_global" else proj
        link = md_link(f"{proj}.md", f"by-project/{proj}.md")
        lines.append(f"| {display} | {len(items)} | {tools_str} | {link} |")

    lines.extend(["", "## 按分类导航", "", "| 分类 | 数量 | 汇总页 |", "| --- | ---: | --- |"])
    for cat in ("memory", "feedback", "rule", "rollout"):
        bucket = CATEGORY_BUCKET[cat]
        title = CATEGORY_TITLES[cat]
        count = len(by_category.get(cat, []))
        lines.append(f"| {title} | {count} | {md_link(f'{bucket}.md', f'by-category/{bucket}.md')} |")

    if duplicates:
        lines.extend(["", f"## 跨工具重复内容提示 ({len(duplicates)} 组)", ""])
        for idx, group in enumerate(duplicates[:20], start=1):
            refs = " / ".join(
                f"{x.tool_label}: {md_link(x.title, x.dest_rel_path)}" for x in group
            )
            lines.append(f"{idx}. {refs}")

    lines.extend(["", "## 最近变更", ""])
    if recent_changes:
        for ch in recent_changes[:15]:
            act = ACTION_LABELS.get(ch.action, ch.action)
            target = ch.archive_rel_path if ch.action == "archived" and ch.archive_rel_path else ch.dest_rel_path
            ref = md_link(ch.title, target) if target else ch.title
            lines.append(f"- `{ch.timestamp}` **[{act}]** ({ch.tool_label} / `{ch.project}`) {ref}")
    else:
        lines.append("- 本次同步无内容变更。")
    lines.append(f"\n完整变更记录见：{md_link('CHANGELOG.md', 'CHANGELOG.md')}")
    lines.append("")
    return "\n".join(lines)


def render_project_view(project: str, entries: list[ManifestEntry], generated_at: str) -> str:
    display = "全局与跨项目记忆 (_global)" if project == "_global" else f"项目记忆：{project}"
    tools = sorted({e.tool_label for e in entries})
    lines = [
        "---",
        f"title: {yaml_quote(display)}",
        f"project: {yaml_quote(project)}",
        f"updated_at: {yaml_quote(generated_at)}",
        f"memory_count: {len(entries)}",
        "tags:",
        '  - "ai-memory-project"',
        f"  - {yaml_quote(f'project/{project}')}",
        "---",
        "",
        f"# {display}",
        "",
        f"> 共 **{len(entries)}** 条记忆 ｜ 覆盖工具：{', '.join(tools)} ｜ 返回：{md_link('总览 INDEX.md', 'INDEX.md', from_subdir='by-project')}",
        "",
    ]

    by_tool: dict[str, list[ManifestEntry]] = defaultdict(list)
    for e in entries:
        by_tool[e.tool_label].append(e)

    for tool_label in sorted(by_tool):
        lines.append(f"## {tool_label}")
        lines.append("")
        items = sorted(by_tool[tool_label], key=lambda x: (x.category, x.source_mtime_iso), reverse=False)
        for item in items:
            link = md_link(item.title, item.dest_rel_path, from_subdir="by-project")
            summary = f" — {item.summary}" if item.summary else ""
            lines.append(f"- **[{item.category}]** {link} (`{item.source_mtime_iso[:10]}`){summary}")
        lines.append("")

    return "\n".join(lines)


def render_category_view(category: str, entries: list[ManifestEntry], generated_at: str) -> str:
    title = CATEGORY_TITLES.get(category, category)
    lines = [
        "---",
        f"title: {yaml_quote(title)}",
        f"category: {yaml_quote(category)}",
        f"updated_at: {yaml_quote(generated_at)}",
        f"memory_count: {len(entries)}",
        "tags:",
        '  - "ai-memory-category"',
        f"  - {yaml_quote(f'category/{category}')}",
        "---",
        "",
        f"# {title}",
        "",
        f"> 共 **{len(entries)}** 条 ｜ 返回：{md_link('总览 INDEX.md', 'INDEX.md', from_subdir='by-category')}",
        "",
    ]

    if not entries:
        lines.append("当前分类暂无记录。\n")
        return "\n".join(lines)

    by_tool: dict[str, list[ManifestEntry]] = defaultdict(list)
    for e in entries:
        by_tool[e.tool_label].append(e)

    for tool_label in sorted(by_tool):
        lines.append(f"## {tool_label} ({len(by_tool[tool_label])})")
        lines.append("")
        items = sorted(by_tool[tool_label], key=lambda x: x.source_mtime_iso, reverse=True)
        for item in items:
            link = md_link(item.title, item.dest_rel_path, from_subdir="by-category")
            proj_badge = f" `{item.project}`" if item.project != "_global" else ""
            summary = f" — {item.summary}" if item.summary else ""
            lines.append(f"- {link}{proj_badge} (`{item.source_mtime_iso[:10]}`){summary}")
        lines.append("")

    return "\n".join(lines)


def render_changelog(history: list[dict[str, str | None]], generated_at: str) -> str:
    lines = [
        "---",
        'title: "AI Memory Hub 变更日志"',
        f"updated_at: {yaml_quote(generated_at)}",
        f"total_logged_events: {len(history)}",
        "---",
        "",
        "# 变更日志 (CHANGELOG)",
        "",
        f"> 自动记录每次记忆新增、更新与源删除归档 ｜ 返回：{md_link('总览 INDEX.md', 'INDEX.md')}",
        "",
    ]

    if not history:
        lines.append("暂无变更记录。\n")
        return "\n".join(lines)

    grouped: dict[str, list[dict[str, str | None]]] = defaultdict(list)
    for item in history:
        ts = str(item.get("timestamp", ""))
        day = ts[:10] if len(ts) >= 10 else "unknown"
        grouped[day].append(item)

    for day in sorted(grouped.keys(), reverse=True):
        lines.append(f"## {day}")
        lines.append("")
        for ch in grouped[day]:
            action = str(ch.get("action", "updated"))
            act_label = ACTION_LABELS.get(action, action)
            ts = str(ch.get("timestamp", ""))
            time_part = ts[11:19] if len(ts) >= 19 else ts
            tool_label = str(ch.get("tool_label", ch.get("tool", "")))
            project = str(ch.get("project", "_global"))
            title = str(ch.get("title", "untitled"))
            target = (
                str(ch["archive_rel_path"])
                if action == "archived" and ch.get("archive_rel_path")
                else str(ch.get("dest_rel_path", ""))
            )
            ref = md_link(title, target) if target else title
            lines.append(f"- `{time_part}` **[{act_label}]** `{tool_label}` / `{project}` — {ref}")
        lines.append("")

    return "\n".join(lines)


def build_jsonl_record(entry: ManifestEntry, dest_file: Path) -> str:
    return jsonl_from_render(entry, dest_file.read_text(encoding="utf-8"))


def jsonl_from_render(entry: ManifestEntry, raw: str) -> str:
    if not raw:
        raise ValueError("empty rendered document")
    end = raw.find("\n---\n", 4) if raw.startswith("---\n") else -1
    content = raw[end + 5:] if end != -1 else raw
    if not content.strip():
        content = raw  # metadata-only memory, no invented body

    payload = {
        "schema_version": 1,
        "id": entry.source_key,
        "tool": entry.tool,
        "tool_label": entry.tool_label,
        "category": entry.category,
        "scope": entry.scope,
        "project": entry.project,
        "subcategory": entry.subcategory,
        "title": entry.title,
        "summary": entry.summary,
        "tags": list(entry.tags),
        "source_path": entry.source_path,
        "archive_path": entry.dest_rel_path,
        "source_mtime": entry.source_mtime_iso,
        "synced_at": entry.synced_at,
        "raw_sha256": entry.raw_sha256,
        "body_sha256": entry.body_sha256,
        "content": content,
    }
    return json.dumps(payload, ensure_ascii=False)
