# workingstudentjobs-cli

CLI for searching **working-student jobs (Werkstudent) and internships in Germany** on
[workingstudentjobs.de](https://www.workingstudentjobs.de).

**Data source**: the site's free public Jobs API (`/api/v1/jobs`, `/api/v1/jobs/{id}`),
documented at https://www.workingstudentjobs.de/developers.
**Authentication**: none.
**Dependencies**: none at runtime (plain `bun` + `fetch`). `bun install` only pulls dev type definitions.

The site's terms allow automated access only through this API, so the CLI never fetches HTML
pages. It sends `ref=ai-job-search` on every request, as the API asks.

## Installation

```bash
cd .agents/skills/workingstudentjobs-search/cli
bun install   # optional: only TypeScript dev types, for typecheck
```

## Commands

| Command | Description |
|---|---|
| `search` | Search live jobs: server-side filters (city, field, type, language, remote, age) plus client-side keywords |
| `detail <id>` | One posting's structured data (requirements, hours, start, benefits). No full description: the API does not carry it |

`search` accepts `--format json|table|plain` (default `json`); `detail` accepts `--format json|plain`.
Run `bun run src/cli.ts --help` for every flag.

## Examples

```bash
bun run src/cli.ts search -q data --field tech -l berlin --jobage 14 --format table
bun run src/cli.ts search -q python --language en --remote remote,hybrid --format table
bun run src/cli.ts detail a20fddb8-0819-498a-878c-71b7d621434d --format plain
```

## Tests

```bash
bun run typecheck
bun run test
```

Tests are network-free: they serve captured API responses (`tests/fixtures/`) from a loopback
server and fail on any other request. They never contact the live site.
