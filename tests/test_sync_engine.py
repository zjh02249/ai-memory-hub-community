from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai_memory_hub.models import HubConfig, SourceSpec, WatchConfig
from ai_memory_hub.sync_engine import run_sync


class TestSyncEngine(unittest.TestCase):
    def _build_config(self, root: Path) -> HubConfig:
        return HubConfig(
            output_dir=root / "vault",
            watch=WatchConfig(),
            archive_deleted=True,
            max_changelog_entries=200,
            global_exclude_dirs=(".git", ".omx"),
            global_exclude_globs=("*.sqlite*", ".env*"),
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
                    id="gemini-rule",
                    tool="gemini",
                    tool_label="Gemini",
                    adapter="single_file",
                    root=root / ".gemini" / "GEMINI.md",
                    category="rule",
                    scope="global",
                    include_exts=(".md",),
                ),
                SourceSpec(
                    id="codex-rules",
                    tool="codex",
                    tool_label="Codex",
                    adapter="directory",
                    root=root / ".codex" / "rules",
                    category="rule",
                    scope="global",
                    include_exts=(".md", ".rules"),
                ),
            ),
        )

    def test_full_lifecycle_add_idempotent_update_archive_and_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            claude_mem = root / ".claude" / "projects" / "D--projects-example-app" / "memory"
            claude_mem.mkdir(parents=True)
            f_mem = claude_mem / "deploy-note.md"
            original_content = "# Deploy Note\n\nAlways verify health check.\n"
            f_mem.write_text(original_content, encoding="utf-8")

            (root / ".gemini").mkdir(parents=True)
            f_gem = root / ".gemini" / "GEMINI.md"
            f_gem.write_text("# Deploy Note\n\nAlways verify health check.\n", encoding="utf-8")

            (root / ".codex" / "rules").mkdir(parents=True)
            f_rule = root / ".codex" / "rules" / "default.rules"
            f_rule.write_text("prefix_rule(pattern=[\"git\"])\n", encoding="utf-8")

            cfg = self._build_config(root)

            # 1. Initial sync
            r1 = run_sync(cfg)
            self.assertEqual(r1.added, 3)
            self.assertEqual(r1.updated, 0)
            self.assertEqual(r1.archived, 0)
            self.assertEqual(r1.total_active, 3)
            self.assertEqual(r1.errors, ())

            # Original file must never be mutated
            self.assertEqual(f_mem.read_text(encoding="utf-8"), original_content)

            # Views & exports created
            index_text = (cfg.output_dir / "INDEX.md").read_text(encoding="utf-8")
            self.assertIn("example-app", index_text)
            self.assertIn("跨工具重复内容提示", index_text)
            self.assertTrue((cfg.output_dir / "by-project" / "example-app.md").exists())
            self.assertTrue((cfg.output_dir / "by-category" / "rules.md").exists())
            self.assertTrue((cfg.output_dir / "by-tool" / "codex" / "rules" / "default.rules.md").exists())

            jsonl_lines = (cfg.output_dir / "exports" / "memories.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(jsonl_lines), 3)
            records = [json.loads(line) for line in jsonl_lines]
            self.assertEqual({r["tool"] for r in records}, {"claude-code", "gemini", "codex"})

            # 2. Idempotent second run
            r2 = run_sync(cfg)
            self.assertEqual(r2.added, 0)
            self.assertEqual(r2.updated, 0)
            self.assertEqual(r2.archived, 0)
            self.assertEqual(r2.unchanged, 3)

            # 3. Update one source file
            f_mem.write_text("# Deploy Note\n\nUpdated verification checklist.\n", encoding="utf-8")
            r3 = run_sync(cfg)
            self.assertEqual(r3.added, 0)
            self.assertEqual(r3.updated, 1)
            self.assertEqual(r3.unchanged, 2)
            archived_doc = (cfg.output_dir / "by-tool" / "claude-code" / "memories" / "example-app" / "deploy-note.md").read_text(encoding="utf-8")
            self.assertIn("Updated verification checklist.", archived_doc)

            # 4. Delete source file -> safely archived into _archive/deleted/
            f_gem.unlink()
            r4 = run_sync(cfg)
            self.assertEqual(r4.archived, 1)
            self.assertEqual(r4.total_active, 2)
            deleted_copies = list((cfg.output_dir / "_archive" / "deleted").rglob("GEMINI.md"))
            self.assertEqual(len(deleted_copies), 1)
            changelog_text = (cfg.output_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("已归档(源已删)", changelog_text)


if __name__ == "__main__":
    unittest.main()
