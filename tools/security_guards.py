#!/usr/bin/env python3
"""Supply-chain guards for the template's riskiest surfaces.

Run from anywhere: python tools/security_guards.py

This repo ships pre-approved Claude Code permissions and CLI code that every
fork user executes. These guards make the dangerous changes LOUD, not
impossible: a PR that intentionally needs one of them must update the
allowlists in this file in the same diff, so the change is explicit and
reviewable rather than buried.

Checks:
1. .claude/settings.json — every permissions.allow entry must be in the exact
   allowlist below. Catches permission widening (e.g. Bash(*), Bash(curl:*)),
   which would auto-approve commands on every fork. The same file's `hooks`
   key is held to an allowlist too: a hook runs automatically when its event
   fires, with no prompt, so it is strictly more dangerous than a pre-approved
   permission. No other top-level key, and no `permissions` key beyond allow,
   ask and deny, may appear: `env`, `apiKeyHelper`, a `statusLine` command or
   `permissions.defaultMode` would run code or switch prompts off behind the
   lists this guard reads. A tracked .claude/settings.local.json, which Claude
   Code applies on top of settings.json, is refused outright, and so is a
   tracked .claude that is not a directory (symlink, file or submodule), and
   a tracked path that can land inside .claude on a Windows or macOS
   checkout under another spelling (.CLAUDE/, the 8.3 name CLAUDE~1/, a
   ~<digit> name inside .claude, a trailing dot or space Windows drops, a
   case variant of agents/, commands/, skills/, settings.json or a skill's
   SKILL.md, or an agent or command whose .md extension is in another case).
2. .gitignore — the personal-data ignore rules must all still be present,
   and no un-allowlisted negation (!pattern) may re-include them. Catches
   weakening that would make future users silently commit their tracker,
   profile exports, or application archives. Lines are read as git reads
   them (BOM skipped, split on newline only, one trailing CR dropped, only
   unescaped trailing spaces trimmed), and every .gitignore in a
   subdirectory, which outranks the root file, is checked for negations. A
   symlinked .gitignore is refused without being read: git 2.32 and later
   do not read it. A .gitignore must be UTF-8.
3. .agents/**/package.json — no npm/bun lifecycle scripts (preinstall,
   install, postinstall, preprepare, prepare, postprepare, prepack), no
   trustedDependencies, no workspaces (nor in a root package.json), and no
   bunfig.toml or .npmrc anywhere in the repo outside node_modules. Catches
   code execution smuggled into `bun install`, a registry swap, and a root
   bunfig.toml whose `preload` would run before every portal CLI. Every
   package in a bun.lock under .agents must be a plain npm registry version,
   and no other lockfile, pnpm-workspace.yaml or symlink may sit there.
   Catches a lockfile that swaps a package for a URL, a git repo or another
   package.
4. Skill and command frontmatter — every `allowed-tools` entry in
   .claude/skills/*/SKILL.md, .agents/skills/*/SKILL.md and
   .claude/commands/**/*.md must be in ALLOWED_SKILL_TOOLS (a portal skill may
   instead grant exactly its own CLI). Claude Code pre-approves these for the
   turn that invokes the skill, with no prompt, regardless of workspace trust,
   so the frontmatter is a second permission allowlist. Catches bare Bash and
   glob grants. The same files may carry no frontmatter `hooks` and no
   !`command` dynamic-context line: both run a command when the skill or
   command loads, before any prompt. A header line outside the plain
   `key: value` and indented-list forms fails, here and in check 5, because
   Claude Code may read a grant in it that this guard does not. The
   settings.json `ask` and `deny` lists
   are also required to keep every rule in REQUIRED_ASK_RULES /
   REQUIRED_DENY_RULES.
5. Agent definitions — every .claude/agents/*.md must declare `tools:` (a
   missing key means every tool) and each entry must be in
   ALLOWED_AGENT_TOOLS, which has no Edit, Write, NotebookEdit or Agent: the
   shipped agents read untrusted postings. `tools:` is tool-name granularity
   (a `Bash(pattern)` entry resolves to plain Bash), so a patterned entry is
   rejected as misleading; settings.json's allow list is what scopes Bash. A
   `permissionMode` must be one that still prompts (ALLOWED_AGENT_PERMISSION_MODES),
   and `hooks` and `mcpServers` are refused.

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

# The exact permission entries the template ships. A PR that adds or changes
# an entry must add it here too - that is the point: the diff shows both.
ALLOWED_PERMISSIONS = {
    "Skill(job-application-assistant)",
    # No portal CLI ships here (they live in ai-job-search-dev/community-portals),
    # and no blanket Bash(bun run:*), which pre-approved `bun run <any file>`.
    # A fork's portal is pre-approved only inside its own skill (_own_cli_grant);
    # for /scrape, /apply and /rank it adds `Bash(bun run .agents/skills/<name>/cli/src/cli.ts:*)`
    # here and in .claude/settings.json, per /add-portal.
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
    # grant names the script and not `curl`.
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
    # /story. Prints one JSON object of totals; reads, never writes.
    "Bash(python tools/story_stats.py:*)",
    "Bash(python3 tools/story_stats.py:*)",
}

# Rules that must stay in .claude/settings.json permissions.ask. An ask rule
# forces a prompt even when an allow rule or a skill's allowed-tools grant
# would otherwise pre-approve the call. These are the files whose content IS
# the permission surface: a session that could edit them silently could widen
# its own grants. Plus the one outbound git action. Extra ask rules are fine;
# removing one of these fails.
REQUIRED_ASK_RULES = [
    "Edit(.claude/settings.json)",
    "Edit(.claude/settings.local.json)",
    "Edit(.claude/skills/*/SKILL.md)",
    # A command's frontmatter may carry allowed-tools too (check 4 reads it).
    # Every depth: Claude Code loads namespaced commands from subfolders, and
    # auto mode wrote .claude/commands/<dir>/<name>.md with no prompt under a
    # top-level-only *.md rule (GHSA-7hw2).
    "Edit(.claude/commands/**)",
    "Edit(.claude/agents/**)",
    "Edit(.github/**)",
    "Edit(tools/security_guards.py)",
    # The files `allow` pre-approves to run, by path: editing one silently
    # turns its allow rule into "run whatever is written here", which is the
    # same widening. Every portal CLI lives under .agents/.
    "Edit(tools/**)",
    "Edit(.agents/**)",
    "Edit(salary_lookup.py)",
    # Files Bun loads by itself from the folder it runs in, with no path on the
    # command line: a bunfig.toml `preload` runs before any portal CLI, and
    # .npmrc reconfigures installs. Portal CLIs run from the repo root, so
    # writing either is the same widening (GHSA-hf4m). check 3 refuses any copy.
    "Edit(**/bunfig.toml)",
    "Edit(**/.npmrc)",
    # Also read by `bun run` from the repo root with no prompt: a root
    # node_modules/<package> answers a bare import the portal's own
    # cli/node_modules does not have (a portal copied in but not yet installed).
    # It is gitignored, so CI never sees it; only a prompt can. A .env NODE_PATH
    # does the same, but needs no ask rule: the Read(.env) and Read(.env.*) deny
    # rules below also refuse writes to those files, in every mode.
    "Edit(node_modules/**)",
    "Bash(git push:*)",
]

# Rules that must stay in .claude/settings.json permissions.deny. A deny rule
# blocks in every permission mode, bypassPermissions included, and overrides
# any allow rule or skill grant. Two groups: shell that uploads data or opens a
# remote shell (nothing in the workflow does either), and reads of credential
# stores (Read denies also cover Bash cat/head/tail/sed on the path). Prefix
# rules are tripwires, not walls: `curl -sS -d` is not caught by `curl -d`.
# SECURITY.md says so. Extra deny rules are fine; removing one of these fails.
REQUIRED_DENY_RULES = [
    "Read(.env)",
    "Read(.env.*)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.gnupg/**)",
    "Bash(curl -d:*)",
    "Bash(curl --data:*)",
    "Bash(curl -F:*)",
    "Bash(curl --form:*)",
    "Bash(curl -T:*)",
    "Bash(curl --upload-file:*)",
    "Bash(curl -X POST:*)",
    "Bash(curl -X PUT:*)",
    "Bash(curl -XPOST:*)",
    "Bash(curl --request POST:*)",
    "Bash(wget --post-data:*)",
    "Bash(wget --post-file:*)",
    "Bash(wget --method=POST:*)",
    "Bash(scp:*)",
    "Bash(sftp:*)",
    "Bash(ssh:*)",
    "Bash(nc:*)",
    "Bash(ncat:*)",
    "Bash(netcat:*)",
]

# Personal-data ignore rules that must never disappear from .gitignore.
REQUIRED_IGNORE_RULES = [
    "salary_data.json",
    # Depth-independent: the job-scraper skill resolves `job_scraper/` relative
    # to its own directory, so the state file lands under .claude/skills/... and
    # a repo-rooted rule silently fails to match it.
    "**/job_scraper/seen_jobs.json",
    "**/job_scraper/seen_jobs.json.bak-*",
    "**/job_scraper/notion_sync.json",
    "**/job_scraper/*.md",
    "*_BehavioralReport.pdf",
    "linkedin_Profile.pdf",
    "cv/main_*.*",
    "!cv/main_example.tex",
    # ATS text extractions (/apply step 5d) carry the CV's full text.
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
    # /interview's prep packs land under documents/applications/**, above.
    "documents/interview/**",
    "job_search_tracker.csv",
    "gmail_sync/",
    "reports/",
    "upskill/*.md",
    # Depth-independent twin of the rule above. The upskill *skill* resolves
    # `upskill/` relative to its own directory - the same observed behavior
    # the **/job_scraper rules exist for - so reports can land at
    # .claude/skills/upskill/upskill/*.md where the rooted rule cannot see
    # them. `**/upskill/*.md` would also ignore the skill's own SKILL.md
    # (the directory shares the name), so the report-file prefix is pinned.
    "**/upskill/report-*.md",
    # Not personal data but the same failure mode: /add-portal can generate a
    # skill for a portal that only returns usable content through a paid
    # fetching service, and that skill reads an API token from the environment.
    ".env",
    ".env.*",
    # Company research cache (/apply Step 3, /interview Step 2). Referenced
    # from commands, not a skill, so a plain rooted rule is correct here -
    # unlike the **/-prefixed job_scraper/upskill rules above.
    "company_research/*.json",
    # Machine-local Claude Code user configuration and ad-hoc permissions approvals.
    ".claude/settings.local.json",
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

# Hook commands the template legitimately ships, as "<Event>:<command>" strings.
# Empty by design - the template ships no hooks at all.
#
# A hook is strictly more dangerous than a permissions.allow entry. A permission
# pre-approves something Claude may choose to do; a hook runs unconditionally when
# its event fires, with no prompt and no model decision in between. Cloning a repo
# and opening it is enough. This is the vector the Shai-Hulud worm used in its
# August 2026 wave, planting a SessionStart hook in .claude/settings.json that
# executed on session start:
# https://research.jfrog.com/post/shai-hulud-is-back-august/
ALLOWED_HOOKS: set[str] = set()

# The only keys .claude/settings.json may carry, at the top level and inside
# `permissions`. Everything the guard does not read is a way around it: `env`
# reaches every allowlisted `python tools/*.py` run (PYTHONPATH, none of them
# runs with -I), `apiKeyHelper` and a `statusLine` command run a program with
# no prompt, `enableAllProjectMcpServers` auto-approves servers, and
# `permissions.defaultMode: bypassPermissions` or `additionalDirectories`
# widen what the allow/ask/deny lists scope. A new key goes here in the same
# PR, exactly as with ALLOWED_PERMISSIONS, so the widening is reviewable.
ALLOWED_SETTINGS_KEYS = {"permissions", "hooks"}
ALLOWED_PERMISSIONS_KEYS = {"allow", "ask", "deny"}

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
OTHER_LOCKFILES = {
    "bun.lockb", "npm-shrinkwrap.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml"
}
LOCKFILE_IS_OPTIONAL = "A portal here needs no bun.lock, so deleting it clears this error."
LOCKFILE_KEYS = {"lockfileVersion", "configVersion", "workspaces", "packages"}
TRAILING_COMMA = re.compile(r",(?=\s*[}\]])")
REGISTRY_PACKAGE = re.compile(r"((?:@[\w.-]+/)?[\w.-]+)@\d+\.\d+\.\d+[\w.+-]*")

# The exact `allowed-tools` entries a skill or command frontmatter may carry.
# Claude Code pre-approves these for the turn that invokes the skill, with no
# prompt, and workspace trust never gates it - so the frontmatter is a second
# permission allowlist and is held to the same bar as settings.json. Tool-level
# entries only: path-scoped Read/Edit rules live in settings.json, and every
# Bash the skills document is allowlisted per command there. A portal skill
# under .agents/skills/<name>/ may additionally grant exactly its own CLI
# (checked structurally below, so no portal name appears here).
ALLOWED_SKILL_TOOLS = {
    "Read",
    "Glob",
    "Grep",
    "WebFetch",
    "WebSearch",
    "Edit",
    "Write",
    "AskUserQuestion",
    "Agent",
    "Bash(bun --version)",
    "Bash(python tools/job_key.py:*)",
    "Bash(python3 tools/job_key.py:*)",
    "Bash(python tools/posting_guard.py:*)",
    "Bash(python3 tools/posting_guard.py:*)",
    "Bash(python tools/scrape_state.py:*)",
    "Bash(python3 tools/scrape_state.py:*)",
}

# The tools a shipped .claude/agents/*.md may list. These agents read untrusted
# posting text, so nothing that edits or writes files, and no Agent (a subagent
# that could spawn a wider one). Bash is scoped by settings.json's allow list,
# not here: `tools:` is tool-name granularity, verified empirically - a
# `Bash(echo *)` entry gives the agent plain Bash.
ALLOWED_AGENT_TOOLS = {"Read", "Glob", "Grep", "WebFetch", "WebSearch", "Bash"}

# An agent's permissionMode applies to everything it does, so only modes that
# still prompt: acceptEdits, auto, dontAsk and bypassPermissions each remove
# the prompts this file's allowlists assume.
ALLOWED_AGENT_PERMISSION_MODES = {"default", "manual", "plan"}

# A skill or command line of the form !`command` runs the command when the
# skill loads and splices its output into the prompt, with no permission check.
DYNAMIC_CONTEXT = re.compile(r"!`[^`\n]+`")

# Characters str.splitlines() breaks on but YAML 1.2 keeps inside a line; a
# line this guard splits and YAML does not is a grant this guard never sees.
FOREIGN_LINE_BREAK = re.compile("[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")


def _key(name: str) -> str:
    """Frontmatter key spelling-insensitive: permissionMode, permission-mode, ..."""
    return name.lower().replace("-", "").replace("_", "")

_FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")


def _frontmatter(text: str):
    """Parse the YAML-ish frontmatter the repo's skills use, stdlib only.

    Returns (dict, problems), or (None, []) when the file has no frontmatter.
    Each value is the raw text of its `key:` line plus every indented line
    under it (a leading `- ` dropped), so whatever scalar or list YAML builds
    from those lines, its tokens are all in the value this guard checks.
    Indented lines never start a key, so a folded description mentioning
    "Bash" cannot be mistaken for a grant. A line outside that shape is a
    problem, not a skip: a real YAML parser may read it as a grant. So is
    `---` inside a line: Claude Code ends the header there, and an agent whose
    `tools:` comes after it gets every tool.
    """
    text = text.lstrip("\ufeff")  # a BOM from a Windows editor is not content
    nl_lines = text.split("\n")
    if nl_lines[0].rstrip() != "---":
        return None, []
    close = next((i for i in range(1, len(nl_lines)) if nl_lines[i].rstrip() == "---"), len(nl_lines))
    foreign = FOREIGN_LINE_BREAK.search("\n".join(nl_lines[: close + 1]))
    if foreign:
        return {}, [f"character {foreign.group()!r} that YAML and this guard split into lines differently"]
    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if end is None:
        return None, []
    data: dict = {}
    problems: list[str] = []
    seen = set()
    key = None
    comments = False  # may an indented `#` line here only be a comment?
    for number, raw in enumerate(lines[1:end], start=2):
        if "---" in raw:
            problems.append(f"line {number}: `---` inside the header: {raw!r}")
        if not raw.strip() or raw.startswith("#"):
            continue
        if raw[:1] in (" ", "\t"):
            if key is None:
                problems.append(f"line {number}: indented line outside any key: {raw!r}")
                continue
            stripped = raw.strip()
            if comments and stripped.startswith("#"):
                continue
            # After a quote or a block marker, a `#` line can be text, not a comment.
            comments = comments and not any(char in stripped for char in "\"'|>")
            if stripped.startswith("- "):
                stripped = stripped[2:]
            data[key] = (data[key] + ", " + stripped) if data[key] else stripped
            continue
        match = _FRONTMATTER_KEY.match(raw)
        if not match:
            problems.append(f"line {number}: unsupported frontmatter syntax: {raw!r}")
            key = None
            continue
        key, value = match.group(1), match.group(2).strip()
        if _key(key) in seen:
            problems.append(f"line {number}: duplicate key {key!r}")
        seen.add(_key(key))
        comments = value == ""
        data[key] = "" if value in (">", "|", ">-", "|-") else value
    return data, problems


def _header_problems(rel: str, problems: list) -> list:
    return [
        f"{rel}: frontmatter {problem}. This guard reads only plain `key: value` lines and "
        "indented lists, and fails closed on anything else, which Claude Code might read as "
        "a grant. Rewrite the line in that form."
        for problem in problems
    ]


def _tool_entries(value: str) -> list:
    """Split an `allowed-tools` or `tools` value into entries."""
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
    if len(parts) == 4 and parts[:2] == [".agents", "skills"] and parts[3] == "SKILL.md":
        cli = f"bun run .agents/skills/{parts[2]}/cli/src/cli.ts"
        return {f"Bash({cli} *)", f"Bash({cli}:*)"}
    return set()


def check_skill_tool_grants() -> None:
    skills = sorted(ROOT.glob(".claude/skills/*/SKILL.md")) + sorted(
        ROOT.glob(".agents/skills/*/SKILL.md")
    )
    # rglob, not glob: Claude Code loads namespaced commands from subfolders of
    # .claude/commands/, so a grant in commands/ops/evil.md is live too.
    commands = sorted((ROOT / ".claude" / "commands").rglob("*.md"))
    for path in skills + commands:
        rel = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: unreadable (must be UTF-8): {exc}")
            continue
        for match in DYNAMIC_CONTEXT.finditer(text):
            errors.append(
                f"{rel}: dynamic-context line {match.group(0)!r}. Claude Code runs a !`command` "
                "when the skill or command loads and splices its output into the prompt, with no "
                "permission check, so this is a pre-approved shell command. Move it into a step "
                "the model runs, where settings.json decides."
            )
        data, problems = _frontmatter(text)
        errors.extend(_header_problems(rel, problems))
        if data is not None and "hooks" in {_key(k) for k in data}:
            errors.append(
                f"{rel}: frontmatter `hooks`. A skill or command hook runs its command with no "
                "prompt whenever its event fires while the skill is active; the template ships no "
                "hooks (SECURITY.md), and settings.json hooks are held to ALLOWED_HOOKS."
            )
        if data is None:
            # A command may omit frontmatter, but not leave it unterminated: Claude
            # Code also accepts `---x` and an indented `---` as the closing line.
            # A longer rule (`-----`) opens no header.
            if path in commands and not re.match(r"---(?!-)", text.lstrip("\ufeff")):
                continue
            errors.append(f"{rel}: missing or unterminated frontmatter (expected --- ... ---)")
            continue
        # A portal skill may grant exactly its own CLI and nothing else - that is
        # the promise SECURITY.md makes.
        own_cli = _own_cli_grant(path)
        permitted = own_cli if own_cli else ALLOWED_SKILL_TOOLS
        for entry in _tool_entries(data.get("allowed-tools", "")):
            if entry in permitted:
                continue
            if "*" in entry and not (
                entry.endswith((" *)", ":*)")) and "*" not in entry[:-2]
            ):
                errors.append(
                    f"{rel}: allowed-tools entry uses a wildcard inside the pattern: "
                    f"{entry!r}. A glob here pre-approves whatever lands at that path, "
                    "including code added later; name the exact command instead."
                )
                continue
            errors.append(
                f"{rel}: allowed-tools entry not in the reviewed allowlist: {entry!r}. "
                "Claude Code pre-approves allowed-tools for the turn that invokes the "
                "skill, with no prompt and regardless of workspace trust, so this line is "
                "a permission allowlist like settings.json. Bare Bash means any command. "
                "If the grant is intentional, add it to ALLOWED_SKILL_TOOLS in "
                "tools/security_guards.py in the same PR; a portal skill may grant only "
                "its own .agents/skills/<name>/cli/src/cli.ts."
            )


def _hook_commands(event: str, entries: object):
    """Yield "<Event>:<command>" for every command a hook event would run.

    Fails closed: any shape this does not recognise yields a marker that cannot
    be in the allowlist, so an unfamiliar hook layout is rejected rather than
    silently skipped.
    """
    unrecognised = f"{event}:<unrecognised hook shape>"
    if not isinstance(entries, list):
        yield unrecognised
        return
    for entry in entries:
        if not isinstance(entry, dict):
            yield unrecognised
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            yield unrecognised
            continue
        for hook in inner:
            command = hook.get("command") if isinstance(hook, dict) else None
            yield f"{event}:{command}" if isinstance(command, str) else unrecognised


def check_permissions() -> None:
    path = ROOT / ".claude" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f".claude/settings.json: unreadable or invalid JSON: {exc}")
        return
    if not isinstance(data, dict):
        errors.append(".claude/settings.json: top-level JSON value must be an object")
        return

    # Checked first: an unknown key is a setting the rest of this guard does
    # not read, and some of them run commands or switch prompting off.
    for key in sorted(set(data) - ALLOWED_SETTINGS_KEYS):
        errors.append(
            f".claude/settings.json: top-level setting not in the reviewed allowlist: {key!r}. "
            "Only `permissions` and `hooks` are checked here; any other key (env, apiKeyHelper, "
            "statusLine, enableAllProjectMcpServers, ...) can run a program or change what every "
            "pre-approved tool sees, with no prompt, on every fork. If the key is intentional, "
            "add it to ALLOWED_SETTINGS_KEYS in tools/security_guards.py in the same PR and "
            "extend the guard to check its value."
        )

    # Checked before the permissions shape guards below, so a file that pairs a
    # malformed permissions block with a hook cannot return early and skip this.
    hooks = data.get("hooks", {})
    if hooks:
        if not isinstance(hooks, dict):
            errors.append(".claude/settings.json: hooks must be an object")
        else:
            for event, entries in hooks.items():
                for command in _hook_commands(str(event), entries):
                    if command not in ALLOWED_HOOKS:
                        errors.append(
                            f".claude/settings.json: hook not in the reviewed allowlist: "
                            f"{command!r}. A hook runs automatically when its event fires - it "
                            "is never gated by the permissions prompt, so it executes on every "
                            "fork without the user agreeing to anything. If this hook is "
                            "intentional, add it to ALLOWED_HOOKS in tools/security_guards.py "
                            "in the same PR so the addition is explicit and reviewable."
                        )

    permissions = data.get("permissions", {})
    if not isinstance(permissions, dict):
        errors.append(".claude/settings.json: permissions must be an object")
        return
    for key in sorted(set(permissions) - ALLOWED_PERMISSIONS_KEYS):
        errors.append(
            f".claude/settings.json: permissions setting not in the reviewed allowlist: {key!r}. "
            "`defaultMode: bypassPermissions` turns every prompt off and `additionalDirectories` "
            "widens what the rules scope, so the allow, ask and deny lists are only as strong as "
            "the keys beside them. If the key is intentional, add it to ALLOWED_PERMISSIONS_KEYS "
            "in tools/security_guards.py in the same PR and extend the guard to check its value."
        )
    allow = permissions.get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(entry, str) for entry in allow):
        errors.append(".claude/settings.json: permissions.allow must be a list of strings")
        return
    for entry in allow:
        if entry not in ALLOWED_PERMISSIONS:
            errors.append(
                f".claude/settings.json: permission not in the reviewed allowlist: {entry!r}. "
                "Pre-approved permissions run without prompting on every fork. If this entry is "
                "intentional, add it to ALLOWED_PERMISSIONS in tools/security_guards.py in the "
                "same PR so the widening is explicit and reviewable."
            )
    for entry in ALLOWED_PERMISSIONS - set(allow):
        # Not an error: settings may legitimately drop an entry. But an
        # allowlist entry that no longer exists should be pruned.
        print(f"note: allowlisted permission not present in settings.json: {entry!r}")

    for key, required, effect in (
        ("ask", REQUIRED_ASK_RULES, "an ask rule forces a prompt even over a skill grant"),
        ("deny", REQUIRED_DENY_RULES, "a deny rule blocks in every mode, bypass included"),
    ):
        rules = permissions.get(key, [])
        if not isinstance(rules, list) or not all(isinstance(entry, str) for entry in rules):
            errors.append(f".claude/settings.json: permissions.{key} must be a list of strings")
            continue
        present = set(rules)
        for rule in required:
            if rule not in present:
                errors.append(
                    f".claude/settings.json: required {key} rule missing: {rule!r}. "
                    f"Removing it silently re-opens what it closed ({effect}). If the "
                    f"change is intentional, update REQUIRED_{key.upper()}_RULES in "
                    "tools/security_guards.py in the same PR so the widening is explicit "
                    "and reviewable."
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


def _agents_paths() -> list[Path]:
    """.agents, in any letter case, and everything under it outside node_modules. Follows no symlink."""
    paths = [p for p in ROOT.iterdir() if p.name.casefold() == ".agents"]
    for top in [p for p in paths if not p.is_symlink()]:
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d != "node_modules"]
            paths += [Path(dirpath) / name for name in dirnames + filenames if name != "node_modules"]
    return sorted(paths)


def _agents_files(names: set[str]) -> list[Path]:
    """Files under .agents with one of these names.

    Folder and file names count in any letter case: a Windows or macOS checkout
    opens BUN.LOCK as bun.lock and puts cli/ and CLI/ in one folder.
    """
    return [p for p in _agents_paths() if p.name.casefold() in names]


def check_agents_symlinks() -> None:
    for path in _agents_paths():
        if path.is_symlink():
            errors.append(
                f"{path.relative_to(ROOT)}: a symlink is forbidden for portals - it can lead "
                "somewhere else on a Windows or macOS checkout, and this guard does not look behind "
                "a linked folder, so a manifest or lockfile there would go unread. Commit the file "
                "or folder itself."
            )


def check_package_manifests() -> None:
    for manifest in _agents_files({"package.json"}):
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


def _reject_duplicate_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate keys; bun and this guard disagree on which wins")
    return data


def _from_registry(key: str, entry) -> bool:
    """Whether a bun.lock entry is `["<name>@<version>", "", {...}, "sha512-..."]`.

    The second field is empty for the default registry and a URL otherwise. The
    key is the package's place in node_modules, so its last name, scope
    included, must be the same: `@bunli/utils` is not `utils`.
    """
    if not (isinstance(entry, list) and len(entry) == 4 and isinstance(entry[0], str)):
        return False
    if not isinstance(entry[2], dict):
        return False
    match = REGISTRY_PACKAGE.fullmatch(entry[0])
    return bool(
        match
        and re.search(r"(@[^/]+/)?[^/]*$", key).group() == match.group(1)
        and entry[1] == ""
        and str(entry[3]).startswith("sha512-")
    )


def _check_bun_lock(lockfile: Path) -> None:
    relpath = lockfile.relative_to(ROOT)
    try:
        data = json.loads(
            TRAILING_COMMA.sub("", lockfile.read_text(encoding="utf-8")),
            object_pairs_hook=_reject_duplicate_keys,
        )
        unknown = sorted(set(data) - LOCKFILE_KEYS)
        packages = data["packages"].items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(f"{relpath}: unreadable or not a bun.lock: {exc!r}")
        return
    if unknown:
        errors.append(f"{relpath}: unreviewed top-level key(s) {unknown}. {LOCKFILE_IS_OPTIONAL}")
    for key, entry in packages:
        if not _from_registry(key, entry):
            errors.append(
                f"{relpath}: {key!r} is not a plain npm registry version of that package. "
                "A URL, git repo or alias, a dependency's own alias included, makes "
                f"`bun install` fetch something other than the package it names. {LOCKFILE_IS_OPTIONAL}"
            )


def check_lockfiles() -> None:
    """A portal needs no bun.lock, but one beside its manifest decides what `bun install` fetches."""
    for path in _agents_files({"bun.lock"} | OTHER_LOCKFILES):
        name = path.name.casefold()
        if name == "bun.lock":
            _check_bun_lock(path)
        else:
            errors.append(
                f"{path.relative_to(ROOT)}: a {name} under .agents is forbidden - "
                "without a bun.lock, `bun install` can take package versions and "
                "download addresses from it, and this guard only reads bun.lock."
            )


def check_root_workspaces() -> None:
    """With `workspaces` in a root package.json, `bun install` in a portal can use the root lockfile."""
    for manifest in sorted(p for p in ROOT.iterdir() if p.name.casefold() == "package.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{manifest.name}: unreadable or invalid JSON: {exc}")
            continue
        if isinstance(data, dict) and "workspaces" in data:
            errors.append(
                f"{manifest.name}: workspaces is forbidden at the repo root - it can make `bun install` in a "
                "portal use the root lockfile, which this guard never reads."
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


_CLAUDE_ENTRIES = {"agents", "commands", "skills", "settings.json"}


def _win_spelling(rel: str) -> str:
    return "/".join(part.rstrip(". ") for part in rel.split("/"))


def _claude_alias(rel: str) -> bool:
    """A tracked path that a case-insensitive, 8.3-name or Win32 checkout folds
    into a .claude path the checks here read only under its exact spelling."""
    parts = rel.split("/")
    if parts[0] != ".claude":
        return _win_spelling(parts[0]).casefold() == ".claude" or bool(re.search(r"~\d", parts[0]))
    if re.search(r"~\d", rel) or _win_spelling(rel) != rel:
        return True
    if len(parts) > 1 and parts[1].casefold() in _CLAUDE_ENTRIES and parts[1] not in _CLAUDE_ENTRIES:
        return True
    if (
        len(parts) > 2 and parts[1] in ("agents", "commands")
        and parts[-1].casefold().endswith(".md") and not parts[-1].endswith(".md")
    ):
        return True
    return (
        len(parts) == 4 and parts[1] == "skills"
        and parts[3].casefold() == "skill.md" and parts[3] != "SKILL.md"
    )


def check_tracked_paths() -> None:
    """Fail on any tracked path with a ``node_modules`` component, a tracked
    ``.claude/settings.local.json`` (machine-local, read on top of settings.json),
    or a tracked ``.claude`` that is not a directory (symlink, file or submodule).

    ``.gitignore``'s old ``node_modules/`` rule matched directories only, so a
    symlink or plain file named ``node_modules`` (a contributor's local symlink
    to an absolute path, #623) was committed, broke ``bun install`` in CI with a
    dangling link, and checked out as a text file on Windows. The rule now has
    no trailing slash; this check catches what the rule cannot, such as a copy
    force-added or inherited from before the rule changed. Skipped quietly when
    the tree is not a git checkout (the guard also runs from a bare copy).
    """
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False
        )
    except OSError:
        return
    if proc.returncode != 0:
        return
    for rel in proc.stdout.decode("utf-8", errors="replace").split("\x00"):
        folded = _win_spelling(rel).casefold()
        if _claude_alias(rel):
            errors.append(
                f"tracked {rel!a}: its letter case (extension included), a trailing dot or "
                "space, or a `~<digit>` that can be an 8.3 short name can make it a .claude "
                "path on a Windows or macOS checkout, where it can replace settings.json or add "
                "settings.local.json, agents, commands or skills that the checks here, which "
                "read the exact spellings, never see. Rename or `git rm --cached` it."
            )
        if folded == ".claude":
            errors.append(
                f"tracked {rel!a} is a symlink, file or submodule, not a directory: Claude Code "
                "loads settings.json, settings.local.json, agents and skills from wherever it "
                "points on each machine (a link target, a submodule checkout), which need not "
                "be what CI read. Commit .claude as a real directory."
            )
        if folded == ".claude/settings.local.json":
            errors.append(
                f"tracked {rel!a}: it is machine-local and ignored, and its env, "
                "apiKeyHelper, statusLine, hooks and permissions apply on top of "
                "settings.json without passing this guard's allowlists. Run `git rm --cached` "
                "on it and move any shared setting into .claude/settings.json."
            )
        if rel and "node_modules" in rel.split("/"):
            errors.append(
                f"tracked path inside node_modules: {rel!a}. Installed dependencies "
                "(or a symlink standing in for them) must never be committed: run "
                "`git rm --cached` on it; .gitignore's `node_modules` rule keeps it out."
            )


def check_agent_tool_grants() -> None:
    for path in sorted((ROOT / ".claude" / "agents").rglob("*.md")):
        rel = path.relative_to(ROOT).as_posix()
        try:
            data, problems = _frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: unreadable (must be UTF-8): {exc}")
            continue
        if data is None:
            errors.append(f"{rel}: missing or unterminated frontmatter (expected --- ... ---)")
            continue
        errors.extend(_header_problems(rel, problems))
        keyed = {_key(k): v for k, v in data.items()}
        mode = keyed.get("permissionmode")
        if mode is not None and str(mode).strip().strip("'\"") not in ALLOWED_AGENT_PERMISSION_MODES:
            errors.append(
                f"{rel}: permissionMode {mode!r}. An agent's mode applies to every call it makes, "
                "and this one removes prompts the allowlists here assume; use one of "
                f"{sorted(ALLOWED_AGENT_PERMISSION_MODES)} or omit the key."
            )
        for key, why in (
            ("hooks", "runs its command with no prompt whenever its event fires inside the agent"),
            ("mcpservers", "connects a server whose tools no allowlist here has reviewed"),
        ):
            if key in keyed:
                errors.append(f"{rel}: frontmatter `{key}`: an agent-scoped entry {why}.")
        if not _tool_entries(data.get("tools", "")):
            errors.append(
                f"{rel}: no `tools:` key - an agent without one gets every tool, including "
                "Edit, Write and Bash. Shipped agents read untrusted posting text; declare "
                f"an explicit list drawn from {sorted(ALLOWED_AGENT_TOOLS)}."
            )
            continue
        for entry in _tool_entries(data["tools"]):
            if entry in ALLOWED_AGENT_TOOLS:
                continue
            if "(" in entry:
                errors.append(
                    f"{rel}: tools entry {entry!r} looks scoped but is not - an agent's "
                    "`tools:` list is tool-name granularity (a `Bash(pattern)` entry gives "
                    "the agent plain Bash). List the bare tool and let settings.json's "
                    "allow list scope it."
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
    check_permissions()
    check_gitignore()
    check_subdirectory_gitignores()
    check_agents_symlinks()
    check_package_manifests()
    check_lockfiles()
    check_root_workspaces()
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
        "security_guards: OK (permissions allowlist, hooks allowlist, gitignore rules, "
        "no symlinked .gitignore, package manifests, lockfiles, "
        "no symlinks under .agents, no bunfig.toml/.npmrc, no tracked node_modules, "
        "settings.local.json, non-directory or aliased .claude, skill/command allowed-tools, "
        "load-time commands, agent tools and modes)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
