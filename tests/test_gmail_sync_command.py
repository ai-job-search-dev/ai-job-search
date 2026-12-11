"""Guards for /gmail-sync's Gmail query and address-source semantics.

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


class TestAddressSourceRule(unittest.TestCase):
    """Step 4 must say where a carried-forward email address comes from.

    `search_threads` (Step 3.4) returns THREAD_VIEW_MINIMAL, and the
    address-shaped text that view shows can differ from the message's own
    headers: `firstlast@company.example` in the search results against
    `first.last@company.example` in the sender header. Master's Step 4
    demands the full message for classification only, so nothing stops a
    session from copying the search form into a Notes line, a contact
    suggestion, or a reply draft - and mail addressed to the wrong form
    reaches nobody. The rule must name both sides: the search results
    locate messages but never supply addresses, the address is the
    get_thread header's own text with its punctuation intact, and a full
    message that establishes no address leaves it unresolved.
    """

    SEARCH_FORM = "firstlast@company.example"
    HEADER_FORM = "first.last@company.example"

    def setUp(self):
        text = GMAIL_SYNC.read_text(encoding="utf-8")
        self.step4 = text[text.index("## Step 4") : text.index("## Step 5")]

    def test_search_threads_results_are_never_an_address_source(self):
        self.assertIn(
            "never a source for an email address",
            self.step4,
            "Step 4 must forbid taking a contact address from search_threads "
            "results: the minimal thread view can render an address "
            "differently from the message's own headers",
        )
        for destination in ("notes", "contact suggestions", "reply drafts"):
            self.assertIn(
                destination,
                self.step4,
                f"the prohibition must name '{destination}' - a search-results "
                "address that reaches it is acted on as if it were the real "
                "address the message used",
            )

    def test_addresses_come_from_get_thread_headers_exactly(self):
        lines = [
            line
            for line in self.step4.splitlines()
            if "sender or recipient header" in line
        ]
        self.assertTrue(
            lines,
            "Step 4 must direct the session to take a carried-forward "
            "address from the relevant sender or recipient header of the "
            "full message",
        )
        line = lines[0]
        self.assertIn(
            "get_thread",
            line,
            "the headers that supply the address must be the ones get_thread "
            "fetched - what the search view showed is not a header",
        )
        self.assertIn(
            "punctuation",
            line,
            "the rule must require preserving the header address's exact "
            "punctuation",
        )

    def test_an_address_the_message_does_not_establish_stays_unresolved(self):
        self.assertIn(
            "leave it unresolved",
            self.step4,
            "a full message that establishes no address must leave it "
            "unresolved - falling back to the search-results form is the "
            "leak the rule exists to stop",
        )

    def test_worked_check_only_the_dotted_form_is_carried_forward(self):
        """The canonical confusion the rule must resolve: given
        `firstlast@company.example` in the search results and
        `first.last@company.example` in the sender header, only the dotted
        form may be carried forward."""
        pairing = [
            line
            for line in self.step4.splitlines()
            if self.SEARCH_FORM in line and self.HEADER_FORM in line
        ]
        self.assertTrue(
            pairing,
            "Step 4 must show the two forms together - the search form it "
            "forbids and the header form it carries forward - so the rule "
            "resolves the case instead of describing it in the abstract",
        )
        self.assertIn(
            "only the dotted form may be carried forward",
            pairing[0],
            "the two forms are different addresses, and the rule must say "
            "which one survives: 'preserve its punctuation' alone does not "
            "say what wins when the search form differs from the header",
        )


if __name__ == "__main__":
    unittest.main()
