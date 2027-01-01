"""Tests for tools/story_stats.py: totals only, never a name, URL, portal, date or path."""

import contextlib
import csv
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

import report_data  # noqa: E402
import story_stats  # noqa: E402

TODAY = datetime.date(2026, 12, 20)
ACME = "acme_robotics_senior_widget_engineer"
OUTCOME = "## Interview stages reached\n- [x] Recruiter screen\n- [x] Offer\n\n**Date resolved:** 2026-10-20\n"
ROWS = [
    ("Acme Robotics", "Senior Widget Engineer", "hired", "2026-08-20"),
    ("Globex", "Data Lead", "applied", "2026-08-22"),
    ("Initech", "Platform Engineer", "interview", "2026-08-25"),
    ("Umbrella Corp", "ML Engineer", "rejected", "2026-09-01"),
    ("Hooli", "Drafted Role", "drafted", "2026-09-02"),
]
SEEN = [
    ("https://acme.example/jobs/1", "jobindex-search", "2026-08-01", True),
    ("https://acme.example/jobs/2", "jobindex-search", "2026-08-02", False),
    ("https://acme.example/jobs/3", "acme-careers", "2026-08-03", False),
    ("https://acme.example/jobs/4", "stepstone-search", "2026-08-04", True),
    ("https://acme.example/jobs/5", "stepstone-search", "2026-08-05", False),
]


def seen_dict(entries=SEEN):
    out = {}
    for url, portal, first, scored in entries:
        e = {"portal": portal, "first_seen": first}
        if scored:
            e["rank_score"] = 7
        out[url] = e
    out[entries[3][0]]["status"] = "expired"
    return {"seen": out}


def make_fork(tmp, tracker_rows=ROWS, seen=None, outcomes=None, header=None, encoding="utf-8"):
    tmp = Path(tmp)
    if tracker_rows is not None:
        with open(tmp / "job_search_tracker.csv", "w", newline="", encoding=encoding) as fh:
            if header is None:
                w = csv.writer(fh)
                w.writerow(report_data.FIELDS)
                for date, company, role, status in [(r[3], r[0], r[1], r[2]) for r in tracker_rows]:
                    row = dict.fromkeys(report_data.FIELDS, "")
                    row.update(date=date, company=company, role=role, status=status)
                    w.writerow([row[f] for f in report_data.FIELDS])
            else:
                fh.write(header + "\n")
    if seen is not None:
        (tmp / "job_scraper").mkdir(exist_ok=True)
        p = tmp / "job_scraper" / "seen_jobs.json"
        if isinstance(seen, bytes):
            p.write_bytes(seen)
        else:
            p.write_text(json.dumps(seen), encoding="utf-8")
    for folder, content in (outcomes or {}).items():
        d = tmp / "documents" / "applications" / folder
        d.mkdir(parents=True, exist_ok=True)
        (d / "outcome.md").write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


class StoryStatsTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = self._td.name
        self.addCleanup(self._td.cleanup)

    def standard(self, **kw):
        kw.setdefault("seen", seen_dict())
        kw.setdefault("outcomes", {ACME: OUTCOME})
        make_fork(self.tmp, **kw)

    def test_totals(self):
        self.standard()
        self.assertEqual(story_stats.collect(self.tmp, today=TODAY), {
            "postings_scanned": 5, "postings_scored": 2, "portals_used": 3,
            "applications": 4, "interviews": 2, "offers": 1, "hired": 1,
            "days_to_hire": 80, "days_basis": "hire", "notes": []})

    def test_output_never_contains_names(self):
        self.standard()
        out = json.dumps(story_stats.collect(self.tmp, today=TODAY)).lower()
        for bad in ["acme", "robotics", "widget", "globex", "initech", "umbrella", "hooli", "engineer",
                    "jobindex", "stepstone", "careers", "http", "example", "2026-"]:
            self.assertNotIn(bad, out)

    def test_missing_tracker(self):
        self.standard(tracker_rows=None)
        r = story_stats.collect(self.tmp, today=TODAY)
        for k in ("applications", "interviews", "offers", "hired"):
            self.assertIsNone(r[k])
        self.assertIn("no application tracker found", r["notes"])
        self.assertEqual(r["postings_scanned"], 5)

    def test_missing_seen_jobs(self):
        self.standard(seen=None)
        r = story_stats.collect(self.tmp, today=TODAY)
        for k in ("postings_scanned", "postings_scored", "portals_used"):
            self.assertIsNone(r[k])
        self.assertIn("no scrape history found", r["notes"])
        self.assertEqual(r["days_to_hire"], 61)

    def test_nothing_at_all(self):
        r = story_stats.collect(self.tmp, today=TODAY)
        for k in ("postings_scanned", "postings_scored", "portals_used",
                  "applications", "interviews", "offers", "hired"):
            self.assertIsNone(r[k])
        self.assertIn("no scrape history found", r["notes"])
        self.assertIn("no application tracker found", r["notes"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(story_stats.main(["--root", self.tmp]), 0)

    def test_empty_seen_jobs_file(self):
        self.standard(seen=b"")
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertIsNone(r["postings_scanned"])
        self.assertIn("scrape history could not be read", r["notes"])

    def test_empty_dict_seen_jobs_counts_zero(self):
        for seen in ({}, {"seen": {}}):
            with self.subTest(seen=seen):
                self.standard(seen=seen)
                r = story_stats.collect(self.tmp, today=TODAY)
                self.assertEqual((r["postings_scanned"], r["postings_scored"], r["portals_used"]), (0, 0, 0))
                self.assertEqual(r["notes"], [])

    def test_unexpected_error_in_load_is_generic_note(self):
        from unittest import mock
        errors = [OSError("documents/applications/acme_robotics_senior_widget_engineer/outcome.md"),
                  csv.Error("acme robotics"), ValueError("acme")]
        for err in errors:
            with self.subTest(err=type(err).__name__):
                self.standard()
                with mock.patch.object(report_data, "load", side_effect=err):
                    r = story_stats.collect(self.tmp, today=TODAY)
                for k in ("applications", "interviews", "offers", "hired"):
                    self.assertIsNone(r[k])
                self.assertIn("application data could not be read", r["notes"])
                self.assertNotIn("acme", json.dumps(r).lower())

    def test_semicolon_tracker_is_generic_note(self):
        self.standard(header=";".join(report_data.FIELDS))
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertIsNone(r["applications"])
        self.assertEqual([n for n in r["notes"] if "application" in n], ["application data could not be read"])
        self.assertNotIn(self.tmp, json.dumps(r))

    def test_non_utf8_outcome_in_company_folder(self):
        self.standard(outcomes={ACME: b"\xff\xfe caf\xe9"})
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertIn("application data could not be read", r["notes"])
        self.assertNotIn("acme", json.dumps(r).lower())

    def test_no_resolved_date_counts_to_today(self):
        self.standard(outcomes={ACME: "## Interview stages reached\n- [x] Offer\n"})
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual(r["days_basis"], "today")
        self.assertEqual(r["days_to_hire"], (TODAY - datetime.date(2026, 8, 1)).days)

    def test_unwrapped_and_sparse_seen_entries(self):
        seen = {
            "u1": {"portal": "a", "first_seen": "2026-08-01"},
            "u2": {"first_seen": "2026-08-02"},
            "u3": {"portal": "b"},
        }
        self.standard(seen=seen)
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual(r["postings_scanned"], 3)
        self.assertEqual(r["portals_used"], 2)

    def test_bom_tracker_counts(self):
        make_fork(self.tmp, tracker_rows=ROWS[1:2], encoding="utf-8-sig")
        self.assertEqual(story_stats.collect(self.tmp, today=TODAY)["applications"], 1)

    def test_bom_legacy_header_and_short_row_count(self):
        header = ",".join(report_data.FIELDS[:13]) + "\n" + \
            "2026-08-22,Globex,,Data Lead,,applied,,,,,,,\n" + \
            "2026-08-23,Initech,,Platform Engineer,"
        make_fork(self.tmp, header=header, encoding="utf-8-sig")
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual(r["applications"], 2)
        self.assertEqual(r["notes"], ["no scrape history found"])

    def test_future_resolved_date_is_ignored(self):
        self.standard(outcomes={ACME: OUTCOME.replace("2026-10-20", "2027-10-20")})
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual(r["days_basis"], "today")
        self.assertEqual(r["days_to_hire"], (TODAY - datetime.date(2026, 8, 1)).days)

    def test_start_uses_earliest_of_scrape_and_tracker(self):
        seen = {"u1": {"portal": "a", "first_seen": "2026-11-01"}}
        self.standard(seen=seen)
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual((r["days_to_hire"], r["days_basis"]), (61, "hire"))

    def test_deeply_nested_seen_jobs_is_unreadable_not_a_crash(self):
        self.standard(seen=("[" * 100000).encode("utf-8"))
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertIsNone(r["postings_scanned"])
        self.assertIn("scrape history could not be read", r["notes"])

    def test_two_hires_use_latest_resolved_date(self):
        rows = ROWS + [("Soylent", "Chef", "hired", "2026-09-10")]
        self.standard(tracker_rows=rows, outcomes={
            ACME: OUTCOME, "soylent_chef": "**Date resolved:** 2026-11-30\n"})
        self.assertEqual(story_stats.collect(self.tmp, today=TODAY)["days_to_hire"], 121)

    def test_bad_dates_are_ignored(self):
        seen = {"u1": {"portal": "a", "first_seen": "2026-08-01T09:00:00Z"},
                "u2": {"portal": "a", "first_seen": "2026-13-45"}}
        self.standard(seen=seen)
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual(r["days_to_hire"], 80)

    def test_cli_prints_json(self):
        self.standard()
        p = subprocess.run([sys.executable, "tools/story_stats.py", "--root", self.tmp],
                           cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(set(json.loads(p.stdout)), {
            "postings_scanned", "postings_scored", "portals_used", "applications", "interviews",
            "offers", "hired", "days_to_hire", "days_basis", "notes"})

    def test_hire_date_reads_merged_archive_folders_regardless_of_sort_order(self):
        # Legacy rule kept hyphens/dots; current rule strips them. Both share one folder_name key,
        # and "-" (ASCII 45) sorts before "r" (ASCII 114).
        rows = [("Acme-Robotics", "Senior Widget Engineer", "hired", "2026-08-20")] + ROWS[1:]
        legacy = Path(self.tmp) / "documents" / "applications" / "acme-robotics_senior_widget_engineer"
        legacy.mkdir(parents=True)
        (legacy / "cv.pdf").write_bytes(b"%PDF")
        self.standard(tracker_rows=rows, outcomes={"acmerobotics_senior_widget_engineer": OUTCOME})
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual((r["days_basis"], r["days_to_hire"]), ("hire", 80))
        p = subprocess.run([sys.executable, "tools/story_stats.py", "--root", self.tmp],
                           cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        cli = json.loads(p.stdout)
        self.assertEqual(cli["days_basis"], "hire")

    def test_hire_date_takes_latest_date_across_merged_archive_folders(self):
        rows = [("Acme-Robotics", "Senior Widget Engineer", "hired", "2026-08-20")] + ROWS[1:]
        self.standard(tracker_rows=rows, outcomes={
            "acme-robotics_senior_widget_engineer": "**Date resolved:** 2026-09-15\n",
            "acmerobotics_senior_widget_engineer": OUTCOME,
        })
        r = story_stats.collect(self.tmp, today=TODAY)
        self.assertEqual((r["days_basis"], r["days_to_hire"]), ("hire", 80))


if __name__ == "__main__":
    unittest.main()
