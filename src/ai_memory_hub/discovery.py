from __future__ import annotations

import fnmatch
import os
import re
import stat
from dataclasses import replace
from pathlib import Path
from typing import Any

from .models import DiscoveredFile, HubConfig, SourceSpec

_WINDOWS_DRIVE_PREFIX = re.compile(r"^[a-zA-Z]-+(.+)$")
_TRAILING_HEX_HASH = re.compile(r"-[0-9a-f]{8,16}$", re.IGNORECASE)
_KNOWN_WORKSPACE_PREFIXES = (
    "git-workspace-",
    "git_workspace-",
    "workspace-",
    "projects-",
    "repos-",
    "code-",
)


def sanitize_segment(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name.strip())
    cleaned = re.sub(r"\s+", "-", cleaned)
    cleaned = cleaned.strip("._-")
    return cleaned or "unnamed"


def normalize_project_name(raw_slug: str, aliases: dict[str, tuple[str, ...]]) -> tuple[str, str]:
    """Normalize a tool-specific project directory slug into (project_name, scope)."""
    raw = raw_slug.strip()
    raw_no_hash = _TRAILING_HEX_HASH.sub("", raw)
    lower = raw_no_hash.lower()

    # Home / user-root / temp / Qoder doc-session directories represent global scope
    if (
        re.fullmatch(r"[a-z]-+users-[^\\/]+", lower)
        or re.match(r"^[a-z]-+users-[^\\/]+-(documents-qoder|appdata)-", lower)
        or lower in {"home", "global", "_global", "default", "default_workspace"}
    ):
        return "_global", "global"

    # Match explicit aliases first (longest alias wins to avoid partial overlap)
    best_match: tuple[int, str] | None = None
    for canonical, variants in aliases.items():
        for variant in variants:
            if variant and variant in lower:
                if best_match is None or len(variant) > best_match[0]:
                    best_match = (len(variant), canonical)
    if best_match is not None:
        return best_match[1], "project"

    # Remove the drive encoded by tools before a workspace directory slug.
    candidate = raw_no_hash
    m = _WINDOWS_DRIVE_PREFIX.match(candidate)
    if m:
        candidate = m.group(1)

    candidate_lower = candidate.lower()
    for prefix in _KNOWN_WORKSPACE_PREFIXES:
        if candidate_lower.startswith(prefix):
            candidate = candidate[len(prefix) :]
            break

    # Remove encoded user-home and tool prefixes from skill directory slugs.
    candidate = re.sub(r"^users-[^\\/]+--[^\\/]+-skills-", "", candidate, flags=re.IGNORECASE)

    normalized = sanitize_segment(candidate)
    if not normalized or normalized.lower() in {"users", "admin", "root", "default"}:
        return "_global", "global"
    return normalized, "project"


def infer_project_from_text(
    text: str,
    aliases: dict[str, tuple[str, ...]],
    known_projects: set[str] | None = None,
) -> str | None:
    lower = text.lower()
    best: tuple[int, str] | None = None

    for canonical, variants in aliases.items():
        for variant in variants:
            if variant and variant in lower:
                if best is None or len(variant) > best[0]:
                    best = (len(variant), canonical)

    if known_projects:
        for proj in sorted(known_projects):
            if proj == "_global" or len(proj) < 3:
                continue
            p_lower = proj.lower()
            p_alt = p_lower.replace("-", "_")
            for token in (p_lower, p_alt):
                if token in lower:
                    if best is None or len(token) > best[0]:
                        best = (len(token), proj)

    return best[1] if best else None


def _is_excluded_dir(name: str, exclude_dirs: set[str]) -> bool:
    return name.lower() in exclude_dirs


def _is_excluded_file(name: str, exclude_globs: tuple[str, ...]) -> bool:
    lower = name.lower()
    for pattern in exclude_globs:
        if fnmatch.fnmatch(lower, pattern.lower()):
            return True
    return False


def _matches_ext(path: Path, include_exts: tuple[str, ...]) -> bool:
    if not include_exts:
        return True
    return path.suffix.lower() in include_exts


def _is_link(path: Path) -> bool:
    st = path.lstat()
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 1024)


def _is_dir(path: Path) -> bool:
    try:
        return not _is_link(path) and stat.S_ISDIR(path.stat().st_mode)
    except FileNotFoundError:
        return False


def _safe_stat(path: Path) -> tuple[int, int] | None:
    # A failed stat during an established scan must reach the source report.
    if _is_link(path):
        return None
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_size, st.st_mtime_ns


def _raise_scan_error(error: OSError) -> None:
    raise error


def _walk_filtered(
    root: Path,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
    include_exts: tuple[str, ...],
    max_depth: int | None = None,
) -> list[Path]:
    results: list[Path] = []
    if not _is_dir(root):
        return results

    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, onerror=_raise_scan_error, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - base_depth

        # Prune excluded directories in-place
        dirnames[:] = sorted(
            d for d in dirnames if not _is_excluded_dir(d, exclude_dirs) and not _is_link(current / d)
        )
        if max_depth is not None and depth >= max_depth:
            dirnames[:] = []

        for filename in sorted(filenames):
            if _is_excluded_file(filename, exclude_globs):
                continue
            fpath = current / filename
            if not _matches_ext(fpath, include_exts):
                continue
            if _is_link(fpath):
                continue
            results.append(fpath)

    return results


def _discover_single_file(
    spec: SourceSpec,
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    try:
        st = _safe_stat(spec.root)
    except FileNotFoundError:
        return []
    if st is None:
        return []
    if _is_excluded_file(spec.root.name, exclude_globs):
        return []
    return [
        DiscoveredFile(
            source_id=spec.id,
            tool=spec.tool,
            tool_label=spec.tool_label,
            source_path=spec.root.resolve(),
            relative_key=spec.root.name,
            category=spec.category,
            scope=spec.scope,
            project="_global",
            size_bytes=st[0],
            mtime_ns=st[1],
        )
    ]


def _discover_directory(
    spec: SourceSpec,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    files = _walk_filtered(
        spec.root,
        exclude_dirs=exclude_dirs,
        exclude_globs=exclude_globs,
        include_exts=spec.include_exts,
        max_depth=spec.max_depth,
    )
    out: list[DiscoveredFile] = []
    for fpath in files:
        st = _safe_stat(fpath)
        if st is None:
            continue
        rel = fpath.relative_to(spec.root).as_posix()
        sub = fpath.relative_to(spec.root).parent.as_posix()
        if sub == ".":
            sub = ""
        out.append(
            DiscoveredFile(
                source_id=spec.id,
                tool=spec.tool,
                tool_label=spec.tool_label,
                source_path=fpath.resolve(),
                relative_key=rel,
                category=spec.category,
                scope=spec.scope,
                project="_global",
                subcategory=sub,
                size_bytes=st[0],
                mtime_ns=st[1],
            )
        )
    return out


def _discover_claude_projects(
    spec: SourceSpec,
    config: HubConfig,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    if not _is_dir(spec.root):
        return []
    out: list[DiscoveredFile] = []
    project_dirs = sorted(p for p in spec.root.iterdir()
                          if not _is_excluded_dir(p.name, exclude_dirs) and _is_dir(p))

    for proj_dir in project_dirs:
        mem_dir = proj_dir / "memory"
        if not _is_dir(mem_dir):
            continue
        project_name, scope = normalize_project_name(proj_dir.name, config.project_aliases)
        # Preserve session/folder uniqueness when multiple non-project dirs map to _global
        if project_name == "_global":
            doc_match = re.search(r"documents-qoder-(.+)$", proj_dir.name, flags=re.IGNORECASE)
            rel_prefix = f"sessions/{sanitize_segment(doc_match.group(1))}" if doc_match else "global"
        else:
            rel_prefix = project_name

        files = _walk_filtered(
            mem_dir,
            exclude_dirs=exclude_dirs,
            exclude_globs=exclude_globs,
            include_exts=spec.include_exts,
        )
        for fpath in files:
            st = _safe_stat(fpath)
            if st is None:
                continue
            rel_in_mem = fpath.relative_to(mem_dir).as_posix()
            out.append(
                DiscoveredFile(
                    source_id=spec.id,
                    tool=spec.tool,
                    tool_label=spec.tool_label,
                    source_path=fpath.resolve(),
                    relative_key=f"{rel_prefix}/{rel_in_mem}",
                    category=spec.category,
                    scope=scope,
                    project=project_name,
                    subcategory="",
                    size_bytes=st[0],
                    mtime_ns=st[1],
                )
            )
    return out


def _discover_agent_memories(
    spec: SourceSpec,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    if not _is_dir(spec.root):
        return []
    out: list[DiscoveredFile] = []
    for agent in sorted(spec.root.iterdir()):
        if _is_excluded_dir(agent.name, exclude_dirs) or not _is_dir(agent):
            continue
        workspace = agent / "workspace" if spec.adapter == "openclaw_agents" else agent
        if not _is_dir(workspace):
            continue
        items = _discover_single_file(replace(spec, root=workspace / "MEMORY.md"), exclude_globs)
        memory = workspace / "memory"
        if _is_dir(memory):
            items += _discover_directory(replace(spec, root=memory), exclude_dirs, exclude_globs)
        for item in items:
            # Keep the established Orca memory/ keys. Root MEMORY.md has its own key.
            rel = item.relative_key
            if item.source_path == (workspace / "MEMORY.md").resolve():
                rel = "_root/MEMORY.md"
            out.append(replace(item, relative_key=f"{sanitize_segment(agent.name)}/{rel}",
                               subcategory=sanitize_segment(agent.name)))
    return out


def _discover_project_instructions(spec: SourceSpec, exclude_globs: tuple[str, ...]) -> list[DiscoveredFile]:
    if not _is_dir(spec.root):
        return []
    out: list[DiscoveredFile] = []
    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        for item in _discover_single_file(replace(spec, root=spec.root / name), exclude_globs):
            out.append(replace(item, category="rule", scope="project", project=sanitize_segment(spec.root.name)))
    return out


def _discover_qoder_memories(
    spec: SourceSpec,
    config: HubConfig,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    files = _walk_filtered(
        spec.root,
        exclude_dirs=exclude_dirs | {"db"},
        exclude_globs=exclude_globs,
        include_exts=spec.include_exts,
    )
    out: list[DiscoveredFile] = []
    for fpath in files:
        st = _safe_stat(fpath)
        if st is None:
            continue
        rel_parts = fpath.relative_to(spec.root).parts
        # Expected pattern: <workspace_hash>/projects/<project_slug>/<category_dir>/<file.md>
        project_name = "_global"
        scope = "global"
        subcategory = ""
        rel_key = fpath.relative_to(spec.root).as_posix()

        if "projects" in rel_parts:
            idx = rel_parts.index("projects")
            if idx + 1 < len(rel_parts):
                project_name, scope = normalize_project_name(
                    rel_parts[idx + 1], config.project_aliases
                )
                remainder = rel_parts[idx + 2 :]
                if len(remainder) >= 2:
                    subcategory = remainder[0]
                    rel_key = "/".join((project_name, *remainder))
                elif len(remainder) == 1:
                    rel_key = f"{project_name}/{remainder[0]}"

        out.append(
            DiscoveredFile(
                source_id=spec.id,
                tool=spec.tool,
                tool_label=spec.tool_label,
                source_path=fpath.resolve(),
                relative_key=rel_key,
                category=spec.category,
                scope=scope,
                project=project_name,
                subcategory=subcategory,
                size_bytes=st[0],
                mtime_ns=st[1],
            )
        )
    return out


def _discover_qoder_flat_memory(
    spec: SourceSpec,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    files = _walk_filtered(
        spec.root,
        exclude_dirs=exclude_dirs,
        exclude_globs=exclude_globs,
        include_exts=spec.include_exts,
    )
    out: list[DiscoveredFile] = []
    for fpath in files:
        st = _safe_stat(fpath)
        if st is None:
            continue
        lower_name = fpath.name.lower()
        category = spec.category
        subcategory = ""
        if lower_name.startswith("feedback-") or lower_name.startswith("feedback_"):
            category = "feedback"
        elif lower_name.startswith("user-") or lower_name.startswith("user_"):
            category = "memory"
            subcategory = "user"
        elif lower_name.startswith("reference-") or lower_name.startswith("reference_"):
            category = "memory"
            subcategory = "reference"
        elif lower_name.startswith("project-") or lower_name.startswith("project_"):
            category = "memory"
            subcategory = "project"

        rel = fpath.relative_to(spec.root).as_posix()
        out.append(
            DiscoveredFile(
                source_id=spec.id,
                tool=spec.tool,
                tool_label=spec.tool_label,
                source_path=fpath.resolve(),
                relative_key=rel,
                category=category,
                scope=spec.scope,
                project="_global",
                subcategory=subcategory,
                size_bytes=st[0],
                mtime_ns=st[1],
            )
        )
    return out


def _discover_codex_memories(
    spec: SourceSpec,
    config: HubConfig,
    exclude_dirs: set[str],
    exclude_globs: tuple[str, ...],
) -> list[DiscoveredFile]:
    files = _walk_filtered(
        spec.root,
        exclude_dirs=exclude_dirs,
        exclude_globs=exclude_globs,
        include_exts=spec.include_exts,
    )
    ns = "v2" if "v2" in spec.root.name.lower() else "v1"
    out: list[DiscoveredFile] = []
    for fpath in files:
        st = _safe_stat(fpath)
        if st is None:
            continue
        rel = fpath.relative_to(spec.root).as_posix()
        rel_parts = fpath.relative_to(spec.root).parts

        if rel_parts and rel_parts[0].lower() == "rollout_summaries":
            inferred = infer_project_from_text(fpath.stem, config.project_aliases)
            project = inferred or "_global"
            scope = "project" if inferred else "global"
            tail = "/".join(rel_parts[1:])
            out.append(
                DiscoveredFile(
                    source_id=spec.id,
                    tool=spec.tool,
                    tool_label=spec.tool_label,
                    source_path=fpath.resolve(),
                    relative_key=f"{ns}/{tail}",
                    category="rollout",
                    scope=scope,
                    project=project,
                    subcategory=f"rollout_summaries/{ns}",
                    size_bytes=st[0],
                    mtime_ns=st[1],
                )
            )
        else:
            sub = Path(rel).parent.as_posix()
            sub = ns if sub == "." else f"{ns}/{sub}"
            out.append(
                DiscoveredFile(
                    source_id=spec.id,
                    tool=spec.tool,
                    tool_label=spec.tool_label,
                    source_path=fpath.resolve(),
                    relative_key=f"{ns}/{rel}",
                    category="memory",
                    scope="global",
                    project="_global",
                    subcategory=sub,
                    size_bytes=st[0],
                    mtime_ns=st[1],
                )
            )
    return out


def discover_source(spec: SourceSpec, config: HubConfig) -> list[DiscoveredFile]:
    if not spec.enabled or spec.adapter == "pending":
        return []
    # Reject roots traversing a symlink/junction and archive/source overlap.
    for part in (spec.root.absolute(), *spec.root.absolute().parents):
        try:
            if _is_link(part):
                raise ValueError("linked_source_root")
        except FileNotFoundError:
            continue
    source = spec.root.resolve()
    output = config.output_dir.resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("source_output_overlap")

    exclude_dirs = {d.lower() for d in (*config.global_exclude_dirs, *spec.exclude_dirs)}
    exclude_globs = (*config.global_exclude_globs, *spec.exclude_globs)

    if spec.adapter == "single_file":
        return _discover_single_file(spec, exclude_globs)
    if spec.adapter == "claude_projects":
        return _discover_claude_projects(spec, config, exclude_dirs, exclude_globs)
    if spec.adapter == "qoder_memories":
        return _discover_qoder_memories(spec, config, exclude_dirs, exclude_globs)
    if spec.adapter == "qoder_flat_memory":
        return _discover_qoder_flat_memory(spec, exclude_dirs, exclude_globs)
    if spec.adapter in ("codex_v2", "codex_memories"):
        return _discover_codex_memories(spec, config, exclude_dirs, exclude_globs)
    if spec.adapter in ("orca_bots", "openclaw_agents"):
        return _discover_agent_memories(spec, exclude_dirs, exclude_globs)
    if spec.adapter == "project_instructions":
        return _discover_project_instructions(spec, exclude_globs)
    if spec.adapter in ("directory", "project_memory"):
        found = _discover_directory(spec, exclude_dirs, exclude_globs)
        if spec.adapter == "project_memory":
            return [replace(item, scope="project", project=sanitize_segment(spec.root.parent.name)) for item in found]
        return found
    raise ValueError("unknown_adapter")


def scan_sources(config: HubConfig) -> tuple[list[DiscoveredFile], list[dict[str, Any]]]:
    """Scan configured, bounded sources and report failures without disclosing paths."""
    discovered: list[DiscoveredFile] = []
    reports: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for spec in config.sources:
        report: dict[str, Any] = {"id": spec.id, "status": "ok", "count": 0, "duplicate_count": 0,
                  "empty_file_count": 0}
        reports.append(report)
        if not spec.enabled:
            report["status"] = "disabled"
            continue
        if spec.adapter == "pending":
            report["status"] = "pending"
            continue
        try:
            root_stat = spec.root.stat()
        except FileNotFoundError:
            report["status"] = "missing"
            continue
        except OSError as exc:
            report.update(status="unreachable", error=type(exc).__name__)
            continue
        try:
            expected_file = spec.adapter == "single_file"
            if not (stat.S_ISREG(root_stat.st_mode) if expected_file else stat.S_ISDIR(root_stat.st_mode)):
                raise ValueError("source_type_changed")
            items = discover_source(spec, config)
        except (OSError, ValueError) as exc:
            report.update(status="unreachable", error=type(exc).__name__)
            continue
        for item in items:
            key = os.path.normcase(str(item.source_path))
            if key in seen_paths:
                report["duplicate_count"] += 1
                continue
            seen_paths.add(key)
            discovered.append(item)
            report["count"] += 1
            report["empty_file_count"] += item.size_bytes == 0
        if not report["count"]:
            report["status"] = "duplicate" if report["duplicate_count"] else "empty"
    discovered.sort(key=lambda d: (d.tool, d.category, d.project, d.relative_key.lower()))
    return discovered, reports


def discover_all(config: HubConfig) -> list[DiscoveredFile]:
    discovered, reports = scan_sources(config)
    if any(r["status"] == "unreachable" for r in reports):
        raise OSError("One or more sources could not be scanned")
    return discovered


def snapshot_signature(config: HubConfig) -> dict[str, tuple[int, int]]:
    """Fast stat-only fingerprint of all discovered files for change detection."""
    sig: dict[str, tuple[int, int]] = {}
    for item in discover_all(config):
        sig[os.path.normcase(str(item.source_path))] = (item.size_bytes, item.mtime_ns)
    return sig
