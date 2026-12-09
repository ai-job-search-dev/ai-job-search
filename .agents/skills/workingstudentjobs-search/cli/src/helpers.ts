// Data source: workingstudentjobs.de's free public Jobs API (https://www.workingstudentjobs.de/developers,
// OpenAPI 3.1 at /openapi.json). No key. The site's terms (section 5) forbid automated scraping
// "except through the public API (section 6)", so this CLI talks to /api/v1/ ONLY and never
// requests an HTML page, the /apply/ redirect or the /go/ links (both disallowed by robots.txt).
//
// The API has no keyword search: it filters by city, field, type, language, working mode and
// first-seen date server-side. Keywords are matched client-side over the pages this CLI walks.

export const HOST = "www.workingstudentjobs.de"
export const API_BASE = `https://${HOST}/api/v1`
/** The app name the API asks every client to send as `ref`, so the site can reach the maintainers before changes. */
export const REF = "ai-job-search"
const UA = "Mozilla/5.0 (compatible; workingstudentjobs-cli/1.0)"

export const FIELDS = [
  "tech", "finance", "marketing", "operations", "hr", "design", "legal", "engineering",
  "research", "consulting", "logistics", "healthcare", "education", "sales", "gastronomy-hospitality",
] as const
export const TYPES = ["working_student", "internship"] as const
export const LANGUAGES = ["en", "de"] as const
export const REMOTE_MODES = ["remote", "hybrid", "onsite"] as const

/** The API's page-size ceiling. */
export const API_PAGE_SIZE = 300

export function writeError(error: string, code: string): void {
  process.stderr.write(JSON.stringify({ error, code }) + "\n")
}

export class ApiError extends Error {
  constructor(message: string, public code: string) {
    super(message)
  }
}

/** True only for an https URL under /api/v1/ on the site's own host. Every request goes through this check. */
export function isApiUrl(input: string): boolean {
  try {
    const u = new URL(input)
    return (
      u.protocol === "https:" &&
      u.hostname === HOST &&
      !u.username &&
      !u.password &&
      (u.port === "" || u.port === "443") &&
      u.pathname.startsWith("/api/v1/") &&
      !u.pathname.includes("..")
    )
  } catch {
    return false
  }
}

function assertApiUrl(url: string): void {
  if (!isApiUrl(url)) {
    throw new ApiError(`Refusing to request ${url.slice(0, 120)}: only ${API_BASE}/ is allowed`, "HOST_REFUSED")
  }
}

/** Resolve a redirect target and check it BEFORE any request is made to it. */
export function nextRedirectUrl(current: string, location: string | null): string {
  if (!location) throw new ApiError("Redirect without a Location header", "BAD_REDIRECT")
  const next = new URL(location, current).href
  assertApiUrl(next)
  return next
}

/**
 * Characters a reader of the posting never sees but a model reading this output does:
 * C0/C1 controls other than tab, newline and carriage return, the soft hyphen, bidi
 * marks/embeddings/overrides/isolates, zero-width characters and invisible operators, the BOM,
 * variation selectors, and Unicode tag characters. Copied from linkedin-search.
 */
const INVISIBLE_CHARS =
  /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u00AD\u061C\u180E\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFE00-\uFE0F\uFEFF\u{E0000}-\u{E007F}\u{E0100}-\u{E01EF}]/gu

/** Strip INVISIBLE_CHARS from every string in a result, recursively: the CLI's output boundary. */
export function stripInvisible<T>(value: T): T {
  if (typeof value === "string") return value.replace(INVISIBLE_CHARS, "") as T
  if (Array.isArray(value)) return value.map(stripInvisible) as T
  if (value !== null && typeof value === "object" && Object.getPrototypeOf(value) === Object.prototype) {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, stripInvisible(v)])) as T
  }
  return value
}

/** Flatten line breaks and tabs for one-line table/plain output. */
export function oneLine(text: string): string {
  return text.replace(/[\t\r\n]+/g, " ")
}

export interface FetchResult {
  status: number
  body: unknown
}

/**
 * GET JSON from the API with backoff and jitter on 429/5xx (honouring Retry-After, capped),
 * redirects followed by hand so each target is checked first. 404 and 410 are returned, not
 * thrown, so callers can report NOT_FOUND / CLOSED. A 400 becomes an ApiError carrying the
 * API's own message.
 */
export async function apiGet(
  startUrl: string,
  opts: { baseDelayMs?: number; maxRetries?: number } = {},
): Promise<FetchResult> {
  let url = startUrl
  assertApiUrl(url)
  const maxRetries = opts.maxRetries ?? 6
  const base = opts.baseDelayMs ?? 500
  let delay = base
  let retries = 0
  let redirects = 0
  for (;;) {
    const response = await fetch(url, {
      headers: { "User-Agent": UA, Accept: "application/json" },
      redirect: "manual",
      signal: AbortSignal.timeout(20000),
    })
    if (response.status >= 300 && response.status < 400 && response.status !== 304) {
      if (++redirects > 5) throw new ApiError("Too many redirects", "BAD_REDIRECT")
      url = nextRedirectUrl(url, response.headers.get("location"))
      continue
    }
    if (response.status === 429 || response.status >= 500) {
      if (retries++ >= maxRetries) {
        throw new ApiError(`Request failed: ${response.status} ${response.statusText}`, response.status === 429 ? "RATE_LIMITED" : "SERVER_ERROR")
      }
      const retryAfter = Number(response.headers.get("retry-after"))
      const wait = Number.isFinite(retryAfter) && retryAfter > 0
        ? Math.min(retryAfter * 1000, 60000)
        : delay + Math.floor(Math.random() * base)
      await new Promise((r) => setTimeout(r, wait))
      delay = Math.min(delay * 2, base * 16)
      continue
    }
    if (response.status === 404 || response.status === 410) return { status: response.status, body: null }
    let body: unknown = null
    try {
      body = await response.json()
    } catch {
      throw new ApiError(`Expected JSON, got ${response.headers.get("content-type") ?? "nothing"} (HTTP ${response.status})`, "PARSE_FAILED")
    }
    if (!response.ok) {
      const err = (body as { error?: { code?: string; message?: string } } | null)?.error
      throw new ApiError(err?.message ?? `Request failed: ${response.status}`, err?.code ? `API_${err.code.toUpperCase()}` : "REQUEST_FAILED")
    }
    return { status: response.status, body }
  }
}

// ---------- API shapes (subset of components.schemas.Job in /openapi.json) ----------

export interface ApiJob {
  id: string
  slug: string
  title: string
  url: string
  apply_url: string
  company: { name: string; slug: string; url: string; website_domain: string | null } | null
  location: { city: string; state: string | null; state_code: string | null; country_code: string; postal_code: string | null } | null
  types: string[]
  field: string | null
  sub_field: string | null
  working_mode: string
  salary: { min: number | null; max: number | null; currency: string; period: string | null } | null
  skills: string[]
  languages: { german: string; english: string }
  sponsored: boolean
  details: Record<string, unknown> | null
  posted_at: string | null
  first_seen_at: string | null
  expires_at: string | null
}

export interface ApiList {
  data: ApiJob[]
  links: { self: string; next?: string | null }
  meta: { limit: number; count: number }
}

export interface ListFilters {
  cities?: string[]
  fields?: string[]
  types?: string[]
  language?: string
  remote?: string[]
  jobageDays?: number
}

/** Turn a city name into the slug form the API's `city` filter takes ("Frankfurt am Main" -> "frankfurt-am-main"). */
export function citySlug(name: string): string {
  return name.trim().toLowerCase().replace(/\s+/g, "-")
}

/** Build the first list URL. Later pages come from `links.next`, never built by hand (the API asks for that). */
export function buildListUrl(f: ListFilters, now: Date = new Date()): string {
  const p = new URLSearchParams()
  p.set("limit", String(API_PAGE_SIZE))
  if (f.cities?.length) p.set("city", f.cities.map(citySlug).join(","))
  if (f.fields?.length) p.set("field", f.fields.join(","))
  if (f.types?.length) p.set("type", f.types.join(","))
  if (f.language) p.set("language", f.language)
  if (f.remote?.length) p.set("remote", f.remote.join(","))
  if (f.jobageDays !== undefined) {
    p.set("since", new Date(now.getTime() - f.jobageDays * 86400000).toISOString())
  }
  p.set("ref", REF)
  return `${API_BASE}/jobs?${p.toString()}`
}

/** Lowercase and fold German umlauts/ß and other diacritics, so "muenchen", "münchen" and "Munchen" compare equal-ish. */
export function fold(text: string): string {
  return text
    .toLowerCase()
    .replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss")
    .normalize("NFKD")
    .replace(/[\u0300-\u036F]/g, "")
}

/** Drop one matching pair of surrounding quotes: `"data engineer"` and `'data engineer'` both mean the phrase. */
export function normalizeQuery(query: string): string {
  const q = query.trim()
  const m = q.match(/^(["'])(.*)\1$/s)
  return (m ? m[2]! : q).trim()
}

/** Client-side keyword match: one case- and umlaut-insensitive substring over title, company, skills and sub-field. */
export function matchesQuery(job: ApiJob, query: string | undefined): boolean {
  if (!query) return true
  const q = fold(normalizeQuery(query))
  if (!q) return true
  const hay = [job.title, job.company?.name ?? "", job.sub_field ?? "", ...(job.skills ?? [])]
  return hay.some((h) => fold(h).includes(q))
}

export interface JobCard {
  id: string
  title: string
  company: string | null
  location: string | null
  date: string | null
  url: string
  types: string[]
  field: string | null
  subField: string | null
  workingMode: string | null
  german: string | null
  english: string | null
  salary: string | null
  skills: string[]
  sponsored: boolean
}

export function formatSalary(s: ApiJob["salary"]): string | null {
  if (!s || (s.min === null && s.max === null)) return null
  const range = s.min !== null && s.max !== null && s.min !== s.max ? `${s.min}-${s.max}` : String(s.min ?? s.max)
  return `${range} ${s.currency}${s.period ? `/${s.period}` : ""}`
}

export function formatLocation(l: ApiJob["location"]): string | null {
  if (!l) return null
  return [l.city, l.state].filter((x, i, a) => x && a.indexOf(x) === i).join(", ") || null
}

export function toCard(j: ApiJob): JobCard {
  return {
    id: j.id,
    title: j.title,
    company: j.company?.name ?? null,
    location: formatLocation(j.location),
    date: j.posted_at ?? j.first_seen_at ?? null,
    url: j.url,
    types: j.types ?? [],
    field: j.field ?? null,
    subField: j.sub_field ?? null,
    workingMode: j.working_mode ?? null,
    german: j.languages?.german ?? null,
    english: j.languages?.english ?? null,
    salary: formatSalary(j.salary),
    skills: j.skills ?? [],
    sponsored: Boolean(j.sponsored),
  }
}

export interface JobDetail extends JobCard {
  description: null
  descriptionNote: string
  companyWebsite: string | null
  firstSeen: string | null
  expires: string | null
  details: Record<string, unknown> | null
}

export const DESCRIPTION_NOTE =
  "The Jobs API carries no full description or original posting link (by design). Read the full text on the job page at `url`."

export function toDetail(j: ApiJob): JobDetail {
  return {
    ...toCard(j),
    description: null,
    descriptionNote: DESCRIPTION_NOTE,
    companyWebsite: j.company?.website_domain ?? null,
    firstSeen: j.first_seen_at ?? null,
    expires: j.expires_at ?? null,
    details: j.details ?? null,
  }
}

export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
