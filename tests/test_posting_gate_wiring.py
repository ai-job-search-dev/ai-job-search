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
SKILLS = REPO / ".agents" / "skills"
AGENTS = REPO / ".agents" / "agents"
APPLY = SKILLS / "apply" / "SKILL.md"
APPLY_TRACKING = SKILLS / "apply" / "references" / "verification-and-tracking.md"
INTERVIEW = SKILLS / "interview" / "SKILL.md"
RESEARCH = SKILLS / "job-application-assistant" / "references" / "09-web-research.md"


class ArchiveWiring(unittest.TestCase):
    def setUp(self):
        text = APPLY_TRACKING.read_text(encoding="utf-8")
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
        text = (SKILLS / "job-application-assistant" / "SKILL.md").read_text(encoding="utf-8")
        step1 = re.search(r"### Step 1: Research & Evaluate Fit(.*?)(?=### Step 2)", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", step1)

    def test_outcome_fresh_fetch_is_gated(self):
        text = (SKILLS / "outcome" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("posting_guard", text)

    def test_upskill_targeted_fetch_is_gated(self):
        """/upskill <URL> fetched a posting and read it straight as content;
        pin the step in both modes."""
        path = SKILLS / "upskill" / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        targeted = re.search(r"### Targeted mode(.*?)(?=\n## Step 3)", text, re.DOTALL).group(1)
        self.assertIn("posting_guard", targeted)
        self.assertIn("--text", targeted)
        self.assertIn("${SCRATCHPAD:?", targeted)
        self.assertNotRegex(targeted, r"\$SCRATCHPAD/", "use ${SCRATCHPAD:?...} so an unset variable fails loudly")
        aggregate = re.search(r"## Step 3: Pass 1(.*?)### Targeted mode", text, re.DOTALL).group(1)
        self.assertIn("fetch the row's `source` URL", aggregate)
        self.assertIn("posting_guard", aggregate)
        self.assertIn("--text", aggregate)
        self.assertIn("${SCRATCHPAD:?", aggregate)
        self.assertIn("(on Windows, `python`)", aggregate)

    def test_notion_sync_digest_is_gated(self):
        """/notion-sync Step 5.3 fetches the job URL and writes a digest of it
        into Notion; the digest is built from the gate's cleaned text only."""
        text = (SKILLS / "notion-sync" / "SKILL.md").read_text(encoding="utf-8")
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
            AGENTS / "posting-fetcher.md",
            AGENTS / "posting-scorer.md",
            SKILLS / "upskill" / "SKILL.md",
            SKILLS / "notion-sync" / "SKILL.md",
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, r"\$SCRATCHPAD/", "use ${SCRATCHPAD:?...} so an unset variable fails loudly")
                self.assertIn("${SCRATCHPAD:?", text)

    def test_fetch_agents_can_discover_installed_portals(self):
        for name in ("posting-fetcher.md", "posting-scorer.md"):
            text = (AGENTS / name).read_text(encoding="utf-8")
            tools = re.search(r"^tools:\s*(.*)$", text, re.M).group(1)
            with self.subTest(agent=name):
                self.assertIn("run_command", tools, "rung 1 needs to find .agents/skills/*/SKILL.md")
                self.assertIn("read_file", tools)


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
            SKILLS / "rank" / "references" / "scoring-and-state.md",
            SKILLS / "outcome" / "SKILL.md",
            AGENTS / "posting-fetcher.md",
            AGENTS / "posting-scorer.md",
            SKILLS / "job-application-assistant" / "SKILL.md",
            SKILLS / "upskill" / "SKILL.md",
            SKILLS / "notion-sync" / "SKILL.md",
        ]
        for path in callers:
            text = path.read_text(encoding="utf-8")
            with self.subTest(caller=path.name):
                self.assertIn(self.verdict, text)
                # Exit 2 = the gate did not run; no caller may go on with ungated text.
                self.assertRegex(text, r"(?i)exit 2 \(?(means )?the gate itself did not run")
                self.assertRegex(text, r"(?i)never (read|archive)[^.]*ungated text")

    def test_rank_records_a_refused_fetch_as_unreachable_not_scored(self):
        for path in (SKILLS / "rank" / "references" / "scoring-and-state.md", AGENTS / "posting-scorer.md"):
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
