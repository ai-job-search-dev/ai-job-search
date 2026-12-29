"""Every argument of a pre-approved script that names a path is on record here.

`Bash(python tools/x.py:*)` in .claude/settings.json approves x.py with any
arguments, so a new `--out` or `--state` widens that permission without any
change to settings.json. This table lists every argument that takes a value,
for every script on the allow list, and says what it may do with a path. An
argument the table does not know fails, which is the point: decide where it may
write, confine it in the script, then add it here.

It reads add_argument() calls only. A path taken from sys.argv or the
environment, or a switch that turns a read into a write, needs a reviewer.
A rule that names no .py file, such as `Bash(python -m tools.x:*)`, is left to
security_guards.py, which refuses every rule it does not list.
"""
import ast
import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

NOT_A_PATH = "not a path"
READS = "reads the path, never writes it"

# Anything else is a write, described by where the script lets it land.
ARGUMENTS = {
    "salary_lookup.py": {"company": NOT_A_PATH, "--city": NOT_A_PATH},
    "tools/rank_state.py": {
        "--state": "a .json file inside job_scraper/",
        "--today": NOT_A_PATH,
        "--now": NOT_A_PATH,
        "--tracker": READS,
        "--focus": NOT_A_PATH,
        "--limit": NOT_A_PATH,
        "--exclude": NOT_A_PATH,
        "--results": READS,
    },
    "tools/job_key.py": {
        "--company": NOT_A_PATH,
        "--title": NOT_A_PATH,
        "--url": NOT_A_PATH,
        "--audit": "with --migrate, a .json file inside job_scraper/ and its backup",
    },
    "tools/scrape_state.py": {
        "command": NOT_A_PATH,
        "--results": READS,
        "--portal": NOT_A_PATH,
        "--domain": NOT_A_PATH,
    },
    "tools/verify_pdf.py": {
        "pdf": READS,
        "--pages": NOT_A_PATH,
        "--min-chars": NOT_A_PATH,
        "--contains": NOT_A_PATH,
        "--dump-text": "a .txt file inside cv/ or cover_letters/",
    },
    "tools/verify_layout.py": {"pdf": READS},
    "tools/robots_check.py": {},  # one URL, read from sys.argv
    "tools/fetch_page.py": {
        "url": NOT_A_PATH,
        "--out": "the temp directory",
        "--max-chars": NOT_A_PATH,
    },
    "tools/posting_guard.py": {"--in": READS, "--out": "the temp directory"},
    "tools/html_report.py": {"--root": READS, "--out": "an .html file"},
    "tools/story_stats.py": {"--root": READS},
}

VALUELESS_ACTIONS = {"store_true", "store_false", "store_const", "count", "help", "version"}


def allow_rules():
    return json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]


def preapproved_scripts(allow):
    """The Python scripts in `allow`; a rule that names a .py file in any other form is returned whole."""
    found = {rule: re.fullmatch(r"Bash\(python3? (\S+\.py)(?::\*)?\)", rule) for rule in allow}
    return {
        match.group(1) if match else rule
        for rule, match in found.items()
        if match or re.match(r"Bash\(.*\.py[^\w./\\-]", rule)
    }


def value_arguments(source):
    """Every long name, or else the first one, of each add_argument() call that takes a value."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument"):
            continue
        action = next((k.value for k in node.keywords if k.arg == "action"), None)
        if isinstance(action, ast.Constant) and action.value in VALUELESS_ACTIONS:
            continue
        spellings = [a.value for a in node.args if isinstance(a, ast.Constant)]
        names.update([s for s in spellings if s.startswith("--")] or spellings[:1] or ["<computed name>"])
    return names


class PreapprovedPathFlags(unittest.TestCase):
    def test_every_preapproved_script_is_on_record(self):
        self.assertLessEqual(
            preapproved_scripts(allow_rules()), set(ARGUMENTS),
            "write the rule as Bash(python tools/x.py:*) and record the script in ARGUMENTS",
        )

    def test_a_new_script_is_noticed_in_any_rule_form(self):
        for rule in ("Bash(python tools/new.py:*)", "Bash(python tools/new.py *)", "Bash(python tools/new.py*)",
                     "Bash(uv run tools/new.py:*)", "Bash(python3 -u tools/new.py)"):
            with self.subTest(rule=rule):
                self.assertTrue(preapproved_scripts([rule]) - set(ARGUMENTS))

    def test_a_rule_that_names_no_python_script_is_ignored(self):
        for rule in ("Bash(bun run .agents/skills/pythonjobs/cli/src/cli.ts:*)", "Bash(bun run scripts/python-jobs.ts:*)",
                     "Bash(bun run .agents/skills/jobs.py/cli/src/cli.ts:*)", "WebFetch(domain:docs.python.org)"):
            with self.subTest(rule=rule):
                self.assertEqual(preapproved_scripts([rule]), set())

    def test_every_argument_that_takes_a_value_is_on_record(self):
        for script, known in ARGUMENTS.items():
            with self.subTest(script=script):
                actual = value_arguments((REPO / script).read_text(encoding="utf-8"))
                self.assertEqual(
                    actual, set(known),
                    f"{script} runs without a prompt: if the new argument names a file it can write, "
                    "confine it in the script, then record it in ARGUMENTS",
                )

    def test_a_new_path_argument_is_noticed(self):
        source = (REPO / "tools" / "rank_state.py").read_text(encoding="utf-8")
        for added in ('ap.add_argument("--log")', 'ap.add_argument("-l", "--log", type=Path)',
                      'ap.add_argument("--state", "--log")'):
            with self.subTest(added=added):
                self.assertEqual(
                    value_arguments(f"{source}\n{added}\n") - set(ARGUMENTS["tools/rank_state.py"]), {"--log"}
                )


if __name__ == "__main__":
    unittest.main()
