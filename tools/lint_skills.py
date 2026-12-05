#!/usr/bin/env python3
"""Lint the repo's Antigravity skill and subagent files.

Run from anywhere: python tools/lint_skills.py

Checks:
- Every SKILL.md (.agents/skills/*/SKILL.md) uses LF line endings and has
  YAML frontmatter that parses, with non-empty `name` and `description` keys
- No Claude-only frontmatter keys (`when_to_use`, `disable-model-invocation`,
  `paths`, `hooks`, `tools`, or `allowed-tools` on non-portal core skills)
- `allowed-tools` entries (if present on a `*-search` portal skill) of the form
  `Bash(bun run <path> *)` point at files that exist relative to repo root / .agents/
- Every subagent file (.agents/agents/*.md) has valid YAML frontmatter with
  `name` and `description`

Exit code 0 on success, 1 with a failure list otherwise.
"""

import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("lint_skills.py requires PyYAML: pip install pyyaml")

ROOT = Path(__file__).resolve().parent.parent
errors: list[str] = []


def rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


FORBIDDEN_SKILL_KEYS = (
    "hooks",
    "when_to_use",
    "disable-model-invocation",
    "paths",
    "tools",
)


def check_skill(path: Path) -> None:
    raw = path.read_bytes()
    if b"\r" in raw:
        errors.append(f"{rel(path)}: file must use LF line endings (found CR)")
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        errors.append(f"{rel(path)}: unreadable (must be UTF-8): {exc}")
        return
    if not text.startswith("---\n"):
        errors.append(f"{rel(path)}: missing YAML frontmatter (file must start with ---)")
        return
    end = text.find("\n---", 4)
    if end == -1:
        errors.append(f"{rel(path)}: unterminated YAML frontmatter")
        return
    try:
        data = yaml.safe_load(text[4:end])
    except yaml.YAMLError as exc:
        errors.append(f"{rel(path)}: frontmatter is not valid YAML: {exc}")
        return
    if not isinstance(data, dict):
        errors.append(f"{rel(path)}: frontmatter did not parse to a mapping")
        return
    for key in ("name", "description"):
        if not data.get(key):
            errors.append(f"{rel(path)}: frontmatter missing required key '{key}'")
    for key in FORBIDDEN_SKILL_KEYS:
        if key in data:
            errors.append(f"{rel(path)}: frontmatter contains unsupported Claude-only key '{key}'")

    is_portal = path.parent.name.endswith("-search")
    if "allowed-tools" in data and not is_portal:
        errors.append(
            f"{rel(path)}: core skill must not declare 'allowed-tools' "
            "(only *-search portal skills may carry it)"
        )
        return

    allowed = data.get("allowed-tools", "")
    if isinstance(allowed, str):
        for match in re.finditer(r"bun run ([^\s)]+)", allowed):
            target = match.group(1).rstrip("*")
            if not target or target.endswith("/"):
                continue
            if "*" in target:
                if not list(ROOT.glob(target)) and not list((ROOT / ".agents").glob(target)):
                    errors.append(f"{rel(path)}: allowed-tools glob matches no files: {target}")
            else:
                candidates = [ROOT / target, ROOT / ".agents" / target]
                if not any(c.is_file() for c in candidates):
                    errors.append(f"{rel(path)}: allowed-tools references a missing file: {target}")


def check_agent(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        errors.append(f"{rel(path)}: missing YAML frontmatter (file must start with ---)")
        return
    end = text.find("\n---", 4)
    if end == -1:
        errors.append(f"{rel(path)}: unterminated YAML frontmatter")
        return
    try:
        data = yaml.safe_load(text[4:end])
    except yaml.YAMLError as exc:
        errors.append(f"{rel(path)}: frontmatter is not valid YAML: {exc}")
        return
    if not isinstance(data, dict):
        errors.append(f"{rel(path)}: frontmatter did not parse to a mapping")
        return
    for key in ("name", "description"):
        if not data.get(key):
            errors.append(f"{rel(path)}: frontmatter missing required key '{key}'")


def main() -> int:
    skills = sorted(ROOT.glob(".agents/skills/*/SKILL.md"))
    agents = sorted((ROOT / ".agents" / "agents").glob("*.md")) if (ROOT / ".agents" / "agents").is_dir() else []
    if not skills:
        errors.append("no SKILL.md files found under .agents/skills/")

    for skill in skills:
        check_skill(skill)
    for agent in agents:
        check_agent(agent)

    if errors:
        print(f"lint_skills: {len(errors)} failure(s)")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(f"lint_skills: OK ({len(skills)} skills, {len(agents)} agents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
