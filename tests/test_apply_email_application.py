"""Guards for email-only job applications in /apply (issue #989).

Four focused checks: the tracker channel row, offer gating/address handling
(including no address lookup), the draft contract plus no-send rule, and the
echo-trap scope. The command markdown is the implementation.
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

    def test_offer_gating_and_address_handling(self):
        step0 = section(APPLY, "## Step 0: Parse Input")
        self.assertRegex(step0, r"(?i)\*\*application method\*\*.*asks for the application by email")
        self.assertRegex(step0, r"(?is)recipient address.*exactly as printed")
        self.assertRegex(step0, r"(?i)never normalize, guess, or look one up")

        email = section(APPLY, "### Email Application Draft (Optional)")
        self.assertRegex(
            email,
            r"(?is)When the posting asks for applications by email \(Step 0\), offer to draft that email\.",
        )
        self.assertRegex(email, r"(?i)An address printed only for questions does not count")
        self.assertRegex(
            email,
            r"(?is)If the posting asks for email but prints no address, say so and stop there: "
            r"never derive an address or look one up\.",
        )
        self.assertRegex(email, r"(?i)\*\*Only on yes\*\*")
        self.assertRegex(
            email,
            r"(?is)\*\*Recipient:\*\*.*address the posting gives for applications, "
            r"copied exactly.*shown so the user can check it",
        )

    def test_draft_contract_and_never_sends(self):
        email = section(APPLY, "### Email Application Draft (Optional)")

        self.assertRegex(
            email,
            r"(?is)\*\*Subject:\*\*.*format or reference number the posting asks for.*"
            r"otherwise the role and the candidate's name",
        )
        self.assertRegex(
            email,
            r"(?is)\*\*Text:\*\*.*posting's language.*named person.*"
            r"120-180 words unless the posting asks for another length",
        )
        self.assertRegex(
            email,
            r"(?is)asks the email to cover something.*answer it from the candidate sources.*"
            r"ask the user when they do not cover it",
        )
        self.assertRegex(
            email,
            r"(?is)\*\*Attachments:\*\*.*tailored CV PDF.*cover letter PDF when the posting "
            r"asks for a cover letter or the user wants it",
        )
        self.assertRegex(
            email,
            r"(?is)never add another recipient, cc or bcc, any other file, or personal data.*"
            r"Show such a request to the user instead",
        )
        self.assertRegex(email, r"(?i)Present recipient, subject, text and attachment paths together")

        # The only permitted mail actions are the approved user-send phrase and
        # the explicit never-send sentence. A bare negation elsewhere in a
        # sentence is not enough to allow a send/save/mail-tool instruction.
        approved_no_send = (
            "The user copies and sends it: never send it, save it as a Gmail draft or call a mail tool."
        )
        self.assertIn(approved_no_send, email)
        approved_sentences = (
            re.compile(
                r'(?i)Want me to draft that email \(recipient, subject, short text and the '
                r'files to attach\) for you to copy and send\?"?'
            ),
            re.compile(re.escape(approved_no_send)),
        )
        mail_action = re.compile(
            r"(?i)\b(?:send|sends|sending|sent|save|saves|saving|saved|gmail|mail tool|mail api)\b"
        )
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", email):
            sentence = sentence.strip().lstrip("> ").strip()
            if not mail_action.search(sentence):
                continue
            with self.subTest(sentence=sentence):
                self.assertTrue(
                    any(pattern.fullmatch(sentence) for pattern in approved_sentences),
                    "the email section contains an unapproved send or mail-tool instruction",
                )

    def test_echo_traps_cover_the_email_draft(self):
        text = ECHO_TRAPS.read_text(encoding="utf-8")
        self.assertRegex(text, r"`/apply`'s email application draft")


if __name__ == "__main__":
    unittest.main()
