"""Where the posting integrity gate (tools/posting_guard.py) is wired beyond /apply
Step 0 and /rank Step 2: the archive, /interview, and the trust-boundary rules.

Why this test exists: a gate that only runs in one place is bypassed the moment
a posting reaches the workflow another way - from the archive in /interview, or
pasted by hand. These pins keep each entry point naming the gate, and keep the
archive free of the excerpts the gate removed (counts only), so a stripped
payload is never re-read by a later session.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APPLY = REPO / ".claude" / "commands" / "apply.md"
INTERVIEW = REPO / ".claude" / "commands" / "interview.md"
RESEARCH = REPO / ".claude" / "skills" / "job-application-assistant" / "09-web-research.md"


class ArchiveWiring(unittest.TestCase):
    def setUp(self):
        text = APPLY.read_text(encoding="utf-8")
        self.step6b = re.search(r"### Step 6b: Record the Application(.*?)(?=### Application-Form Fields)", text, re.DOTALL).group(1)

    def test_archive_stores_cleaned_text_with_counts_only(self):
        item7 = re.search(r"7\. \*\*Archive the posting now\.\*\*(.*?)(?=\n\n|\Z)", self.step6b, re.DOTALL).group(1)
        self.assertIn("verbatim", item7)  # still never a summary (test_apply_records_application pins it too)
        self.assertIn("posting_guard", item7)
        self.assertIn("counts", item7)
        self.assertRegex(item7, r"never .*excerpt", "removed content must not be re-archived as quotes")


class InterviewWiring(unittest.TestCase):
    def test_step1_gates_the_archived_posting_in_text_mode(self):
        text = INTERVIEW.read_text(encoding="utf-8")
        step1 = re.search(r"## Step 1: Load the Application Context(.*?)(?=\n## Step 2)", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", step1)
        self.assertIn("--text", step1)


class OtherFrontDoors(unittest.TestCase):
    """The skill's own Step 1, /outcome's fresh-fetch archive and /interview's
    fetch fallback are the other places a posting enters; each names the gate."""

    def test_skill_step1_names_the_gate(self):
        text = (REPO / ".claude" / "skills" / "job-application-assistant" / "SKILL.md").read_text(encoding="utf-8")
        step1 = re.search(r"### Step 1: Research & Evaluate Fit(.*?)(?=### Step 2)", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", step1)
        # The gate shipped in 1.3.6; any later edit bumps the marker again.
        version = re.search(r"^framework_version: (\d+)\.(\d+)\.(\d+)$", text, re.MULTILINE)
        self.assertIsNotNone(version)
        self.assertGreaterEqual(tuple(int(part) for part in version.groups()), (1, 3, 6))

    def test_outcome_fresh_fetch_is_gated(self):
        text = (REPO / ".claude" / "commands" / "outcome.md").read_text(encoding="utf-8")
        self.assertIn("posting_guard", text)

    def test_upskill_targeted_fetch_is_gated(self):
        """/upskill <URL> WebFetched a posting and read it straight as content;
        the Oct 18 trust-boundary line told it the text was untrusted but named
        no gate. Pin the step in both modes and the scoped grant."""
        path = REPO / ".claude" / "skills" / "upskill" / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        targeted = re.search(r"### Targeted mode(.*?)(?=\n## Step 3)", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", targeted)
        self.assertIn("--text", targeted)
        self.assertIn("${SCRATCHPAD:?", targeted)
        self.assertNotRegex(targeted, r"\$SCRATCHPAD/", "use ${SCRATCHPAD:?...} so an unset variable fails loudly")
        # Aggregate mode may WebFetch a tracker row's `source` URL to infer
        # skills; that page is the posting too, and it goes through the same
        # gate before anything is read from it.
        aggregate = re.search(r"## Step 3: Pass 1(.*?)### Targeted mode", text, re.DOTALL).group(1)
        self.assertIn("WebFetch the row's `source` URL", aggregate)
        self.assertIn("posting_guard", aggregate)
        self.assertIn("--text", aggregate)
        self.assertIn("${SCRATCHPAD:?", aggregate)
        self.assertIn("(on Windows, `python`)", aggregate, "Step 2's Windows note sits a section above this command")
        tools = re.search(r"^allowed-tools:\s*(.*)$", text, re.M).group(1)
        for spelling in ("python", "python3"):
            self.assertIn(f"Bash({spelling} tools/posting_guard.py:*)", tools,
                          "`.claude/settings.json` already allows the gate for the session; "
                          "the scoped grant pre-approves it so the step runs without a "
                          "prompt in an untrusted workspace, like the scraper's job_key.py grant")

    def test_notion_sync_digest_is_gated(self):
        """/notion-sync Step 5.3 WebFetches the job URL and writes a digest of it
        into Notion; the digest is built from the gate's cleaned text only."""
        text = (REPO / ".claude" / "commands" / "notion-sync.md").read_text(encoding="utf-8")
        step5 = re.search(r"## Step 5: Write the Detail Page(.*?)(?=^---$)", text, re.DOTALL | re.MULTILINE).group(1)
        posting = re.search(r"^3\. \*\*The posting\*\*(.*?)(?=^4\. )", step5, re.DOTALL | re.MULTILINE).group(1)
        self.assertIn("posting_guard", posting)
        self.assertIn("--text", posting)
        self.assertIn("${SCRATCHPAD:?", posting)
        self.assertIn("cleaned", posting)
        # Exit 1 is a dead page, not a suspicious one.
        self.assertIn("Posting text could not be read", posting)
        # A page body is stored and re-read by later sessions, so the gate's
        # quoted findings (fragments of the content it stripped) stay out of it,
        # as /apply's archive keeps counts only; the user sees them in Step 6.
        self.assertRegex(posting, r"never copy the gate's findings into the page")
        step6 = re.search(r"## Step 6: Report(.*?)(?=^## (?!Pipeline Sync)|\Z)", text, re.DOTALL | re.MULTILINE).group(1)
        self.assertIn("⚠", step6, "Step 5.3 sends flagged postings here; the report must list them")
        self.assertIn("findings", step6)
        self.assertIn("exit 1", step6, "a hidden-only page (exit 1 with ⚠) is flagged too")

    def test_interview_fetch_fallback_is_gated(self):
        text = INTERVIEW.read_text(encoding="utf-8")
        step1 = re.search(r"## Step 1: Load the Application Context(.*?)(?=\n## Step 2)", text, re.DOTALL).group(1)
        fallback = re.search(r"2\. \*\*Fallbacks\*\*(.*?)(?=\n3\. )", step1, re.DOTALL).group(1)
        self.assertIn("posting_guard", fallback)

    def test_scratchpad_is_guarded_everywhere_the_gate_writes(self):
        for path in (
            APPLY,
            REPO / ".claude" / "agents" / "posting-fetcher.md",
            REPO / ".claude" / "agents" / "posting-scorer.md",
            REPO / ".claude" / "skills" / "upskill" / "SKILL.md",
            REPO / ".claude" / "commands" / "notion-sync.md",
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, r"\$SCRATCHPAD/", "use ${SCRATCHPAD:?...} so an unset variable fails loudly")
                self.assertIn("${SCRATCHPAD:?", text)

    def test_fetch_agents_can_discover_installed_portals(self):
        for name in ("posting-fetcher.md", "posting-scorer.md"):
            text = (REPO / ".claude" / "agents" / name).read_text(encoding="utf-8")
            tools = re.search(r"^tools:\s*(.*)$", text, re.M).group(1)
            with self.subTest(agent=name):
                self.assertIn("Glob", tools, "rung 1 needs to find .agents/skills/*/SKILL.md")


class TrustBoundaryWiring(unittest.TestCase):
    def test_09_trust_boundary_names_the_gate(self):
        text = RESEARCH.read_text(encoding="utf-8")
        boundary = re.search(r"## Trust boundary(.*?)(?=\n## )", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", boundary)
        self.assertIn("framework_version: 1.1.9", text)


class RefusedVerdictWiring(unittest.TestCase):
    """#865: the gate's third outcome, `refused (no text to evaluate)`, means the
    fetch or paste gave nothing readable - not that the posting is suspicious.
    Every caller says what to do with it, quoting the verdict exactly as the tool
    prints it, so renaming the string in the tool fails here instead of leaving
    the callers to improvise."""

    @classmethod
    def setUpClass(cls):
        source = (REPO / "tools" / "posting_guard.py").read_text(encoding="utf-8")
        cls.verdict = re.search(r'^NO_TEXT_VERDICT = "([^"]+)"$', source, re.MULTILINE).group(1)

    def test_every_caller_names_the_refused_verdict(self):
        callers = [
            APPLY,
            INTERVIEW,
            REPO / ".claude" / "commands" / "rank.md",
            REPO / ".claude" / "commands" / "outcome.md",
            REPO / ".claude" / "agents" / "posting-fetcher.md",
            REPO / ".claude" / "agents" / "posting-scorer.md",
            REPO / ".claude" / "skills" / "job-application-assistant" / "SKILL.md",
            REPO / ".claude" / "skills" / "upskill" / "SKILL.md",
            REPO / ".claude" / "commands" / "notion-sync.md",
        ]
        for path in callers:
            text = path.read_text(encoding="utf-8")
            with self.subTest(caller=path.name):
                self.assertIn(self.verdict, text)
                # Exit 2 = the gate did not run; no caller may go on with ungated text.
                self.assertRegex(text, r"(?i)exit 2 \(?(means )?the gate itself did not run")
                self.assertRegex(text, r"(?i)never (read|archive)[^.]*ungated text")

    def test_rank_records_a_refused_fetch_as_unreachable_not_scored(self):
        for path in (REPO / ".claude" / "commands" / "rank.md", REPO / ".claude" / "agents" / "posting-scorer.md"):
            text = path.read_text(encoding="utf-8")
            line = next(l for l in text.splitlines() if self.verdict in l)
            with self.subTest(caller=path.name):
                self.assertIn("`unreachable`", line)
                self.assertIn("never as scored", line)
                # A ⚠ from any failed rung must survive an all-fail run too.
                self.assertRegex(line, r"⚠ verdict line is the `fetch_error`")

    def test_apply_never_evaluates_an_empty_posting(self):
        text = APPLY.read_text(encoding="utf-8")
        step0 = re.search(r"## Step 0: Parse Input(.*?)(?=\n## Step 1)", text, re.DOTALL).group(1)
        self.assertIn(self.verdict, step0)
        self.assertIn("Never evaluate fit on an empty posting", step0)


if __name__ == "__main__":
    unittest.main()
