#!/usr/bin/env python3
"""Supply-chain guards for the Antigravity template's riskiest surfaces.

Run from anywhere: python tools/security_guards.py

This repo ships Antigravity skills, subagent briefs, and optional portal CLI
installers. These guards make dangerous changes LOUD, not impossible: a PR that
intentionally needs one of them must update the allowlists in this file in the
same diff, so the change is explicit and reviewable rather than buried.

Checks:
1. .gitignore — the personal-data ignore rules must all still be present,
   and no un-allowlisted negation (!pattern) may re-include them.
2. .agents/**/package.json — no npm/bun lifecycle scripts (preinstall,
   install, postinstall, preprepare, prepare, postprepare, prepack), no
   trustedDependencies, no workspaces, and no bunfig.toml or .npmrc anywhere
   in the repo outside node_modules.
3. Tracked paths — no tracked node_modules, no tracked legacy .claude/ or
   CLAUDE.md files, and .agents must not be a symlink, file, or submodule.
4. Skill frontmatter — core skills under .agents/skills/<name>/SKILL.md must
   not declare `allowed-tools`, `hooks`, or Claude-only frontmatter keys; portal
   skills (*-search) may grant only their own CLI via `allowed-tools`. No
   !`command` dynamic-context lines may appear.
5. Agent definitions — every .agents/agents/*.md must declare `tools:` drawn
   strictly from ALLOWED_AGENT_TOOLS (read-only: read_file, search_web,
   run_command — no write_file, edit_file, or invoke_subagent).

Stdlib only. Exit 0 on success, 1 with a failure list otherwise.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
errors: list[str] = []

# The exact CLI scripts documented across the Antigravity workflows. Kept as a
# reviewed allowlist so tests and PR diffs catch newly introduced helper CLIs.
ALLOWED_PERMISSIONS = {
    "Bash(python salary_lookup.py:*)",
    "Bash(python3 salary_lookup.py:*)",
    "Bash(python tools/rank_state.py:*)",
    "Bash(python3 tools/rank_state.py:*)",
    "Bash(python tools/job_key.py:*)",
    "Bash(python3 tools/job_key.py:*)",
    "Bash(python tools/scrape_state.py:*)",
    "Bash(python3 tools/scrape_state.py:*)",
    "Bash(python tools/verify_pdf.py:*)",
    "Bash(python3 tools/verify_pdf.py:*)",
    "Bash(python tools/verify_layout.py:*)",
    "Bash(python3 tools/verify_layout.py:*)",
    # No bare Bash(pdftotext:*): it writes its output to any path it is given,
    # and tools/verify_pdf.py already wraps it with that path confined.
    # The browser-header retry in 09-web-research.md. fetch_page.py is GET-only
    # with a fixed argv and refuses to write inside the repo, which is why the
    # docs name the script and not `curl`.
    "Bash(python tools/robots_check.py:*)",
    "Bash(python3 tools/robots_check.py:*)",
    "Bash(python tools/fetch_page.py:*)",
    "Bash(python3 tools/fetch_page.py:*)",
    # The posting integrity gate (/apply Step 0, /rank Step 2, /interview Step 1).
    # Reads a file or stdin, writes only to an explicit --out, never fetches.
    "Bash(python tools/posting_guard.py:*)",
    "Bash(python3 tools/posting_guard.py:*)",
    # /html-report. Reads the tracker and archives, writes one .html file;
    # the script refuses any --out that does not end in .html.
    "Bash(python tools/html_report.py:*)",
    "Bash(python3 tools/html_report.py:*)",
}

# Personal-data ignore rules that must never disappear from .gitignore.
REQUIRED_IGNORE_RULES = [
    "salary_data.json",
    # Depth-independent: a skill may resolve `job_scraper/` relative to its own
    # directory if run locally.
    "**/job_scraper/seen_jobs.json",
    "**/job_scraper/seen_jobs.json.bak-*",
    "**/job_scraper/notion_sync.json",
    "**/job_scraper/*.md",
    "*_BehavioralReport.pdf",
    "linkedin_Profile.pdf",
    "cv/main_*.*",
    "!cv/main_example.tex",
    # ATS text extractions (/apply Step 5d) carry the CV's full text.
    "cv/*.txt",
    "cover_letters/cover_*.*",
    # /apply also recognizes the uppercase Cover_* naming variant.
    "cover_letters/Cover_*.*",
    "documents/cv/**",
    "documents/linkedin/**",
    "documents/diplomas/**",
    "documents/references/**",
    "documents/projects/**",
    "documents/applications/**",
    "documents/postings/**",
    # Belt-and-braces, not the primary guard: nothing writes here.
    "documents/interview/**",
    "job_search_tracker.csv",
    "gmail_sync/",
    "reports/",
    "upskill/*.md",
    # Depth-independent twin of the rule above.
    "**/upskill/report-*.md",
    # Fetching service API tokens must never be committed.
    ".env",
    ".env.*",
    # Company research cache (/apply Step 3, /interview Step 2).
    "company_research/*.json",
]

# Negation (re-include) rules the template legitimately ships. .gitignore is
# order-sensitive: a later `!pattern` re-includes a path an earlier rule
# excluded, so a rule can be physically present in REQUIRED_IGNORE_RULES yet
# no longer ignored (e.g. adding `!salary_data.json`). Set membership on the
# required rules cannot see that. Any negation outside this allowlist is a
# failure - add an intentional one here in the same PR, exactly as with
# ALLOWED_PERMISSIONS, so the widening is explicit and reviewable.
ALLOWED_IGNORE_NEGATIONS = {
    "!cover_letters/OpenFonts/fonts/**",
    "!cv/main_example.tex",
    "!cover_letters/cover_example.tex",
    "!documents/**/.gitkeep",
}

# Fork-local extension of the negation allowlist. A fork that adds its own tracked
# directory under a personal-data ignore rule (say, `!leads/.gitkeep`) lists the
# negation here instead of editing this file, so `git merge upstream/master` never
# conflicts on ALLOWED_IGNORE_NEGATIONS. One negation per line, `#` comments and blank
# lines allowed. The file can only EXTEND the negation allowlist: any other
# non-comment line is a failure. Upstream never ships it (see
# check_local_negations_absent_upstream).
LOCAL_NEGATIONS_FILE = ROOT / ".github" / "security-guards-local.txt"
UPSTREAM_REPO = "ai-job-search-dev/ai-job-search"

# Antigravity core skills use only `name` and `description` in YAML
# frontmatter; Claude-only keys must not be introduced in core skills.
FORBIDDEN_SKILL_KEYS = {
    "hooks": "The template ships no hooks (SECURITY.md).",
    "whentouse": "Antigravity uses `description` triggers instead of `when_to_use`.",
    "disablemodelinvocation": "`disable-model-invocation` is a Claude-only frontmatter key.",
    "paths": "`paths` is a Claude-only frontmatter key.",
    "tools": "`tools` is reserved for .agents/agents/*.md definitions, not skills.",
}

# Bun also runs the root package's preprepare and postprepare hooks on install,
# even with no dependencies and no prepare script (verified on Bun 1.3.10/1.4.2).
FORBIDDEN_SCRIPTS = {
    "preinstall", "install", "postinstall", "preprepare", "prepare", "postprepare", "prepack"
}
# Manifest keys that pull code into `bun install` by another door: `workspaces`
# installs sub-packages with their own lifecycle scripts (a workspace
# postinstall ran under Bun 1.3.10, scripts the top-level check never saw), and
# `trustedDependencies` re-enables dependency scripts. A bunfig.toml or .npmrc
# beside the manifest reconfigures the install itself (registry, scopes,
# cache), so every dependency can come from a server the portal's author
# picked; both are refused for the same reason. tools/install_portal_clis.py
# skips all of these. Bun also reads a bunfig.toml from the folder it runs in,
# which for every portal CLI is the repo root, so the guard refuses either file
# anywhere in the repo (check_install_config_files).
FORBIDDEN_MANIFEST_KEYS = {"trustedDependencies", "workspaces"}
INSTALL_CONFIG_FILES = ("bunfig.toml", ".npmrc")

# The tools a shipped .agents/agents/*.md may list. These agents read untrusted
# posting text, so nothing that edits or writes files, and no invoke_subagent.
ALLOWED_AGENT_TOOLS = {"read_file", "search_web", "run_command"}

# An agent's permissionMode applies to everything it does, so only modes that
# still prompt: acceptEdits, auto, dontAsk and bypassPermissions each remove
# the prompts this file's allowlists assume.
ALLOWED_AGENT_PERMISSION_MODES = {"default", "manual", "plan"}

# A skill or command line of the form !`command` runs the command when the
# skill loads and splices its output into the prompt, with no permission check.
DYNAMIC_CONTEXT = re.compile(r"!`[^`\n]+`")


def _key(name: str) -> str:
    """Frontmatter key spelling-insensitive: permissionMode, permission-mode, ..."""
    return name.lower().replace("-", "").replace("_", "")

_FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")


def _frontmatter(text: str):
    """Parse the YAML-ish frontmatter the repo's skills use, stdlib only.

    Returns a dict, or None when the file has no frontmatter. Handles
    `key: value`, folded/literal scalars (`key: >` / `key: |` followed by
    indented lines), and `key:` followed by `- item` lines. Indented lines
    never start a key, so a folded description mentioning "Bash" cannot be
    mistaken for a grant. Anything fancier than that is not used here, and
    an unrecognised shape surfaces as a missing key rather than a crash.
    """
    text = text.lstrip("﻿")  # a BOM from a Windows editor is not content
    if not text.startswith("---"):
        return None
    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return None
    data: dict = {}
    key = None
    for raw in lines[1:end]:
        if raw[:1] in (" ", "\t"):
            if key is None:
                continue
            stripped = raw.strip()
            if stripped.startswith("- "):
                if not isinstance(data[key], list):
                    data[key] = []
                data[key].append(stripped[2:].strip())
            elif isinstance(data[key], str):
                data[key] = (data[key] + " " + stripped).strip()
            continue
        match = _FRONTMATTER_KEY.match(raw)
        if not match:
            key = None
            continue
        key, value = match.group(1), match.group(2).strip()
        data[key] = "" if value in (">", "|", ">-", "|-") else value
    return data


def _tool_entries(value) -> list:
    """Split an `allowed-tools` value into entries (string or list form)."""
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not isinstance(value, str):
        return []
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):  # YAML flow list
        value = value[1:-1]
    entries, depth, current = [], 0, []
    for char in value:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        if char == "," and depth == 0:
            entries.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    entries.append("".join(current).strip())
    return [entry for entry in entries if entry]


def _own_cli_grant(path: Path) -> set:
    """The two spellings of 'this portal skill may run its own CLI'."""
    try:
        rel = path.relative_to(ROOT).as_posix()
    except ValueError:
        return set()
    parts = rel.split("/")
    if (
        len(parts) == 4
        and parts[:2] == [".agents", "skills"]
        and parts[2].endswith("-search")
        and parts[3] == "SKILL.md"
    ):
        cli = f"bun run .agents/skills/{parts[2]}/cli/src/cli.ts"
        return {f"Bash({cli} *)", f"Bash({cli}:*)"}
    return set()


def check_skill_tool_grants() -> None:
    skills = sorted(ROOT.glob(".agents/skills/*/SKILL.md"))
    for path in skills:
        rel = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: unreadable (must be UTF-8): {exc}")
            continue
        for match in DYNAMIC_CONTEXT.finditer(text):
            errors.append(
                f"{rel}: dynamic-context line {match.group(0)!r}. A !`command` "
                "must not appear in a skill file. Move it into a step the model runs."
            )
        data = _frontmatter(text)
        if data is None:
            errors.append(f"{rel}: missing or unterminated frontmatter (expected --- ... ---)")
            continue
        keyed = {_key(k): k for k in data}
        for norm_key, why in FORBIDDEN_SKILL_KEYS.items():
            if norm_key in keyed:
                errors.append(f"{rel}: frontmatter `{keyed[norm_key]}`. {why}")
        # Core Antigravity skills must not carry allowed-tools; a portal skill
        # (*-search) may grant only its own CLI for cross-client compatibility.
        own_cli = _own_cli_grant(path)
        entries = _tool_entries(data.get("allowed-tools", ""))
        if not own_cli:
            if "allowedtools" in keyed or entries:
                errors.append(
                    f"{rel}: core skill must not declare `allowed-tools` ({entries or keyed.get('allowedtools')!r}); "
                    "only *-search portal skills may grant their own CLI."
                )
            continue
        for entry in entries:
            if entry in own_cli:
                continue
            if "*" in entry and not (
                entry.endswith((" *)", ":*)")) and "*" not in entry[:-2]
            ):
                errors.append(
                    f"{rel}: allowed-tools entry uses a wildcard inside the pattern: "
                    f"{entry!r}. Name the exact command instead."
                )
                continue
            errors.append(
                f"{rel}: allowed-tools entry not in the reviewed allowlist: {entry!r}. "
                "A portal skill may grant only its own .agents/skills/<name>/cli/src/cli.ts."
            )


def _gitignore_lines(path: Path) -> list[str]:
    """The patterns in a .gitignore, read the way git reads them.

    git skips a leading UTF-8 BOM, splits on ``\\n`` only, drops one trailing
    ``\\r`` and then only unescaped trailing spaces (not tabs or other
    whitespace); leading whitespace is part of the pattern. The guard used to
    strip both ends, so ` salary_data.json` satisfied the required-rule check
    while git had stopped ignoring the file (it now matched only a name
    beginning with a space).
    """
    return [
        re.sub(r"(?<!\\)((?:\\\\)*) +$", r"\1", line.removesuffix("\r"))
        for line in path.read_bytes().decode("utf-8-sig").split("\n")
    ]


def _other_gitignores():
    """Every .gitignore below the root, skipping .git and installed dependencies."""
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in (".git", "node_modules"))
        if ".gitignore" in filenames and Path(dirpath) != ROOT:
            yield Path(dirpath) / ".gitignore"


def _normalized_pattern(pattern: str) -> str:
    """A .gitignore pattern with the spellings git treats as the same rule folded.

    A leading ``/`` only anchors the pattern to the .gitignore's directory, and the
    root ``.gitignore`` is that directory, so ``/salary_data.json`` and
    ``salary_data.json`` are the same rule for a file at the repo root.
    """
    pattern = pattern.strip()
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return pattern.lstrip("/")


_REQUIRED_IGNORE_PATTERNS = {
    _normalized_pattern(rule) for rule in REQUIRED_IGNORE_RULES if not rule.startswith("!")
}


def load_local_negations() -> set[str]:
    """Negations a fork lists in .github/security-guards-local.txt (empty if absent)."""
    if not LOCAL_NEGATIONS_FILE.is_file():
        return set()
    # utf-8-sig: Windows editors prepend a BOM, which would otherwise ride along
    # on the first negation and make it "not a negation". A file that is not
    # UTF-8 at all (PowerShell 5.1's `>` and Out-File write UTF-16) is reported
    # like any other unreadable guarded file, never as a traceback.
    try:
        raw = LOCAL_NEGATIONS_FILE.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f".github/security-guards-local.txt: unreadable (must be UTF-8): {exc}")
        return set()
    extra: set[str] = set()
    for number, line in enumerate(raw, start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.startswith("!"):
            errors.append(
                f".github/security-guards-local.txt:{number}: {line!r} is not a negation. "
                "The file may only list `!pattern` lines that extend the .gitignore "
                "negation allowlist."
            )
            continue
        if _normalized_pattern(line[1:]) in _REQUIRED_IGNORE_PATTERNS:
            errors.append(
                f".github/security-guards-local.txt:{number}: {line!r} negates a required "
                "personal-data ignore rule (REQUIRED_IGNORE_RULES). A fork may re-include "
                "its own tracked paths, never the rule that keeps personal data out of git."
            )
            continue
        problem = _local_negation_problem(line[1:])
        if problem is None:
            extra.add(line)
            continue
        kind, examples = problem
        if kind == "named":
            path, rule = examples[0]
            errors.append(
                f".github/security-guards-local.txt:{number}: {line!r} re-includes {path!r}, "
                f"which the required personal-data rule {rule!r} covers by its own shape. A "
                "fork may re-include its own files inside an ignored personal-data folder "
                "(`!documents/applications/notes.md`), never a file or folder a required "
                "rule itself names."
            )
        elif kind == "syntax":
            errors.append(
                f".github/security-guards-local.txt:{number}: {line!r} uses a backslash, a "
                "[class] or `***`, which this check does not read (git's matcher reads them "
                "in ways that are easy to get wrong). List each of your own files by its "
                "path from the repo root instead (`!/leads/.gitkeep`)."
            )
        elif kind == "complex":
            shown = repr(line) if len(line) <= 60 else repr(line[:60]) + "..."
            errors.append(
                f".github/security-guards-local.txt:{number}: {shown} is too long or "
                "has too many `**` segments to compare with the required personal-data rules. "
                "List each of your own files by its path from the repo root instead "
                "(`!/leads/.gitkeep`)."
            )
        else:
            listed = ", ".join(f"{path!r} ({rule!r})" for path, rule in examples)
            errors.append(
                f".github/security-guards-local.txt:{number}: {line!r} can re-include files "
                f"that required personal-data rules ignore, for example {listed}. "
                "List each of your own files by its path from the repo root instead "
                "(`!/leads/.gitkeep`)."
            )
    return extra


def _local_negation_problem(pattern: str) -> tuple[str, list[tuple[str, str]]] | None:
    """Why a fork-local negation may not be allowed: (kind, [(path, rule), ...]), or None.

    Text comparison cannot see `!**/job_search_tracker.csv`, `!*.png` or `!*` as
    re-including what a required rule ignores, so the patterns are compared as
    patterns:
    - "syntax": a backslash, a [class] or a run of three or more stars. git's
      matcher reads each in ways that are easy to get wrong (an escaped `/` is a
      separator, `[!]]` and `[[:alpha:]]` are classes, `***` is `**`), and no fork
      needs one to name its own files, so the line is refused unread;
    - "complex": too long, or too many `**` segments (each `/**/` doubles the
      comparison); refused unread for the same reason;
    - "pattern": a wildcard (`*`, `**`, `?`), or no slash (so it matches at any
      depth), and some path matches both it and a required rule; up to three
      (example, rule) pairs;
    - "named": a path from the repo root with no wildcard names one file or
      folder, which is what this file is for, and is allowed inside a folder a
      required rule ignores recursively (`documents/applications/notes.md`), but
      not when a required rule covers that path by its own shape: a CV, the real
      seen_jobs.json, a folder a rule ignores as a whole; one (path, rule) pair.
    Matching folds case, as Windows and macOS checkouts do.
    """
    while pattern.startswith("./"):
        pattern = "/" + pattern[2:]
    if _BACKSLASH in pattern or "[" in pattern or "***" in pattern:
        return ("syntax", [])
    if (
        len(pattern) > _MAX_NEGATION_LENGTH
        or pattern.split("/").count("**") > _MAX_DOUBLE_STAR_SEGMENTS
    ):
        return ("complex", [])
    if _is_literal_path(pattern):
        path = pattern.strip("/")
        here = _literal_tokens(path)
        below = _literal_tokens(path + "/" + _PROBE_NAME)
        for rule, variants in _REQUIRED_PATTERN_VARIANTS:
            if any(_overlap(here, v) is not None for v in variants) and not any(
                _overlap(below, v) is not None for v in variants
            ):
                return ("named", [(path, rule)])
        return None
    mine = _pattern_variants(pattern)
    hits: list[tuple[str, str]] = []
    for rule, variants in _REQUIRED_PATTERN_VARIANTS:
        example = next(
            (e for m in mine for r in variants if (e := _overlap(m, r)) is not None), None
        )
        if example is not None:
            hits.append((example, rule))
            if len(hits) == 3:
                break
    return ("pattern", hits) if hits else None


# A .gitignore pattern as token sequences, for the syntax the check reads:
# literals, `?`, `*` and `**`. A token is ("c", negated, chars, preferred) for one
# character - a literal or `?`; `/` only ever matches a literal slash - or
# ("*", charset) for a run of characters: `*` stops at `/`, `**` does not.
_BACKSLASH = chr(92)
_PROBE_NAME = "securityguardsprobe"
_MAX_NEGATION_LENGTH = 200
_MAX_DOUBLE_STAR_SEGMENTS = 3
_SLASH = ("c", False, frozenset("/"), "/")
_NOT_SLASH = ("c", True, frozenset("/"), None)
_ANYTHING = ("c", True, frozenset(), None)
_STAR = ("*", _NOT_SLASH)
_DOUBLE_STAR = ("*", _ANYTHING)


def _is_literal_path(pattern: str) -> bool:
    """No wildcard, and a slash before the end, so git anchors it."""
    return not any(ch in pattern for ch in "*?[") and "/" in pattern.rstrip("/")


def _char(ch: str) -> tuple:
    return ("c", False, frozenset({ch.lower(), ch.upper()}) - {"/"}, ch)


def _literal_tokens(path: str) -> tuple:
    return tuple(_SLASH if ch == "/" else _char(ch) for ch in path)


def _segment_tokens(segment: str) -> list:
    tokens: list = []
    i = 0
    while i < len(segment):
        ch = segment[i]
        if ch == "*":
            run = i
            while i < len(segment) and segment[i] == "*":
                i += 1
            # `**` inside a segment ("documents**") is documented as a plain `*`,
            # as git 2.56 treats it, yet git 2.40 lets it cross `/`; a fork may
            # run either, and the wider reading can only refuse more.
            tokens.append(_DOUBLE_STAR if i - run > 1 else _STAR)
            continue
        tokens.append(_NOT_SLASH if ch == "?" else _char(ch))
        i += 1
    return tokens


def _pattern_variants(pattern: str) -> list[tuple]:
    """The token sequences one .gitignore pattern matches paths with.

    `**` as a whole segment follows git: a leading `**/` is any folder or none, a
    middle `/**/` is zero or more folders, a trailing `/**` is everything inside. A
    pattern with no slash before its end matches at any depth. A trailing `/`
    (folders only) is treated as matching files too, which can only refuse more.
    """
    body = pattern.rstrip("/")
    anchored = "/" in body
    segments = body.lstrip("/").split("/")
    variants: list[list] = [[]]
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            options = [[_DOUBLE_STAR]] if last else [[], [_DOUBLE_STAR, _SLASH]]
        else:
            options = [_segment_tokens(segment) + ([] if last else [_SLASH])]
        variants = [v + o for v in variants for o in options]
    if not anchored:
        variants += [[_DOUBLE_STAR, _SLASH] + v for v in variants]
    return [tuple(v) for v in variants]


def _meet(token: tuple, preferred_from: tuple) -> str | None:
    """A character both single-character tokens match, preferring the second's own."""
    _, neg_a, set_a, pref_a = token
    _, neg_b, set_b, pref_b = preferred_from

    def ok(ch: str) -> bool:
        return (ch in set_a) != neg_a and (ch in set_b) != neg_b

    for ch in (pref_b, pref_a):
        if ch is not None and ok(ch):
            return ch
    if not neg_a:
        candidates = sorted(set_a, key=lambda c: (c != c.lower(), c))
    elif not neg_b:
        candidates = sorted(set_b, key=lambda c: (c != c.lower(), c))
    else:
        # Both are `?` or a star's run: anything but `/` (and `/` itself for `**`).
        candidates = sorted(set(_PROBE_NAME))
    return next((ch for ch in candidates if ok(ch)), None)


def _overlap(a: tuple, b: tuple) -> str | None:
    """A path both token sequences match, or None if there is none.

    The usual two-pointer search over wildcard patterns: a run token may match
    nothing, or take one character the other side also matches and stay. When both
    sides are runs, one may end first or both take a character together. The path is
    a real one: no empty folder name, no leading or trailing slash, so a `*` that
    stands for a whole folder name matches at least one character.
    """
    seen: dict[tuple[int, int, bool], str | None] = {}

    def step(ch: str | None, after_slash: bool, i: int, j: int) -> str | None:
        if ch is None or (ch == "/" and after_slash):
            return None
        rest = go(i, j, ch == "/")
        return None if rest is None else ch + rest

    def go(i: int, j: int, after_slash: bool) -> str | None:
        key = (i, j, after_slash)
        if key in seen:
            return seen[key]
        seen[key] = None
        ta = a[i] if i < len(a) else None
        tb = b[j] if j < len(b) else None
        result: str | None = None
        if ta is None and tb is None:
            result = None if after_slash else ""
        elif ta is not None and ta[0] == "*":
            result = go(i + 1, j, after_slash)
            if result is None and tb is not None:
                if tb[0] == "*":
                    result = go(i, j + 1, after_slash)
                    if result is None:
                        result = step(_meet(ta[1], tb[1]), after_slash, i, j)
                else:
                    result = step(_meet(ta[1], tb), after_slash, i, j + 1)
        elif tb is not None and tb[0] == "*":
            result = go(i, j + 1, after_slash)
            if result is None and ta is not None:
                result = step(_meet(tb[1], ta), after_slash, i + 1, j)
        elif ta is not None and tb is not None:
            result = step(_meet(ta, tb), after_slash, i + 1, j + 1)
        seen[key] = result
        return result

    return go(0, 0, True)


_REQUIRED_PATTERN_VARIANTS = [
    (rule, _pattern_variants(rule)) for rule in REQUIRED_IGNORE_RULES if not rule.startswith("!")
]


def check_local_negations_absent_upstream() -> None:
    """The local-negations file must never exist on the upstream template itself."""
    if os.environ.get("GITHUB_REPOSITORY") == UPSTREAM_REPO and LOCAL_NEGATIONS_FILE.exists():
        errors.append(
            ".github/security-guards-local.txt must not exist on the upstream template: "
            "it is a fork-only extension point. Remove it from this PR."
        )


def check_gitignore() -> None:
    path = ROOT / ".gitignore"
    if path.is_symlink():
        errors.append(
            ".gitignore is a symlink: git refuses to read an in-tree .gitignore that is a "
            "symlink, so none of its rules apply and personal data is no longer ignored. "
            "Commit it as a regular file."
        )
        return
    try:
        lines = _gitignore_lines(path)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f".gitignore: unreadable (must be UTF-8): {exc}")
        return
    rules = set(lines)
    for rule in REQUIRED_IGNORE_RULES:
        if rule not in rules:
            errors.append(
                f".gitignore: required personal-data rule missing: {rule!r}. "
                "These rules keep fork users from committing personal data. If the rule moved "
                "or was renamed intentionally, update REQUIRED_IGNORE_RULES in "
                "tools/security_guards.py in the same PR."
            )
    check_local_negations_absent_upstream()
    allowed_negations = ALLOWED_IGNORE_NEGATIONS | load_local_negations()
    for line in lines:
        if line.startswith("!") and line not in allowed_negations:
            errors.append(
                f".gitignore: negation rule not in the reviewed allowlist: {line!r}. "
                "A negation re-includes a path an earlier rule excluded and can silently "
                "re-expose personal data (a required ignore rule stays present but stops "
                "taking effect). If this negation is intentional, add it to "
                "ALLOWED_IGNORE_NEGATIONS in tools/security_guards.py in the same PR "
                "(on a fork, list it in .github/security-guards-local.txt instead)."
            )


def check_subdirectory_gitignores() -> None:
    # A .gitignore in a subdirectory outranks the root file for paths under it,
    # so a negation there re-includes personal data the root rules excluded.
    # The allowlist above is written for the root file (a pattern is relative
    # to its own file), so an intentional negation in a subdirectory is listed
    # as "<dir>/.gitignore:!pattern". None is shipped.
    for sub in _other_gitignores():
        rel = sub.relative_to(ROOT).as_posix()
        if sub.is_symlink():
            errors.append(
                f"{rel} is a symlink: git 2.32 and later do not read an in-tree .gitignore "
                "that is a symlink and older git does, so its rules depend on the git version. "
                "Commit it as a regular file."
            )
            continue
        try:
            sub_lines = _gitignore_lines(sub)
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: unreadable (must be UTF-8): {exc}")
            continue
        for line in sub_lines:
            if line.startswith("!") and f"{rel}:{line}" not in ALLOWED_IGNORE_NEGATIONS:
                errors.append(
                    f"{rel}: negation rule not in the reviewed allowlist: {line!r}. "
                    "A subdirectory .gitignore takes precedence over the root file, so this "
                    "re-includes paths the root rules exclude. If it is intentional, add "
                    f"{rel + ':' + line!r} to ALLOWED_IGNORE_NEGATIONS in "
                    "tools/security_guards.py in the same PR."
                )


def check_package_manifests() -> None:
    manifests = [
        p for p in ROOT.glob(".agents/**/package.json") if "node_modules" not in p.parts
    ]
    for manifest in manifests:
        relpath = manifest.relative_to(ROOT)
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{relpath}: unreadable or invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{relpath}: top-level JSON value must be an object")
            continue
        scripts = data.get("scripts", {})
        if not isinstance(scripts, dict):
            errors.append(f"{relpath}: scripts must be an object")
            continue
        bad = FORBIDDEN_SCRIPTS & set(scripts)
        if bad:
            errors.append(
                f"{relpath}: lifecycle script(s) {sorted(bad)} are forbidden - they execute "
                "arbitrary code during `bun install` on every fork user's machine."
            )
        if "trustedDependencies" in data:
            errors.append(
                f"{relpath}: trustedDependencies is forbidden - it re-enables dependency "
                "lifecycle scripts that bun blocks by default."
            )
        if "workspaces" in data:
            errors.append(
                f"{relpath}: workspaces is forbidden - each workspace package brings its own "
                "lifecycle scripts, which this check never reads, into `bun install`."
            )


def check_install_config_files() -> None:
    """No bunfig.toml or .npmrc anywhere in the repo, outside node_modules.

    Bun reads both from the folder it runs in, with no path on the command
    line. Every portal CLI runs from the repo root (`bun run
    .agents/skills/<name>/cli/src/cli.ts`), so a root bunfig.toml with
    `preload` runs its script before any portal, under the portal's own grant
    (GHSA-hf4m). One beside a portal manifest reconfigures `bun install`
    (registry, scopes, trusted packages) for every fork user (GHSA-wq7j). The
    template ships neither, so any copy fails, tracked or not. Names compare
    case-insensitively: a Windows or macOS checkout opens BUNFIG.TOML as
    bunfig.toml.
    """
    wanted = {name.casefold() for name in INSTALL_CONFIG_FILES}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d.casefold() not in (".git", "node_modules")]
        for name in filenames:
            if name.casefold() in wanted:
                rel = (Path(dirpath) / name).relative_to(ROOT).as_posix()
                errors.append(
                    f"{rel}: a {name} in the repo is forbidden - Bun reads it by itself from the "
                    "folder it runs in, so at the repo root its `preload` runs code before every "
                    "portal CLI, and beside a portal manifest it reconfigures `bun install` "
                    "(registry, scopes) for every fork user."
                )


def _win_spelling(rel: str) -> str:
    return "/".join(part.rstrip(". ") for part in rel.split("/"))


def check_tracked_paths() -> None:
    """Fail on any tracked path with a ``node_modules`` component, any present
    or committed ``.claude``/``CLAUDE.md`` path, or an ``.agents`` root that is
    a symlink, file, or submodule rather than a real directory.
    """
    for legacy in (".claude", "CLAUDE.md"):
        if (ROOT / legacy).exists():
            errors.append(
                f"present legacy Claude path {legacy!a}: this Antigravity repository "
                "must not contain .claude/ or CLAUDE.md files."
            )
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False
        )
        del_proc = subprocess.run(
            ["git", "ls-files", "--deleted", "-z"], cwd=ROOT, capture_output=True, check=False
        )
    except OSError:
        return
    if proc.returncode != 0:
        return
    deleted = (
        set(del_proc.stdout.decode("utf-8", errors="replace").split("\x00"))
        if del_proc.returncode == 0
        else set()
    )
    for rel in proc.stdout.decode("utf-8", errors="replace").split("\x00"):
        if not rel:
            continue
        folded = _win_spelling(rel).casefold()
        first_part = _win_spelling(rel.split("/")[0]).casefold()
        if (first_part == ".claude" or folded == "claude.md") and rel not in deleted:
            errors.append(
                f"tracked legacy Claude path {rel!a}: this Antigravity repository "
                "must not contain .claude/ or CLAUDE.md files."
            )
        if folded == ".agents":
            errors.append(
                f"tracked {rel!a} is a symlink, file or submodule, not a directory: "
                "commit .agents as a real directory."
            )
        if "node_modules" in rel.split("/"):
            errors.append(
                f"tracked path inside node_modules: {rel!a}. Installed dependencies "
                "(or a symlink standing in for them) must never be committed: run "
                "`git rm --cached` on it; .gitignore's `node_modules` rule keeps it out."
            )


def check_agent_tool_grants() -> None:
    agents_dir = ROOT / ".agents" / "agents"
    if not agents_dir.is_dir():
        return
    for path in sorted(agents_dir.rglob("*.md")):
        rel = path.relative_to(ROOT).as_posix()
        try:
            data = _frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: unreadable (must be UTF-8): {exc}")
            continue
        if data is None:
            errors.append(f"{rel}: missing or unterminated frontmatter (expected --- ... ---)")
            continue
        keyed = {_key(k): v for k, v in data.items()}
        mode = keyed.get("permissionmode")
        if mode is not None and str(mode).strip().strip("'\"") not in ALLOWED_AGENT_PERMISSION_MODES:
            errors.append(
                f"{rel}: permissionMode {mode!r} removes prompts; use one of "
                f"{sorted(ALLOWED_AGENT_PERMISSION_MODES)} or omit the key."
            )
        for key, why in (
            ("hooks", "runs its command with no prompt whenever its event fires inside the agent"),
            ("mcpservers", "connects a server whose tools no allowlist here has reviewed"),
        ):
            if key in keyed:
                errors.append(f"{rel}: frontmatter `{key}`: an agent-scoped entry {why}.")
        if "tools" not in data or not _tool_entries(data.get("tools")):
            errors.append(
                f"{rel}: no `tools:` key - shipped agents read untrusted posting text; declare "
                f"an explicit list drawn from {sorted(ALLOWED_AGENT_TOOLS)}."
            )
            continue
        for entry in _tool_entries(data.get("tools")):
            if entry in ALLOWED_AGENT_TOOLS:
                continue
            if "(" in entry:
                errors.append(
                    f"{rel}: tools entry {entry!r} looks scoped but is not - list the bare tool name."
                )
                continue
            errors.append(
                f"{rel}: tools entry not in the reviewed allowlist: {entry!r}. Shipped agent "
                "definitions read untrusted posting text, so they may not edit or write "
                "files or spawn further agents. If the grant is intentional, add it to "
                "ALLOWED_AGENT_TOOLS in tools/security_guards.py in the same PR."
            )


def main() -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    check_gitignore()
    check_subdirectory_gitignores()
    check_package_manifests()
    check_install_config_files()
    check_tracked_paths()
    check_skill_tool_grants()
    check_agent_tool_grants()
    if errors:
        print(f"security_guards: {len(errors)} failure(s)")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(
        "security_guards: OK (gitignore rules, no symlinked .gitignore, package manifests, "
        "no bunfig.toml/.npmrc, no tracked node_modules or .claude/CLAUDE.md, real .agents dir, "
        "skill/agent tool grants, load-time commands)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
