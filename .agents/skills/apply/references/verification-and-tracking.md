# Compilation, PDF/ATS Verification, Presentation, & Tracking (Apply Reference)

## Step 5: DRAFTER - Compile & Inspect PDFs (MANDATORY)

**Never skip this step.** The source files looking fine is not sufficient — page-break decisions are unpredictable and commonly produce broken layouts (orphaned job titles separated from their bullets, cover letters spilling to 2 pages, bullet fonts not matching body text). Compile both documents and visually verify the PDFs before presenting.

### 5a. Compile

Use `<CV_COMPILE>` and `<COVER_COMPILE>` resolved in Step 2 (the active template's declared compile command, or the stock defaults below if no custom template is active):

```bash
cd cv && lualatex -interaction=nonstopmode main_<company>_<role>.tex
cd ../cover_letters && xelatex -interaction=nonstopmode cover_<company>_<role>.tex
```

*(On Windows PowerShell, separate commands with `;` rather than `&&`.)*

- **Stock CV** uses **lualatex** — pdflatex fails on modern MiKTeX with fontawesome5 font-expansion errors. lualatex handles the same sources cleanly.
- **Stock cover letter** uses **xelatex** — cover.cls requires fontspec.
- **Custom template active:** run its declared `<CV_COMPILE>`/`<COVER_COMPILE>` command instead, substituting the actual filename for `<file>`. Never fall back to lualatex/xelatex when a custom template's compile command is a different toolchain (e.g. `typst compile`) — that command is what the manifest actually verified in `/add-template` Step 4.

If either compile fails, fix the error and re-compile until clean. A missing `.sty`/`.cls` error: follow **Missing LaTeX packages** in `05-cv-templates.md`.

### 5b. Inspect layout

**Measure first, then look.** A visual read catches gross breakage but cannot tell you that a page is 40% empty, and the failure below survives both a clean compile and a correct page count:

> **Windows:** run these tools as `python`, not `python3`.

```bash
python3 tools/verify_pdf.py cv/main_<company>_<role>.pdf --pages 2
python3 tools/verify_pdf.py cover_letters/cover_<company>_<role>.pdf --pages 1
python3 tools/verify_layout.py cv/main_<company>_<role>.pdf
python3 tools/verify_layout.py cover_letters/cover_<company>_<role>.pdf
```

The two `--pages` lines are the page-count check: exactly 2 pages for the CV and exactly 1 for the cover letter (the hard limits in `05-cv-templates.md` and `06-cover-letter-templates.md`), exit 1 otherwise. With a custom template active, substitute its declared **Page limit** from the `ACTIVE-TEMPLATE` block.

The layout script reports, per page, where the text starts and stops, bottom whitespace as a share of page height, and the largest vertical gap between lines. It exits 1 on: a hole over 100pt (~7 blank lines), a non-final page ending more than 25% early, body text colliding with the page-number footer, a final page more than 35% empty, and an entry header or section heading stranded at a page break.

The hole check is the one a visual read misses. A moderncv `\cventry` renders as a `tabular`, so it is an **unbreakable block**: when it does not fit in the space left, the whole entry jumps to the next page and leaves a hole behind, while the document still compiles and still reports the right page count. Fix it by shortening the entry that follows the hole, not by stretching the page.

If Poppler is missing, or no `pdftotext` on PATH supports `-bbox` (Git for Windows ships an xpdf build without it), the script exits 2 with `skipped:` - note the degraded mode in the Step 6 report and rely on the visual inspection alone. Exit 2 is never a layout verdict.

Then read both PDFs via `read_file` and verify:

**CV (`cv/main_<company>_<role>.pdf`):**
- [ ] Exactly 2 pages (not 1, not 3)
- [ ] No orphaned `\cventry` titles — a job/education title line must never sit alone at the bottom of page 1 with its bullets on page 2.
- [ ] Section headings are not isolated at the top of page 2 with only 1-2 lines below
- [ ] No awkward whitespace gaps

**Cover letter (`cover_letters/cover_<company>_<role>.pdf`):**
- [ ] Exactly 1 page
- [ ] Signature block visible, not cut off or pushed to a second page
- [ ] Bullet list font matches surrounding body text (both should be Raleway-Medium)

### 5c. Iterate until clean

If the layout has problems, edit the source files (`<CV_EXT>`/`<COVER_EXT>`) and recompile. Common fixes below are **LaTeX-specific** (stock templates, or a custom LaTeX template) — see `05-cv-templates.md` and `06-cover-letter-templates.md` for full details, and consult the active template's own manifest ("Known pitfalls") for a non-LaTeX toolchain:

- **Orphaned CV entry title:** `\usepackage{needspace}` in preamble, then `\needspace{5\baselineskip}` immediately before the problematic `\cventry`
- **CV spills to page 3 with only a trailing section:** `\enlargethispage{2-3\baselineskip}` before a late section
- **Substantial content on page 3:** cut content using **relevance-weighted cutting** (see `05-cv-templates.md` → "Relevance-weighted cutting"). Score each candidate line by (a) relevance to THIS posting's keywords and responsibilities, (b) uniqueness (is it duplicated elsewhere?), (c) narrative load (does the cover letter depend on it?). Cut the lowest-total-score line first, regardless of section. Do NOT mechanically apply a static section-based priority order.
- **Cover letter itemize breaks compile or uses wrong font:** close `\lettercontent{}` before the list, wrap the list in `{\raggedright\fontspec[Path = OpenFonts/fonts/raleway/, BoldFont = Raleway-Bold]{Raleway-Medium}\fontsize{11pt}{13pt}\selectfont \begin{itemize}...\end{itemize}\par}`
- **Cover letter spills to 2 pages:** trim using the same relevance-weighted logic. First cut: sentences that restate what a bullet already said. Second cut: a bullet that does not hit posting keywords. Last resort: a bullet that does hit posting keywords. Never reduce geometry or line spacing.

Do not proceed to Step 6 until both PDFs pass inspection.

### 5d. ATS & keyword verification (CV)

An ATS parser reads the PDF's embedded **text layer**, not the rendered page. Extract with `python3 tools/verify_pdf.py` (tries **pypdf** first — BSD, `pip install pypdf` — then Poppler `pdftotext`). If both are missing, print a one-line warning that the mechanical parse check is skipped, do the keyword-coverage check against your visual `read_file` of the PDF instead, and note the degraded mode in the Step 6 report.

**1. Extract the text layer:**

```bash
python3 tools/verify_pdf.py cv/main_<company>_<role>.pdf --ascii-dates --dump-text cv/main_<company>_<role>.txt
```

`--ascii-dates` is the date-range check from `05-cv-templates.md` ("Date fields must be ASCII ranges"): it exits 1 if the raw text layer has a year joined to a Unicode dash. Fix a hit in the `<CV_EXT>` date argument (a single ASCII hyphen), then re-run 5a-5c and re-extract. Record the printed `extractor: pypdf` or `extractor: pdftotext` line in the Step 6 report, then read the `.txt` file. If `verify_pdf.py` is unavailable, fallback: `cd cv && pdftotext -layout -enc UTF-8 main_<company>_<role>.pdf main_<company>_<role>.txt`.

**2. Parseability checks** on the extracted text:
- [ ] **Text extracted at all**, with no garbage runs: no `(cid:NNN)` markers, no `` replacement characters, no missing visible text
- [ ] **Email, phone, and the LinkedIn and GitHub URLs where the CV lists them, survive as literal text**
- [ ] **Reading order matches the visual order**
- [ ] **Dates recognizable and ASCII-joined** — each role and degree has its years present in the extraction with a start *and* an end, and `--ascii-dates` above exited 0

Failures here are template-level problems: fix them in `<CV_EXT>`, then re-run 5a–5c and re-extract.

**3. Keyword coverage.** Reuse the required/preferred keyword list from Step 1. Match each keyword against the extracted text, **in the posting's language** (when posting language differs from CV language, a concept covered in the CV's own language counts as synonym-only). Report a table:

| Keyword | Priority | Status | Note |
|---|---|---|---|
| ... | required/preferred | covered / synonym-only / missing (have it) / missing (gap) | where it appears, or why absent |

- **covered** — term appears verbatim or trivial inflection.
- **synonym-only** — concept present under another term; prefer the posting's exact hard keyword where truthfully applicable (never voice words).
- **missing (have it)** — profile supports this skill: add naturally, preferring experience bullets, then re-run 5a–5c.
- **missing (gap)** — genuine gap: leave it missing. **Never stuff keywords.**

**4. Clean up:** delete the extracted `.txt` file.

### 5e. Clean up build artifacts

After the final clean compile (and after 5b-5d have passed), delete the intermediate files the compile command left behind. Keep the source (`<CV_EXT>`/`<COVER_EXT>`), the `.pdf`, and every template asset (`cover.cls`, `OpenFonts/`, a custom template's files).

- **Stock or custom LaTeX toolchain:** remove `.aux`, `.log`, `.out`, `.fls`, `.fdb_latexmk`, `.synctex.gz` for `cv/main_<company>_<role>.*` and `cover_letters/cover_<company>_<role>.*` (using `Remove-Item` in PowerShell on Windows or `rm -f` on POSIX).
- **Custom template whose compile command redirects to `build/`:** also remove `cv/build` and `cover_letters/build`.
- **Zero-artifact toolchain (e.g. `typst compile`):** nothing to delete.

---

## Step 6: Present Final Output

Run the full verification checklist from `AGENTS.md` now — this is the **only** verification pass in the workflow. Re-read both files once here to verify final state on disk matches your mental model after the Step 4 and Step 5 edits.

### Verification Checklist
Report pass/fail for each item in the `AGENTS.md` verification checklist (factual accuracy, targeting, consistency, quality).

### Key Tailoring Decisions
Summarize 3-5 key decisions made to tailor the application:
- What was emphasized and why
- What company-specific angles were incorporated
- What the reviewer suggested that was most impactful
- Any gaps that were acknowledged or reframed

### Echo Traps
Show the flag table from `10-echo-traps.md` with each original, its rewrite, and any "your call" items. Ask whether to rewrite any "your call" item or revert any rewrite. Check each new rewrite against `10-echo-traps.md`, then re-run Step 5 on the changed document. When there were no hits, say so in one line.

### Files Created
List the files written:
- `cv/main_<company>_<role><CV_EXT>`
- `cover_letters/cover_<company>_<role><COVER_EXT>`

Tell the user: `"Both files are ready for your review. Open them to check the final output before compiling."`

### Step 6b: Record the Application

Do this before the optional offer below, and before ending the turn for any other reason.

1. Read `job_search_tracker.csv`. If it does not exist, create it with the standard header (identical to `/outcome` Step 1.1):
   ```
   date,company,sector,role,role_type,channel,status,contact_person,fit_rating,notes,cv_file,cover_letter_file,source,deadline
   ```
   **If the file exists and its header does not end in `,deadline`, append `,deadline` to the header line only** - no data row is touched (rows written before this migration have no 14th field and are read as an empty deadline).
2. Match existing rows case-insensitively on company and role. **On no match, or when every match holds a final status, append a new row. On a match that is still open, update it.** "Final" and "open" are defined by the **Tracker status vocabulary** in `.agents/skills/outcome/SKILL.md` — legacy space spellings `no response` / `offer declined` count as final.
3. Values for a new row:

   | Column | Value |
   |---|---|
   | `date` | today |
   | `status` | `drafted` |
   | `fit_rating` | overall score from Step 1 as a bare number, 0-100 — never `XX/100` or a verdict word |
   | `cv_file`, `cover_letter_file` | the two paths listed under "Files Created" above |
   | `source` | the posting URL from input, empty when pasted as text |
   | `channel` | `portal` when from a job portal, `online` for company careers page, empty when unknown |
   | `sector`, `role_type`, `contact_person` | from the posting when stated, empty otherwise |
   | `deadline` | application deadline extracted in Step 0, as `YYYY-MM-DD`, empty when none (Never guess one.) |

4. **Updating an open row: never move it backwards.** Refresh `cv_file`, `cover_letter_file`, `fit_rating`, `source` and `deadline` (leave an existing deadline alone when this run extracted none), and append an undated `redrafted` marker to `notes`. Leave `status` alone, and leave `date` alone unless status is still `drafted`, in which case it becomes today.
5. Never restructure the CSV, reorder rows, or touch other rows.
6. **Do not modify `job_scraper/seen_jobs.json`.**
7. **Archive the posting now.** Write the posting text you are holding from Step 0 - the text as `tools/posting_guard.py` cleaned it, verbatim from there and never a summary, never a fresh fetch - to `documents/applications/<company>_<role>/job_posting.md`, creating the folder if absent. Append a `## posting_guard` section holding the verdict line and the finding **counts** only (hidden blocks, instruction-like lines, hidden URLs, invisible characters, mixed-script words); never the excerpts, so content the gate removed is never re-read by `/interview`, `/outcome` or `/setup` later. Derive `<company>_<role>` from the `company` and `role` values this tracker row ends up holding, by the same rule `/outcome` Step 1.4 uses. **If the file already exists, leave it** - re-running `/apply` keeps the older posting that was actually submitted. **If you no longer hold the posting text, write nothing** - say so in the report and never reconstruct it from memory; `/outcome` Step 3.2 archives it later.

Name the tracker row in the "Files Created" report above, and the archived posting - saying explicitly when an existing `job_posting.md` was left in place rather than written.

### Application-Form Fields (Optional Third Artifact)

Check whether the posting or portal asks for free-text fields (`08-application-forms.md`). If so, offer:
> "This posting has free-text application fields I can draft too — [name the specific fields]. Want those drafted?"

**Only on yes**, read `08-application-forms.md`, draft the fields grounded against the same three-source union, check against `10-echo-traps.md`, re-count against word/character limits, and save per that file's "Output format" section. **On no, or when none exist, move on.**

### Next Steps
- **Submitted?** `/outcome <company>` moves the `drafted` row to `applied` and starts the per-application record for `/setup` calibration.
- **Interview scheduled?** `/interview` builds a stage-specific prep pack from this posting and the documents you just created.
