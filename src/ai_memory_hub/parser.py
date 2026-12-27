from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .discovery import infer_project_from_text
from .models import DiscoveredFile, HubConfig, ParsedMemory

_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_DECOR_RE = re.compile(r"[`*_~]+")
_FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$")


def decode_bytes(raw: bytes) -> tuple[str, str]:
    encodings = ["utf-8", "gb18030"]
    if raw.startswith(b"\xef\xbb\xbf"):
        encodings.insert(0,"utf-8-sig")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings.insert(0,"utf-16")
    for encoding in encodings:
        try:
            return encoding, raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return "utf-8-replace", raw.decode("utf-8", errors="replace")


def read_text_safely(path: Path) -> tuple[bytes, str]:
    raw = path.read_bytes()
    return raw, decode_bytes(raw)[1]


def _parse_scalar(val: str) -> Any:
    s = val.strip()
    if not s:
        return ""
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(",") if part.strip()]
    lower = s.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    return s


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse leading YAML frontmatter without external dependencies, preserving body verbatim."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, text

    lines = normalized.split("\n")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in ("---", "..."):
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")

    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in fm_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key:
            meta.setdefault(current_list_key, [])
            if isinstance(meta[current_list_key], list):
                meta[current_list_key].append(_parse_scalar(stripped[2:]))
            continue

        m = _FRONTMATTER_KEY_RE.match(line)
        if m:
            key = m.group(1).strip()
            raw_val = m.group(2).strip()
            if not raw_val:
                meta[key] = []
                current_list_key = key
            else:
                meta[key] = _parse_scalar(raw_val)
                current_list_key = None
        else:
            current_list_key = None

    return meta, body


def extract_title(discovered: DiscoveredFile, frontmatter: dict[str, Any], body: str) -> str:
    for key in ("title", "name"):
        val = frontmatter.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    for line in body.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            title = _MD_DECOR_RE.sub("", _MD_LINK_RE.sub(r"\1", m.group(1))).strip()
            if title:
                return title[:120]

    stem = discovered.source_path.stem
    # Strip Codex rollout timestamp prefix like 2026-11-24T04-23-03-keFY-
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[A-Za-z0-9]+-", "", stem)
    return stem.replace("_", " ").strip() or discovered.source_path.name


def extract_summary(frontmatter: dict[str, Any], body: str, max_len: int = 180) -> str:
    desc = frontmatter.get("description")
    if isinstance(desc, str) and desc.strip():
        clean = re.sub(r"\s+", " ", desc.strip())
        return clean if len(clean) <= max_len else clean[: max_len - 1].rstrip() + "…"

    in_code_fence = False
    para_lines: list[str] = []
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            continue
        if not stripped:
            if para_lines:
                break
            continue
        if stripped.startswith("#") or stripped.startswith("---") or stripped.startswith("|"):
            if para_lines:
                break
            continue
        if stripped.startswith("> "):
            stripped = stripped[2:].strip()
        if stripped.startswith(("- ", "* ")):
            stripped = stripped[2:].strip()
        para_lines.append(stripped)
        if sum(len(x) for x in para_lines) >= max_len:
            break

    joined = " ".join(para_lines)
    joined = _MD_LINK_RE.sub(r"\1", joined)
    joined = _MD_DECOR_RE.sub("", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    if not joined:
        return ""
    return joined if len(joined) <= max_len else joined[: max_len - 1].rstrip() + "…"


def build_tags(discovered: DiscoveredFile, frontmatter: dict[str, Any], project: str) -> tuple[str, ...]:
    tags: list[str] = [
        "ai-memory",
        f"tool/{discovered.tool}",
        f"category/{discovered.category}",
    ]
    if project and project != "_global":
        tags.append(f"project/{project}")
    if discovered.subcategory:
        sub_tag = re.sub(r"[^A-Za-z0-9_\-/\u4e00-\u9fff]+", "-", discovered.subcategory).strip("-")
        if sub_tag:
            tags.append(f"sub/{sub_tag}")

    orig_type = frontmatter.get("type")
    if isinstance(orig_type, str) and orig_type.strip():
        tags.append(f"origin-type/{orig_type.strip().lower()}")

    orig_tags = frontmatter.get("tags")
    if isinstance(orig_tags, list):
        for t in orig_tags:
            ts = str(t).strip().lstrip("#")
            if ts:
                tags.append(ts)
    elif isinstance(orig_tags, str) and orig_tags.strip():
        tags.append(orig_tags.strip().lstrip("#"))

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for tag in tags:
        low = tag.lower()
        if low not in seen:
            seen.add(low)
            unique.append(tag)
    return tuple(unique)


def parse_memory_file(
    discovered: DiscoveredFile,
    config: HubConfig,
    known_projects: set[str] | None = None,
    *, raw: bytes | None = None,
) -> ParsedMemory:
    raw_bytes = discovered.source_path.read_bytes() if raw is None else raw
    encoding, text = decode_bytes(raw_bytes)
    raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    ext = discovered.source_path.suffix.lower() or ".md"
    is_markdown = ext in (".md", ".mdc")

    if is_markdown:
        frontmatter, body = split_frontmatter(text)
    else:
        frontmatter, body = {}, text

    norm_body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    body_sha256 = hashlib.sha256(norm_body.encode("utf-8")).hexdigest()

    title = extract_title(discovered, frontmatter, body)
    summary = extract_summary(frontmatter, body)

    # Enrich project attribution for global/rollout notes when clearly tied to a known project
    project = discovered.project
    scope = discovered.scope
    if project == "_global" and discovered.category == "rollout":
        inferred = infer_project_from_text(
            f"{discovered.source_path.stem} {title}",
            config.project_aliases,
            known_projects=known_projects,
        )
        if inferred:
            project = inferred
            scope = "project"

    enriched_discovered = DiscoveredFile(
        source_id=discovered.source_id,
        tool=discovered.tool,
        tool_label=discovered.tool_label,
        source_path=discovered.source_path,
        relative_key=discovered.relative_key,
        category=discovered.category,
        scope=scope,
        project=project,
        subcategory=discovered.subcategory,
        size_bytes=discovered.size_bytes,
        mtime_ns=discovered.mtime_ns,
    )

    tags = build_tags(enriched_discovered, frontmatter, project)

    return ParsedMemory(
        discovered=enriched_discovered,
        title=title,
        summary=summary,
        body=body.replace("\r\n", "\n").replace("\r", "\n"),
        raw_sha256=raw_sha256,
        body_sha256=body_sha256,
        original_frontmatter=frontmatter,
        tags=tags,
        is_markdown=is_markdown,
        source_ext=ext, encoding=encoding,
    )
