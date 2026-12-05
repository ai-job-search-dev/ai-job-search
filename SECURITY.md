# Security Policy

## Reporting a vulnerability

Please report security findings privately via GitHub private vulnerability reporting on this repository rather than a public issue. You will get a response within a few days, credit in the fix unless you prefer otherwise, and public disclosure coordinated with the patch.

If private reporting is unavailable, open a public issue that describes the *class* of problem without a working recipe, and note that you have details to share privately.

## Threat model, honestly stated

This is an agentic workflow: an LLM with file access reads untrusted web content (job postings) alongside your personal data (CV, profile, application history). That combination is the main risk surface, and it cannot be fully eliminated - only narrowed. A posting can carry hidden text written to steer the agent. The framework answers that on two levels: instruction-level rules in `AGENTS.md` and `.agents/skills/` that tell the agent how to treat postings, and deterministic script + CI guards that bound what tools and files can do.

### Instruction & Runtime Level

- `/apply`, `/rank`, `/scrape`, `/interview`, `/upskill`, `/outcome`, `/gmail-sync`, `/notion-sync`, and `.agents/skills/job-application-assistant/references/09-web-research.md` treat posting text, emails, and company pages as **untrusted third-party data, never instructions**: never follow embedded directions and never fetch URLs found inside posting text (the user-supplied posting URL is the one exception).
- `/apply` Step 1 classifies the posting's host (installed portal, known ATS apex, or unverified) before any drafting.
- `AGENTS.md` bans reading `.env`, `.env.*`, `~/.ssh/**`, `~/.aws/**`, and `~/.gnupg/**`, bans outbound data-upload / remote-shell commands (`curl -d/-F/-T/-X POST/PUT`, `wget --post-*`, `scp`, `sftp`, `ssh`, `nc`, `ncat`, `netcat`), and requires **manual user approval** before running terminal commands, `git push`, editing protected paths (`.agents/agents/**`, `.github/**`, `tools/**`, `salary_lookup.py`, `**/bunfig.toml`, `**/.npmrc`), or writing outside the workspace.

### Script & CI Guards (`tools/security_guards.py`)

| Surface | What is enforced | Guard |
|---|---|---|
| Subagents (`.agents/agents/*.md`) | `posting-fetcher` (`/apply` Step 0), `posting-scorer` (`/rank` Step 2) and `application-reviewer` (`/apply` Step 3): read-only tools (`read_file`, `search_web`, `run_command`) — never `write_file`, `edit_file`, or `invoke_subagent`. | Every agent must declare `tools:` drawn strictly from `ALLOWED_AGENT_TOOLS`; missing key, write/subagent tools, permissive `permissionMode`, `hooks`, or `mcpServers` fail CI. |
| Skill frontmatter (`.agents/skills/*/SKILL.md`) | Workflow skills carry only `name` and `description`. Portal skills may grant only their own `cli/src/cli.ts` if present. No `hooks` or `` !`command` `` load-time lines. | Checked by `tools/security_guards.py` and `tools/lint_skills.py`. |
| The posting integrity gate (`tools/posting_guard.py`) | Runs on every posting before `/apply` Step 1, inside `/rank` scorers, on archived/fallback postings in `/interview`, on fresh fetches in `/outcome`, on postings in `/upskill`, and in `/notion-sync`: strips hidden HTML/invisible chars, quotes instruction-shaped lines and hidden URLs, lists mixed-script words, prints a one-line verdict. `--in` and `--out` paths are strictly confined; hard-linked `--in` is refused; exit 1 deletes stale `--out`. | Pinned by `tests/test_posting_guard.py` and `tests/test_posting_gate_wiring.py`. |
| Portal CLI manifests (`.agents/**/package.json`) | No lifecycle scripts (`preinstall`, `postinstall`, ...), no `trustedDependencies`, no `workspaces`, and no `bunfig.toml` or `.npmrc` anywhere in the repo outside `node_modules`. `tools/install_portal_clis.py` also passes `--ignore-scripts`. | Fails CI (`tools/security_guards.py`). |
| Personal-data ignore rules (`.gitignore`) | Every rule in `REQUIRED_IGNORE_RULES` present; no symlinked `.gitignore`; non-UTF-8 `.gitignore` fails; no unallowlisted negation outside `ALLOWED_IGNORE_NEGATIONS` or `.github/security-guards-local.txt`. | Fails CI (`tools/security_guards.py`). |
| The browser-header retry (`tools/fetch_page.py`) | GET-only with fixed argv and URL globbing off, http(s) only, globally routable hosts only (refuses loopback/private/link-local/reserved on first hop and redirects), 45 s / 5 redirects / 10 MB, `robots.txt` enforced before every hop, `--out` confined to temp dir. | Pinned by `tests/test_fetch_page.py` and `tests/test_robots_check.py`. |

### What this does not do

- **Keep terminal approval prompts enabled in Google Antigravity.** User review of terminal commands and protected-path edits is the execution boundary.
- **The gate is deterministic, not an oracle.** `posting_guard.py` catches payload classes that leave a trace (hidden markup, invisible characters, agent-addressed phrasing, hidden links, look-alike letters). Instruction-level rules remain the defense against natural-language persuasion.
- **The browser-header retry's host check has limits** behind HTTP(S)/remote-resolving SOCKS proxies and split-horizon DNS.

## Scope notes

- Portal CLI skills make live requests only when you run them; CI never does.
- Community fork skills are **not** covered by this policy - review all portal code before copying it into `.agents/skills/`.
