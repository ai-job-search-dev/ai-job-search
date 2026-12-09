---
name: workingstudentjobs-search
version: 1.0.0
description: >
  Use this skill whenever the user wants to search for working-student jobs (Werkstudent)
  or internships (Praktikum) in Germany on workingstudentjobs.de, filter them by city, field,
  English-only vs German-required, or remote/hybrid/onsite, or look up a specific
  workingstudentjobs.de posting - even if they don't name the site. Trigger phrases:
  working student jobs, working student job Germany, student jobs Germany, internship Germany,
  English-speaking working student jobs, Werkstudent, Werkstudentenstelle, Werkstudentenjob,
  Werkstudent Berlin, Werkstudent München, Werkstudent Hamburg, Praktikum, Praktikumsstelle,
  Pflichtpraktikum, Studentenjob, Stellen für Studenten, workingstudentjobs.
context: fork
enabled: true  # set to false to keep this portal installed but have /scrape skip it
allowed-tools: Bash(bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts *)
---

# workingstudentjobs.de Search Skill

Searches **[workingstudentjobs.de](https://www.workingstudentjobs.de)**, a curated German job
board for **working-student roles (Werkstudent) and internships**. It aggregates postings from
company careers pages (Greenhouse, Lever, Ashby, Personio, SmartRecruiters, Workday and more),
LinkedIn and Amazon Jobs, deduplicates them, and classifies each by field, language and working
mode. About 19,600 live roles across Germany.

It uses the site's **free public Jobs API** (no key, zero runtime dependencies - runs with just
`bun`). The site's terms (section 6) explicitly permit API use, including in apps, and robots.txt
allows `/api/v1/jobs`. This is the sanctioned access path: the terms (section 5) forbid automated
scraping *except* through the API, so **the CLI never requests HTML pages** - only `/api/v1/` on
`www.workingstudentjobs.de`, with any other host or path refused, redirects included. It sends
`ref=ai-job-search` on every request, as the API asks, and identifies itself with its own
user-agent. API conditions: link each job by its `url`; don't re-host the listings as a competing
job board; respect the 60 requests/minute limit (the CLI backs off on 429).

**Eligibility:** working-student roles in Germany normally require current university enrolment
(the `enrolment` field in `detail` says so per posting). Check this against the candidate profile
before recommending a role.

## When to use this skill

- Find Werkstudent roles or internships in a German city, field or working mode
- Find roles where **English is enough** (`--language en`) or German is required (`--language de`)
- Get the structured requirements of one posting: study fields and level, minimum semester,
  enrolment, German/English level, hours per week, start date, duration, benefits

## Commands

### Search job listings

```bash
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts search [flags]
```

| Flag | Meaning |
|---|---|
| `--query`, `-q <text>` | Keywords, matched **client-side** against title, company, skills and sub-field (the API has no keyword search). |
| `--location`, `-l <cities>` | City names or slugs, comma separated, max 20: `Berlin`, `muenchen,hamburg`, `"Frankfurt am Main"`. German spellings with or without umlauts work. |
| `--field <list>` | `tech`, `engineering`, `marketing`, `finance`, `operations`, `sales`, `hr`, `consulting`, `design`, `research`, `legal`, `logistics`, `education`, `healthcare`, `gastronomy-hospitality` |
| `--type <list>` | `working_student`, `internship` (a job can be both) |
| `--language <en\|de>` | `en` = English is enough, no German required; `de` = German required |
| `--remote <list>` | `remote`, `hybrid`, `onsite` |
| `--jobage <days>` | Jobs the site **first saw** in the last N days (1-365), via the API's `since`. |
| `--page <n>` | 1-indexed page of *matching* results. Default 1. |
| `--limit`, `-n <n>` | Results per page, 0-300. Default 50. |
| `--scan-pages <n>` | Max API pages (300 jobs each) walked to find keyword matches, 1-30. Default 10. |
| `--format json\|table\|plain` | Default `json`. |

Query syntax: no OR and no operators. The whole `--query` is one case-insensitive, umlaut-insensitive substring (`ä`=`ae`, `ß`=`ss`) matched against title, company, skills and sub-field, so a multi-word query matches only that exact phrase in that word order; one pair of surrounding double or single quotes is dropped and changes nothing. Verified live 2026-12-08 (`--field tech --jobage 7`): `data engineering`, `"data engineering"` and `'data engineering'` each matched 10, `"engineering data"` 0, `data OR engineering` 0.

Server-side filters (`--location`, `--field`, `--type`, `--language`, `--remote`, `--jobage`) narrow
the set **before** keywords are matched, so combine them to keep each call to one or two requests.
`meta.matched` is the total number of matches; it is complete only when `meta.exhaustive` is
`true` (otherwise raise `--scan-pages` or narrow the filters).

### Get one posting's details

```bash
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts detail <id> [--format json|plain]
```

`<id>` is the `id` (a UUID) from a search result. Returns the search fields plus `details`
(study fields and levels, `min_semester`, `enrolment`, `german_level`, `english_level`,
`hours_per_week`, `start`, `duration_months`, `internship_type`, `benefits`, `cover_letter`,
`prior_experience`) as extracted by the site. **No full description:** the API does not carry
it (`description` is `null`); read the posting text on the job page at `url`. A closed job exits 1
with code `CLOSED`; an unknown id with `NOT_FOUND`.

## Examples

```bash
# Tech working-student roles in Berlin from the last two weeks, mentioning "data"
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts search -q data --field tech -l berlin --jobage 14 --format table

# English-only Python roles, remote or hybrid, anywhere in Germany
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts search -q python --language en --remote remote,hybrid --format table

# Engineering Werkstudent roles in Munich and Stuttgart
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts search --field engineering -l "muenchen,stuttgart" --type working_student

# Marketing internships in Hamburg, posted this week
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts search --field marketing --type internship -l hamburg --jobage 7 --format plain

# Requirements of one posting
bun run .agents/skills/workingstudentjobs-search/cli/src/cli.ts detail a20fddb8-0819-498a-878c-71b7d621434d --format plain
```

## Output

| Format | Shape |
|---|---|
| `json` (default) | `{ "meta": { count, page, perPage, matched, scanned, pagesFetched, exhaustive }, "results": [ { id, title, company, location, date, url, types, field, subField, workingMode, german, english, salary, skills, sponsored } ] }` |
| `table` | One row per job: id, title, company, location, mode, German requirement, date |
| `plain` | A short block per job, with skills, languages and salary |

`date` is `posted_at` (falls back to `first_seen_at`). `german` is `required`, `optional` or
`not_required`. Missing values are `null`. Errors go to stderr as `{ "error", "code" }` with exit 1.

## Notes

- **No keyword search in the API** - only filters. The CLI walks pages newest-first (300 per page,
  following the API's `links.next` cursor) and matches keywords locally.
- `--jobage` filters on when the *site first saw* a job, not the employer's posting date. The API
  asks syncing clients to overlap by 72 hours; `/scrape` deduplicates by URL anyway.
- `url` carries `?ref=ai-job-search` by design (the API keeps the ref on links).
- `sponsored: true` marks a paid listing.
- Responses are cached by the site for up to an hour, so a just-published job can lag.
- The API's `apply_url` is not emitted: it is an `/apply/` redirect, which robots.txt disallows for
  automated clients. Apply from the job page.
- Endpoint details, parameters and response structure: `url-reference.md`.
