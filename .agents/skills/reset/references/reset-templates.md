# Blank Skeletons & Cleanup Commands (Reset Reference)

## Profile Reset Skeletons & Placeholder Restoration

Keep each `01`–`10` file's `---` `framework_version` frontmatter block intact and replace only what follows.

### `01-candidate-profile.md`

```markdown
# Candidate Profile

<!-- Run /setup to populate this file -->

## Identity

### Work authorization
- **Work authorization:** [YOUR_WORK_AUTHORIZATION]

### Languages

| Language | Level | Notes |
|----------|-------|-------|

## Education

## Professional Experience

## Independent Projects

## Technical Skills

## Publications

## Awards

## References
```

### `02-behavioral-profile.md`

```markdown
# Behavioral Profile

<!-- Run /setup to populate this file -->

## Overview

## Core Behavioral Drives

## Strongest Behaviors

## How You Work Best

## Growth Areas (frame positively in applications)

## Mapping to Job Posting Language

## Management Style Preferences

## Using This in Applications
```

### `03-writing-style.md`
Remove any `## Patterns Observed in Past Applications` section added by `/setup` Path A; leave all writing rules intact.

### `04-job-evaluation.md`
Restore personalized fields back to their placeholder tokens, leaving every surrounding line untouched:

| Line to restore | Token |
|---|---|
| `**Strong match areas:**` | `[YOUR_PRIMARY_SKILLS]` |
| `**Moderate match areas:**` | `[YOUR_SECONDARY_SKILLS]` |
| `**Weak match areas:**` | `[SKILLS_YOU_LACK]` |
| `**Strong:**` (Experience Match) | `[YOUR_DIRECT_EXPERIENCE_DOMAINS]` |
| `**Moderate:**` (Experience Match) | `[YOUR_ADJACENT_EXPERIENCE]` |
| `**Entry-level:**` (Experience Match) | `[ROLES_WITH_LIMITED_EXPERIENCE]` |
| the three `**Career goals:**` bullets | `[YOUR_CAREER_GOAL_1]`, `[YOUR_CAREER_GOAL_2]`, `[YOUR_CAREER_GOAL_3]` |
| `- Tasks that energize:` | `[YOUR_ENERGIZING_TASKS]` |
| `- Tasks that drain:` | `[YOUR_DRAINING_TASKS]` |
| `- **Security**:` | `[YOUR_FINANCIAL_SITUATION_CONTEXT]` |
| `- **Flexibility**:` | `[YOUR_SCHEDULE_CONSTRAINTS]` |
| `- **Professional development**:` | `[YOUR_GROWTH_PRIORITIES]` |
| `- **Permit limits:**` (under `### Permit timing gate`) | `[YOUR_PERMIT_TIMING_LIMITS]` |

Keep `### Permit timing gate` and its paragraph; remove any free-form permit-timing block or `## Calibration from Past Applications` section. Leave dimensions, bands, weights, gates, research checklist/cache, and salary benchmark intact.

### `05-cv-templates.md`
Replace the section starting `**Create 2-3 profile statement templates for your main role types:**` through the role-specific template blocks (stopping before `"Statements labeled"`) with:

```markdown
**Create 2-3 profile statement templates for your main role types:**

<!-- SETUP: These are populated based on your background -->
```

Restore the LaTeX template contact block to: `\name{[FIRST_NAME]}{[LAST_NAME]}`, `\address{[YOUR_ADDRESS]}{}{}`, `\phone[mobile]{[YOUR_PHONE]}`, `\email{[YOUR_EMAIL]}`, `\extrainfo{\urlstyle{same}\begin{tabular}[t]{@{}c@{}}\href{[YOUR_LINKEDIN_URL]}{\nolinkurl{[YOUR_LINKEDIN_URL]}}\\\href{[YOUR_GITHUB_URL]}{\nolinkurl{[YOUR_GITHUB_URL]}}\end{tabular}}`, and `[YOUR_NAME]` in `pdftitle`.

### `06-cover-letter-templates.md`
Restore `\namesection{}{\Huge{[YOUR_NAME]}}{  \href{mailto:[YOUR_EMAIL]}{[YOUR_EMAIL]} | [YOUR_PHONE] |  \urlstyle{same}\href{[YOUR_LINKEDIN_URL]}{\nolinkurl{[YOUR_LINKEDIN_URL]}}` and `\signature{[YOUR_NAME]}`.

### `07-interview-prep.md`
Remove `## Ready-Made STAR Examples` (and all examples under it) plus any `## STAR Candidates (Complete Manually)` section, and replace with:

```markdown
## Ready-Made STAR Examples

<!-- Run /setup to populate STAR examples from your actual experience -->
```

### `.agents/skills/scrape/references/search-queries.md`
Restore Search Sites (`[YOUR_JOB_BOARD]`, `[YOUR_INDUSTRY_JOB_BOARD]`, `[YOUR_ADDITIONAL_JOB_BOARD]`, `[YOUR_COUNTRY]` / `[YOUR_CITY]`), the four Query Categories (`[YOUR_PRIMARY_ROLE_TYPE]`, `[YOUR_DOMAIN_EXPERTISE]`, `[YOUR_ADJACENT_ROLE_TYPE]`, `Broader Technical / Consulting`, titles/skills/locations), and Location Filter (`[YOUR_CITY]`, `[ACCEPTABLE_AREA_1]`, `[ACCEPTABLE_AREA_2]`, `[BORDERLINE_AREA]`, `[TOO_FAR_AREA]`). Remove extra priority categories or translated duplicates added by `/setup`.

---

## Documents Cleanup (POSIX shell)

```bash
(
  set -e
  for directory in documents documents/cv documents/linkedin documents/diplomas documents/references documents/projects documents/postings documents/applications; do
    if [ -L "$directory" ]; then
      printf 'Reset stopped: %s is a symbolic link.\n' "$directory" >&2
      exit 1
    fi
  done
  for directory in documents/cv documents/linkedin documents/diplomas documents/references documents/projects documents/postings documents/applications; do
    [ -d "$directory" ] || continue
    find "$directory" -mindepth 1 -maxdepth 1 ! -name .gitkeep -exec rm -rf -- {} +
  done
)
```
