from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_memory_hub.discovery import normalize_project_name
from ai_memory_hub.models import DiscoveredFile, HubConfig, WatchConfig
from ai_memory_hub.parser import parse_memory_file, split_frontmatter


def _dummy_config(tmp: Path) -> HubConfig:
    return HubConfig(
        output_dir=tmp / "out",
        watch=WatchConfig(),
        archive_deleted=True,
        max_changelog_entries=100,
        global_exclude_dirs=(".git", ".omx"),
        global_exclude_globs=("*.sqlite*", ".env*"),
        project_aliases={
            "example-app": ("example-app", "example_app"),
            "example-service": ("example-service", "example_service"),
        },
        sources=(),
    )


class TestParser(unittest.TestCase):
    def test_normalize_project_name(self) -> None:
        aliases = {"example-app": ("example-app", "example_app")}
        self.assertEqual(
            normalize_project_name("D--projects-example-app", aliases),
            ("example-app", "project"),
        )
        self.assertEqual(
            normalize_project_name("C--Users-example", aliases),
            ("_global", "global"),
        )
        self.assertEqual(
            normalize_project_name("d-repos-example_service_api", aliases),
            ("example_service_api", "project"),
        )
        self.assertEqual(
            normalize_project_name("example-platform-0123456789abcdef", aliases),
            ("example-platform", "project"),
        )
        self.assertEqual(
            normalize_project_name("default-0123456789abcdef", aliases),
            ("_global", "global"),
        )
        self.assertEqual(
            normalize_project_name("C--Users-example-Documents-Qoder-2024-01-02-01234567", aliases),
            ("_global", "global"),
        )

    def test_split_frontmatter_preserves_body(self) -> None:
        raw = (
            "---\n"
            "name: 部署校验规则\n"
            "description: 每次部署后验证健康接口\n"
            "type: feedback\n"
            "tags:\n"
            "  - deploy\n"
            "  - ops\n"
            "---\n\n"
            "# 正文标题\n\n保持原文不丢失。\n"
        )
        fm, body = split_frontmatter(raw)
        self.assertEqual(fm["name"], "部署校验规则")
        self.assertEqual(fm["type"], "feedback")
        self.assertEqual(fm["tags"], ["deploy", "ops"])
        self.assertIn("保持原文不丢失。", body)
        self.assertTrue(body.startswith("# 正文标题"))

    def test_parse_codex_rollout_infers_project(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "2024-01-02T03-04-05-abcd-example_app_run_recovery.md"
            f.write_text("# Example App Run Recovery\n\nRecovered stream state cleanly.\n", encoding="utf-8")
            st = f.stat()
            d = DiscoveredFile(
                source_id="codex-v2",
                tool="codex",
                tool_label="Codex",
                source_path=f,
                relative_key=f"rollout_summaries/{f.name}",
                category="rollout",
                scope="global",
                project="_global",
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
            )
            parsed = parse_memory_file(d, _dummy_config(root))
            self.assertEqual(parsed.discovered.project, "example-app")
            self.assertEqual(parsed.discovered.scope, "project")
            self.assertEqual(parsed.title, "Example App Run Recovery")
            self.assertIn("Recovered stream state cleanly.", parsed.summary)
            self.assertIn("project/example-app", parsed.tags)


if __name__ == "__main__":
    unittest.main()
