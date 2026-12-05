---
name: add-template
description: Registers a custom CV or cover letter template (LaTeX, Typst, or other PDF toolchain), test-compiles it, and wires it into /apply. Do not use for drafting applications (/apply) or resetting profile data (/reset).
---

# /add-template - Register a Custom CV or Cover Letter Template

You are helping the user register their own CV or cover letter template with the AI Job Search framework — LaTeX, Typst, or any other toolchain that compiles to PDF from the command line. The framework ships with moderncv (banking style) for CVs and a custom `cover.cls` for cover letters. This skill lets the user swap in their own template: store the template files, capture usage instructions (source extension, compile command, fonts, style rules, page limits), verify the template compiles, and wire it into the `/apply` workflow so every future application uses it.

Follow these steps **in order**.

---

## Step 0: Parse Arguments

- If `--list`: run **List Mode** below and stop.
- If `--use <name>`: run **Switch Mode** below, then continue to **Step 5: Activate** with the resolved template metadata. `--use default` deactivates any custom template and restores the stock guidance (see Step 5).
- If a file path or @-mentioned file is given: treat it as the template source and carry it into Step 1.
- Otherwise: start the registration flow at Step 1.

### List Mode

Scan `templates/**/TEMPLATE.md` to find registered templates. For each, read the manifest and print a table:

```
## Registered Templates

| Name | Type | Source | Toolchain | Fonts | Active |
|------|------|--------|-----------|-------|--------|
| <name> | CV / Cover letter | .tex/.typ/... | lualatex/typst/... | <main font> | yes/no |
```

A template is **active** if `05-cv-templates.md` (CV) or `06-cover-letter-templates.md` (cover letter) under `.agents/skills/job-application-assistant/references/` contains an `ACTIVE-TEMPLATE` managed block naming it. If no custom templates exist, say so and explain that `/add-template` registers one. Stop here.

### Switch Mode

If `--use <name>`:

1. If `<name>` is `default`, skip template resolution and continue to Step 5 with `default` as the activation target.
2. Scan `templates/**/TEMPLATE.md` and find manifests whose parent folder name exactly matches `<name>`.
3. If no manifest matches, stop and say the template is not registered. Suggest `/add-template --list` to see available names.
4. If more than one manifest matches, stop and list the matching manifest paths. Ask the user to rename one of the templates; activation must be unambiguous.
5. Read the matching `TEMPLATE.md` and extract: **Type**, **Source extension**, **Compile command**, **Engine/toolchain**, **Page limit**, and **Fonts**.
6. Derive the template folder from the manifest path and verify `template<source-extension>` exists in the same folder. If missing, stop with an error.
7. Derive `<type>` for Step 5 from the manifest path (`templates/cv/<name>/TEMPLATE.md` -> `cv`, `templates/cover_letters/<name>/TEMPLATE.md` -> `cover_letters`).
8. Continue to Step 5 using the resolved metadata. Do not re-run Steps 1-4.

---

## Step 1: Template Type and Source

Ask the user (skip anything already provided):

1. **Type:** Is this a **CV** template or a **cover letter** template?
2. **Source:** Where is the template? Accept a path or @-mention of a source file (`.tex`, `.typ`, or another compile-to-PDF format), pasted template content, or a directory containing the template and its assets.

Read every provided file. If the template references an include the declared toolchain doesn't ship by default, confirm the user has the file and ask for it if missing.

---

## Step 2: Capture Template Instructions

Interview the user for the metadata that `/apply` needs to use the template correctly. Infer as much as possible from the source first and present inferences for confirmation. Collect:

1. **Name** - short kebab-case identifier (e.g. `awesome-cv`, `classic-serif`). Must not collide with an existing folder in `templates/`.
2. **Source extension** - the main file's extension (`.tex`, `.typ`, ...).
3. **Compile command** - the full command `/apply` and Step 4's test compile will run, using `<file>` (no extension) as the placeholder for the output basename:
   - **`.tex` source**: if the source uses `fontspec` or loads font files by path, it requires `xelatex` or `lualatex`. Render as `rm -f <file>.pdf && mkdir -p build && lualatex -interaction=nonstopmode -output-directory=build <file>.tex && mv build/<file>.pdf ./` (or the appropriate engine; on Windows PowerShell, translate the build cleanup/move to PowerShell equivalents when running locally).
   - **`.typ` source**: default to `typst compile <file>.typ <file>.pdf`.
   - **Anything else**: ask the user for the exact compile command.

   **Build directory rule:** if the toolchain can redirect its intermediate files, the declared command sends them to a `build/` folder beside the source and still leaves the PDF next to the source where `/apply` reads it. If Step 4 fails only because of the redirect, drop the redirect but keep the leading PDF removal, and record why under "Known pitfalls".
4. **Fonts** - bundled font files (copy into `fonts/`) or system/distribution fonts.
5. **Style rules** - color scheme, section order, heading style, spacing, bullet formatting, date format.
6. **Page limit** - hard page count (default: **2 pages** for a CV, **1 page** for a cover letter).
7. **Known pitfalls** (optional).

---

## Step 3: Store the Template

Create `templates/cv/<name>/` or `templates/cover_letters/<name>/` and write:

1. **`template<source-extension>`** — skeleton with all personal data replaced by `[PLACEHOLDER]` tokens (`[YOUR_NAME]`, `[YOUR_EMAIL]`, etc.).
2. **Class/style/package files** — companion files alongside the skeleton.
3. **`fonts/`** — bundled font files with adjusted relative paths.
4. **`TEMPLATE.md`** — the manifest:

```markdown
# Template: <name>

- **Type:** CV | Cover letter
- **Source extension:** .tex | .typ | ...
- **Engine/toolchain:** lualatex | xelatex | pdflatex | typst | <other> (display label only)
- **Page limit:** <N> page(s)
- **Fonts:** <main font> (<bundled in fonts/ | system font - must be installed>)
- **Class/packages:** <documentclass/imports and any non-standard packages, or "standard">

## Compile command

    cd <output dir> && <the full declared command, e.g. rm -f <file>.pdf && mkdir -p build && lualatex -interaction=nonstopmode -output-directory=build <file>.tex && mv build/<file>.pdf ./ or typst compile <file>.typ <file>.pdf>

## Style rules

- <rule 1: colors, section order, heading style, ...>
- <rule 2>

## Known pitfalls

- <pitfall and its fix, or "none recorded">
```

---

## Step 4: Verify the Template Compiles (MANDATORY)

1. Copy `template<source-extension>` to a scratch file in the same folder (`_compile_test.<ext>`) and fill every `[PLACEHOLDER]` with realistic dummy data.
2. With manual user approval, compile using the declared compile command (adapting POSIX chaining/cleanup to PowerShell on Windows when running in `run_command`).
3. If the compile fails: diagnose (missing font, wrong engine, missing LaTeX package per **Missing LaTeX packages** in `.agents/skills/job-application-assistant/references/05-cv-templates.md`) and re-compile until clean.
4. On success, read the PDF via `read_file` to verify layout renders sensibly and matches the declared page limit. Record surprises under "Known pitfalls".
5. Delete the scratch source file, scratch PDF, `build/`, and any `_compile_test.*` byproduct.

Do not proceed to Step 5 until the test compile passes.

---

## Step 5: Activate the Template

Activation wires the template into `/apply` by adding a **managed block** to `.agents/skills/job-application-assistant/references/05-cv-templates.md` (CV) or `06-cover-letter-templates.md` (cover letter) immediately after the H1 title:

```markdown
<!-- BEGIN ACTIVE-TEMPLATE (managed by /add-template - do not edit by hand) -->
> **Active template override: `<name>`**
>
> A custom template is active. Where this block conflicts with the stock guidance below, this block wins. Structural advice below (tailoring, page-budget, cutting rules) still applies.
>
> - **Template skeleton:** `templates/<type>/<name>/template<source-extension>` — use this as the structural reference instead of the stock template
> - **Manifest:** `templates/<type>/<name>/TEMPLATE.md` — read this for style rules and known pitfalls before drafting
> - **Source extension:** `<source-extension>` (not `.tex` unless the template's own toolchain is LaTeX)
> - **Compile command:** `<the full declared command>` (not the command named in the stock guidance below — `/apply`'s compile step must use this instead). Run it from the output directory. If it redirects to `build/`, the log is in `build/`, and `/apply`'s Step 5e cleanup must delete that `build/` folder too
> - **Fonts:** <font summary, including any path note for bundled fonts>
> - **Page limit:** exactly <N> page(s)
> - **Output file:** `cv/main_<company>_<role><source-extension>` / `cover_letters/cover_<company>_<role><source-extension>`; copy any class/package/font files the template needs into the output directory, or reference them by relative path
<!-- END ACTIVE-TEMPLATE -->
```

Rules:
- Exactly **one** managed block per guidance file; replace between `BEGIN`/`END` markers when switching.
- **`--use default`**: remove the managed block entirely.
- Do not modify anything outside the markers.

---

## Step 6: Confirm

Present a summary naming `templates/<type>/<name>/`, the passing test compile command and page limit, and follow-up commands (`/add-template --list`, `/add-template --use <other-name>`, `/add-template --use default`).

---

## Design Principles & Security

- Registration is idempotent; templates stay profile-agnostic (`[PLACEHOLDER]` tokens); Step 4 compile verification is non-negotiable.
- Require manual user approval before running compile commands or deleting scratch build artifacts.
