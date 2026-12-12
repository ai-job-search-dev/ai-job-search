---
framework_version: 1.0.2
---

# Agent Guidelines: AI Job Search

This workspace is structured to manage job search activities, scraper tools, CVs, cover letters, and interview preparation.

## Thin-Pointer Design (Single Source of Truth)

To prevent duplication and configuration drift across different AI agent frameworks (Claude Code, Google Antigravity, Codex, Cursor, Gemini CLI, etc.), this workspace uses a unified thin-pointer design. All agent runtimes should load the canonical specifications and candidate profiles from the files and directories below:

1. **Personal Candidate Profile:**
   - The candidate profile, contact details, education, and target preferences are defined in [CLAUDE.md](CLAUDE.md) and the individual profile methodology files under [.claude/skills/job-application-assistant/](.claude/skills/job-application-assistant/) (specifically `01-*.md` etc.).
2. **Canonical Workflow Specifications:**
   - The step-by-step instructions and triggers for tasks (setup, scrape, rank, apply, courses, upskill, interview) are defined in the [.claude/](.claude/) directory (specifically under `.claude/skills/` and `.claude/commands/`). `/courses` (`.claude/skills/course-scraper/`) searches free/subsidised courses — SEPE national entry points first, then the CCAA employment services — and is offered after `/scrape` when the profile's `### Free courses` subsection in `CLAUDE.md` says yes (`/setup` asks the question during onboarding).
   - Do not duplicate these rules or specifications. Treat `.claude/` files as the single source of truth.
3. **Portal Search Skills:**
   - Job-portal search CLIs are installed under `.agents/skills/` in the portable Agent Skills format (with a `SKILL.md` per portal). None ship with this repo: copy them in from [community-portals](https://github.com/ai-job-search-dev/community-portals). Codex and Antigravity discover these automatically; the `/scrape` workflow in [.claude/skills/job-scraper/](.claude/skills/job-scraper/) orchestrates them. One course portal ships with this repo: `sepe-cursos-search` (SEPE national training entry points, for `/courses` — course portals are skipped by `/scrape`).
