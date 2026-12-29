"""Tests for tools/rank_state.py - /rank's state helper (#395).

/rank used to pull the whole of seen_jobs.json through the model's context to
select candidates, then emit it back to record scores. That cost the whole
backlog per run no matter how few jobs were being scored, and it grew for the
life of the workspace. These pin the behaviour the three subcommands took
over: selection matches Step 1's existing rules, the sweep matches rule 6
exactly (including its two defensive-parse edge cases), and the write-back
matches Step 4's existing rules exactly - the location_verdict legacy
migration, the deadline null-is-not-a-correction rule, and verbatim
strengths/gaps persistence.
"""
import csv
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "rank_state.py"

TODAY = "2026-09-03"


def entry(**over):
    base = {
        "title": "SOC Analyst",
        "company": "Acme",
        "url": "https://example.com/job",
        "first_seen": "2026-08-30",
        "deadline": None,
        "status": "new",
        "portal": "linkedin-search",
    }
    base.update(over)
    return base


class RankStateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "seen_jobs.json"
        self.addCleanup(self._tmp.cleanup)

    def write_state(self, seen):
        self.state.write_text(json.dumps({"seen": seen}), encoding="utf-8")

    # The tracker header /apply Step 6b writes and /outcome updates in place.
    TRACKER_HEADER = (
        "date,company,sector,role,role_type,channel,status,contact_person,fit_rating,"
        "notes,cv_file,cover_letter_file,source,deadline\n"
    )

    def write_tracker(self, *rows):
        tracker = self.tmp / "tracker.csv"
        lines = [
            f"{d},{company},Fintech,{role},Strategy & Operations,portal,{status},,80,,,,https://example.com/{i},\n"
            for i, (d, company, role, status) in enumerate(rows)
        ]
        tracker.write_text(self.TRACKER_HEADER + "".join(lines), encoding="utf-8")
        return tracker

    def run_tool(self, *args, expect=0, today=TODAY, now=None):
        clock = ["--now", now] if now else []
        if args and args[0] == "apply" and "--tracker" not in args:
            # apply reads job_search_tracker.csv at the repo root by default, so
            # point it at a missing file unless the test supplies its own: a real
            # tracker in a working copy must never leak into these tests.
            args = (*args, "--tracker", str(self.tmp / "none.csv"))
        proc = subprocess.run(
            [sys.executable, str(TOOL), *args, "--state", str(self.state), "--today", today, *clock],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, expect, proc.stderr)
        return json.loads(proc.stdout)

    def read_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["seen"]


class Candidates(RankStateCase):
    def test_selects_only_new_entries_and_projects_a_compact_row(self):
        self.write_state(
            {
                "a": entry(),
                "b": entry(status="ranked", rank_score=70),
                "c": entry(status="skipped"),
                "d": entry(status="expired"),
            }
        )
        out = self.run_tool("candidates", "--tracker", str(self.tmp / "none.csv"))
        self.assertEqual([row["key"] for row in out["selected"]], ["a"])
        self.assertEqual(
            set(out["selected"][0]),
            {"key", "title", "company", "url", "portal", "deadline", "posted_date", "employment_type"},
            "the projection is the point: strengths/gaps and every other stored field "
            "stay on disk rather than entering the conversation",
        )

    def test_employment_type_is_projected_with_null_for_entries_without_one(self):
        # /scrape stores the posting's employment_type (#619) and rank.md Step 5
        # shows it on the shortlist line "because /scrape already stored the
        # value" - but Step 1 forbids reading seen_jobs.json, so the only way the
        # value reaches the report is through this projection. An entry that
        # predates the field, or stored null, is emitted as null, not dropped.
        self.write_state({"a": entry(employment_type="contract"), "b": entry(title="Other", employment_type=None), "c": entry(title="Older")})
        out = self.run_tool("candidates", "--tracker", str(self.tmp / "none.csv"))
        self.assertEqual([row["employment_type"] for row in out["selected"]], ["contract", None, None])

    def test_limit_defers_the_rest_and_reports_the_count(self):
        self.write_state({f"k{i}": entry(title=f"Role {i}") for i in range(25)})
        out = self.run_tool("candidates", "--limit", "10", "--tracker", str(self.tmp / "none.csv"))
        self.assertEqual(len(out["selected"]), 10)
        self.assertEqual(out["eligible"], 25)
        self.assertEqual(
            out["deferred"],
            15,
            "a backlog larger than the batch limit must be reported, not silently truncated - "
            "the user has to know a re-run continues it",
        )

    def test_limit_zero_means_no_cap(self):
        self.write_state({f"k{i}": entry(title=f"Role {i}") for i in range(15)})
        out = self.run_tool("candidates", "--limit", "0", "--tracker", str(self.tmp / "none.csv"))
        self.assertEqual(len(out["selected"]), 15)
        self.assertEqual(out["deferred"], 0)

    def test_saved_fit_orders_eligible_candidates_before_limit(self):
        self.write_state(
            {
                "medium": entry(fit="medium"),
                "missing": entry(),
                "low": entry(fit="low"),
                "high-first": entry(fit="high"),
                "unknown": entry(fit="unrated"),
                "high-second": entry(fit="high"),
                "malformed": entry(fit=["high"]),
            }
        )
        tracker = str(self.tmp / "none.csv")
        out = self.run_tool("candidates", "--limit", "1", "--tracker", tracker)
        self.assertEqual([row["key"] for row in out["selected"]], ["high-first"])
        self.assertEqual(out["eligible"], 7)
        self.assertEqual(out["deferred"], 6)

        out = self.run_tool("candidates", "--limit", "0", "--tracker", tracker)
        self.assertEqual(
            [row["key"] for row in out["selected"]],
            ["high-first", "high-second", "medium", "low", "missing", "unknown", "malformed"],
        )

    def test_tracker_pairs_are_excluded(self):
        self.write_state({"a": entry(company="Acme", title="SOC Analyst"), "b": entry(company="Other")})
        tracker = self.tmp / "tracker.csv"
        tracker.write_text("date,company,role\n2026-08-01,ACME,soc analyst\n", encoding="utf-8")
        out = self.run_tool("candidates", "--tracker", str(tracker))
        self.assertEqual([row["key"] for row in out["selected"]], ["b"])
        self.assertEqual(out["excluded_by_tracker"], 1)

    def test_tracker_exclusion_handles_utf8_bom_and_reordered_columns(self):
        self.write_state({"a": entry(company="Acme", title="SOC Analyst"), "b": entry(company="Other")})
        tracker = self.tmp / "tracker.csv"
        # A spreadsheet export can prepend a BOM to either matching column.
        for encoding in ("utf-8", "utf-8-sig"):
            for csv_text in (
                "date,company,role\r\n2026-08-01,ACME,soc analyst\r\n",
                "company,role,date\r\nACME,soc analyst,2026-08-01\r\n",
                "role,company,date\r\nsoc analyst,ACME,2026-08-01\r\n",
            ):
                with self.subTest(encoding=encoding, header=csv_text.splitlines()[0]):
                    tracker.write_bytes(csv_text.encode(encoding))
                    out = self.run_tool("candidates", "--tracker", str(tracker))
                    self.assertEqual([row["key"] for row in out["selected"]], ["b"])
                    self.assertEqual(out["excluded_by_tracker"], 1)

    def test_tracker_exclusion_preserves_unicode_identity(self):
        # Use the standard /outcome header and the real candidates CLI.
        header = (
            "date,company,sector,role,role_type,channel,status,contact_person,"
            "fit_rating,notes,cv_file,cover_letter_file,source,deadline"
        ).split(",")
        cases = (
            # Tracked company/role, candidate company/title, expected exclusion.
            ("Acme", "设计师", "Acme", "工程师", False),
            ("Acme", "工程师", "Acme", "工程师", True),
            ("腾讯", "Engineer", "腾讯", "Engineer", True),
            ("腾讯", "Engineer", "阿里巴巴", "Engineer", False),
            ("Компания", "Инженер", "КОМПАНИЯ", "ИНЖЕНЕР", True),
            ("Café", "Engineer", "Cafe\u0301", "Engineer", True),
            ("Straße", "Engineer", "STRASSE", "Engineer", True),
            ("कला Labs", "Engineer", "कल Labs", "Engineer", False),
            ("Acme, Inc.", "SOC Analyst", "ACME_INC", "soc-analyst", True),
        )
        tracker = self.tmp / "tracker.csv"
        for company, role, candidate_company, title, excluded in cases:
            with self.subTest(tracked=(company, role), candidate=(candidate_company, title)):
                self.write_state({
                    "candidate": entry(company=candidate_company, title=title),
                    "other": entry(company="Other", title="Untracked role"),
                })
                with tracker.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=header)
                    writer.writeheader()
                    writer.writerow({"date": TODAY, "company": company, "role": role, "status": "applied"})
                out = self.run_tool("candidates", "--tracker", str(tracker))
                self.assertEqual(
                    [row["key"] for row in out["selected"]],
                    ["other"] if excluded else ["candidate", "other"],
                )
                self.assertEqual(out["excluded_by_tracker"], int(excluded))

    def test_tracker_saved_in_a_legacy_code_page_is_reported_not_a_traceback(self):
        # A spreadsheet's plain "CSV" save on Windows writes cp1252, not UTF-8.
        self.write_state({"a": entry()})
        tracker = self.tmp / "tracker.csv"
        tracker.write_bytes("date,company,role\r\n2026-08-01,Ørsted,SOC Analyst\r\n".encode("cp1252"))
        proc = subprocess.run(
            [sys.executable, str(TOOL), "candidates", "--state", str(self.state), "--tracker", str(tracker)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("is not UTF-8 text - re-save it as CSV UTF-8", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_a_rejection_flags_the_same_companys_other_roles(self):
        # /outcome recorded a rejection for one role; /scrape then found another
        # role at the same company. It is still ranked, but carries the outcome.
        self.write_state(
            {
                "crypto": entry(company="Acme", title="Strategy & Operations Manager - Crypto"),
                "other": entry(company="Other Co", title="Strategy & Operations Manager"),
            }
        )
        tracker = self.write_tracker(("2026-08-01", "ACME", "Strategy & Operations Manager", "rejected"))
        out = self.run_tool("candidates", "--tracker", str(tracker))
        rows = {row["key"]: row for row in out["selected"]}
        self.assertEqual(set(rows), {"crypto", "other"}, "a prior application is a signal, never a veto")
        self.assertEqual(
            rows["crypto"]["prior_outcome"],
            {"company": "ACME", "status": "rejected", "role": "Strategy & Operations Manager", "date": "2026-08-01"},
        )
        self.assertNotIn("prior_outcome", rows["other"], "only a company already in the tracker is flagged")
        self.assertEqual(out["excluded_by_tracker"], 0)

    def test_an_open_application_flags_too_and_its_exact_role_stays_excluded(self):
        self.write_state(
            {
                "same": entry(company="Acme", title="SOC Analyst"),
                "next": entry(company="Acme", title="SOC Lead"),
            }
        )
        tracker = self.write_tracker(("2026-08-02", "Acme", "SOC Analyst", "applied"))
        out = self.run_tool("candidates", "--tracker", str(tracker))
        self.assertEqual([row["key"] for row in out["selected"]], ["next"], "the exact role is still excluded")
        self.assertEqual(
            out["selected"][0]["prior_outcome"],
            {"company": "Acme", "status": "applied", "role": "SOC Analyst", "date": "2026-08-02"},
        )

    def test_a_legal_form_or_country_suffix_still_matches_but_never_loosens_the_exclusion(self):
        self.write_state(
            {
                "suffix": entry(company="Acme", title="SOC Lead"),
                "country": entry(company="Beta Denmark ApS", title="SOC Lead"),
                "two_word_country": entry(company="Gamma South Korea", title="SOC Lead"),
                "same_role": entry(company="Acme", title="SOC Analyst"),
                "unrelated": entry(company="Acmecorp", title="SOC Lead"),
            }
        )
        tracker = self.write_tracker(
            ("2026-08-01", "Acme A/S", "SOC Analyst", "rejected"),
            ("2026-08-02", "Beta", "SOC Analyst", "interview"),
            ("2026-08-03", "Gamma", "SOC Analyst", "applied"),
        )
        out = self.run_tool("candidates", "--tracker", str(tracker))
        rows = {row["key"]: row for row in out["selected"]}
        self.assertEqual(
            set(rows),
            {"suffix", "country", "two_word_country", "same_role", "unrelated"},
            "Acme vs Acme A/S is not an exact company+role match, so the exclusion keeps it",
        )
        self.assertEqual(rows["suffix"]["prior_outcome"]["company"], "Acme A/S")
        self.assertEqual(rows["same_role"]["prior_outcome"]["company"], "Acme A/S")
        self.assertEqual(rows["country"]["prior_outcome"]["company"], "Beta")
        self.assertEqual(
            rows["two_word_country"]["prior_outcome"]["company"],
            "Gamma",
            "the longest country name is stripped, not just its last word",
        )
        self.assertNotIn("prior_outcome", rows["unrelated"], "only whole trailing words are stripped")

    def test_the_latest_row_wins_whatever_its_status_and_a_bad_date_is_never_guessed(self):
        self.write_state({"a": entry(company="Acme", title="Program Manager")})
        tracker = self.write_tracker(
            ("2026-05-01", "Acme", "SOC Analyst", "rejected"),
            ("2026-07-15", "Acme", "Security Engineer", "no response"),
            ("ASAP", "Acme", "Analyst", "rejected"),
        )
        out = self.run_tool("candidates", "--tracker", str(tracker))
        self.assertEqual(
            out["selected"][0]["prior_outcome"],
            {"company": "Acme", "status": "no_response", "role": "Security Engineer", "date": "2026-07-15"},
            "the legacy space spelling is read as the canonical status",
        )

        self.write_tracker(("ASAP", "Acme", "Analyst", "Rejected"))
        out = self.run_tool("candidates", "--tracker", str(tracker))
        self.assertEqual(
            out["selected"][0]["prior_outcome"],
            {"company": "Acme", "status": "rejected", "role": "Analyst", "date": None},
            "a date that is not YYYY-MM-DD is reported as unknown, never inferred",
        )

    def test_focus_filters_on_title_company_and_stored_fit_notes(self):
        self.write_state(
            {
                "a": entry(title="Data Scientist"),
                "b": entry(title="SOC Analyst"),
                "c": entry(title="Engineer", strengths=["strong data science match"]),
            }
        )
        out = self.run_tool("candidates", "--focus", "data scien", "--tracker", str(self.tmp / "n.csv"))
        self.assertEqual(sorted(row["key"] for row in out["selected"]), ["a", "c"])

    def test_all_flag_includes_every_status_but_skipped(self):
        self.write_state(
            {
                "a": entry(status="ranked"),
                "b": entry(status="expired"),
                "c": entry(status="skipped"),
                "d": entry(status="new"),
            }
        )
        out = self.run_tool("candidates", "--all", "--tracker", str(self.tmp / "n.csv"))
        self.assertEqual(sorted(row["key"] for row in out["selected"]), ["a", "b", "d"])

    def test_past_deadline_new_and_unreachable_are_left_out_unless_all(self):
        # Without --all, past-deadline new/unreachable entries must not consume
        # --limit slots or displace live jobs; missing, unparseable, and today's
        # deadlines stay eligible, and --all still revives past-deadline entries.
        self.write_state(
            {
                "new_past": entry(status="new", fit="high", deadline="2026-09-02"),
                "unreach_past": entry(status="unreachable", fit="high", deadline="2026-09-01"),
                "due_today": entry(status="new", fit="medium", deadline=TODAY),
                "live": entry(status="new", fit="medium", deadline="2026-09-20"),
                "no_deadline": entry(status="new", fit="low", deadline=None),
                "bad_deadline": entry(status="new", fit="low", deadline="ASAP"),
                "ranked_past": entry(status="ranked", deadline="2026-09-01"),
            }
        )
        tracker = str(self.tmp / "none.csv")
        out = self.run_tool("candidates", "--limit", "2", "--tracker", tracker)
        self.assertEqual([row["key"] for row in out["selected"]], ["due_today", "live"])
        self.assertEqual(out["eligible"], 4)
        self.assertEqual(out["deferred"], 2)
        self.assertEqual(out["past_deadline"], ["new_past", "unreach_past"])

        out_all_live = self.run_tool("candidates", "--limit", "0", "--tracker", tracker)
        self.assertEqual(
            [row["key"] for row in out_all_live["selected"]],
            ["due_today", "live", "no_deadline", "bad_deadline"],
        )

        out_all = self.run_tool("candidates", "--all", "--limit", "0", "--tracker", tracker)
        self.assertEqual(out_all["past_deadline"], [])
        self.assertEqual(
            set(row["key"] for row in out_all["selected"]),
            {"new_past", "unreach_past", "due_today", "live", "no_deadline", "bad_deadline", "ranked_past"},
        )

    def test_past_deadline_entry_in_tracker_counts_as_excluded_by_tracker(self):
        self.write_state({"a": entry(company="Acme", title="SOC Analyst", status="new", deadline="2026-09-01")})
        tracker = self.write_tracker(("2026-08-01", "Acme", "SOC Analyst", "applied"))
        out = self.run_tool("candidates", "--tracker", str(tracker))
        self.assertEqual(out["selected"], [])
        self.assertEqual(out["excluded_by_tracker"], 1)
        self.assertEqual(out["past_deadline"], [])

    def test_missing_state_file_exits_nonzero(self):
        proc = subprocess.run(
            [sys.executable, str(TOOL), "candidates", "--state", str(self.tmp / "nope.json"),
             "--tracker", str(self.tmp / "n.csv")],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not found", proc.stderr + proc.stdout)


class Sweep(RankStateCase):
    def test_retires_past_deadlines_and_flags_the_closing_ones(self):
        self.write_state(
            {
                "past": entry(status="ranked", deadline="2026-09-01"),
                "soon": entry(status="ranked", deadline="2026-09-07"),
                "later": entry(status="ranked", deadline="2026-12-01"),
            }
        )
        out = self.run_tool("sweep", "--write")
        self.assertEqual([r["key"] for r in out["newly_expired"]], ["past"])
        self.assertEqual([r["key"] for r in out["closing_soon"]], ["soon"])
        self.assertEqual(self.read_state()["past"]["status"], "expired")
        self.assertEqual(self.read_state()["soon"]["status"], "ranked")

    def test_entries_without_a_deadline_are_left_alone(self):
        """The majority case. Inferring one from first_seen would retire jobs
        on a date nobody set."""
        self.write_state({"a": entry(status="ranked", deadline=None), "b": entry(status="ranked")})
        out = self.run_tool("sweep", "--write")
        self.assertEqual(out["newly_expired"], [])
        self.assertTrue(all(e["status"] == "ranked" for e in self.read_state().values()))

    def test_non_iso_deadlines_are_reported_not_compared(self):
        """Portals have shipped "ASAP", DD.MM.YYYY and free text into this field."""
        self.write_state(
            {
                "asap": entry(status="ranked", deadline="ASAP", portal="jobindex-search"),
                "euro": entry(status="ranked", deadline="31.08.2026", portal="jobbank-search"),
            }
        )
        out = self.run_tool("sweep", "--write")
        self.assertEqual(out["newly_expired"], [])
        self.assertEqual(
            sorted(r["portal"] for r in out["unparseable_deadlines"]),
            ["jobbank-search", "jobindex-search"],
            "a bad stored value is traced back to the portal that wrote it",
        )
        self.assertTrue(all(e["status"] == "ranked" for e in self.read_state().values()))

    def test_only_ranked_entries_are_swept_and_excluded_keys_are_skipped(self):
        # sweep retires past-deadline new/unreachable entries alongside ranked
        # ones (clearing retry history on unreachable and recording each row's
        # previous_status), while keeping swept, closing_soon and
        # unparseable_deadlines scoped to ranked entries only.
        self.write_state(
            {
                "new_past": entry(status="new", deadline="2026-09-01"),
                "new_today": entry(status="new", deadline=TODAY),
                "new_excluded": entry(status="new", deadline="2026-09-01"),
                "unreach_past": entry(
                    status="unreachable",
                    deadline="2026-09-02",
                    fetch_attempts=1,
                    first_unreachable="2026-09-01T09:00:00Z",
                    last_fetch_error="timeout",
                ),
                "new_soon": entry(status="new", deadline="2026-09-07"),
                "new_asap": entry(status="new", deadline="ASAP", portal="jobindex-search"),
                "skipped_past": entry(status="skipped", deadline="2026-09-01"),
                "rescored": entry(status="ranked", deadline="2026-09-01"),
                "other": entry(status="ranked", deadline="2026-09-01"),
            }
        )
        out = self.run_tool("sweep", "--write", "--exclude", "rescored,new_excluded")
        self.assertEqual(
            {r["key"]: r["previous_status"] for r in out["newly_expired"]},
            {"new_past": "new", "unreach_past": "unreachable", "other": "ranked"},
        )
        self.assertEqual(out["swept"], 1, "swept counts ranked entries only")
        self.assertEqual(out["closing_soon"], [], "new entries do not enter closing_soon")
        self.assertEqual(out["unparseable_deadlines"], [], "new entries do not enter unparseable_deadlines")
        state = self.read_state()
        self.assertEqual(state["new_past"]["status"], "expired")
        self.assertEqual(state["new_today"]["status"], "new", "a new job due today stays new")
        self.assertEqual(state["new_excluded"]["status"], "new", "a new job in --exclude is left alone")
        self.assertEqual(state["unreach_past"]["status"], "expired")
        for field in ("fetch_attempts", "first_unreachable", "last_fetch_error", "expired_reason"):
            self.assertNotIn(field, state["unreach_past"])
        self.assertEqual(state["new_soon"]["status"], "new")
        self.assertEqual(state["new_asap"]["status"], "new")
        self.assertEqual(state["skipped_past"]["status"], "skipped")
        self.assertEqual(state["rescored"]["status"], "ranked")
        self.assertEqual(state["other"]["status"], "expired")

    def test_sweep_prints_closing_soon_and_unparseable_before_newly_expired(self):
        # A first sweep over an old list can retire hundreds of entries at once;
        # closing_soon and unparseable_deadlines must come before newly_expired
        # so they are not buried at the end of a long output.
        self.write_state(
            {
                "past": entry(status="new", deadline="2026-09-01"),
                "soon": entry(status="ranked", deadline="2026-09-07"),
                "bad": entry(status="ranked", deadline="ASAP", portal="jobindex-search"),
            }
        )
        proc = subprocess.run(
            [sys.executable, str(TOOL), "sweep", "--state", str(self.state), "--today", TODAY],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        keys = list(json.loads(proc.stdout).keys())
        self.assertLess(keys.index("closing_soon"), keys.index("newly_expired"))
        self.assertLess(keys.index("unparseable_deadlines"), keys.index("newly_expired"))
        self.assertLess(proc.stdout.index('"closing_soon"'), proc.stdout.index('"newly_expired"'))
        self.assertLess(proc.stdout.index('"unparseable_deadlines"'), proc.stdout.index('"newly_expired"'))

    def test_excluded_keys_tolerate_spaces_after_commas(self):
        self.write_state(
            {
                "a": entry(status="ranked", deadline="2026-09-01"),
                "b": entry(status="ranked", deadline="2026-09-01"),
                "other": entry(status="ranked", deadline="2026-09-01"),
            }
        )
        out = self.run_tool("sweep", "--write", "--exclude", "a, b")
        self.assertEqual([r["key"] for r in out["newly_expired"]], ["other"])
        self.assertEqual(out["swept"], 1)
        self.assertEqual(self.read_state()["b"]["status"], "ranked", "a key scored this run is never swept")

    def test_without_write_nothing_is_persisted(self):
        self.write_state({"past": entry(status="ranked", deadline="2026-09-01")})
        out = self.run_tool("sweep")
        self.assertEqual([r["key"] for r in out["newly_expired"]], ["past"])
        self.assertFalse(out["written"])
        self.assertEqual(self.read_state()["past"]["status"], "ranked")


class Apply(RankStateCase):
    def results(self, payload):
        path = self.tmp / "results.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def _scored(self, **extra):
        base = {"key": "a", "status": "scored", "deadline": None,
                "scores": {d: 80 for d in ("technical", "experience", "behavioral", "career")},
                "location_verdict": "PASS", "language_gate": "PASS", "language": "en",
                "strengths": ["s"], "gaps": ["g"]}
        base.update(extra)
        return base

    def test_apply_rows_carry_prior_outcome_for_step_5(self):
        # Step 5 builds the report from apply's output alone (rank.md Step 4),
        # so rule 8's marker must arrive there, not only in Step 1's candidates.
        self.write_state({
            "acme": entry(company="Acme", title="Operations Lead"),
            "acme_far": entry(company="Acme", title="Program Manager"),
            "delta": entry(company="Delta", title="Program Manager"),
        })
        tracker = self.write_tracker(("2026-08-01", "Acme A/S", "Strategy Manager", "rejected"))
        out = self.run_tool("apply", "--tracker", str(tracker), "--results", self.results([
            self._scored(key="acme"),
            self._scored(key="acme_far", location_verdict="FAIL"),
            self._scored(key="delta"),
        ]))
        expected = {"company": "Acme A/S", "status": "rejected", "role": "Strategy Manager", "date": "2026-08-01"}
        ranked = {row["key"]: row for row in out["ranked"]}
        self.assertEqual(ranked["acme"]["prior_outcome"], expected)
        self.assertEqual(out["vetoed"][0]["key"], "acme_far")
        self.assertEqual(out["vetoed"][0]["prior_outcome"], expected, "an excluded job keeps its marker too")
        self.assertNotIn("prior_outcome", ranked["delta"], "a company not in the tracker gets no key")
        self.assertNotIn("prior_outcome", self.read_state()["acme"], "a report field, never persisted")

    def test_candidates_and_apply_report_the_same_prior_outcome(self):
        self.write_state({"a": entry(company="Beta Denmark ApS", title="SOC Lead")})
        tracker = self.write_tracker(
            ("2026-07-01", "Beta", "SOC Analyst", "rejected"),
            ("2026-09-15", "Beta", "Security Engineer", "interview"),
        )
        step1 = self.run_tool("candidates", "--tracker", str(tracker))["selected"][0]["prior_outcome"]
        step4 = self.run_tool("apply", "--tracker", str(tracker), "--results", self.results([self._scored()]))
        self.assertEqual(step4["ranked"][0]["prior_outcome"], step1)
        self.assertEqual(step1["status"], "interview", "the latest row wins, whatever its status")

    def test_unreachable_and_gave_up_rows_keep_the_marker(self):
        # A flagged job that could not be fetched lands in "Couldn't fetch" or
        # "Gave up, check manually", where the user applies by hand: Step 5 takes
        # the marker from apply's output there too.
        self.write_state({
            "retry": entry(company="Acme", title="Operations Lead"),
            "done": entry(company="Acme Denmark A/S", title="Program Manager", status="unreachable",
                          fetch_attempts=2, first_unreachable="2026-09-01T09:00:00Z"),
            "other": entry(company="Delta", title="Program Manager"),
        })
        tracker = self.write_tracker(("2026-08-01", "Acme A/S", "Strategy Manager", "rejected"))
        out = self.run_tool("apply", "--tracker", str(tracker), "--results", self.results([
            {"key": key, "status": "unreachable", "fetch_error": "403 after curl retry"}
            for key in ("retry", "done", "other")
        ]), today="2026-09-04", now="2026-09-04T09:00:00Z")
        expected = {"company": "Acme A/S", "status": "rejected", "role": "Strategy Manager", "date": "2026-08-01"}
        unreachable = {row["key"]: row for row in out["unreachable"]}
        self.assertEqual(unreachable["retry"]["prior_outcome"], expected)
        self.assertNotIn("prior_outcome", unreachable["other"])
        self.assertEqual([row["key"] for row in out["gave_up"]], ["done"])
        self.assertEqual(out["gave_up"][0]["prior_outcome"], expected)
        self.assertNotIn("prior_outcome", self.read_state()["done"], "a report field, never persisted")

    def test_an_unreadable_tracker_costs_the_markers_not_the_write_back(self):
        # tracker_rows exits on a tracker that is not UTF-8 (a spreadsheet's plain
        # "CSV" save). apply reads it before saving, so exiting there would lose a
        # whole scored batch for a report-only marker.
        self.write_state({"a": entry(company="Café Nord", title="Operations Lead")})
        tracker = self.tmp / "tracker.csv"
        tracker.write_bytes(
            (self.TRACKER_HEADER + "2026-08-01,Café Nord,Fintech,Analyst,S&O,portal,rejected,,70,,,,,\n")
            .encode("cp1252")
        )
        proc = subprocess.run(
            [sys.executable, str(TOOL), "apply", "--state", str(self.state), "--today", TODAY,
             "--tracker", str(tracker), "--results", self.results([self._scored()])],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("not UTF-8", proc.stderr)
        out = json.loads(proc.stdout)
        self.assertNotIn("prior_outcome", out["ranked"][0])
        self.assertEqual(self.read_state()["a"]["status"], "ranked", "the scored batch is still written")

    def test_apply_persists_guard_verdict(self):
        # The scoring agent runs tools/posting_guard.py on each fetched body and
        # returns the verdict line as `guard`; it is stored additively and echoed
        # in the rows so Step 5 can show a ⚠ marker without re-reading state.
        verdict = "posting_guard: ⚠ 1 instruction-like line - review before continuing (1 hidden block removed)"
        stored = "⚠ 1 instruction-like line - review before continuing (1 hidden block removed)"
        self.write_state({"a": entry(status="new"), "b": entry(status="new")})
        out = self.run_tool("apply", "--results", self.results([
            self._scored(guard=verdict),
            self._scored(key="b", guard="clean", location_verdict="FAIL"),
        ]))
        self.assertEqual(self.read_state()["a"]["guard"], stored)
        self.assertEqual(out["ranked"][0]["guard"], stored)
        self.assertEqual(self.read_state()["b"]["guard"], "clean")
        self.assertEqual(out["vetoed"][0]["guard"], "clean")

    def test_apply_without_guard_key_unchanged(self):
        # An agent on the old prompt returns no `guard`: nothing is written and
        # the row carries None, exactly as before the field existed.
        self.write_state({"a": entry(status="new")})
        out = self.run_tool("apply", "--results", self.results([self._scored()]))
        self.assertNotIn("guard", self.read_state()["a"])
        self.assertIsNone(out["ranked"][0]["guard"])

    def test_apply_normalises_the_guard_verdict(self):
        # The agent may return the gate's first line verbatim; the stored value
        # is "clean" for any clean verdict (with or without the context
        # parenthetical) and the ⚠ text without the "posting_guard:" prefix
        # otherwise, so Step 5's "anything other than clean" rule holds.
        self.write_state({k: entry(status="new") for k in "abc"})
        out = self.run_tool("apply", "--results", self.results([
            self._scored(key="a", guard="posting_guard: clean"),
            self._scored(key="b", guard="posting_guard: clean (8 hidden blocks removed, none instruction-like)"),
            self._scored(key="c", guard="posting_guard: ⚠ 1 instruction-like line - review before continuing"),
        ]))
        state = self.read_state()
        self.assertEqual(state["a"]["guard"], "clean")
        self.assertEqual(state["b"]["guard"], "clean")
        self.assertEqual(state["c"]["guard"], "⚠ 1 instruction-like line - review before continuing")
        self.assertEqual([row["guard"] for row in out["ranked"]], ["clean", "clean", "⚠ 1 instruction-like line - review before continuing"])

    def test_apply_drops_a_stale_guard_when_rescored_without_one(self):
        self.write_state({"a": entry(status="ranked", guard="⚠ old", rank_score=50, rank_date="2026-08-01")})
        out = self.run_tool("apply", "--results", self.results([self._scored()]))
        self.assertNotIn("guard", self.read_state()["a"])
        self.assertIsNone(out["ranked"][0]["guard"])

    def test_apply_truncates_and_rejects_non_string_guard(self):
        self.write_state({"a": entry(status="new"), "b": entry(status="new")})
        out = self.run_tool("apply", "--results", self.results([
            self._scored(guard="x" * 500),
            self._scored(key="b", guard={"not": "a string"}),
        ]))
        self.assertEqual(len(self.read_state()["a"]["guard"]), 200)
        self.assertNotIn("guard", self.read_state()["b"])
        self.assertIsNone(out["ranked"][1]["guard"])

    def test_scored_keys_keep_past_deadlines_out_of_the_shortlist(self):
        for status in ("new", "ranked", "expired"):
            with self.subTest(status=status):
                original = entry(status=status, deadline="2026-09-02")
                if status != "new":
                    original.update(rank_score=61, rank_date="2026-08-31", strengths=["stored strength"])
                self.write_state({"a": original})
                tracker = str(self.tmp / "none.csv")
                if status == "new":
                    # Without --all, candidates leaves a past-deadline new entry out.
                    skipped = self.run_tool("candidates", "--tracker", tracker)
                    self.assertEqual(skipped["selected"], [])
                    self.assertEqual(skipped["past_deadline"], ["a"])
                # With --all, past-deadline entries can still be re-fetched, and
                # apply keeps them out of the shortlist if no fresher deadline arrives.
                selected = self.run_tool("candidates", "--all", "--tracker", tracker)["selected"]
                self.assertEqual([row["key"] for row in selected], ["a"])
                result = {"key": "a", "status": "scored", "deadline": None,
                          "scores": {dimension: 80 for dimension in ("technical", "experience", "behavioral", "career")},
                          "location_verdict": "PASS", "language_gate": "PASS", "language": "en",
                          "strengths": ["fresh strength"], "gaps": []}
                out = self.run_tool("apply", "--results", self.results([result]))
                self.assertEqual(out["ranked"], [])
                self.assertEqual(out["vetoed"], [])
                self.assertEqual([row["key"] for row in out["expired"]], ["a"])
                self.assertEqual(self.read_state()["a"], dict(original, status="expired"))
                swept = self.run_tool("sweep", "--write", "--exclude", "a")
                self.assertEqual(swept["swept"], 0)
                self.assertEqual(self.read_state()["a"]["status"], "expired")

    def test_deadline_apply_boundaries_and_dry_run_keep_existing_semantics(self):
        cases = [
            (TODAY, None, "scored", "ranked"),
            ("2026-09-04", None, "scored", "ranked"),
            ("ASAP", None, "scored", "ranked"),
            (None, None, "scored", "ranked"),
            ("2026-09-02", "2026-09-04", "scored", "ranked"),
            (None, None, "expired", "expired"),
            ("2026-09-02", None, "scored", "expired"),
        ]
        for stored, fresh, status, expected in cases:
            with self.subTest(stored=stored, fresh=fresh, status=status):
                self.write_state({"a": entry(deadline=stored)})
                before = self.state.read_bytes()
                result = {"key": "a", "status": status, "deadline": fresh,
                          "scores": {dimension: 80 for dimension in ("technical", "experience", "behavioral", "career")}}
                path = self.results([result])
                dry = self.run_tool("apply", "--results", path, "--dry-run")
                self.assertFalse(dry["written"])
                self.assertEqual(self.state.read_bytes(), before)
                self.assertEqual([row["key"] for row in dry[expected]], ["a"])
                out = self.run_tool("apply", "--results", path)
                self.assertEqual([row["key"] for row in out[expected]], ["a"])
                self.assertEqual(self.read_state()["a"]["status"], expected)
                self.assertEqual(self.read_state()["a"]["deadline"], fresh or stored)

    def test_past_deadline_does_not_bypass_scoring_errors(self):
        for result in ({"key": "a", "status": "scored", "scores": {"technical": 80}},
                       {"key": "missing", "status": "scored", "scores": {}}):
            with self.subTest(result=result):
                original = entry(deadline="2026-09-02")
                self.write_state({"a": original})
                before = self.state.read_bytes()
                path = self.results([result])
                dry = self.run_tool("apply", "--results", path, "--dry-run", expect=1)
                self.assertEqual(len(dry["errors"]), 1)
                self.assertEqual(self.state.read_bytes(), before)
                out = self.run_tool("apply", "--results", path, expect=1)
                self.assertEqual(len(out["errors"]), 1)
                self.assertEqual(out["expired"], [])
                self.assertEqual(self.read_state()["a"], original)

    def test_weights_bands_and_persisted_fields(self):
        self.write_state({"a": entry()})
        out = self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 80, "experience": 60, "behavioral": 70, "career": 75},
                        "location_verdict": "PASS",
                        "language_gate": "PASS",
                        "deadline": "2026-09-05",
                        "strengths": ["s1", "s2"],
                        "gaps": ["g1"],
                    }
                ]
            ),
        )
        stored = self.read_state()["a"]
        # 80*.30 + 60*.25 + 70*.15 + 75*.30 = 72
        self.assertEqual(stored["rank_score"], 72)
        self.assertEqual(stored["rank_verdict"], "Good Fit")
        self.assertEqual(stored["status"], "ranked")
        self.assertEqual(stored["rank_date"], TODAY)
        self.assertEqual(stored["strengths"], ["s1", "s2"])
        self.assertEqual(stored["gaps"], ["g1"])
        self.assertEqual(stored["deadline"], "2026-09-05")
        self.assertTrue(out["ranked"][0]["urgent"], "a deadline inside 7 days carries the urgency marker")

    def test_employment_type_is_echoed_in_the_ranked_row(self):
        # Step 5 is written from apply's rows without re-reading state, so the
        # stored employment_type has to ride along like posted_date does.
        self.write_state({"a": entry(employment_type="contract"), "b": entry(title="Other")})
        out = self.run_tool("apply", "--results", self.results([self._scored(), self._scored(key="b")]))
        self.assertEqual({row["key"]: row["employment_type"] for row in out["ranked"]}, {"a": "contract", "b": None})
        self.assertEqual(self.read_state()["a"]["employment_type"], "contract", "apply never rewrites the scraper's field")

    def test_expired_status_is_written_through(self):
        self.write_state({"a": entry()})
        out = self.run_tool("apply", "--results", self.results([{"key": "a", "status": "expired"}]))
        self.assertEqual(self.read_state()["a"]["status"], "expired")
        self.assertEqual([r["key"] for r in out["expired"]], ["a"])

    def test_null_deadline_does_not_erase_a_stored_one(self):
        """Absence is not a correction: a fetch that degraded to a listing page
        returns no deadline, and blanking the stored date would also put the
        entry out of the sweep's reach forever."""
        self.write_state({"a": entry(deadline="2026-10-01")})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                        "deadline": None,
                    }
                ]
            ),
        )
        self.assertEqual(self.read_state()["a"]["deadline"], "2026-10-01")

    def test_legacy_verdict_stored_under_location_is_migrated(self):
        self.write_state({"a": entry(location="FLAG")})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                    }
                ]
            ),
        )
        stored = self.read_state()["a"]
        self.assertEqual(stored["location_verdict"], "FLAG")
        self.assertNotIn("location", stored, "a legacy verdict is moved, never left to read as a place")

    def test_a_real_place_in_location_survives(self):
        self.write_state({"a": entry(location="Athens, Greece")})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                        "location_verdict": "PASS",
                    }
                ]
            ),
        )
        self.assertEqual(self.read_state()["a"]["location"], "Athens, Greece")

    def test_vetoed_rows_are_separated_from_the_ranking(self):
        self.write_state({"a": entry(), "b": entry(), "c": entry()})
        scores = {"technical": 90, "experience": 90, "behavioral": 90, "career": 90}
        out = self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {"key": "a", "status": "scored", "scores": scores, "location_verdict": "FAIL"},
                    {"key": "b", "status": "scored", "scores": scores, "language_gate": "FAIL",
                     "language_note": "requires fluent Polish"},
                    {"key": "c", "status": "scored", "scores": {"technical": 40, "experience": 40,
                                                                "behavioral": 40, "career": 40}},
                ]
            ),
        )
        self.assertEqual(sorted(r["key"] for r in out["vetoed"]), ["a", "b"])
        self.assertEqual([r["key"] for r in out["ranked"]], ["c"])
        self.assertEqual(self.read_state()["b"]["language_note"], "requires fluent Polish")

    def test_language_note_is_dropped_when_gate_passes(self):
        self.write_state({"a": entry(language_note="stale note from a prior run")})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                        "language_gate": "PASS",
                    }
                ]
            ),
        )
        self.assertNotIn("language_note", self.read_state()["a"])

    def test_strengths_and_gaps_are_capped_and_stored_verbatim(self):
        self.write_state({"a": entry()})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                        "strengths": ["one", "two", "three", "four"],
                        "gaps": ["<script>not sanitized on purpose, stored as plain data</script>"],
                    }
                ]
            ),
        )
        stored = self.read_state()["a"]
        self.assertEqual(len(stored["strengths"]), 3, "at most 3 bullets, matching the spec")
        self.assertEqual(
            stored["gaps"],
            ["<script>not sanitized on purpose, stored as plain data</script>"],
            "gaps are stored verbatim - untrusted data, never reformatted",
        )

    def test_all_replaces_rather_than_accumulates_arrays(self):
        self.write_state({"a": entry(status="ranked", strengths=["old strength"], gaps=["old gap"])})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    {
                        "key": "a",
                        "status": "scored",
                        "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50},
                        "strengths": ["new strength"],
                        "gaps": ["new gap"],
                    }
                ]
            ),
        )
        stored = self.read_state()["a"]
        self.assertEqual(stored["strengths"], ["new strength"])
        self.assertEqual(stored["gaps"], ["new gap"])

    def test_unknown_key_is_an_error_not_a_silent_drop(self):
        self.write_state({"a": entry()})
        out = self.run_tool(
            "apply", "--results", self.results([{"key": "ghost", "status": "scored", "scores": {}}]), expect=1
        )
        self.assertEqual(out["errors"][0]["key"], "ghost")

    def test_missing_score_dimension_is_an_error(self):
        self.write_state({"a": entry()})
        out = self.run_tool(
            "apply",
            "--results",
            self.results([{"key": "a", "status": "scored", "scores": {"technical": 80}}]),
            expect=1,
        )
        self.assertIn("experience", out["errors"][0]["error"])
        self.assertEqual(self.read_state()["a"]["status"], "new", "a rejected result never half-writes an entry")

    def test_dry_run_prints_but_never_writes(self):
        self.write_state({"a": entry()})
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [{"key": "a", "status": "scored",
                  "scores": {"technical": 50, "experience": 50, "behavioral": 50, "career": 50}}]
            ),
            "--dry-run",
        )
        self.assertEqual(self.read_state()["a"]["status"], "new")

    def test_invalid_scores_report_errors_without_changing_the_entry(self):
        dimensions = ("technical", "experience", "behavioral", "career")
        invalid = (-1, 101, True, False, float("nan"), float("inf"), -float("inf"), 10**400)
        for dimension in dimensions:
            for value in invalid:
                with self.subTest(dimension=dimension, value=value):
                    original = entry(status="ranked", rank_score=70, strengths=["keep"])
                    self.write_state({"a": original, "b": entry()})
                    scores = dict.fromkeys(dimensions, 50)
                    scores[dimension] = value
                    out = self.run_tool(
                        "apply", "--results", self.results([
                            {"key": "a", "status": "scored", "scores": scores},
                            {"key": "b", "status": "scored", "scores": dict.fromkeys(dimensions, 80)},
                        ]), expect=1,
                    )
                    self.assertEqual(len(out["errors"]), 1)
                    self.assertEqual(out["errors"][0]["key"], "a")
                    self.assertIn(dimension, out["errors"][0]["error"])
                    self.assertEqual(self.read_state()["a"], original)
                    self.assertEqual([row["key"] for row in out["ranked"]], ["b"])
                    self.assertEqual(self.read_state()["b"]["rank_score"], 80)

    def test_score_boundaries_and_fractional_scores_remain_valid(self):
        for value, expected in ((0, 0), (100, 100), (72.5, 73)):
            with self.subTest(value=value):
                self.write_state({"a": entry()})
                out = self.run_tool("apply", "--results", self.results([
                    {"key": "a", "status": "scored", "scores": dict.fromkeys(
                        ("technical", "experience", "behavioral", "career"), value)},
                ]))
                self.assertEqual(out["errors"], [])
                self.assertEqual(self.read_state()["a"]["rank_score"], expected)

    def test_re_scoring_an_already_ranked_job_is_idempotent(self):
        """Re-running /rank never re-scores an already-ranked job unless --all
        says so (Step 4), but if it does score one again, apply must produce
        the same result deterministically rather than accumulating state."""
        self.write_state({"a": entry(status="ranked", rank_score=40, strengths=["old"])})
        scores = {"technical": 90, "experience": 90, "behavioral": 90, "career": 90}
        self.run_tool(
            "apply", "--results",
            self.results([{"key": "a", "status": "scored", "scores": scores, "strengths": ["new"]}]),
        )
        stored = self.read_state()["a"]
        self.assertEqual(stored["rank_score"], 90)
        self.assertEqual(stored["strengths"], ["new"])


class Unreachable(RankStateCase):
    """#534: a posting that could not be fetched is not a closed posting.

    Both used to become `expired`, which `candidates` never selects again, so a
    403 or a timeout on ranking day removed an open job from the pipeline for
    good. `unreachable` is retried on later runs and only gives up to `expired`
    after 3 attempts with at least 48 hours between the first and the last, so a
    scheduled run plus a manual one on the same day cannot burn every attempt on
    one outage.
    """

    RETRY_FIELDS = ("fetch_attempts", "first_unreachable", "last_fetch_error")

    def results(self, payload):
        path = self.tmp / "results.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def fail_fetch(self, now, error="403 after curl retry"):
        return self.run_tool(
            "apply",
            "--results",
            self.results([{"key": "a", "status": "unreachable", "fetch_error": error}]),
            today=now[:10],
            now=now,
        )

    def test_a_failed_fetch_is_recorded_as_unreachable_not_expired(self):
        self.write_state({"a": entry()})
        out = self.fail_fetch("2026-09-03T09:00:00Z")
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "unreachable")
        self.assertEqual(stored["fetch_attempts"], 1)
        self.assertEqual(stored["first_unreachable"], "2026-09-03T09:00:00Z")
        self.assertEqual(stored["last_fetch_error"], "403 after curl retry")
        self.assertEqual([r["key"] for r in out["unreachable"]], ["a"])
        self.assertEqual(out["unreachable"][0]["fetch_attempts"], 1)
        self.assertEqual(out["expired"], [])
        self.assertEqual(out["gave_up"], [])

    def test_unreachable_entries_are_selected_again_on_the_next_run(self):
        self.write_state(
            {
                "a": entry(status="unreachable", fetch_attempts=1, first_unreachable="2026-09-02T09:00:00Z"),
                "b": entry(status="expired"),
            }
        )
        out = self.run_tool("candidates", "--tracker", str(self.tmp / "none.csv"))
        self.assertEqual([row["key"] for row in out["selected"]], ["a"])

    def test_three_failures_inside_48_hours_keep_retrying(self):
        """A scheduled run and a manual one the same day, then one more short of
        48 hours: the attempt count is reached, the time floor is not."""
        self.write_state({"a": entry()})
        for now in ("2026-09-03T09:00:00Z", "2026-09-03T18:00:00Z", "2026-09-05T08:59:00Z"):
            out = self.fail_fetch(now)
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "unreachable", "47h59m between first and last must not give up")
        self.assertEqual(stored["fetch_attempts"], 3)
        self.assertEqual(stored["first_unreachable"], "2026-09-03T09:00:00Z")
        self.assertEqual(out["gave_up"], [])

    def test_gives_up_after_three_failures_48_hours_apart(self):
        self.write_state({"a": entry()})
        for now, error in (
            ("2026-09-03T09:00:00Z", "403"),
            ("2026-09-04T09:00:00Z", "timeout"),
            ("2026-09-05T09:00:00Z", "login wall"),
        ):
            out = self.fail_fetch(now, error)
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "expired")
        self.assertEqual(stored["expired_reason"], "unreachable")
        self.assertEqual(out["unreachable"], [])
        self.assertEqual(
            out["gave_up"],
            [
                {
                    "key": "a",
                    "title": "SOC Analyst",
                    "company": "Acme",
                    "url": "https://example.com/job",
                    "fetch_attempts": 3,
                    "last_fetch_error": "login wall",
                }
            ],
            "a job given up on is reported once with its link, since it may still be live",
        )
        out = self.run_tool("candidates", "--tracker", str(self.tmp / "none.csv"), today="2026-09-06")
        self.assertEqual(out["selected"], [])

    def test_a_later_successful_fetch_clears_the_retry_fields(self):
        self.write_state(
            {"a": entry(status="unreachable", fetch_attempts=2, first_unreachable="2026-09-01T09:00:00Z",
                        last_fetch_error="timeout")}
        )
        self.run_tool(
            "apply",
            "--results",
            self.results(
                [{"key": "a", "status": "scored",
                  "scores": {"technical": 60, "experience": 60, "behavioral": 60, "career": 60}}]
            ),
        )
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "ranked")
        for field in self.RETRY_FIELDS:
            self.assertNotIn(field, stored)

    def test_a_confirmed_closed_posting_still_expires_at_once(self):
        self.write_state(
            {"a": entry(status="unreachable", fetch_attempts=1, first_unreachable="2026-09-02T09:00:00Z",
                        last_fetch_error="timeout")}
        )
        out = self.run_tool("apply", "--results", self.results([{"key": "a", "status": "expired"}]))
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "expired")
        self.assertNotIn("expired_reason", stored)
        for field in self.RETRY_FIELDS:
            self.assertNotIn(field, stored)
        self.assertEqual([r["key"] for r in out["expired"]], ["a"])

    def test_a_failed_fetch_past_the_stored_deadline_still_expires(self):
        """A posting that closed on 2026-09-20 and returns 403 on 2026-10-05 is
        closed by its own deadline, not unreachable: it expires at once, as the
        scored path would, rather than being retried and later listed under
        "Gave up, check manually" as possibly live."""
        self.write_state(
            {"a": entry(deadline="2026-09-20", status="unreachable", fetch_attempts=1,
                        first_unreachable="2026-10-04T09:00:00Z", last_fetch_error="timeout")}
        )
        out = self.fail_fetch("2026-10-05T09:00:00Z")
        stored = self.read_state()["a"]
        self.assertEqual(stored["status"], "expired")
        self.assertNotIn("expired_reason", stored)
        for field in self.RETRY_FIELDS:
            self.assertNotIn(field, stored)
        self.assertEqual([r["key"] for r in out["expired"]], ["a"])
        self.assertEqual(out["unreachable"], [])
        self.assertEqual(out["gave_up"], [])

    def test_fetch_error_is_stored_as_bounded_plain_text(self):
        self.write_state({"a": entry()})
        self.fail_fetch("2026-09-03T09:00:00Z", error="x" * 500)
        self.assertLessEqual(len(self.read_state()["a"]["last_fetch_error"]), 200)

    def test_an_unknown_status_is_an_error_not_a_missing_score(self):
        self.write_state({"a": entry()})
        out = self.run_tool(
            "apply", "--results", self.results([{"key": "a", "status": "unreachble"}]), expect=1
        )
        self.assertIn("unknown status 'unreachble'", out["errors"][0]["error"])
        self.assertEqual(self.read_state()["a"]["status"], "new", "a rejected result never half-writes an entry")

    def test_malformed_results_are_errors_not_a_traceback(self):
        self.write_state({"a": entry(), "b": entry(title="Other")})
        out = self.run_tool(
            "apply",
            "--results",
            self.results(
                [
                    7,
                    "a",
                    {"key": ["a"], "scores": {}},
                    {"key": "a", "scores": [90, 80]},
                    {"key": "b", "scores": {"technical": 80, "experience": 80, "behavioral": 80, "career": 80}},
                ]
            ),
            expect=1,
        )
        self.assertEqual(
            [e["error"] for e in out["errors"]],
            [
                "result is not an object",
                "result is not an object",
                "no such key in seen_jobs.json",
                "scores must be an object",
            ],
        )
        self.assertEqual([r["key"] for r in out["ranked"]], ["b"], "valid results in the same batch still apply")
        self.assertEqual(self.read_state()["a"]["status"], "new")

    def test_an_unknown_gate_verdict_is_an_error_not_a_shortlisted_job(self):
        scores = {dimension: 90 for dimension in ("technical", "experience", "behavioral", "career")}
        for field, value in (("location_verdict", "Fail"), ("language_gate", "fail"), ("location_verdict", "REJECT")):
            with self.subTest(field=field, value=value):
                self.write_state({"a": entry()})
                result = {"key": "a", "status": "scored", "scores": scores, field: value}
                out = self.run_tool("apply", "--results", self.results([result]), expect=1)
                self.assertEqual(out["ranked"], [], "a deal-breaker spelled differently must not reach the shortlist")
                self.assertIn(f"unknown {field} {value!r}", out["errors"][0]["error"])
                self.assertEqual(self.read_state()["a"]["status"], "new", "a rejected result never half-writes an entry")

    def test_non_object_entry_is_reported_not_a_traceback(self):
        """`candidates` and `sweep` read every entry, so either crashed on a non-object
        one. `apply` only touches the keys its results name, so on master a result
        naming the bad entry crashed and a result naming only a valid entry exited 0
        and wrote it. `load_state` now refuses the file for all three, naming the key."""
        self.write_state({"a": entry(), "b": "oops"})
        def results_file(name, payload):
            path = self.tmp / name
            path.write_text(json.dumps(payload), encoding="utf-8")
            return str(path)

        naming_bad = results_file("naming_bad.json", [{"key": "b", "status": "unreachable"}])
        naming_good = results_file(
            "naming_good.json",
            [{"key": "a", "status": "scored",
              "scores": {"technical": 80, "experience": 80, "behavioral": 80, "career": 80}}],
        )
        for args in (
            ("candidates", "--tracker", str(self.tmp / "none.csv")),
            ("sweep",),
            ("apply", "--results", naming_bad),
            ("apply", "--results", naming_good),
        ):
            with self.subTest(command=args[0], results=args[-1]):
                proc = subprocess.run(
                    [sys.executable, str(TOOL), *args, "--state", str(self.state), "--today", TODAY],
                    capture_output=True, text=True, encoding="utf-8",
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("entry is not an object: b", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
        stored = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(
            stored.get("seen", stored),
            {"a": entry(), "b": "oops"},
            "a refused file is never half-written",
        )


if __name__ == "__main__":
    unittest.main()
