---
name: reset
description: Clears candidate profile data from skill files, deletes user documents from documents/, or both after explicit RESET confirmation. Do not use for initial onboarding (/setup) or updating a single profile section (/setup --section).
---

# /reset - Reset Candidate Profile Data

You are resetting parts of the job search framework back to a blank state so the user can start fresh with `/setup`.

**This skill is destructive.** Nothing is deleted until the user explicitly confirms. Follow these steps exactly in order.

---

## Step 0: Parse Scope from Arguments

Check user arguments for a scope keyword:
- `profile` — clears candidate profile data from skill files only
- `documents` — deletes user-provided files from the `documents/` folder only
- `all` — both of the above

If empty or unrecognized, ask:

> **What would you like to reset?**
>
> - **`profile`** — Clears candidate data from the skill files (profile, behavioral, STAR examples, profile statements, personalized evaluation criteria, search queries). The framework structure, scoring framework, and writing rules are preserved. Use this to re-run `/setup` from scratch.
>
> - **`documents`** — Deletes all files you've placed in the `documents/` folder (CV PDFs, LinkedIn export, diplomas, references, project summaries, pasted job postings, past applications). The folder structure and `README.md` are preserved.
>
> - **`all`** — Both of the above.
>
> Reply with `profile`, `documents`, or `all`.

Wait for the user's response before continuing.

---

## Step 1: Show Exactly What Will Be Cleared

Before doing anything, show the user precisely what will be wiped.

### If scope includes `profile`:

Read the current state of these files and report whether each has content or is already empty:

- `.agents/skills/job-application-assistant/references/01-candidate-profile.md`
- `.agents/skills/job-application-assistant/references/02-behavioral-profile.md`
- `.agents/skills/job-application-assistant/references/03-writing-style.md` *(any "Patterns Observed in Past Applications" section only — the writing rules are preserved)*
- `.agents/skills/job-application-assistant/references/04-job-evaluation.md` *(personalized match areas, career goals, and life-situation constraints only — the scoring framework is preserved)*
- `.agents/skills/job-application-assistant/references/05-cv-templates.md` *(profile statements section and the contact block inside the LaTeX template only — framework structure is preserved)*
- `.agents/skills/job-application-assistant/references/06-cover-letter-templates.md` *(contact line and signature inside the LaTeX template only — framework structure is preserved)*
- `.agents/skills/job-application-assistant/references/07-interview-prep.md` *(STAR examples and STAR candidates sections only — framework structure is preserved)*
- `.agents/skills/scrape/references/search-queries.md` *(role titles, domain keywords, and location terms only — query structure is preserved)*

Present as:

```
## Profile reset will clear:

- 01-candidate-profile.md — [has content / already empty]
  Full file will be replaced with a blank template.

- 02-behavioral-profile.md — [has content / already empty]
  Full file will be replaced with a blank template.

- 03-writing-style.md — [has observations from past applications / nothing to clear]
  Any "Patterns Observed in Past Applications" section that /setup drew from your
  own cover letters will be removed. The writing rules are preserved.

- 04-job-evaluation.md — [has personalized criteria / already blank]
  Your match areas, career goals, energizing/draining tasks, life-situation
  constraints, and permit timing limits will be restored to placeholders. The
  scoring framework (dimensions, score bands, weights, Eligibility and Language
  Gates, Company Research Checklist) is preserved.

- 05-cv-templates.md — [has profile statements or contact details / already blank]
  Profile statement templates will be cleared and the contact block in the LaTeX template restored to placeholders. LaTeX structure and tailoring guidelines are preserved.

- 06-cover-letter-templates.md — [has contact details / already blank]
  The contact line and signature in the LaTeX template will be restored to placeholders. Letter structure, opening patterns, and closing formulations are preserved.

- 07-interview-prep.md — [has STAR examples / already blank]
  STAR examples and any STAR candidate stubs will be cleared. Framework, tough questions, and roleplay guidelines are preserved.

- scrape/references/search-queries.md — [has personalized queries / already blank]
  Your job boards, role titles, domain keywords, city, and commute tiers will be
  restored to placeholders. The query structure and filter sections are preserved.

The following files are NOT touched (they contain framework rules, not candidate data):
  - 08-application-forms.md
  - 09-web-research.md
  - 10-echo-traps.md

Outside the profile scope, still holding your personal data: `.agents/profile.md` and
`cv/main_example.tex`. This scope covers skill files only.
```

### If scope includes `documents`:

List all files present in `documents/cv/`, `documents/linkedin/`, `documents/diplomas/`, `documents/references/`, `documents/projects/`, `documents/postings/`, and `documents/applications/`. Include nested and hidden user entries in the inventory; exclude and preserve each subfolder's tracked `.gitkeep` placeholder and `documents/README.md`. If all document subfolders are already empty, state `"All document subfolders are already empty — nothing to delete."` and skip the confirmation step for this scope.

---

## Step 2: Require Explicit Confirmation

Present the confirmation prompt:

> **This cannot be undone.**
>
> Type **`RESET`** (all caps) to confirm, or anything else to cancel.

Wait for the user's response.
- If exact `RESET`: proceed to Step 3.
- Anything else: abort and tell them `"Reset cancelled. Nothing was changed."`

---

## Step 3: Execute the Reset

### Profile reset

Every reference file `01`–`10` under `.agents/skills/job-application-assistant/references/` opens with a `---` frontmatter block carrying its `framework_version` marker (`tools/check_framework_version.py` and `tools/check_upstream_updates.py` require it). **Never remove or rewrite it** — replace only what follows using the exact blank skeletons and restoration tables in [references/reset-templates.md](references/reset-templates.md).

### Documents reset

For each non-empty document subfolder, delete all user entries (including nested folders and hidden files) while preserving the seven subfolders, their `.gitkeep` placeholders, and `documents/README.md`. Check first that neither `documents/` nor any of its seven subfolders is a symbolic link/junction (stop and ask the user if any is linked), then run the cleanup command with manual user approval:
- **POSIX (macOS/Linux/Git Bash):** use the POSIX cleanup script in [references/reset-templates.md](references/reset-templates.md).
- **Windows PowerShell:** remove non-`.gitkeep` children from each of the seven subfolders using PowerShell `Get-ChildItem -Force` filtered by `$_.Name -ne '.gitkeep'` and `Remove-Item -Recurse -Force`.

---

## Step 4: Confirm What Was Done and Next Steps

Report `## Reset complete` with `### Cleared` and `### Unchanged`, then remind the user:
- **If profile was reset:** skill files are blank; run `/setup` to repopulate; note `.agents/profile.md` and `cv/main_example.tex` are outside `profile` scope and still hold personal data if making the repo public.
- **If documents were reset:** user documents cleared while `.gitkeep` placeholders and `documents/README.md` are preserved.
- **If both were reset:** both cleared, folders preserved, run `/setup`.
