"""Guards for /gmail-sync's Gmail query semantics.

The command's stated intent is "skip sent/drafts - status signals come
from what employers send you". `in:inbox` does not mean that: it matches
only messages currently IN the inbox, so it also excludes every archived
message - and, self-defeatingly, the mail matched by the very
job-search label Step 3.1 hunts for, because the standard filter that
applies such a label also archives ("skip the inbox"). The correct
operators for the stated intent are `-in:sent -in:drafts` (review
finding F18, 2026-08-19). The failure mode is silent under-detection: a
missed rejection or interview invite just looks like "no updates".
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GMAIL_SYNC = REPO / ".claude" / "commands" / "gmail-sync.md"


class TestGmailQueryOperators(unittest.TestCase):
    def setUp(self):
        self.text = GMAIL_SYNC.read_text(encoding="utf-8")

    def test_query_excludes_sent_and_drafts_explicitly(self):
        self.assertIn(
            "-in:sent -in:drafts",
            self.text,
            "the query must exclude sent/drafts with negative operators, "
            "which keep archived and label-filtered mail in scope",
        )

    def test_query_never_restricts_to_the_inbox(self):
        self.assertNotIn(
            "in:inbox",
            self.text.replace("-in:sent", "").replace("-in:drafts", ""),
            "in:inbox silently drops archived mail and everything a "
            "label-and-archive filter routed past the inbox - exactly the "
            "mail the label search in Step 3.1 exists to find",
        )


class TestCompanyRunKeepsOtherCompaniesMail(unittest.TestCase):
    """`/gmail-sync acme` narrows the open applications to Acme (Step 2.4),
    but the Step 3 query still returns ATS and labelled mail from every
    employer. That mail is unmatched on such a run only because its company
    was filtered out, so Step 8 must neither store its IDs nor move the
    shared `last_sync` past it: either one hides it from the next full run.
    """

    def setUp(self):
        text = GMAIL_SYNC.read_text(encoding="utf-8")
        step_8 = text.split("## Step 8: Update State", 1)[1].split("\n---", 1)[0]
        self.company_rules = [
            p for p in step_8.split("\n\n") if "company argument" in p
        ]

    def test_step_8_has_one_rule_for_company_runs(self):
        self.assertEqual(
            len(self.company_rules), 1,
            "Step 8 must say how a run with a company argument updates state",
        )

    def test_company_run_stores_only_matched_message_ids(self):
        rule = " ".join(self.company_rules)
        self.assertIn("only the IDs of messages matched to", rule)
        self.assertIn("never an unmatched one", rule)

    def test_company_run_leaves_ambiguous_matches_unstored(self):
        """A message naming Acme and another tracked company matches only
        Acme on `/gmail-sync acme`, because Step 5 sees the filtered set.
        Storing it would stop the next full run from flagging it."""
        rule = " ".join(self.company_rules)
        self.assertIn("also names another open application", rule)
        self.assertIn("unfiltered set stays unstored", rule)

    def test_company_run_leaves_last_sync_alone(self):
        self.assertIn("leave `last_sync` unchanged", " ".join(self.company_rules))


if __name__ == "__main__":
    unittest.main()
