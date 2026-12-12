import { htmlFetch, PAGES, parseSepePage, type SepeCourseResult } from "../helpers.js"

export interface SearchOpts {
  query?: string
  limit?: number
  format: "json" | "table" | "plain"
}

export async function collectResults(query: string, limit: number): Promise<SepeCourseResult[]> {
  const scored: Array<{ result: SepeCourseResult; score: number; order: number }> = []
  for (const [order, page] of PAGES.entries()) {
    let html = ""
    try {
      html = await htmlFetch(page.url)
    } catch {
      continue // one framework page failing must not lose the others
    }
    if (!html) continue
    const result = parseSepePage(page, html, query)
    const matched = result.matched_terms ?? []
    // The specialties catalogue is the SEPE's searchable entry point: it is
    // always a result (it is where a specialty search happens), ranked by
    // how well this query matches its page like everything else.
    const isCatalogue = page.id === "catalogo-especialidades"
    if (matched.length === 0 && !isCatalogue) continue
    const score = matched.length + (isCatalogue ? 0.5 : 0)
    scored.push({ result, score, order })
  }
  return scored
    .sort((a, b) => b.score - a.score || a.order - b.order)
    .slice(0, Math.max(0, limit))
    .map((s) => s.result)
}

export async function runSearch(opts: SearchOpts): Promise<number> {
  if (!opts.query) {
    process.stderr.write(JSON.stringify({ error: "--query is required", code: "BAD_QUERY" }) + "\n")
    return 1
  }
  try {
    const results = await collectResults(opts.query, opts.limit ?? 5)

    if (opts.format === "table") {
      if (results.length === 0) {
        process.stdout.write("No results.\n")
      } else {
        const rows = results.map((r) => {
          const title = (r.title || "").slice(0, 38).padEnd(38)
          const provider = (r.provider || "—").slice(0, 10).padEnd(10)
          return `${r.id.padEnd(28)} ${title} ${provider} ${r.ccaa}`
        })
        const header =
          "ID".padEnd(28) + " " + "TITLE".padEnd(38) + " " + "PROVIDER".padEnd(10) + " CCAA"
        process.stdout.write([header, "-".repeat(header.length), ...rows].join("\n") + "\n")
      }
    } else if (opts.format === "plain") {
      process.stdout.write(
        results
          .map(
            (r) =>
              `${r.title}\n  ${r.provider} · ${r.ccaa}\n  id: ${r.id}\n  ${r.url}`,
          )
          .join("\n\n") + "\n",
      )
    } else {
      process.stdout.write(
        JSON.stringify({ meta: { count: results.length, query: opts.query }, results }, null, 2) +
          "\n",
      )
    }
    return 0
  } catch (e) {
    process.stderr.write(
      JSON.stringify({ error: e instanceof Error ? e.message : String(e), code: "SEARCH_FAILED" }) +
        "\n",
    )
    return 1
  }
}
