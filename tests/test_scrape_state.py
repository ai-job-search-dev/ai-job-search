"""The scrape helper filters before detail fetches and never rewrites old entries."""

import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import scrape_state  # noqa: E402


class ScrapeStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "job_scraper" / "seen_jobs.json"
        self.tracker = self.root / "tracker.csv"
        self.results = self.root / "results.json"

    def run_tool(self, command, jobs):
        self.results.write_text(json.dumps(jobs), encoding="utf-8")
        args = argparse.Namespace(command=command, results=self.results, state=self.state, tracker=self.tracker)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(scrape_state.run(args), 0)
        return json.loads(output.getvalue())

    def test_candidates_excludes_history_tracker_and_repeated_hits_before_detail(self):
        old = {f"old_{i}": {"title": f"Old {i}", "company": "Archive", "url": f"https://jobs.test/{i}"} for i in range(1000)}
        old["legacy_key"] = {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old"}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        self.tracker.write_text("date,company,role\n2026-10-21,Tracked,Analyst\n", encoding="utf-8")
        jobs = [
            {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old"},
            {"title": "Analyst", "company": "Tracked", "url": "https://jobs.test/tracked"},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"},
        ]
        out = self.run_tool("candidates", jobs)
        self.assertEqual(out["selected"], [jobs[2]])
        self.assertEqual((out["already_seen"], out["already_applied"], out["repeated_in_batch"]), (1, 1, 1))
        self.assertNotIn("Old 999", json.dumps(out))

    def test_one_malformed_portal_hit_does_not_stop_other_candidates(self):
        valid = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"}
        out = self.run_tool("candidates", [valid, {"company": "Nobody", "url": "https://jobs.test/bad"}, None])
        self.assertEqual(out["selected"], [valid])
        self.assertEqual([item["index"] for item in out["invalid"]], [1, 2])

    def test_unnamed_employer_is_a_posting_not_a_malformed_hit(self):
        # The portal contract (add-portal.md) says a missing value is null,
        # never omitted, and freehire, linkedin and jobindex all emit
        # `company: null` for a board posting with no employer name. Before,
        # candidates filed every such hit under `invalid`, so an unnamed
        # posting never reached the detail fetch or the history.
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "freehire-search", "source": "cli"}
        unnamed = {"title": "Backend Engineer", "company": None, "url": "https://jobs.test/unnamed", **extra}
        out = self.run_tool("candidates", [unnamed, {"title": "Builder", "company": 7, "url": "https://jobs.test/x"}])
        self.assertEqual(out["selected"], [unnamed])
        self.assertEqual([item["index"] for item in out["invalid"]], [1])
        self.assertIn("non-string company", out["invalid"][0]["error"])

        out = self.run_tool("store", [unnamed])
        self.assertEqual(out["added"], ["unknown-company_backend-engineer"])
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertIsNone(seen["unknown-company_backend-engineer"]["company"])
        # The second run finds it in the history, by URL and by the empty pair.
        out = self.run_tool("candidates", [dict(unnamed, url="https://jobs.test/unnamed/")])
        self.assertEqual((out["selected"], out["already_seen"]), ([], 1))

    def test_websearch_hit_without_a_company_key_does_not_lose_the_batch(self):
        # Step 1c's WebSearch fallback hits are assembled by the agent, not a
        # portal CLI, and Step 2 says never to invent a missing company - so a
        # hit can arrive with no `company` key at all. identity() already reads
        # that as an unnamed employer; the key computation raised KeyError,
        # which escaped run() and dropped every other hit in the run.
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "websearch", "source": "websearch"}
        unnamed = {"title": "Data Scientist", "url": "https://jobs.test/ws-unnamed", **extra}
        named = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh", **extra}
        out = self.run_tool("candidates", [unnamed, named])
        self.assertEqual(out["selected"], [unnamed, named])
        self.assertEqual(out["invalid"], [])

        out = self.run_tool("store", [unnamed, named])
        self.assertEqual(out["added"], ["unknown-company_data-scientist", "fresh_builder"])

    def test_store_adds_only_new_jobs_and_preserves_ranked_history(self):
        old = {"legacy_key": {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old", "status": "ranked", "rank_score": 91}}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        fresh = {
            "title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh",
            "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
            "location": "Remote",
        }
        out = self.run_tool("store", [fresh, {**fresh, "url": "https://jobs.test/another"}])
        self.assertEqual(out["added"], ["fresh_builder"])
        stored = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(stored["legacy_key"], old["legacy_key"])
        self.assertEqual(stored["fresh_builder"], fresh)

    def test_candidates_and_store_fold_hits_that_share_a_canonical_key(self):
        # The pair identity keeps accents (NFC + casefold) while make_key folds
        # them to ASCII, so an accented title and its unaccented spelling at the
        # same company are two pairs but one key. Before, candidates selected
        # the second spelling and store raised on it after validating the
        # batch, so one such hit lost every other new posting in the run.
        old = {"fresh_developpeur-python": {"title": "Développeur Python", "company": "Fresh", "url": "https://jobs.test/fr"}}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "jobindex-search", "source": "cli"}
        jobs = [
            {"title": "Developpeur Python", "company": "Fresh", "url": "https://jobs.test/en", **extra},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/build", **extra},
            {"title": "Développeur Python", "company": "Fresh", "url": "https://jobs.test/fr2", **extra},
            {"title": "DEVELOPPEUR PYTHON", "company": "Fresh", "url": "https://jobs.test/en2", **extra},
        ]
        out = self.run_tool("candidates", jobs)
        self.assertEqual(out["selected"], [jobs[1]])
        self.assertEqual((out["already_seen"], out["repeated_in_batch"]), (3, 0))

        out = self.run_tool("store", jobs)
        self.assertEqual(out["added"], ["fresh_builder"])
        self.assertEqual(out["already_seen"], 3)
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(sorted(seen), ["fresh_builder", "fresh_developpeur-python"])
        self.assertEqual(seen["fresh_developpeur-python"]["title"], "Développeur Python")

    def test_c_sharp_and_c_plus_plus_titles_are_different_postings(self):
        base = {
            "company": "Acme", "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
        }
        cpp = {**base, "title": "C++ Developer", "url": "https://jobs.test/1111111"}
        self.assertEqual(len(self.run_tool("store", [cpp])["added"]), 1)
        csharp = {**base, "title": "C# Developer", "url": "https://jobs.test/2222222"}
        out = self.run_tool("candidates", [csharp])
        self.assertEqual(out["selected"], [csharp])
        self.assertEqual(len(self.run_tool("store", [csharp])["added"]), 1)

    def test_second_non_latin_posting_of_one_employer_is_not_dropped(self):
        # robota.ua URLs carry the employer's number before the posting's. Keyed
        # on that one alone, the second posting was counted as already seen.
        extra = {"first_seen": "2026-12-30", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "websearch", "source": "websearch"}
        first = {"title": "Інженер з ремонту електронного обладнання", "company": "Ajax Systems",
                 "url": "https://robota.ua/company3235793/vacancy10601228", **extra}
        second = {"title": "Операційний Менеджер", "company": "Ajax Systems",
                  "url": "https://robota.ua/company3235793/vacancy10950610", **extra}
        self.assertEqual(len(self.run_tool("store", [first])["added"]), 1)
        out = self.run_tool("candidates", [first, second])
        self.assertEqual((out["selected"], out["already_seen"]), ([second], 1))

    def test_store_creates_missing_history_and_rejects_partial_entries_without_writing(self):
        good = {
            "title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh",
            "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
        }
        with self.assertRaisesRegex(ValueError, "invalid portal or source"):
            self.run_tool("store", [good, {**good, "title": "Analyst", "url": "https://jobs.test/other", "source": None}])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_tool("store", [good])["added"], ["fresh_builder"])
        self.assertIn("fresh_builder", json.loads(self.state.read_text(encoding="utf-8"))["seen"])

    def test_history_counts_portal_and_legacy_host_without_emitting_entries(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": {
            "one": {"portal": "example-search", "url": "https://jobs.test/1"},
            "two": {"url": "https://careers.jobs.test/2"},
            "three": {"url": "https://other.test/3"},
        }}), encoding="utf-8")
        args = argparse.Namespace(command="history", state=self.state, portal="example-search", domain="jobs.test")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(scrape_state.run(args), 0)
        self.assertEqual(json.loads(output.getvalue()), {"portal": "example-search", "prior_entries": 2})


if __name__ == "__main__":
    unittest.main()
