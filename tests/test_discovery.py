from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ai_memory_hub.discovery import discover_all, discover_source, normalize_project_name
from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig


class TestDiscovery(unittest.TestCase):
    def test_generic_workspace_names_preserve_project_components(self) -> None:
        for slug, expected in (
            ("Z--projects-example-app", "example-app"),
            ("Z--repos-example_service", "example_service"),
            ("Z--git-workspace-team-project-example", "team-project-example"),
            ("Z--git_workspace-team-project-example", "team-project-example"),
            ("Z--workspace-example-0123456789abcdef", "example"),
        ):
            with self.subTest(slug=slug):
                self.assertEqual(normalize_project_name(slug, {}), (expected, "project"))

    def test_explicit_aliases_keep_longest_match(self) -> None:
        aliases = {
            "shared": ("example",),
            "chosen-project": ("team-project-example",),
        }
        self.assertEqual(
            normalize_project_name("Z--repos-team-project-example", aliases),
            ("chosen-project", "project"),
        )

    def test_generic_user_roots_and_skill_paths(self) -> None:
        self.assertEqual(
            normalize_project_name("Z--Users-example", {}),
            ("_global", "global"),
        )
        self.assertEqual(
            normalize_project_name("Users-example--tool-skills-help", {}),
            ("help", "project"),
        )

    def _config(self, root: Path, sources: tuple[SourceSpec, ...]) -> HubConfig:
        return HubConfig(root / 'out', WatchConfig(), True, 100,
                         ('.git', '.omx'), ('*secret*', '.env*'), {}, sources)

    def test_bounded_agent_memories_and_optional_project_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in ('bots/a/MEMORY.md', 'bots/b/MEMORY.md', 'bots/a/memory/note.md',
                        'bots/a/chat.md', 'bots/a/memory/secret.md',
                        'agents/a/workspace/MEMORY.md', 'agents/a/workspace/memory/note.md',
                        'agents/a/workspace/chat.md', 'project/AGENTS.md', 'project/CLAUDE.md',
                        'project/nested/AGENTS.md'):
                f = root / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text('# Durable note\n', encoding='utf8')
            specs = tuple(SourceSpec(a, a, a, a, root / d) for a, d in
                          [('orca_bots', 'bots'), ('openclaw_agents', 'agents'),
                           ('project_instructions', 'project')])
            found = discover_all(self._config(root, specs))
            self.assertEqual(len(found), 7)
            self.assertEqual(len({str(f.source_path) for f in found}), 7)
            self.assertFalse(any(f.source_path.name in ('chat.md', 'secret.md') for f in found))

    def test_source_status_and_scan_failure(self) -> None:
        from ai_memory_hub.discovery import scan_sources
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'notes').mkdir()
            (root / 'empty').mkdir()
            (root / 'notes/a.md').write_text('# A\n', encoding='utf8')
            base = SourceSpec('ok', 'test', 'Test', 'directory', root / 'notes')
            specs = (base, replace(base, id='duplicate'), replace(base, id='missing', root=root/'absent'),
                     replace(base, id='empty', root=root/'empty'), replace(base, id='disabled', enabled=False),
                     replace(base, id='pending', adapter='pending'))
            cfg = self._config(root, specs)
            found, reports = scan_sources(cfg)
            self.assertEqual(len(found), 1)
            self.assertEqual([r['status'] for r in reports],
                             ['ok', 'duplicate', 'missing', 'empty', 'disabled', 'pending'])
            with patch('ai_memory_hub.discovery.os.walk', side_effect=PermissionError('private path')):
                found, reports = scan_sources(replace(cfg, sources=(base,)))
            self.assertEqual(found, [])
            self.assertEqual(reports[0]['status'], 'unreachable')
            self.assertNotIn('private path', str(reports))

    def test_output_loop_and_link_are_not_collected(self) -> None:
        from ai_memory_hub.discovery import scan_sources
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'out').mkdir()
            (root/'out/a.md').write_text('# A\n', encoding='utf8')
            spec = SourceSpec('loop', 'test', 'Test', 'directory', root)
            found, reports = scan_sources(self._config(root, (spec,)))
            self.assertEqual(found, [])
            self.assertEqual(reports[0]['status'], 'unreachable')
            target = root/'outside'
            target.mkdir()
            (target/'note.md').write_text('# A\n', encoding='utf8')
            try:
                (root/'linked').symlink_to(target, target_is_directory=True)
            except OSError:
                import sys
                if sys.platform != 'win32':
                    self.skipTest('Symlink creation unavailable')
                import _winapi
                _winapi.CreateJunction(str(target),str(root/'linked'))
            linked = replace(spec, root=root/'linked')
            with self.assertRaises(ValueError):
                discover_source(linked, self._config(root,(linked,)))

    def test_walk_errors_and_changed_root_type_are_unreachable(self) -> None:
        from ai_memory_hub.discovery import scan_sources
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            notes = root/'notes'
            notes.mkdir()
            spec = SourceSpec('notes', 'test', 'Test', 'directory', notes)
            cfg = self._config(root, (spec,))
            def failed_walk(*args, **kwargs):
                kwargs['onerror'](PermissionError('hidden'))
                return iter(())
            with patch('ai_memory_hub.discovery.os.walk', side_effect=failed_walk):
                found, reports = scan_sources(cfg)
            self.assertEqual(found, [])
            self.assertEqual(reports[0]['status'], 'unreachable')
            notes.rmdir()
            notes.write_text('changed type', encoding='utf8')
            self.assertEqual(scan_sources(cfg)[1][0]['status'], 'unreachable')

    def test_reparse_directories_are_pruned_and_depth_respected(self) -> None:
        from ai_memory_hub import discovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            notes = root/'notes'
            (notes/'linked').mkdir(parents=True)
            (notes/'nested').mkdir()
            (notes/'a.md').write_text('# A\n', encoding='utf8')
            (notes/'linked/hidden.md').write_text('# Hidden\n', encoding='utf8')
            (notes/'nested/deep.md').write_text('# Deep\n', encoding='utf8')
            spec = SourceSpec('notes', 'test', 'Test', 'directory', notes)
            original = discovery._is_link
            with patch.object(discovery, '_is_link', side_effect=lambda p: p.name == 'linked' or original(p)):
                found = discover_source(spec, self._config(root, (spec,)))
            self.assertEqual({f.source_path.name for f in found}, {'a.md','deep.md'})
            limited = replace(spec, max_depth=0)
            found = discover_source(limited, self._config(root, (limited,)))
            self.assertEqual({f.source_path.name for f in found}, {'a.md'})

    def test_partial_scan_and_root_link_fail_closed(self) -> None:
        from ai_memory_hub import discovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            notes = root/'notes'
            notes.mkdir()
            (notes/'a.md').write_text('# A\n', encoding='utf8')
            spec = SourceSpec('notes', 'test', 'Test', 'directory', notes)
            cfg = self._config(root, (spec,))
            def interrupted_walk(*args, **kwargs):
                yield str(notes), [], ['a.md']
                kwargs['onerror'](PermissionError('hidden'))
            with patch.object(discovery.os, 'walk', side_effect=interrupted_walk):
                found, reports = discovery.scan_sources(cfg)
            self.assertEqual(found, [])
            self.assertEqual(reports[0]['status'], 'unreachable')
            original = discovery._is_link
            with patch.object(discovery, '_is_link', side_effect=lambda p: p == notes or original(p)):
                found, reports = discovery.scan_sources(cfg)
            self.assertEqual(found, [])
            self.assertEqual(reports[0]['status'], 'unreachable')

    def test_adapters_and_security_filters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # Claude projects
            claude_mem = root / ".claude" / "projects" / "D--projects-example-app" / "memory"
            claude_mem.mkdir(parents=True)
            (claude_mem / "MEMORY.md").write_text("# Example App Mem\n", encoding="utf-8")
            (claude_mem / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
            # Non-memory file inside project dir should be ignored
            (claude_mem.parent / "transcript.jsonl").write_text("{}\n", encoding="utf-8")

            # Codex v2 with .omx and .git noise
            codex_v2 = root / ".codex" / "memories_v2"
            (codex_v2 / "rollout_summaries").mkdir(parents=True)
            (codex_v2 / ".omx" / "state").mkdir(parents=True)
            (codex_v2 / ".git").mkdir(parents=True)
            (codex_v2 / "memory_summary.md").write_text("# Summary\n", encoding="utf-8")
            (codex_v2 / "rollout_summaries" / "2024-01-02T03-04-05-abcd-example_app_fix.md").write_text(
                "# Fix\n", encoding="utf-8"
            )
            (codex_v2 / ".omx" / "state" / "session.md").write_text("noise\n", encoding="utf-8")
            (codex_v2 / ".git" / "HEAD.md").write_text("noise\n", encoding="utf-8")
            (codex_v2 / "memories.sqlite").write_text("binary", encoding="utf-8")

            # Qoder memories & flat memory
            qoder_proj = (
                root
                / ".qoder-cn"
                / "memories"
                / "01234567"
                / "projects"
                / "d-projects-example-app"
                / "project_tech_stack"
            )
            qoder_proj.mkdir(parents=True)
            (qoder_proj / "技术栈.md").write_text("# 技术栈\n", encoding="utf-8")
            (root / ".qoder-cn" / "memories" / "db").mkdir(parents=True)
            (root / ".qoder-cn" / "memories" / "db" / "memory.db").write_text("db", encoding="utf-8")

            qoder_flat = root / ".qoder-cn" / "memory"
            qoder_flat.mkdir(parents=True)
            (qoder_flat / "feedback-clear-diagnosis.md").write_text("# 清晰诊断\n", encoding="utf-8")
            (qoder_flat / "user-profile.md").write_text("# 用户偏好\n", encoding="utf-8")

            cfg = HubConfig(
                output_dir=root / "out",
                watch=WatchConfig(),
                archive_deleted=True,
                max_changelog_entries=100,
                global_exclude_dirs=(".git", ".omx"),
                global_exclude_globs=("*.sqlite*", "*.db*", ".env", ".env.*", "*secret*"),
                project_aliases={"example-app": ("example-app", "example_app")},
                sources=(
                    SourceSpec(
                        id="claude-proj",
                        tool="claude-code",
                        tool_label="Claude Code",
                        adapter="claude_projects",
                        root=root / ".claude" / "projects",
                        category="memory",
                        scope="project",
                        include_exts=(".md",),
                    ),
                    SourceSpec(
                        id="codex-v2",
                        tool="codex",
                        tool_label="Codex",
                        adapter="codex_v2",
                        root=codex_v2,
                        category="memory",
                        scope="global",
                        include_exts=(".md",),
                    ),
                    SourceSpec(
                        id="qoder-cn-mem",
                        tool="qoder-cn",
                        tool_label="Qoder CN",
                        adapter="qoder_memories",
                        root=root / ".qoder-cn" / "memories",
                        category="memory",
                        scope="project",
                        include_exts=(".md",),
                    ),
                    SourceSpec(
                        id="qoder-cn-flat",
                        tool="qoder-cn",
                        tool_label="Qoder CN",
                        adapter="qoder_flat_memory",
                        root=qoder_flat,
                        category="feedback",
                        scope="global",
                        include_exts=(".md",),
                    ),
                ),
            )

            found = discover_all(cfg)
            names = {f.source_path.name for f in found}
            self.assertEqual(
                names,
                {
                    "MEMORY.md",
                    "memory_summary.md",
                    "2024-01-02T03-04-05-abcd-example_app_fix.md",
                    "技术栈.md",
                    "feedback-clear-diagnosis.md",
                    "user-profile.md",
                },
            )
            by_name = {f.source_path.name: f for f in found}
            self.assertEqual(by_name["MEMORY.md"].project, "example-app")
            self.assertEqual(by_name["技术栈.md"].project, "example-app")
            self.assertEqual(by_name["2024-01-02T03-04-05-abcd-example_app_fix.md"].category, "rollout")
            self.assertEqual(by_name["feedback-clear-diagnosis.md"].category, "feedback")
            self.assertEqual(by_name["user-profile.md"].category, "memory")


if __name__ == "__main__":
    unittest.main()
