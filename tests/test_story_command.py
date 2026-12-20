"""Tests for the /story command file and its permission."""

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
import security_guards  # noqa: E402

COMMAND_FILE = REPO_ROOT / ".claude" / "commands" / "story.md"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"
EMAIL = "madslorentzen17@gmail.com"


class StoryCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = COMMAND_FILE.read_text(encoding="utf-8")

    def test_starts_with_title(self):
        self.assertTrue(self.text.startswith("# /story"))

    def test_first_screen_copy_present(self):
        for phrase in (
            "/story never posts, sends or uploads anything.",
            "appears under your GitHub account",
            "doesn't use it",
            EMAIL,
            "1. Story with stats",
            "2. Story without stats",
            "3. Not now",
        ):
            self.assertIn(phrase, self.text)

    def test_choice_comes_before_the_script(self):
        self.assertLess(self.text.index("3. Not now"), self.text.index("story_stats.py"))

    def test_not_now_offers_later_routes_before_any_tool(self):
        start = self.text.index("No problem. Whenever you're ready")
        reply = self.text[start:self.text.index("\n", start)]
        for needle in ("/story", "discussions/new?category=stories", EMAIL):
            self.assertIn(needle, reply)
        self.assertLess(start, self.text.index("story_stats.py"))

    def test_never_reads_raw_data_directly(self):
        for line in self.text.splitlines():
            if line.startswith(("python", "cat ", "head ", "grep ", "open(")):
                for name in ("job_search_tracker.csv", "seen_jobs.json", "documents/applications"):
                    self.assertNotIn(name, line)

    def test_no_em_dash(self):
        self.assertNotIn("\u2014", self.text)

    def test_permission_granted(self):
        allow = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["allow"]
        for py in ("python", "python3"):
            entry = f"Bash({py} tools/story_stats.py:*)"
            self.assertIn(entry, allow)
            self.assertIn(entry, security_guards.ALLOWED_PERMISSIONS)


if __name__ == "__main__":
    unittest.main()
