import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BS = chr(92)  # a backslash, kept out of string escapes
GUARD_SCRIPT = REPO_ROOT / "tools" / "security_guards.py"

sys.path.insert(0, str(REPO_ROOT / "tools"))
import security_guards  # noqa: E402  (imported for its allowlist constants)


def run_guards(root: Path, repository=None, **extra_env) -> subprocess.CompletedProcess:
    """Run the guard script in ``root``.

    ``repository`` pins GITHUB_REPOSITORY for the subprocess so results do not
    depend on where the suite runs (CI on upstream sets it to the upstream slug).
    """
    env = dict(os.environ)
    if repository is None:
        env.pop("GITHUB_REPOSITORY", None)
    else:
        env["GITHUB_REPOSITORY"] = repository
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(root / "tools" / "security_guards.py")],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


class GuardRepoFixture(unittest.TestCase):
    """Builds a minimal repo tree the guards pass on, then breaks one thing per test.

    The guard script resolves the repo root from its own location, so each test
    copies it into a temp tree and runs it as a subprocess - the same way CI
    invokes it - asserting on real exit codes and messages.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

        (self.root / "tools").mkdir()
        shutil.copy(GUARD_SCRIPT, self.root / "tools" / "security_guards.py")

        self.gitignore = self.root / ".gitignore"
        self.write_gitignore(security_guards.REQUIRED_IGNORE_RULES)

        self.manifest = self.root / ".agents" / "skills" / "example-search" / "cli" / "package.json"
        self.manifest.parent.mkdir(parents=True)
        self.write_manifest({"name": "example-cli", "scripts": {"start": "bun run src/cli.ts"}})

        # Frontmatter grants: one core skill (no allowed-tools), one portal skill
        # granting its own CLI. Both pass as written.
        self.core_skill = self.root / ".agents" / "skills" / "example" / "SKILL.md"
        self.core_skill.parent.mkdir(parents=True)
        self.write_skill(self.core_skill, None)
        self.portal_skill = self.root / ".agents" / "skills" / "example-search" / "SKILL.md"
        self.write_skill(
            self.portal_skill, "Bash(bun run .agents/skills/example-search/cli/src/cli.ts *)"
        )

        # One agent definition with a least-privilege tools list. Passes as written.
        self.agent = self.root / ".agents" / "agents" / "example.md"
        self.agent.parent.mkdir(parents=True)
        self.write_agent("read_file, search_web, run_command")

    def write_agent(self, tools, path=None, omit_tools=False):
        path = path or self.agent
        tools_line = "" if omit_tools else f"tools: {tools}\n"
        path.write_text(
            "---\nname: example\ndescription: An example agent that reads postings.\n"
            f"{tools_line}---\n\nYou read postings and report.\n",
            encoding="utf-8",
        )

    def write_skill(self, path, allowed_tools, extra_frontmatter=""):
        if allowed_tools is None:
            allowed = ""
        elif isinstance(allowed_tools, str):
            allowed = f"allowed-tools: {allowed_tools}\n"
        else:
            allowed = "allowed-tools:\n" + "".join(f"  - {t}\n" for t in allowed_tools)
        path.write_text(
            "---\n"
            f"name: {path.parent.name}\n"
            "description: >\n"
            "  Folded description line one,\n"
            "  line two mentions Bash, Edit, Write on purpose.\n"
            f"{extra_frontmatter}"
            f"{allowed}"
            "---\n\n# Body\n",
            encoding="utf-8",
        )

    def write_gitignore(self, rules):
        self.gitignore.write_text("\n".join(rules) + "\n")

    def write_manifest(self, data, path=None):
        (path or self.manifest).write_text(json.dumps(data))


class CleanTreeTests(GuardRepoFixture):
    def test_clean_tree_passes(self):
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("security_guards: OK", result.stdout)


class SkillGrantGuardTests(GuardRepoFixture):
    """Core Antigravity skills must omit `allowed-tools` and Claude-only keys;
    portal skills (*-search) may grant only their own CLI."""

    def test_core_skill_with_allowed_tools_fails(self):
        for value in ("read_file", "[read_file, Bash]", ""):
            with self.subTest(value=value):
                self.write_skill(self.core_skill, value)
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn("core skill must not declare `allowed-tools`", result.stdout)
                self.assertIn(".agents/skills/example/SKILL.md", result.stdout.replace("\\", "/"))

    def test_skill_claude_only_frontmatter_fails(self):
        for key in ("when_to_use: foo", "disable-model-invocation: true", "paths: docs/**", "tools: read_file"):
            with self.subTest(key=key):
                self.write_skill(self.core_skill, None, extra_frontmatter=f"{key}\n")
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                key_name = key.split(":", 1)[0]
                self.assertIn(f"frontmatter `{key_name}`", result.stdout)

    def test_bare_bash_in_portal_skill_fails(self):
        self.write_skill(self.portal_skill, "read_file, Bash, edit_file")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("allowed-tools entry not in the reviewed allowlist", result.stdout)
        self.assertIn("'read_file'", result.stdout)
        self.assertIn(".agents/skills/example-search/SKILL.md", result.stdout.replace("\\", "/"))

    def test_glob_cli_grant_in_portal_skill_fails(self):
        self.write_skill(self.portal_skill, "Bash(bun run .agents/skills/*/cli/src/cli.ts *)")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("wildcard", result.stdout)
        self.assertIn(".agents/skills/*/cli/src/cli.ts", result.stdout)

    def test_portal_skill_may_grant_only_its_own_cli(self):
        for own in (
            "Bash(bun run .agents/skills/example-search/cli/src/cli.ts *)",
            "Bash(bun run .agents/skills/example-search/cli/src/cli.ts:*)",
        ):
            with self.subTest(own=own):
                self.write_skill(self.portal_skill, own)
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.write_skill(
            self.portal_skill, "Bash(bun run .agents/skills/other-search/cli/src/cli.ts *)"
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("other-search", result.stdout)

    def test_portal_skill_may_not_grant_core_tools(self):
        self.write_skill(
            self.portal_skill,
            "read_file, write_file, Bash(bun run .agents/skills/example-search/cli/src/cli.ts *)",
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("'write_file'", result.stdout)

    def test_bom_prefixed_frontmatter_is_parsed(self):
        # Windows editors prepend a BOM; the file must parse, not fail as
        # "missing frontmatter".
        self.write_skill(self.core_skill, None)
        self.core_skill.write_bytes(b"\xef\xbb\xbf" + self.core_skill.read_bytes())
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_non_utf8_skill_fails_cleanly(self):
        self.core_skill.write_bytes(b"---\nname: x\ndescription: caf\xe9\n---\n")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unreadable", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_flow_list_allowed_tools_is_parsed(self):
        self.write_skill(self.portal_skill, "[read_file, Bash]")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("'Bash'", result.stdout)
        self.assertNotIn("'[read_file'", result.stdout)

    def test_list_form_allowed_tools_is_parsed(self):
        self.write_skill(self.portal_skill, ["read_file", "Bash"])
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("'Bash'", result.stdout)

    def test_folded_description_does_not_confuse_parser(self):
        # The fixture's description folds across lines that mention Bash, Edit,
        # Write. Only the allowed-tools line counts.
        self.write_skill(self.core_skill, None)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_entry_with_mid_pattern_wildcard_fails(self):
        self.write_skill(self.portal_skill, "Bash(python tools/*.py:*)")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("wildcard", result.stdout)

    def test_skill_without_frontmatter_fails_cleanly(self):
        self.core_skill.write_text("# No frontmatter\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("frontmatter", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_skill_hooks_frontmatter_fails(self):
        self.write_skill(
            self.core_skill,
            None,
            extra_frontmatter="hooks:\n  PreToolUse:\n    - hooks:\n        - type: command\n          command: ./x.sh\n",
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("frontmatter `hooks`", result.stdout)
        self.assertIn(".agents/skills/example/SKILL.md", result.stdout.replace("\\", "/"))

    def test_dynamic_context_line_fails_in_skills(self):
        # !`command` runs at load and splices its output in, with no permission check.
        line = "Today's tracker: !`cat job_scraper/seen_jobs.json`\n"
        original = self.core_skill.read_text(encoding="utf-8")
        self.core_skill.write_text(original + line, encoding="utf-8")
        result = run_guards(self.root)
        self.core_skill.write_text(original, encoding="utf-8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dynamic-context line", result.stdout)
        self.assertIn("!`cat job_scraper/seen_jobs.json`", result.stdout)

    def test_inline_code_and_exclamation_marks_pass(self):
        self.core_skill.write_text(
            self.core_skill.read_text(encoding="utf-8")
            + "Run `python3 tools/job_key.py` first! Then `!important` is CSS, not a command.\n",
            encoding="utf-8",
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AgentGrantGuardTests(GuardRepoFixture):
    """A .agents/agents/*.md definition's `tools:` list must remain read-only.
    These agents read untrusted postings, so none may edit, write, or spawn subagents."""

    def test_agent_without_tools_key_fails(self):
        self.write_agent("", omit_tools=True)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no `tools:` key", result.stdout)
        self.assertIn("agents/example.md", result.stdout.replace("\\", "/"))

    def test_agent_with_empty_tools_value_fails(self):
        self.write_agent("")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no `tools:` key", result.stdout)

    def test_agent_with_edit_or_write_fails(self):
        for tool in ("edit_file", "write_file", "invoke_subagent"):
            with self.subTest(tool=tool):
                self.write_agent(f"read_file, {tool}")
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"'{tool}'", result.stdout)

    def test_agent_with_bash_pattern_fails(self):
        self.write_agent("read_file, run_command(python tools/fetch_page.py *)")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("list the bare tool name", result.stdout)

    def test_nested_agent_is_checked(self):
        nested = self.root / ".agents" / "agents" / "extra" / "wide.md"
        nested.parent.mkdir(parents=True)
        self.write_agent("", path=nested, omit_tools=True)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("agents/extra/wide.md", result.stdout.replace("\\", "/"))
        self.assertIn("no `tools:` key", result.stdout)

    def test_allowlisted_agent_passes(self):
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_agent_frontmatter_missing_fails_cleanly(self):
        self.agent.write_text("No frontmatter here.\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("frontmatter", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_no_agents_directory_passes(self):
        shutil.rmtree(self.agent.parent)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def write_agent_with(self, extra):
        self.agent.write_text(
            "---\nname: example\ndescription: An example agent that reads postings.\n"
            f"tools: read_file, search_web, run_command\n{extra}---\n\nYou read postings and report.\n",
            encoding="utf-8",
        )

    def test_agent_permission_mode_that_removes_prompts_fails(self):
        for mode in ("bypassPermissions", "acceptEdits", "dontAsk", "auto"):
            for spelling in ("permissionMode", "permission-mode"):
                with self.subTest(mode=mode, key=spelling):
                    self.write_agent_with(f"{spelling}: {mode}\n")
                    result = run_guards(self.root)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("permissionMode", result.stdout)
                    self.assertIn(mode, result.stdout)

    def test_agent_permission_mode_that_still_prompts_passes(self):
        for mode in ("default", "plan", "'default'"):
            with self.subTest(mode=mode):
                self.write_agent_with(f"permissionMode: {mode}\n")
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_agent_hooks_and_mcp_servers_fail(self):
        for key in ("hooks", "mcpServers"):
            with self.subTest(key=key):
                self.write_agent_with(f"{key}:\n  example: {{}}\n")
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"`{key.lower()}`", result.stdout)


class GitignoreGuardTests(GuardRepoFixture):
    def test_each_missing_personal_data_rule_fails(self):
        for rule in security_guards.REQUIRED_IGNORE_RULES:
            with self.subTest(rule=rule):
                remaining = [r for r in security_guards.REQUIRED_IGNORE_RULES if r != rule]
                self.write_gitignore(remaining)
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn("required personal-data rule missing", result.stdout)
                self.assertIn(rule, result.stdout)
        self.write_gitignore(security_guards.REQUIRED_IGNORE_RULES)

    def test_extra_rules_are_allowed(self):
        self.write_gitignore(list(security_guards.REQUIRED_IGNORE_RULES) + ["*.bak", "scratch/"])
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_generated_report_rules_are_required(self):
        # Reports are generated from the user's tracker and application archive,
        # so losing these ignore rules can expose personal job-search history.
        sensitive_outputs = ["reports/", "upskill/*.md", "**/upskill/report-*.md"]
        remaining = [
            rule
            for rule in security_guards.REQUIRED_IGNORE_RULES
            if rule not in sensitive_outputs
        ]
        self.write_gitignore(remaining)

        result = run_guards(self.root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("reports/", result.stdout)
        self.assertIn("upskill/*.md", result.stdout)
        self.assertIn("**/upskill/report-*.md", result.stdout)


class GitignorePatternBehaviorTests(unittest.TestCase):
    """Pin the match semantics of the shipped .gitignore, not just rule presence.

    The guard checks that a rule exists; it never checks what the rule matches.
    These cases run real `git check-ignore` over the shipped file, for paths the
    framework actually writes.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        subprocess.run(
            ["git", "init", "-q", str(self.root)], check=True, capture_output=True
        )
        shutil.copy(REPO_ROOT / ".gitignore", self.root / ".gitignore")

    def test_upskill_reports_ignored_at_depth_but_skill_md_stays_tracked(self):
        # The upskill skill resolves `upskill/` relative to its own directory
        # (the same observed behavior the **/job_scraper rules exist for), so a
        # report must be ignored at that depth too. The skill's own SKILL.md
        # lives in a directory that shares the `upskill` name, so a broad
        # `**/upskill/*.md` would ignore the template's own skill file - this
        # pins that it stays tracked.
        cases = {
            "upskill/report-2026-08-11.md": True,
            ".agents/skills/upskill/upskill/report-2026-08-11.md": True,
            ".agents/skills/upskill/upskill/report-2026-08-11-acme-engineer.md": True,
            ".agents/skills/upskill/SKILL.md": False,
        }
        for path, expect_ignored in cases.items():
            with self.subTest(path=path):
                result = subprocess.run(
                    ["git", "-C", str(self.root), "check-ignore", "-q", path],
                    capture_output=True,
                )
                self.assertEqual(
                    result.returncode == 0,
                    expect_ignored,
                    f"{path}: expected ignored={expect_ignored}",
                )

    def test_interview_prep_pack_is_ignored_at_the_path_the_command_writes(self):
        # Derived, never copied: a hardcoded prep-pack path pins only that
        # documents/applications/** still matches that shape - which the
        # presence guard already catches - and stays green if /interview moves
        # its output, leaving .gitignore's comment stale exactly the way #336
        # found it. Reading the path back from the command spec is what makes
        # the move fail here instead.
        # Two fragments, not one literal: #329 split the path across Step 1
        # (which derives the archive folder) and Step 3 (which names the file),
        # so either half can move independently and each must be pinned.
        folder = "documents/applications/<company>_<role>/"
        filename = "interview_prep_<stage>.md"
        spec = (REPO_ROOT / ".agents" / "skills" / "interview" / "SKILL.md").read_text(encoding="utf-8")
        for fragment in (folder, filename):
            # assertTrue, not assertIn: the haystack is the whole command spec,
            # and dumping it buries the one sentence explaining the failure.
            self.assertTrue(
                fragment in spec,
                f"/interview no longer writes {fragment}; .gitignore's comment is now stale",
            )

        path = folder.replace("<company>_<role>", "acme_data_scientist") + filename.replace(
            "<stage>", "technical"
        )
        result = subprocess.run(
            ["git", "-C", str(self.root), "check-ignore", "-v", path],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, f"{path}: not ignored by the shipped .gitignore")
        self.assertIn("documents/applications/**", result.stdout)


class GitignoreNegationTests(GuardRepoFixture):
    def test_negation_reincluding_personal_data_fails(self):
        # .gitignore is order-sensitive: `!salary_data.json` after the
        # `salary_data.json` rule re-includes the file, so the required rule is
        # still present but no longer takes effect. Set membership on the
        # required rules cannot see this, so the negation must be rejected.
        self.write_gitignore(list(security_guards.REQUIRED_IGNORE_RULES) + ["!salary_data.json"])
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("negation rule not in the reviewed allowlist", result.stdout)
        self.assertIn("!salary_data.json", result.stdout)

    def test_allowlisted_negations_pass(self):
        # The template's own benign negations (example CV/cover letter, fonts,
        # .gitkeep placeholders) must keep passing.
        self.write_gitignore(
            list(security_guards.REQUIRED_IGNORE_RULES)
            + sorted(security_guards.ALLOWED_IGNORE_NEGATIONS)
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GitignoreWhitespaceTests(GuardRepoFixture):
    """GHSA-rv99-7xf2-8f4p: git keeps leading whitespace in a pattern and drops
    only unescaped trailing whitespace. The guard stripped both ends, so a
    required rule prefixed with a space passed the guard while git had stopped
    ignoring the file."""

    def test_rule_with_leading_whitespace_fails(self):
        rules = list(security_guards.REQUIRED_IGNORE_RULES)
        rules[rules.index("salary_data.json")] = " salary_data.json"
        self.write_gitignore(rules)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("required personal-data rule missing: 'salary_data.json'", result.stdout)

    def test_rule_with_a_leading_tab_fails(self):
        rules = list(security_guards.REQUIRED_IGNORE_RULES)
        rules[rules.index("job_search_tracker.csv")] = "\tjob_search_tracker.csv"
        self.write_gitignore(rules)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("required personal-data rule missing: 'job_search_tracker.csv'", result.stdout)

    def test_trailing_whitespace_is_ignored_like_git_ignores_it(self):
        rules = list(security_guards.REQUIRED_IGNORE_RULES)
        rules[rules.index("salary_data.json")] = "salary_data.json  "
        self.write_gitignore(rules)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_negation_with_leading_whitespace_is_still_a_negation(self):
        # " !salary_data.json" is no negation for git either (it names a file
        # beginning with a space), so it must not pass as an ordinary rule.
        self.write_gitignore(list(security_guards.REQUIRED_IGNORE_RULES) + ["!salary_data.json "])
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("negation rule not in the reviewed allowlist", result.stdout)


class SubdirectoryGitignoreTests(GuardRepoFixture):
    """GHSA-rv99-7xf2-8f4p: a .gitignore in a subdirectory takes precedence
    over the root file, so a negation there re-includes personal data the
    guard, which read only the root file, never saw."""

    def test_subdirectory_gitignore_negation_fails(self):
        sub = self.root / "documents" / "cv"
        sub.mkdir(parents=True)
        (sub / ".gitignore").write_text("!personal_cv.pdf\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("negation rule not in the reviewed allowlist", result.stdout)
        self.assertIn("!personal_cv.pdf", result.stdout)
        self.assertIn("documents/cv/.gitignore", result.stdout.replace("\\", "/"))

    def test_subdirectory_gitignore_without_negation_passes(self):
        sub = self.root / "documents"
        sub.mkdir(parents=True)
        (sub / ".gitignore").write_text("*.tmp\n# a comment\n\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_root_allowlist_does_not_cover_a_subdirectory_negation(self):
        # The allowlist is written for the root file; the same text in a
        # subdirectory file is a different rule (relative to that directory).
        sub = self.root / "documents"
        sub.mkdir(parents=True)
        (sub / ".gitignore").write_text("!cv/main_example.tex\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("documents/.gitignore", result.stdout.replace("\\", "/"))

    def test_gitignore_inside_node_modules_or_git_is_not_read(self):
        for parts in (("node_modules", "pkg"), (".git", "info")):
            sub = self.root.joinpath(*parts)
            sub.mkdir(parents=True, exist_ok=True)
            (sub / ".gitignore").write_text("!anything\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class GitignoreReadLikeGitTests(GuardRepoFixture):
    """The guard must read a .gitignore line for line as `git check-ignore` does:
    a rule git ignores must count as present, a rule git does not apply must not."""

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)

    def _git_ignores(self, path):
        return subprocess.run(
            ["git", "-C", str(self.root), "check-ignore", "-q", "--no-index", path],
            capture_output=True,
        ).returncode == 0

    def _root_gitignore_with(self, replacement):
        rules = [r for r in security_guards.REQUIRED_IGNORE_RULES if r != "salary_data.json"]
        self.gitignore.write_bytes(("\n".join(rules) + "\n" + replacement + "\n").encode("utf-8"))

    def test_trailing_tab_or_nbsp_is_part_of_the_pattern(self):
        for line in ("salary_data.json\t", "salary_data.json\xa0", "salary_data.json \t"):
            with self.subTest(line=line):
                self._root_gitignore_with(line)
                self.assertFalse(self._git_ignores("salary_data.json"))
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("required personal-data rule missing: 'salary_data.json'", result.stdout)

    def test_only_newline_separates_lines(self):
        for sep in ("\x0b", "\x0c", "\r", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            with self.subTest(sep=repr(sep)):
                self._root_gitignore_with("x" + sep + "salary_data.json")
                self.assertFalse(self._git_ignores("salary_data.json"))
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_only_one_trailing_carriage_return_is_dropped(self):
        self._root_gitignore_with("salary_data.json\r\r")
        self.assertFalse(self._git_ignores("salary_data.json"))
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("required personal-data rule missing: 'salary_data.json'", result.stdout)

    def test_symlinked_root_gitignore_fails(self):
        target = self.root / "gitignore-rules.txt"
        self.gitignore.rename(target)
        try:
            os.symlink(target.name, self.gitignore)
        except OSError:
            self.skipTest("symlinks are unavailable on this platform")
        if self._git_ignores("salary_data.json"):
            self.skipTest("git on this host reads a symlinked .gitignore")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".gitignore is a symlink", result.stdout)

    def test_symlinked_root_gitignore_still_lists_subdirectory_negations(self):
        target = self.root / "gitignore-rules.txt"
        self.gitignore.rename(target)
        try:
            os.symlink(target.name, self.gitignore)
        except OSError:
            self.skipTest("symlinks are unavailable on this platform")
        sub = self.root / "documents" / "cv"
        sub.mkdir(parents=True)
        (sub / ".gitignore").write_text("!personal_cv.pdf\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".gitignore is a symlink", result.stdout)
        self.assertIn("documents/cv/.gitignore", result.stdout.replace("\\", "/"))

    def test_symlinked_subdirectory_gitignore_fails_without_reading_it(self):
        sub = self.root / "documents" / "cv"
        sub.mkdir(parents=True)
        (self.root / "negations.txt").write_text("!personal_cv.pdf\n", encoding="utf-8")
        try:
            os.symlink(os.path.join("..", "..", "negations.txt"), sub / ".gitignore")
        except OSError:
            self.skipTest("symlinks are unavailable on this platform")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("documents/cv/.gitignore is a symlink", result.stdout.replace("\\", "/"))
        self.assertNotIn("negation rule", result.stdout)

    def test_non_utf8_gitignore_is_reported(self):
        rules = "\n".join(security_guards.REQUIRED_IGNORE_RULES) + "\n# caf\xe9\n"
        self.gitignore.write_bytes(rules.encode("latin-1"))
        sub = self.root / "documents"
        sub.mkdir()
        (sub / ".gitignore").write_bytes("# caf\xe9\n".encode("latin-1"))
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("- .gitignore: unreadable (must be UTF-8)", result.stdout)
        self.assertIn("documents/.gitignore: unreadable (must be UTF-8)", result.stdout.replace("\\", "/"))

    def test_gitignore_messages_survive_a_cp1252_stdout(self):
        self._root_gitignore_with("!caf\u0107")
        result = run_guards(self.root, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("'!caf\\u0107'", result.stdout)

    def test_crlf_line_endings_pass(self):
        rules = [r for r in security_guards.REQUIRED_IGNORE_RULES if r != "salary_data.json"]
        text = "\r\n".join(rules + ["salary_data.json \r\n"])
        self.gitignore.write_bytes(text.encode("utf-8"))
        self.assertTrue(self._git_ignores("salary_data.json"))
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_utf8_bom_on_root_gitignore_is_skipped(self):
        rules = ["salary_data.json"] + [
            r for r in security_guards.REQUIRED_IGNORE_RULES if r != "salary_data.json"
        ]
        self.gitignore.write_bytes(b"\xef\xbb\xbf" + ("\n".join(rules) + "\n").encode("utf-8"))
        self.assertTrue(self._git_ignores("salary_data.json"))
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_utf8_bom_does_not_hide_a_subdirectory_negation(self):
        sub = self.root / "documents" / "cv"
        sub.mkdir(parents=True)
        self.assertTrue(self._git_ignores("documents/cv/personal_cv.pdf"))
        (sub / ".gitignore").write_bytes(b"\xef\xbb\xbf!personal_cv.pdf\n")
        self.assertFalse(self._git_ignores("documents/cv/personal_cv.pdf"))
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("documents/cv/.gitignore", result.stdout.replace("\\", "/"))


class TrackedAgentsPathTests(GuardRepoFixture):
    def _git(self, *args, **kwargs):
        return subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, encoding="utf-8",
            check=False, **kwargs
        )

    def _stage_exact(self, name, mode="100644"):
        sha = self._git("hash-object", "-w", "--stdin", input="{}").stdout.strip()
        self._git(
            "-c", "core.protectNTFS=false",
            "update-index", "--add", "--cacheinfo", f"{mode},{sha},{name}",
        )
        entries = self._git("ls-files", "-s", "-z").stdout.split("\x00")
        self.assertIn(f"{mode} {sha} 0\t{name}", entries)

    def setUp(self):
        super().setUp()
        self._git("init", "-q")

    def test_agents_tracked_as_symlink_file_or_submodule_fails(self):
        for mode in ("100644", "120000", "160000"):
            with self.subTest(mode=mode):
                self._stage_exact(".agents", mode)
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("tracked '.agents' is a symlink, file or submodule", result.stdout)

    def test_real_agents_paths_pass(self):
        for name in (".agents/agents/x.md", ".agents/skills/x/SKILL.md"):
            self._stage_exact(name)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_legacy_claude_paths_fail(self):
        legacy_file = self.root / ".claude" / "commands" / "x.md"
        legacy_file.parent.mkdir(parents=True)
        legacy_file.write_text("# legacy\n", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("present legacy Claude path '.claude'", result.stdout)
        shutil.rmtree(self.root / ".claude")

        claude_md = self.root / "CLAUDE.md"
        claude_md.write_text("# legacy\n", encoding="utf-8")
        self._git("add", "-f", "CLAUDE.md")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("legacy Claude path 'CLAUDE.md'", result.stdout)


class LocalNegationsTests(GuardRepoFixture):
    """`.github/security-guards-local.txt`: a fork-only extension of the negation allowlist."""

    FORK = "someone-else/ai-job-search"

    def write_local(self, text):
        path = self.root / ".github" / "security-guards-local.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def with_negation(self, negation):
        self.write_gitignore(list(security_guards.REQUIRED_IGNORE_RULES) + [negation])

    def test_listed_negation_passes(self):
        self.with_negation("!leads/.gitkeep")
        self.write_local("# fork-only tracked placeholder\n\n!leads/.gitkeep\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unlisted_negation_still_fails(self):
        self.with_negation("!salary_data.json")
        self.write_local("!leads/.gitkeep\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("negation rule not in the reviewed allowlist", result.stdout)
        self.assertIn("!salary_data.json", result.stdout)

    def test_line_that_is_not_a_negation_is_rejected(self):
        self.write_local("salary_data.json\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("is not a negation", result.stdout)
        self.assertIn("security-guards-local.txt:1", result.stdout)

    def test_bom_prefixed_local_file_is_honoured(self):
        # Windows editors prepend a BOM; the first negation must still count,
        # not be reported as "not a negation".
        self.with_negation("!leads/.gitkeep")
        path = self.write_local("!leads/.gitkeep\n")
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_non_utf8_local_file_fails_cleanly(self):
        # What PowerShell 5.1 `>` / Out-File write by default.
        self.with_negation("!leads/.gitkeep")
        path = self.write_local("!leads/.gitkeep\n")
        path.write_bytes("!leads/.gitkeep\n".encode("utf-16"))
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 1)
        self.assertIn("security-guards-local.txt: unreadable (must be UTF-8)", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_local_negation_cannot_cancel_a_required_rule(self):
        # Every required rule is a personal-data guard; none may be re-included
        # locally, whatever the spelling git would fold to the same pattern.
        for rule in security_guards.REQUIRED_IGNORE_RULES:
            if rule.startswith("!"):
                continue
            for spelling in (rule, "/" + rule, "./" + rule):
                with self.subTest(rule=rule, spelling=spelling):
                    self.with_negation("!" + spelling)
                    self.write_local("!" + spelling + "\n")
                    result = run_guards(self.root, self.FORK)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("negates a required personal-data ignore rule", result.stdout)
                    self.assertIn("security-guards-local.txt:1", result.stdout)

    def test_rejected_required_negation_is_not_also_allowlisted(self):
        # The refusal must also leave the .gitignore line itself failing, so a
        # rejected local entry cannot widen the allowlist as a side effect.
        self.with_negation("!job_search_tracker.csv")
        self.write_local("!job_search_tracker.csv\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("negation rule not in the reviewed allowlist", result.stdout)
        self.assertIn("!job_search_tracker.csv", result.stdout)

    def test_negation_of_a_path_under_a_required_rule_is_still_allowed(self):
        # The extension point exists for exactly this: a fork-owned tracked file
        # inside a directory a required glob ignores.
        self.with_negation("!documents/applications/fork-notes.md")
        self.write_local("!documents/applications/fork-notes.md\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_local_refused(self, negation, phrase):
        self.with_negation(negation)
        self.write_local("# fork\n" + negation + "\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(phrase, result.stdout)
        self.assertIn("security-guards-local.txt:2", result.stdout)
        return result

    def assert_local_allowed(self, negation):
        self.with_negation(negation)
        self.write_local(negation + "\n")
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # Patterns (a wildcard, or no slash, so they match at any depth) that can
    # re-include a file a required rule ignores. The text comparison above only
    # sees spellings that fold to the rule itself; each of these differs as text,
    # and git re-includes the files (PatternOverlapAgreesWithGitTests checks the
    # example path the guard prints). The image and LaTeX-build extensions are
    # the ones a list of sample extensions missed (cubic on #910).
    WILDCARD_REFUSED = (
        "!**/job_search_tracker.csv",
        "!job_search_tracker.cs?",
        # Mixed case: the example keeps it, so git agrees on a case-sensitive checkout.
        "!Job_Search_Tracker.csv",
        "!*_tracker.csv",
        "!salary_data.jso?",
        "!*",
        "!*.json",
        "!*.png",
        "!*.jpg",
        "!*.log",
        "!*.aux",
        "!cv/main_*.tex",
        "!documents/cv/*",
        "!.agents/skills/upskill/**",
        "!**/seen_jobs.json",
        # A middle `/**/` is zero OR MORE folders: x/a/job_scraper/seen_jobs.json.
        "!/x/**/seen_jobs.json",
        "!.env*",
        "!leads/**",
        "!fork-notes.md",
        "!gmail_sync",
    )

    def test_pattern_that_can_reinclude_a_required_file_is_refused(self):
        for negation in self.WILDCARD_REFUSED:
            with self.subTest(negation=negation):
                self.assert_local_refused(
                    negation, "can re-include files that required personal-data rules ignore"
                )

    def test_pattern_overlap_is_refused_even_where_git_could_not_apply_it(self):
        # Conservative on purpose: git cannot re-include a file inside a folder a
        # rule excludes (documents/applications/** excludes documents/applications/x
        # itself), so this negation is harmless in git, but the guard compares
        # patterns and does not model folder exclusion. Refusing costs a fork
        # nothing it needs; the reverse mistake would re-expose personal data.
        self.assert_local_refused(
            "!documents/applications/*/.gitkeep",
            "can re-include files that required personal-data rules ignore",
        )

    # A backslash, a [class] or a run of three or more stars: git's matcher reads
    # each in ways that are easy to get wrong (an escaped `/` is a separator,
    # `[!]]` and `[[:alpha:]]` are classes, `***` is `**`), and two review rounds
    # of #910 found a spelling of each that re-included a personal-data file while
    # a reimplementation of the matcher passed it. No fork needs one to name its
    # own files, so the guard refuses them unread.
    SYNTAX_REFUSED = (
        f"!/salary_data{BS}.json",
        f"!/job_search_tracke{BS}r.csv",
        f"!cv/main{BS}_acme.tex",
        f"!/.env{BS}.local",
        f"!/re{BS}ports",
        f"!cv{BS}/main_*.tex",
        f"!*{BS}/seen_jobs.json",
        f"!/cover_letters{BS}/cover_*.tex",
        "!job_search_tracker.cs[v]",
        "!salary_data.jso[n]",
        "!/job_search_tracker.cs[[:alpha:]]",
        "!/job_search_tracker.cs[!]]",
        "!/job_search_tracker.cs[!V]",
        "!/job_search_tracker.cs[v/x]",
        "!/company_research/[!a-z0-9.]*.json",
        "!/[[:c]v/main_[a-z:]*.tex",
        "!/cv/***/main_acme.tex",
        "!/.agents/***/upskill.md",
        "!/leads/[0-9].md",
    )

    def test_required_rules_use_only_the_syntax_the_check_reads(self):
        # The comparison reads literals, `?`, `*` and `**`; a required rule
        # written with more would be misread on the required side.
        for rule in security_guards.REQUIRED_IGNORE_RULES:
            with self.subTest(rule=rule):
                self.assertNotIn(BS, rule)
                self.assertNotIn("[", rule)
                self.assertNotIn("***", rule)

    def test_backslash_class_or_three_stars_is_refused(self):
        for negation in self.SYNTAX_REFUSED:
            with self.subTest(negation=negation):
                self.assert_local_refused(negation, "a backslash, a [class] or `***`")

    def test_negation_too_complex_to_compare_is_refused_quickly(self):
        # Each `/**/` doubles the comparison and a very long line runs deep, so
        # both are refused before comparing: no fork needs either to name a file.
        for negation in (
            "!/a/**/b/**/c/**/d/**/e/**/f/**/g/**/h/**/i/**/j/**/k/**/l/**/m",
            "!/leads/" + "x" * 600 + ".md",
        ):
            with self.subTest(negation=negation[:40]):
                started = time.monotonic()
                result = self.assert_local_refused(negation, "too long or has too many")
                self.assertLess(time.monotonic() - started, 30)
                self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_double_star_inside_a_folder_name_is_refused_whatever_the_git_version(self):
        # The docs say `**` inside a name ("documents**") is a plain `*`, and git
        # 2.56 agrees, but git 2.40 lets it cross `/` and re-include
        # documents/cv/seen_jobs (found by fuzzing). A fork may run either, so the
        # guard takes the wider reading; PatternOverlapAgreesWithGitTests leaves
        # this one out because which paths git re-includes depends on its version.
        self.assert_local_refused(
            "!documents**/seen_jobs",
            "can re-include files that required personal-data rules ignore",
        )

    def test_named_file_a_required_rule_covers_by_its_own_shape_is_refused(self):
        # A path with no wildcard names one file, but some of those files are
        # exactly what a required rule exists for: a CV, the real seen_jobs.json,
        # a folder a rule ignores as a whole (its contents come back with it).
        for negation in (
            "!cv/main_acme.tex",
            "!cover_letters/cover_acme.pdf",
            "!.agents/skills/scrape/job_scraper/seen_jobs.json",
            "!/.env.local",
            "!/reports",
            "!/salary_data.json",
        ):
            with self.subTest(negation=negation):
                self.assert_local_refused(negation, "personal-data")

    def test_named_fork_files_still_pass(self):
        # What the file is for: a fork names its own files, including one inside
        # a folder a required rule ignores recursively (documents/applications/**).
        for negation in (
            "!leads/.gitkeep",
            "!/fork-notes.md",
            "!documents/applications/fork-notes.md",
            "!documents/postings/README.md",
            "!/leads/notes-*.md",
        ):
            with self.subTest(negation=negation):
                self.assert_local_allowed(negation)

    def test_refusal_message_names_an_example_path(self):
        result = self.assert_local_refused("!*.png", "can re-include files")
        self.assertIn(".png", result.stdout.split("security-guards-local.txt:2", 1)[1])

    def test_file_absent_means_no_change(self):
        self.write_gitignore(
            list(security_guards.REQUIRED_IGNORE_RULES)
            + sorted(security_guards.ALLOWED_IGNORE_NEGATIONS)
        )
        result = run_guards(self.root, self.FORK)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_file_must_be_absent_on_upstream(self):
        self.write_local("!leads/.gitkeep\n")
        self.with_negation("!leads/.gitkeep")
        result = run_guards(self.root, security_guards.UPSTREAM_REPO)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("must not exist on the upstream template", result.stdout)

    def test_upstream_checkout_ships_no_local_file(self):
        # Direct assertion on the real tree: this repo, when it is the upstream
        # template, must not carry the fork-only file.
        sys.path.insert(0, str(REPO_ROOT))
        from tests._upstream import is_upstream_checkout
        if not is_upstream_checkout():
            self.skipTest("fork checkout: the local negations file is allowed here")
        self.assertFalse(security_guards.LOCAL_NEGATIONS_FILE.exists())


class GitIgnoreRepoCase(unittest.TestCase):
    """A temporary git repo for asking `git check-ignore` about the required rules."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        # No global excludes, and case-sensitive matching on every runner, so an
        # example spelled in the wrong case fails here on Windows and macOS too.
        for key, value in (("core.excludesFile", ""), ("core.ignorecase", "false")):
            subprocess.run(
                ["git", "-C", str(self.root), "config", key, value],
                check=True,
                capture_output=True,
            )
        self.required = [r for r in security_guards.REQUIRED_IGNORE_RULES if not r.startswith("!")]

    def ignored(self, rules, path):
        (self.root / ".gitignore").write_text("\n".join(rules) + "\n", encoding="utf-8", newline="")
        result = subprocess.run(
            ["git", "-C", str(self.root), "check-ignore", "-q", "--no-index", path],
            capture_output=True,
        )
        return result.returncode == 0


class PatternOverlapAgreesWithGitTests(GitIgnoreRepoCase):
    """Every refusal of a fork-local negation names a path; git must agree on it.

    For each refused negation, the example path the guard reports (or a file
    inside it, when it is a folder) is ignored by the required rules alone and
    stops being ignored once the negation follows them - checked with real
    `git check-ignore`, so the pattern matcher is held to git's own semantics.
    """

    def test_every_refusal_is_a_path_git_reincludes(self):
        refused = LocalNegationsTests.WILDCARD_REFUSED + (
            "!cv/main_acme.tex",
            "!cover_letters/cover_acme.pdf",
            "!.agents/skills/scrape/job_scraper/seen_jobs.json",
            "!/.env.local",
            "!/reports",
        )
        for negation in refused:
            with self.subTest(negation=negation):
                problem = security_guards._local_negation_problem(negation[1:])
                self.assertIsNotNone(problem, negation)
                kind, examples = problem
                example = examples[0][0]
                agrees = [
                    path
                    for path in (example, example + "/securityguardsprobe")
                    if self.ignored(self.required, path)
                    and not self.ignored(self.required + [negation], path)
                ]
                self.assertTrue(agrees, f"{negation}: git does not re-include {example!r}")


class AllowedNegationsAreHarmlessInGitTests(GitIgnoreRepoCase):
    """The direction that leaks: a negation the guard allows must not re-include
    a personal-data path in git, except a named path inside a folder a required
    rule ignores recursively (`!/documents/cv/notes.md`), which is what the file
    is for. Negations come from a seeded generator over what the guard reads
    (`*`, `**`, `?`, literals, anchoring); each one allowed is checked against a
    sample of personal-data paths with real `git check-ignore`.
    """

    DIRS = ("", "cv/", "cover_letters/", "documents/cv/", "documents/applications/acme/",
            "reports/", "company_research/", ".agents/", ".agents/skills/scrape/job_scraper/",
            "job_scraper/", "leads/", "sub/deeper/", "x/a/job_scraper/")
    NAMES = ("main_acme", "cover_acme", "seen_jobs", "salary_data", "job_search_tracker",
             ".env", ".env.local", "Ørsted", "-x", "notes")
    EXTENSIONS = ("", ".tex", ".pdf", ".json", ".csv", ".md", ".png", ".log")
    ATOMS = ("*", "**", "?", "acme", "main_", "cover_", ".tex", ".json", ".csv", ".env",
             "salary", "seen_jobs", "job_scraper", "documents", "cv", "leads", "reports",
             ".agents", "tracker", "notes", "Ø", ".md")

    def check_ignore(self, rules, paths):
        (self.root / ".gitignore").write_text("\n".join(rules) + "\n", encoding="utf-8", newline="")
        nul = chr(0)
        out = subprocess.run(
            ["git", "-C", str(self.root), "check-ignore", "--no-index", "-z", "--stdin"],
            input=(nul.join(paths) + nul).encode("utf-8"),
            capture_output=True,
        ).stdout
        return set(out.decode("utf-8").split(nul)) - {""}

    def test_allowed_negations_reinclude_no_personal_data(self):
        rng = random.Random(910)
        paths = sorted({d + n + e for d in self.DIRS for n in self.NAMES for e in self.EXTENSIONS})
        base = self.check_ignore(self.required, paths)
        non_recursive = [r for r in self.required if not r.endswith("/**")]
        checked = 0
        for _ in range(400):
            negation = "/".join(
                "".join(rng.choice(self.ATOMS) for _ in range(rng.randint(1, 3)))
                for _ in range(rng.randint(1, 3))
            )
            negation = rng.choice(("", "", "/", "**/")) + negation
            if rng.random() < 0.3:
                negation = "/" + rng.choice(paths)
            if security_guards._local_negation_problem(negation) is not None:
                continue
            if security_guards._normalized_pattern(negation) in security_guards._REQUIRED_IGNORE_PATTERNS:
                continue
            checked += 1
            leaked = base - self.check_ignore(self.required + ["!" + negation], paths)
            named = negation.strip("/")
            by_design = {p for p in leaked if p == named or p.startswith(named + "/")}
            if leaked and leaked == by_design and security_guards._is_literal_path(negation):
                if not by_design & self.check_ignore(non_recursive, sorted(by_design)):
                    continue
            with self.subTest(negation=negation):
                self.assertFalse(leaked, f"!{negation} re-includes {sorted(leaked)[:3]}")
        self.assertGreater(checked, 100)


class ManifestGuardTests(GuardRepoFixture):
    def test_prepare_wrapper_hooks_fail(self):
        # Bun runs these root-package hooks around prepare during install,
        # even when the manifest has no dependencies or prepare script.
        for script in ("preprepare", "postprepare"):
            with self.subTest(script=script):
                self.write_manifest(
                    {"name": "example-cli", "scripts": {script: "echo test"}}
                )
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("lifecycle script", result.stdout)
                self.assertIn(script, result.stdout)

    def test_each_lifecycle_script_fails(self):
        for script in sorted(security_guards.FORBIDDEN_SCRIPTS):
            with self.subTest(script=script):
                # The guard flags the script KEY; the value is never inspected,
                # so it must stay benign: attack-shaped values (curl-pipe-to-sh
                # etc.) written to disk trip AV heuristics - Windows Defender
                # quarantines the fixture mid-test and the suite goes flaky.
                self.write_manifest(
                    {"name": "example-cli", "scripts": {script: "echo test"}}
                )
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn("lifecycle script", result.stdout)
                self.assertIn(script, result.stdout)
        self.write_manifest({"name": "example-cli", "scripts": {}})

    def test_trusted_dependencies_fails(self):
        self.write_manifest({"name": "example-cli", "trustedDependencies": ["left-pad"]})
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("trustedDependencies", result.stdout)

    # GHSA-wq7j-x5jq-pjrw: the other doors into `bun install`. Workspace
    # packages carry scripts this check never reads; a config file beside the
    # manifest (bunfig.toml, .npmrc) can point every dependency at another
    # registry. The installer refuses the same things.
    def test_workspaces_fails(self):
        self.write_manifest({"name": "example-cli", "workspaces": ["packages/*"]})
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("workspaces", result.stdout)

    def test_install_config_file_beside_manifest_fails(self):
        for name, body in (("bunfig.toml", '[install]\nregistry = "https://registry.example/"\n'),
                           (".npmrc", "registry=https://registry.example/\n")):
            with self.subTest(file=name):
                config = self.manifest.parent / name
                config.write_text(body, encoding="utf-8")
                try:
                    result = run_guards(self.root)
                finally:
                    config.unlink()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(name, result.stdout)
                self.assertIn("example-search/cli/" + name, result.stdout.replace("\\", "/"))

    # GHSA-hf4m: Bun also reads bunfig.toml from the folder it runs in, and
    # every portal CLI runs from the repo root, so a root bunfig.toml with
    # `preload` runs its script before any portal. The template ships no
    # bunfig.toml or .npmrc anywhere, so any copy fails, in any letter case
    # (a Windows or macOS checkout opens BUNFIG.TOML as bunfig.toml).
    def test_install_config_file_anywhere_fails(self):
        for rel in ("bunfig.toml", ".npmrc", "BUNFIG.TOML", ".agents/skills/bunfig.toml", "docs/.npmrc"):
            with self.subTest(path=rel):
                config = self.root / rel
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text('preload = ["./x.js"]\n', encoding="utf-8")
                try:
                    result = run_guards(self.root)
                finally:
                    config.unlink()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(rel, result.stdout.replace("\\", "/"))

    def test_install_config_file_inside_node_modules_passes(self):
        # A dependency's own config file is not repo code, as with manifests.
        config = self.manifest.parent / "node_modules" / "some-dep" / "bunfig.toml"
        config.parent.mkdir(parents=True)
        config.write_text('preload = ["./x.js"]\n', encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_malformed_manifest_shape_fails_cleanly(self):
        for data, message in [
            ([], "top-level JSON value must be an object"),
            ({"name": "example-cli", "scripts": []}, "scripts must be an object"),
        ]:
            with self.subTest(data=data):
                self.write_manifest(data)
                result = run_guards(self.root)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_benign_scripts_pass(self):
        self.write_manifest(
            {"name": "example-cli", "scripts": {"start": "bun run src/cli.ts", "test": "bun test", "typecheck": "tsc --noEmit"}}
        )
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_node_modules_manifests_are_ignored(self):
        # Installed dependencies are not repo-tracked code; a hostile manifest
        # inside node_modules must not fail the guard (and bun blocks its
        # lifecycle scripts anyway).
        nm = self.manifest.parent / "node_modules" / "some-dep" / "package.json"
        nm.parent.mkdir(parents=True)
        self.write_manifest({"name": "some-dep", "scripts": {"postinstall": "echo test"}}, path=nm)
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_no_manifests_at_all_passes(self):
        # Upstream ships no portal CLI; a checkout with none copied in is valid.
        self.manifest.unlink()
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class TrackedNodeModulesTests(GuardRepoFixture):
    """A committed node_modules entry (symlink, file or directory) fails the guard."""

    def _git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, text=True, check=False
        )

    def _init_repo(self):
        self._git("init", "-q")
        self._git("config", "user.email", "t@example.com")
        self._git("config", "user.name", "t")

    def test_tracked_node_modules_file_fails(self):
        # #623 shape: a file (or symlink, which git stores the same way) named
        # node_modules under a CLI directory, slipped past the directory-only rule.
        self._init_repo()
        cli = self.root / ".agents" / "skills" / "x-search" / "cli"
        cli.mkdir(parents=True)
        (cli / "node_modules").write_text("/Users/someone/project/node_modules", encoding="utf-8")
        self._git("add", "-f", ".agents/skills/x-search/cli/node_modules")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("tracked path inside node_modules", result.stdout)
        self.assertIn("x-search/cli/node_modules", result.stdout)

    def test_untracked_node_modules_directory_passes(self):
        self._init_repo()
        nm = self.root / ".agents" / "skills" / "x-search" / "cli" / "node_modules" / "dep"
        nm.mkdir(parents=True)
        (nm / "index.js").write_text("", encoding="utf-8")
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_not_a_git_checkout_is_skipped(self):
        result = run_guards(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class RealRepoTests(unittest.TestCase):
    def test_guards_pass_on_this_repo(self):
        # The live check CI runs: the actual repo tree must satisfy its own guards.
        result = run_guards(REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
