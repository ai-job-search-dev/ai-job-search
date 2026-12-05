import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
LINTER_SCRIPT = REPO_ROOT / "tools" / "lint_skills.py"


def run_linter(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "lint_skills.py")],
        capture_output=True,
        text=True,
    )


class LinterRepoFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

        tools = self.root / "tools"
        tools.mkdir()
        shutil.copy(LINTER_SCRIPT, tools / "lint_skills.py")
        # The Python-test CI job does not install PyYAML; the separate lint job
        # does. These settings-focused tests only need a valid frontmatter map.
        # The stub parses simple "key: value" lines, enough for the flat
        # frontmatter these fixtures write, so the checks under test see the
        # actual file content instead of a canned mapping.
        (tools / "yaml.py").write_text(
            "class YAMLError(Exception):\n"
            "    pass\n\n"
            "def safe_load(text):\n"
            "    result = {}\n"
            "    for line in (text or '').splitlines():\n"
            "        if ':' in line:\n"
            "            key, _, value = line.partition(':')\n"
            "            result[key.strip()] = value.strip()\n"
            "    return result\n",
            encoding="utf-8",
        )

        skill = self.root / ".agents" / "skills" / "example" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            "---\nname: example\ndescription: Example skill\n---\n",
            encoding="utf-8",
            newline="\n",
        )

        self.portal_skill = self.root / ".agents" / "skills" / "example-search" / "SKILL.md"
        self.portal_skill.parent.mkdir(parents=True)
        self.portal_skill.write_text(
            "---\nname: example-search\ndescription: Example portal skill\n---\n",
            encoding="utf-8",
            newline="\n",
        )

        self.agent = self.root / ".agents" / "agents" / "example.md"
        self.agent.parent.mkdir(parents=True)
        self.agent.write_text(
            "---\nname: example\ndescription: Example agent\ntools: read_file, search_web, run_command\n---\n",
            encoding="utf-8",
            newline="\n",
        )


class SkillAndAgentCheckTests(LinterRepoFixture):
    """check_skill() and check_agent() are the linter's main job."""

    def write_skill(self, frontmatter: str, portal: bool = False):
        skill = self.portal_skill if portal else (self.root / ".agents" / "skills" / "example" / "SKILL.md")
        skill.write_text(frontmatter, encoding="utf-8", newline="\n")

    def test_valid_fixture_passes(self):
        result = run_linter(self.root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("lint_skills: OK", result.stdout)

    def test_allowed_tools_referencing_a_missing_file_fails(self):
        self.write_skill(
            "---\n"
            "name: example-search\n"
            "description: Example portal skill\n"
            "allowed-tools: Bash(bun run .agents/skills/example-search/DOES_NOT_EXIST.ts *)\n"
            "---\n",
            portal=True,
        )

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("allowed-tools references a missing file", result.stdout)
        self.assertIn("DOES_NOT_EXIST.ts", result.stdout)

    def test_allowed_tools_referencing_an_existing_file_passes(self):
        target = self.root / ".agents" / "skills" / "example-search" / "cli.ts"
        target.write_text("// present\n", encoding="utf-8", newline="\n")
        self.write_skill(
            "---\n"
            "name: example-search\n"
            "description: Example portal skill\n"
            "allowed-tools: Bash(bun run .agents/skills/example-search/cli.ts *)\n"
            "---\n",
            portal=True,
        )

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_core_skill_with_allowed_tools_fails(self):
        self.write_skill(
            "---\n"
            "name: example\n"
            "description: Example skill\n"
            "allowed-tools: read_file\n"
            "---\n"
        )

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("core skill must not declare 'allowed-tools'", result.stdout)

    def test_skill_with_claude_only_frontmatter_fails(self):
        for key in ("when_to_use: trigger", "disable-model-invocation: true", "paths: *.md", "hooks: true", "tools: read_file"):
            with self.subTest(key=key):
                self.write_skill(
                    "---\n"
                    "name: example\n"
                    "description: Example skill\n"
                    f"{key}\n"
                    "---\n"
                )
                result = run_linter(self.root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("unsupported Claude-only key", result.stdout)

    def test_skill_with_crlf_line_endings_fails(self):
        skill = self.root / ".agents" / "skills" / "example" / "SKILL.md"
        skill.write_bytes(b"---\r\nname: example\r\ndescription: Example skill\r\n---\r\n")

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("must use LF line endings", result.stdout)

    def test_frontmatter_missing_description_fails(self):
        self.write_skill("---\nname: example\ndescription:\n---\n")

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("missing required key 'description'", result.stdout)

    def test_agent_missing_frontmatter_fails(self):
        self.agent.write_text("# No frontmatter\n", encoding="utf-8")

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("missing YAML frontmatter", result.stdout)

    def test_agent_missing_description_fails(self):
        self.agent.write_text("---\nname: example\ndescription:\n---\n", encoding="utf-8")

        result = run_linter(self.root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("missing required key 'description'", result.stdout)


if __name__ == "__main__":
    unittest.main()
