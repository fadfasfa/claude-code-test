"""Validate the repository's active agent navigation without reading project data."""

from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "docs" / "当前规则"
REGISTRY = RULES / "10-工作区登记.md"
ACTIVE_MARKDOWN = (
    ROOT / "README.md",
    ROOT / "PROJECT.md",
    ROOT / "AGENTS.md",
    ROOT / "CLAUDE.md",
    ROOT / "docs/index.md",
    *RULES.glob("*.md"),
    ROOT / "scripts/README.md",
    ROOT / ".agents/skills/README.md",
    ROOT / ".claude/README.md",
    *ROOT.glob(".agents/skills/*/SKILL.md"),
    *ROOT.glob(".agents/skills/*/references/*.md"),
    *ROOT.glob(".claude/skills/*/SKILL.md"),
    *ROOT.glob(".claude/commands/*.md"),
)
OPTIONAL_LOCAL_PROJECTS = {"sc2-coop-info-zh", "chess-coach-test"}
LINK_TARGET = re.compile(r"\]\(([^)]+)\)")


class GovernanceNavigationTests(unittest.TestCase):
    def test_active_links_resolve_without_promoting_archives(self):
        for document in ACTIVE_MARKDOWN:
            for line in document.read_text(encoding="utf-8").splitlines():
                for target in LINK_TARGET.findall(line):
                    path, _, _ = target.partition("#")
                    if not path or "://" in path:
                        continue
                    destination = (document.parent / path).resolve()
                    with self.subTest(source=document.relative_to(ROOT), target=target):
                        relative = destination.relative_to(ROOT)
                        if (relative.parts[0] in OPTIONAL_LOCAL_PROJECTS
                                and not (ROOT / relative.parts[0]).exists()):
                            self.assertIn("本", line)
                            continue
                        self.assertTrue(destination.exists())
                        if relative.parts[:2] == ("docs", "历史归档"):
                            self.assertRegex(line, "历史|退役|归档")

    def test_shortcuts_reach_the_intended_rule_sections(self):
        # A working file path is not sufficient: a stale anchor drops the agent
        # at the start of the Git manual instead of the selected operation.
        for document in ACTIVE_MARKDOWN:
            for link in LINK_TARGET.findall(document.read_text(encoding="utf-8")):
                rel, _, anchor = link.partition("#")
                if not anchor or "://" in rel:
                    continue
                page = (document.parent / rel).resolve() if rel else document
                if page.parent not in (RULES, ROOT / "scripts"):
                    continue
                with self.subTest(source=document.relative_to(ROOT), target=link):
                    headings = re.findall(
                        r"(?m)^#{1,6} +(.+)$", page.read_text(encoding="utf-8")
                    )
                    keys = [
                        re.sub(r"[^\w -]", "", h.strip().lower()).replace(" ", "-")
                        for h in headings
                    ]
                    self.assertEqual(keys.count(anchor), 1)

    def test_read_only_routes_do_not_require_entering_cleanup_or_pr_repair(self):
        index = (ROOT / "docs/index.md").read_text(encoding="utf-8").splitlines()
        review = next(row for row in index if row.startswith("| 只审查 |"))
        self.assertIn("#只读-pr-审查)", review)
        self.assertNotIn("#pr-修复后的推送规则)", review)
        policy = (RULES / "20-Git与高危操作.md").read_text(encoding="utf-8")
        assets = policy.split("## 高危资产\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("#需要单独授权的高危操作)", assets)
        self.assertIn("#执行规则)", assets)
        shared = policy.split("## cleanup-worktrees 执行合同", 1)[1].split("### ", 1)[0]
        self.assertIn("#worktree-路径与-codex-使用边界)", shared)

    def test_workspace_registry_is_unique_and_points_inside_each_project(self):
        rows = re.findall(
            r"(?m)^\| `([^/]+)/` \| ([^|]+) \| ([^|]+) \|$",
            REGISTRY.read_text(encoding="utf-8"),
        )
        self.assertEqual(len(rows), len({name for name, _, _ in rows}))
        self.assertEqual({name for name, _, _ in rows}, {
            "run", "sm2-randomizer", "sc2-coop-info-zh", "QuantProject",
            "heybox", "sms-monitor", "subtitle_extractor", "chess-coach-test",
        })
        directory_roles = (RULES / "50-目录职责.md").read_text(encoding="utf-8")
        for name, boundary, entry in rows:
            with self.subTest(workspace=name):
                self.assertNotIn(f"| `{name}/`", directory_roles)
                targets = LINK_TARGET.findall(entry)
                self.assertTrue(targets)
                self.assertTrue(all(path.startswith(f"../../{name}/") for path in targets))
                if name == "sc2-coop-info-zh":
                    self.assertIn("独立 Git", boundary)
                if name in {"QuantProject", "chess-coach-test"}:
                    self.assertIn("本地私有", boundary)
                if name == "chess-coach-test":
                    self.assertIn("专用 worktree", boundary)

    def test_git_root_from_representative_workspace_paths(self):
        for relative in (".", "run", "sm2-randomizer", "sc2-coop-info-zh"):
            start = ROOT / relative
            if relative in OPTIONAL_LOCAL_PROJECTS and not start.exists():
                continue
            with self.subTest(start=relative):
                result = subprocess.run(
                    ["git", "rev-parse", "--show-toplevel"], cwd=start, check=True,
                    capture_output=True, text=True, encoding="utf-8",
                )
                owning_root = start if relative in OPTIONAL_LOCAL_PROJECTS else ROOT
                self.assertEqual(Path(result.stdout.strip()).resolve(), owning_root.resolve())


if __name__ == "__main__":
    unittest.main()
