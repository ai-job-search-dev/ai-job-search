#!/usr/bin/env bun
// Self-contained CLI for searching SEPE (Servicio Público de Empleo Estatal)
// national training entry points - the framework pages behind free/subsidised
// training in Spain. No external CLI framework, so it runs anywhere `bun` is
// available with zero runtime dependencies.
//
// Personal use only. Identifies itself with the repo-convention UA
// "Mozilla/5.0 (compatible; ai-job-search-cursos/1.0)" and keeps volume low
// (one fetch per framework page per search).

import { runSearch, type SearchOpts } from "./commands/search.js"
import { runDetail, type DetailOpts } from "./commands/detail.js"

interface Flags {
  _: string[]
  [k: string]: string | boolean | string[]
}

function parseFlags(argv: string[]): Flags {
  const flags: Flags = { _: [] }
  const alias: Record<string, string> = { q: "query", n: "limit" }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a.startsWith("--") || a.startsWith("-")) {
      const key = alias[a.replace(/^-+/, "")] ?? a.replace(/^-+/, "")
      const next = argv[i + 1]
      if (next === undefined || next.startsWith("-")) {
        flags[key] = true
      } else {
        flags[key] = next
        i++
      }
    } else {
      ;(flags._ as string[]).push(a)
    }
  }
  return flags
}

export async function main(): Promise<void> {
  const flags = parseFlags(process.argv.slice(2))

  if (flags.help || flags.h) {
    console.log(`Usage: bun run src/cli.ts [search|detail] [options]

Options:
  --query <text> / -q <text>   Keywords for the SEPE training search (required for search)
  --limit <n> / -n <n>         Cap results emitted (default 5)
  --id <id-or-url>             Framework page id or SEPE URL (required for detail)
  --format json|table|plain    Output format (default json)
  --help / -h                  Show this help message`)
    process.exit(0)
  }

  const subcommand = flags._[0] || "search"

  if (subcommand === "search") {
    if (!flags.query) {
      console.error("Error: --query is required")
      process.exit(1)
    }
    const opts: SearchOpts = {
      query: String(flags.query),
      limit: flags.limit !== undefined ? Number(flags.limit) : undefined,
      format: (flags.format as "json" | "table" | "plain") || "json",
    }
    process.exit(await runSearch(opts))
  } else if (subcommand === "detail") {
    if (!flags.id) {
      console.error("Error: --id is required for detail command")
      process.exit(1)
    }
    const opts: DetailOpts = {
      id: String(flags.id),
      format: (flags.format as "json" | "plain") || "plain",
    }
    process.exit(await runDetail(opts))
  } else {
    console.error(`Error: unknown subcommand "${subcommand}". Use search or detail.`)
    process.exit(1)
  }
}

main().catch((e) => {
  console.error("Unhandled error:", e)
  process.exit(1)
})
