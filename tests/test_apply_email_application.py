"""Guards for email-only job applications in /apply (issue #989).

Four focused checks: the tracker channel row, no address lookup, never send,
and the echo-trap scope. The command markdown is the implementation.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APPLY = REPO / ".claude" / "commands" / "apply.md"
ECHO_TRAPS = REPO / ".claude" / "skills" / "job-application-assistant" / "10-echo-traps.md"


def section(path: Path, heading: str) -> str:
    """The body of one markdown section, up to the next heading of any depth."""
    text = path.read_text(encoding="utf-8")
    start = text.index(heading) + len(heading)
    rest = text[start:]
    end = re.search(r"^#{1,4} ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


class EmailApplicationDraft(unittest.TestCase):
    def test_channel_row(self):
        step_6b = section(APPLY, "### Step 6b: Record the Application")
        channel_row = next(
            line for line in step_6b.splitlines() if line.strip().startswith("| `channel` |")
        )
        self.assertRegex(channel_row, r"(?i)`email`.*posting.*email")
        self.assertIn("`portal`", channel_row)
        self.assertIn("`online`", channel_row)
        self.assertRegex(
            step_6b,
            r"(?is)set `channel` to `email` when the posting asks for email "
            r"and the row is still `drafted` or has no channel "
            r"\(a submitted row keeps the channel the user recorded\)",
        )

    def test_no_address_lookup(self):
        email = section(APPLY, "### Email Application Draft (Optional)")
        self.assertRegex(email, r"(?is)address printed only for questions does not count")
        self.assertRegex(email, r"(?is)prints no address.*never derive an address or look one up")

    def test_never_sends_or_uses_a_mail_tool(self):
        email = section(APPLY, "### Email Application Draft (Optional)")
        self.assertRegex(email, r"(?i)user copies and sends it")
        self.assertRegex(email, r"(?i)never send it")
        self.assertRegex(email, r"(?i)Gmail draft")
        self.assertRegex(email, r"(?i)mail tool")
        mail_action = re.compile(r"(?i)\b(?:send|sends|save|saving|gmail|mail tool|mail api)\b")
        allowed = re.compile(r"(?i)(?:\bnever\b|\bnot\b|user copies and sends it|for you to copy and send)")
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", email):
            if mail_action.search(sentence):
                with self.subTest(sentence=sentence):
                    self.assertRegex(
                        sentence,
                        allowed,
                        "the email section contains an unnegated send or mail-tool instruction",
                    )

    def test_echo_traps_cover_the_email_draft(self):
        text = ECHO_TRAPS.read_text(encoding="utf-8")
        self.assertRegex(text, r"`/apply`'s email application draft")


if __name__ == "__main__":
    unittest.main()
