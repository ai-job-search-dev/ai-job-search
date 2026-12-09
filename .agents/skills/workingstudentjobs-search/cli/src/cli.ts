#!/usr/bin/env bun
// Self-contained CLI for workingstudentjobs.de's free public Jobs API: working-student jobs
// (Werkstudent) and internships in Germany. No CLI framework and no runtime dependencies.
//
// The API filters by city, field, type, language, working mode and date server-side; it has no
// keyword search, so --query is matched client-side over the pages this CLI walks (see search.ts).

import { runSearch, type SearchOpts } from "./commands/search.js"
import { runDetail, type DetailOpts } from "./commands/detail.js"
import { ArgError, parseArgs, type ParsedArgs } from "./args.js"
import { FIELDS, writeError } from "./helpers.js"

const HELP = `workingstudentjobs-cli - search working-student jobs and internships in Germany (workingstudentjobs.de)

USAGE
  bun run src/cli.ts search [flags]
  bun run src/cli.ts detail <id> [--format json|plain]

SEARCH FLAGS
  --query, -q <text>       Keywords, matched client-side (case- and umlaut-insensitive) against
                           title, company, skills and sub-field. One phrase; no OR.
  --location, -l <cities>  City names or slugs, comma separated (max 20): "Berlin", "muenchen,hamburg".
  --field <list>           ${FIELDS.join(", ")}
  --type <list>            working_student, internship (a job can be both)
  --language <en|de>       en = English is enough (no German needed); de = German required
  --remote <list>          remote, hybrid, onsite
  --jobage <days>          Only jobs the site first saw in the last N days (1-365).
  --page <n>               1-indexed page of matching results. Default 1.
  --limit, -n <n>          Results per page (0-300). Default 50.
  --scan-pages <n>         Max API pages (300 jobs each) to walk for keyword matches (1-30). Default 10.
  --format <fmt>           json (default) | table | plain

DETAIL
  <id>   The "id" field (a UUID) from a search result. Returns the structured posting data
         (study fields and levels, hours per week, start, duration, German/English level, benefits).
         The API carries no full description: read that on the job page ("url").

EXAMPLES
  bun run src/cli.ts search -q "data" --field tech -l berlin --jobage 14 --format table
  bun run src/cli.ts search -q python --language en --remote remote,hybrid --format table
  bun run src/cli.ts search --field engineering -l muenchen --type working_student
  bun run src/cli.ts detail 025cd45b-8f50-4fed-a7d3-a1d455e0f09b --format plain
`

async function main(): Promise<number> {
  let args: ParsedArgs
  try {
    args = parseArgs(process.argv.slice(2))
  } catch (e) {
    if (e instanceof ArgError) {
      writeError(e.message, e.code)
      return 1
    }
    throw e
  }

  if (args.help) {
    process.stdout.write(HELP)
    return 0
  }
  if (!args.command) {
    writeError("No command given. Use search or detail, or --help.", "NO_COMMAND")
    return 1
  }

  if (args.command === "search") {
    const f = args.flags
    const opts: SearchOpts = {
      query: f.query as string | undefined,
      cities: f.location as string[] | undefined,
      fields: f.field as string[] | undefined,
      types: f.type as string[] | undefined,
      language: f.language as string | undefined,
      remote: f.remote as string[] | undefined,
      jobageDays: f.jobage as number | undefined,
      page: (f.page as number | undefined) ?? 1,
      limit: f.limit as number | undefined,
      scanPages: (f["scan-pages"] as number | undefined) ?? 10,
      format: args.format as SearchOpts["format"],
    }
    return runSearch(opts)
  }

  if (args.command === "detail") {
    const id = args.positional[0]
    if (!id) {
      writeError("detail requires a job <id>", "NO_ID")
      return 1
    }
    const opts: DetailOpts = { id, format: args.format as DetailOpts["format"] }
    return runDetail(opts)
  }

  writeError(`Unknown command "${args.command}"`, "BAD_CMD")
  return 1
}

main()
  .then((code) => process.exit(code))
  .catch((e) => {
    process.stderr.write(JSON.stringify({ error: e instanceof Error ? e.message : String(e), code: "INTERNAL_ERROR" }) + "\n")
    process.exit(1)
  })
