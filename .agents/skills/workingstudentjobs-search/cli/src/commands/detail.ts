import {
  API_BASE, apiGet, ApiError, oneLine, REF, stripInvisible, toDetail, UUID_RE, writeError,
  type ApiJob, type JobDetail,
} from "../helpers.js"

export interface DetailOpts {
  id: string
  format: "json" | "plain"
}

/** Accept a bare job id (UUID) or this API's own job URL; anything else is refused. */
export function toJobId(input: string): string | null {
  const s = input.trim()
  if (UUID_RE.test(s)) return s.toLowerCase()
  try {
    const u = new URL(s)
    const m = u.pathname.match(/^\/api\/v1\/jobs\/([0-9a-f-]{36})\/?$/i)
    if (u.protocol === "https:" && u.hostname === "www.workingstudentjobs.de" && m && UUID_RE.test(m[1]!)) {
      return m[1]!.toLowerCase()
    }
  } catch {
    // not a URL
  }
  return null
}

function fmt(v: unknown): string {
  if (v === null || v === undefined) return ""
  if (Array.isArray(v)) return v.map(fmt).filter(Boolean).join(", ")
  if (typeof v === "object") {
    const o = v as Record<string, unknown>
    if ("min" in o || "max" in o) {
      const lo = o.min ?? null, hi = o.max ?? null
      return lo === null && hi === null ? "" : lo === hi || hi === null ? String(lo) : lo === null ? `up to ${hi}` : `${lo}-${hi}`
    }
    if ("level" in o || "cefr" in o) return [o.level, o.cefr].filter(Boolean).join(" ")
    if ("asap" in o || "date" in o) return o.asap ? "asap" : String(o.date ?? "")
    return Object.entries(o).map(([k, x]) => `${k}: ${fmt(x)}`).join("; ")
  }
  return String(v)
}

function renderPlain(job: JobDetail): string {
  const lines = [
    oneLine(job.title),
    `${oneLine(job.company || "-")} · ${oneLine(job.location || "-")} · ${job.workingMode || "-"}`,
    "",
    `Type: ${job.types.join(", ") || "-"}`,
    `Field: ${job.field || "-"}${job.subField ? ` / ${job.subField}` : ""}`,
    `Languages: German ${job.german || "-"}, English ${job.english || "-"}`,
    job.salary ? `Salary: ${job.salary}` : null,
    job.skills.length ? `Skills: ${oneLine(job.skills.join(", "))}` : null,
    job.date ? `Posted: ${job.date}` : null,
    job.expires ? `Expires: ${job.expires}` : null,
    job.companyWebsite ? `Company website: ${job.companyWebsite}` : null,
  ].filter((l): l is string => l !== null)
  if (job.details) {
    const d = Object.entries(job.details)
      .map(([k, v]) => [k.replace(/_/g, " "), fmt(v)] as const)
      .filter(([, v]) => v !== "")
      .map(([k, v]) => `  ${k}: ${oneLine(v)}`)
    if (d.length) lines.push("", "Requirements and conditions (from the posting, AI-extracted by the site):", ...d)
  }
  lines.push("", job.descriptionNote, `URL: ${job.url}`)
  return lines.join("\n")
}

export async function runDetail(opts: DetailOpts): Promise<number> {
  const id = toJobId(opts.id)
  if (!id) {
    writeError(
      `"${opts.id.slice(0, 80)}" is not a workingstudentjobs.de job id. Pass the "id" field (a UUID) from a search result.`,
      "BAD_ID",
    )
    return 1
  }
  try {
    const { status, body } = await apiGet(`${API_BASE}/jobs/${id}?ref=${REF}`)
    if (status === 404) {
      writeError("No public job with this id", "NOT_FOUND")
      return 1
    }
    if (status === 410) {
      writeError("This job is closed (HTTP 410)", "CLOSED")
      return 1
    }
    const raw = (body as { data?: ApiJob } | null)?.data
    if (!raw || typeof raw.id !== "string") {
      writeError("Unexpected response: no job data", "PARSE_FAILED")
      return 1
    }
    const job = stripInvisible(toDetail(raw))
    process.stdout.write((opts.format === "plain" ? renderPlain(job) : JSON.stringify(job, null, 2)) + "\n")
    return 0
  } catch (e) {
    writeError(e instanceof Error ? e.message : String(e), e instanceof ApiError ? e.code : "DETAIL_FAILED")
    return 1
  }
}
