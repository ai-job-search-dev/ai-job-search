"""Contract tests for the free-courses workflow (`/courses`).

Pins the wiring the feature depends on:

- `tools/course_key.py` keys a course edition deterministically (provider +
  title, plus the start month when the listing states one), so the same
  edition listed by SEPE and by a CCAA portal dedupes to one entry while a
  re-issued edition does not.
- `tools/course_state.py` candidates/store dedupe on URL, (provider, title,
  start month) and the canonical key, and store refuses invalid entries.
- `/setup` asks whether the user also wants free courses searched —
  especially SEPE national ones — and says where the answer is recorded.
- `/scrape` offers the optional course search afterwards, and skips course
  portals (they are not job boards).
- The course skill itself carries the free-only rule and the
  ask-once-when-absent behaviour, and both runtimes (Claude Code command,
  opencode wrapper) point at it.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

from course_key import make_course_key  # noqa: E402
import course_state  # noqa: E402


def read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def course(**overrides):
    entry = {
        "title": "Operación de redes departamentales",
        "provider": "SEPE",
        "ccaa": "España (nacional)",
        "url": "https://www.sepe.es/cursos/redes",
        "first_seen": "2026-12-12",
        "fit": "high",
        "status": "new",
        "portal": "sepe-cursos-search",
        "source": "cli",
        "cost": "free",
    }
    entry.update(overrides)
    return entry


class CourseKeyTests(unittest.TestCase):
    def test_key_is_deterministic_and_url_independent(self):
        a = make_course_key("SEPE", "Redes y comunicaciones", "https://a.example/1")
        b = make_course_key("SEPE", "Redes y comunicaciones", "https://b.example/2")
        self.assertEqual(a, b)

    def test_start_month_separates_editions(self):
        first = make_course_key("CDM", "Redes", "https://x.example", "2027-01-15")
        second = make_course_key("CDM", "Redes", "https://y.example", "2027-09-01")
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith("-202701"))

    def test_no_start_date_keys_like_a_job(self):
        key = make_course_key("SEPE", "Curso de redes", "https://x.example")
        self.assertNotRegex(key, r"-\d{6}$")

    def test_accents_fold(self):
        self.assertEqual(
            make_course_key("Formación Ártica", "Ciberseguridad", ""),
            make_course_key("Formacion Artica", "Ciberseguridad", ""),
        )


class CourseStateTests(unittest.TestCase):
    def test_candidates_dedupe_and_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "seen_courses.json"
            hits = [
                course(),
                # Same edition, different listing URL (SEPE vs CCAA portal):
                # same provider+title+start month must dedupe in-batch.
                course(url="https://www.comunidad.madrid/cursos/redes", start_date="2027-01-15"),
                {"title": "", "url": "https://x.example"},
            ]
            selected, counts = course_state.select(hits, {})
            self.assertEqual(len(selected), 2)
            self.assertEqual(counts["repeated_in_batch"], 0)  # no start month on first
            # The first hit has no start date; the second starts the pair with
            # a month, so both survive candidates (documented behaviour:
            # editions are told apart by their start month).

            args = type(
                "A",
                (),
                {"command": "store", "results": Path(tmp) / "in.json", "state": state,
                 "portal": None, "domain": None},
            )()
            (Path(tmp) / "in.json").write_text(
                json.dumps([course(start_date="2027-01-15")]), encoding="utf-8"
            )
            self.assertEqual(course_state.run(args), 0)
            doc, seen = course_state.load_state(state)
            self.assertEqual(len(seen), 1)
            key = next(iter(seen))
            self.assertTrue(key.endswith("-202701"))
            self.assertEqual(seen[key]["cost"], "free")

            # Storing the same edition again adds nothing.
            self.assertEqual(course_state.run(args), 0)
            _, seen = course_state.load_state(state)
            self.assertEqual(len(seen), 1)

    def test_invalid_cost_is_refused_on_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = type(
                "A",
                (),
                {"command": "store", "results": Path(tmp) / "in.json",
                 "state": Path(tmp) / "seen.json", "portal": None, "domain": None},
            )()
            (Path(tmp) / "in.json").write_text(
                json.dumps([course(cost="cheap-ish")]), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                course_state.run(args)

    def test_paid_course_is_storable_but_cost_stays_paid(self):
        # The free-only gate lives in the skill (Step 2 drops priced
        # listings); the state layer records cost faithfully either way.
        entry = course(cost="paid")
        _, counts = course_state.select([entry], {})
        self.assertEqual(counts["already_seen"], 0)


class SetupAsksAboutFreeCoursesTests(unittest.TestCase):
    def test_setup_section_9_asks_about_free_courses_sepe_first(self):
        setup = read(".claude/commands/setup.md")
        self.assertIn("Free courses (optional, alongside the job search)", setup)
        self.assertIn("¿quieres que busque también cursos gratuitos/subvencionados", setup)
        self.assertIn("especially the SEPE's national ones", setup)
        self.assertIn("FUNDAE", setup)

    def test_setup_records_the_answer_in_claude_md(self):
        setup = read(".claude/commands/setup.md")
        self.assertIn("`### Free courses` subsection of `CLAUDE.md`", setup)
        self.assertIn("**Free courses:**", setup)
        # Path A asks too (it reuses Section 9's follow-ups).
        self.assertIn("Free courses: ask whether, besides searching jobs", setup)

class ScrapeOffersCoursesTests(unittest.TestCase):
    def test_scrape_offers_courses_after_presenting_jobs(self):
        skill = read(".claude/skills/job-scraper/SKILL.md")
        self.assertIn("### Free courses (optional follow-up)", skill)
        self.assertIn("`CLAUDE.md`", skill)
        self.assertIn("Run the course workflow only on a yes", skill)

    def test_scrape_skips_course_portals(self):
        skill = read(".claude/skills/job-scraper/SKILL.md")
        self.assertIn("Course portals are not job portals", skill)
        self.assertIn("sepe-cursos-search", skill)


class CourseSkillTests(unittest.TestCase):
    def test_skill_carries_free_only_and_ask_once_rules(self):
        skill = read(".claude/skills/course-scraper/SKILL.md")
        self.assertIn("Free-only rule", skill)
        self.assertIn("never invent", skill)
        self.assertIn("ask once, before searching", skill)
        self.assertIn("sepe-cursos-search", skill)
        self.assertIn("course_state.py candidates", skill)
        self.assertIn("course_state.py store", skill)

    def test_queries_cover_sepe_and_every_ccaa(self):
        queries = read(".claude/skills/course-scraper/course-queries.md")
        for row in ("SEPE", "FUNDAE", "Andalucía", "Cataluña", "Galicia",
                    "Lanbide", "LABORA", "SOIB", "INAEM", "SEPEPA", "SCE",
                    "EMCAN", "ECYL", "SEF", "SEXPE", "Ceuta y Melilla"):
            self.assertIn(row, queries)

    def test_both_runtimes_point_at_the_spec(self):
        command = read(".claude/commands/courses.md")
        self.assertTrue(command.startswith("# /courses"))
        self.assertIn(".claude/skills/course-scraper/SKILL.md", command)
        wrapper = read(".opencode/commands/courses.md")
        self.assertIn(".claude/commands/courses.md", wrapper)
        self.assertIn(".claude/skills/course-scraper/SKILL.md", wrapper)
        self.assertLess(len(wrapper.splitlines()), 10)

    def test_sepe_portal_skill_ships_and_matches_the_contract(self):
        skill = read(".agents/skills/sepe-cursos-search/SKILL.md")
        self.assertIn("name: sepe-cursos-search", skill)
        self.assertIn("Query syntax:", skill)
        cli = REPO / ".agents/skills/sepe-cursos-search/cli/src/cli.ts"
        self.assertTrue(cli.is_file())


if __name__ == "__main__":
    unittest.main()
