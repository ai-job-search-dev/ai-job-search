import {
  apiGet, ApiError, buildListUrl, matchesQuery, oneLine, stripInvisible, toCard, writeError,
  type ApiList, type JobCard, type ListFilters,
} from "../helpers.js"

export interface SearchOpts extends ListFilters {
  query?: string
  page: number
  limit?: number
  scanPages: number
  format: "json" | "table" | "plain"
}

export interface SearchResult {
  meta: {
    count: number
    page: number
    perPage: number
    matched: number
    scanned: number
    pagesFetched: number
    exhaustive: boolean
  }
  results: JobCard[]
}

const DEFAULT_PAGE_SIZE = 50

/**
 * Walk the API's pages (newest first, 300 jobs each, following `links.next`) and collect jobs
 * that match the keyword query. Stops once it has enough matches for the requested page, when
 * the API has no next page, or after `scanPages` API pages - whichever comes first.
 * `meta.matched` is the complete match count only when `meta.exhaustive` is true.
 */
export async function collect(opts: SearchOpts, now: Date = new Date()): Promise<SearchResult> {
  const perPage = opts.limit ?? DEFAULT_PAGE_SIZE
  const want = opts.page * perPage
  const matches: JobCard[] = []
  let url: string | null = buildListUrl(opts, now)
  let scanned = 0
  let pagesFetched = 0
  let exhaustive = false

  while (url && pagesFetched < opts.scanPages) {
    const { status, body } = await apiGet(url)
    if (status === 404 || status === 410) throw new ApiError("The jobs list returned " + status, "NOT_FOUND")
    const list = body as ApiList
    if (!list || !Array.isArray(list.data)) throw new ApiError("Unexpected response: no data array", "PARSE_FAILED")
    pagesFetched++
    scanned += list.data.length
    for (const job of list.data) {
      if (matchesQuery(job, opts.query)) matches.push(toCard(job))
    }
    url = list.links?.next ?? null
    if (!url) exhaustive = true
    // An unfiltered query can stop as soon as the page is full; a keyword query keeps going
    // only until it has enough matches, so a normal call stays at one or two requests.
    if (matches.length >= want && perPage > 0) break
    if (perPage === 0) break
  }

  const start = (opts.page - 1) * perPage
  return {
    meta: { count: 0, page: opts.page, perPage, matched: matches.length, scanned, pagesFetched, exhaustive },
    results: matches.slice(start, start + perPage),
  }
}

function renderTable(cards: JobCard[]): string {
  if (cards.length === 0) return "No results."
  const cell = (s: string | null, w: number) => oneLine(s || "-").slice(0, w).padEnd(w)
  const header = "ID".padEnd(37) + "TITLE".padEnd(46) + "COMPANY".padEnd(26) + "LOCATION".padEnd(22) + "MODE".padEnd(8) + "DE".padEnd(13) + "DATE"
  const rows = cards.map((c) =>
    c.id.padEnd(37) + cell(c.title, 45) + " " + cell(c.company, 25) + " " + cell(c.location, 21) + " " +
    cell(c.workingMode, 7) + " " + cell(c.german, 12) + " " + (c.date ?? "-").slice(0, 10),
  )
  return [header, "-".repeat(header.length), ...rows].join("\n")
}

function renderPlain(cards: JobCard[]): string {
  if (cards.length === 0) return "No results."
  return cards
    .map((c) => {
      const lines = [
        oneLine(c.title),
        `  ${oneLine(c.company || "-")} · ${oneLine(c.location || "-")} · ${c.workingMode || "-"} · ${(c.date ?? "-").slice(0, 10)}`,
        `  ${c.types.join("/") || "-"} · ${c.field || "-"}${c.subField ? `/${c.subField}` : ""} · German: ${c.german || "-"} · English: ${c.english || "-"}${c.salary ? ` · ${c.salary}` : ""}`,
        c.skills.length ? `  skills: ${oneLine(c.skills.join(", "))}` : "",
        `  id: ${c.id}`,
        `  ${c.url}`,
      ]
      return lines.filter(Boolean).join("\n")
    })
    .join("\n\n")
}

export async function runSearch(opts: SearchOpts): Promise<number> {
  try {
    const res = stripInvisible(await collect(opts))
    res.meta.count = res.results.length
    if (opts.format === "table") process.stdout.write(renderTable(res.results) + "\n")
    else if (opts.format === "plain") process.stdout.write(renderPlain(res.results) + "\n")
    else process.stdout.write(JSON.stringify(res, null, 2) + "\n")
    return 0
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), e instanceof ApiError ? e.code : "SEARCH_FAILED")
    return 1
  }
}
