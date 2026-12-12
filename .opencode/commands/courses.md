---
description: Search free/subsidised courses (SEPE + CCAA), dedupe and present new ones
---

Load the `courses` skill with the `skill` tool and follow it exactly. Its canonical specs are `.claude/commands/courses.md` and `.claude/skills/course-scraper/SKILL.md`; do not restate, shorten or "improve" its rules here. Treat `$ARGUMENTS` as the focus area or flags the spec accepts; if it is empty, run the default sweep (SEPE nacional + your profile scope).

Map the Claude Code tool names the spec uses to this runtime's (`Read`→`read`, `Glob`→`glob`, `Grep`→`grep`, `Edit`→`edit`, `Write`→`write`, `Bash`→`bash`, `WebFetch`→`webfetch`, `WebSearch`→`websearch`, `Skill`→`skill`, `Agent`→`task`). If a subagent named in the spec is not installed, issue the portal CLI calls as parallel shell calls instead.
