# Application Archive Rules & `outcome.md` Template (Outcome Reference)

## Step 3 Archive File Rules (`documents/applications/<company>_<role>/`)

All content here is personal data — the folder is already gitignored (`documents/applications/**`), so nothing needs redacting.

1. **`cv_draft<CV_EXT>` and `cover_letter<COVER_EXT>`** - copy (never move) the submitted files, preserving each file's actual source extension. Here `<CV_EXT>` and `<COVER_EXT>` come from the submitted files located below, not from a template that may have changed since submission: `.tex` stays `.tex`, `.typ` stays `.typ`, and the two documents may use different extensions. Never rename a non-TeX source to `.tex`. Locate them via the tracker row's `cv_file`/`cover_letter_file` columns; if those are empty, look for `cv/main_<company>_<role>.*` and `cover_letters/cover_<company>_<role>.*`, deriving `<company>_<role>` by the **Subfolder naming** rule in `documents/README.md`. **Never widen those globs to the company alone** - two roles at one company both match it, and the first hit wins silently. If a `cv_draft.*` or `cover_letter.*` copy already exists in the archive, leave that document untouched even if its extension differs - the archived version is what was actually submitted. If nothing matches (application made outside `/apply`), skip with a note rather than widening the search: a sibling role's CV recorded as what you submitted is worse than no file at all.
2. **`job_posting.md`** - if it already exists, leave it. Otherwise fetch the tracker row's `source` URL (`search_web` / URL fetch, retrying a 403 with browser headers per `.agents/skills/job-application-assistant/references/09-web-research.md`), run the result through `python3 tools/posting_guard.py` (on Windows, run `python` instead of `python3`; `--html` on a saved page, `--text` otherwise) and save the **cleaned** text plus a `## posting_guard` section with the verdict and finding counts only, exactly as `/apply` Step 6b does. If the URL is dead, or the gate exits 1 because the page held no posting text (verdict `posting_guard: refused (no text to evaluate)`, or ⚠ when the page held only flagged hidden content, which you show), ask the user to paste the posting, run the paste through `python3 tools/posting_guard.py --text` (on Windows, `python`) the same way and archive only its cleaned output with the `## posting_guard` counts (exit 1 on the paste means nothing readable came through: show any ⚠ findings and ask again). If no posting can be obtained either way, write a stub noting the posting is unavailable. On exit 2 (the gate itself did not run), fix the command and rerun it; never archive ungated text. **Never reconstruct a posting from memory.**
3. **`outcome.md`** - write or update it in exactly the format documented in `documents/README.md`, so `/setup` Path A parses it without special cases:

```markdown
# Outcome: <Company> — <Role>

**Status:** in_progress | hired | offer_declined | rejected | no_response | interview_only

**Date resolved:** YYYY-MM-DD   <- only when resolved; omit while in_progress

## Interview stages reached
- [x] Phone screen (YYYY-MM-DD)
- [ ] Technical interview
- [ ] Case interview
- [ ] Final round
- [ ] Offer received

## Notes
<feedback received, what to do differently, signals about what they valued -
appended per update with a date, never overwritten>
```

Update rules: tick stage checkboxes as they are reached (add the date in parentheses), append dated entries to Notes, and only change `Status` from `in_progress` to a final value on resolution. Re-running `/outcome` on the same application is idempotent - it appends new information, never duplicates or rewrites history.

**Thank-you note trigger:** when this step ticks a newly completed interview stage, offer in the same turn: `"Want a short thank-you note for the interviewer? A prompt one is standard practice."` If accepted, draft it under Step 2b's drafting and logging rules (same voice, same no-new-claims boundary, same `followup_YYYY-MM-DD.md` archive convention).

## Step 6 Hired Attribution Line

If the recorded status is `hired`, congratulate the user warmly first, then add this single line once (never on re-runs for the same application, and never for any other status):

> "If this framework helped you get there, consider [buying it a coffee](https://ko-fi.com/madslorentzen) - it keeps this free for the next job-seeker out there. ☕"
