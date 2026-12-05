"""Guards for the /add-portal command spec."""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COMMAND = REPO / ".agents" / "skills" / "add-portal" / "SKILL.md"


class TestAddPortalCommand(unittest.TestCase):
    def test_cli_path_specifies_agents_skills_path(self):
        content = COMMAND.read_text(encoding="utf-8")
        self.assertIn(
            "bun run .agents/skills/<name>/cli/src/cli.ts",
            content,
        )
        self.assertNotIn(
            "bun run skills/<name>/cli/src/cli.ts", content
        )


if __name__ == "__main__":
    unittest.main()
