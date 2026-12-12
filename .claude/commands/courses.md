# /courses - Search free courses (SEPE + CCAA)

Finds new **free or publicly subsidised** courses matching your profile — SEPE national entry points first, then the autonomous-community employment services in scope — and deduplicates against `course_scraper/seen_courses.json`.

Follow `.claude/skills/course-scraper/SKILL.md` exactly; it is the canonical spec for this workflow (search strategy in `.claude/skills/course-scraper/course-queries.md`). Treat `$ARGUMENTS` as the focus area or flags the spec accepts (a topic, `--ccaa <name|todas>`, `--paid-ok`); if empty, run the default sweep from your profile's free-courses subsection in `CLAUDE.md`.

If the profile has no free-courses preference recorded yet, the spec's Step 0 asks whether you also want free courses searched — especially SEPE national ones — before searching. Enrolment is always manual: the workflow presents courses, it never enrols you.
