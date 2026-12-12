// Data source: sepe.es official training framework pages (static HTML).
// The SEPE publishes the national training framework (iniciativas, the
// Catálogo de Especialidades Formativas, the entities register, FUNDAE);
// scheduled course editions are managed by the CCAA employment services
// (unemployed) and FUNDAE (employed). This CLI searches those framework
// pages and returns them as course entry points - fields a framework page
// does not state (dates, modality, hours, price) stay null, never invented.
//
// Personal use only. Identifies itself honestly and keeps volume low:
// one fetch per framework page per search, no retries on 4xx.

export interface SepePage {
  id: string
  title: string
  url: string
  /** Why this page matters for a course search, in one line. */
  note: string
}

export interface SepeCourseResult {
  id: string
  title: string
  provider: string
  // Aliases of the job-portal Step 2 contract (company/date/location/url),
  // which every *-search CLI in .agents/skills/ emits; /courses reads the
  // course fields below, /scrape must never treat this portal as a job board.
  company: string
  date: string | null
  location: string
  ccaa: string
  province: string | null
  modality: string | null
  hours: number | null
  start_date: string | null
  enrol_deadline: string | null
  cost: string | null
  certificate: boolean | null
  url: string
  description: string | null
  matched_terms?: string[]
}

export const UA = "Mozilla/5.0 (compatible; ai-job-search-cursos/1.0)"
export const BASE_URL = "https://www.sepe.es/HomeSepe/formacion-trabajo.html"

/** The SEPE's searchable national entry point (its e-office flow). */
export const CATALOG_SEARCH_URL =
  "https://sede.sepe.gob.es/FOET_CATALOGO_EEFF_SEDE/flows/main?execution=e1s1"

/** Framework pages, in the order a course search should consider them. */
export const PAGES: SepePage[] = [
  {
    id: "iniciativas-formacion",
    title: "Iniciativas de la formación en el trabajo",
    url: "https://www.sepe.es/HomeSepe/formacion-trabajo/iniciativas-formacion-trabajo.html",
    note: "Ofertas formativas para ocupados (FUNDAE) y para desempleados (servicios de empleo de las CCAA)",
  },
  {
    id: "catalogo-especialidades",
    title: "Catálogo de Especialidades Formativas",
    url: "https://www.sepe.es/HomeSepe/formacion-trabajo/catalogo-especialidades-formativas.html",
    note: `Buscador oficial en la sede del SEPE: ${CATALOG_SEARCH_URL}`,
  },
  {
    id: "sistema-formacion",
    title: "¿Qué es el Sistema de Formación en el trabajo?",
    url: "https://www.sepe.es/HomeSepe/formacion-trabajo/sistema-formacion-trabajo.html",
    note: "Marco general del sistema de formación profesional para el empleo",
  },
  {
    id: "fundae",
    title: "Fundación Estatal para la Formación en el Empleo (FUNDAE)",
    url: "https://www.sepe.es/HomeSepe/formacion-trabajo/fundacion-estatal-formacion-empleo.html",
    note: "Oferta formativa para personas trabajadoras ocupadas, gestionada por FUNDAE y el SEPE",
  },
  {
    id: "registro-entidades-formacion",
    title: "Registro Estatal de Entidades de Formación",
    url: "https://www.sepe.es/HomeSepe/formacion-trabajo/registro-estatal-entidades-formacion.html",
    note: "Entidades acreditadas para impartir formación para el empleo",
  },
]

/** Fetch HTML with exponential backoff on 429/5xx. Returns "" on a 404. */
export async function htmlFetch(url: string): Promise<string> {
  const maxRetries = 4
  let delay = 500
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const response = await fetch(url, {
      headers: {
        "User-Agent": UA,
        Accept: "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
      },
      redirect: "follow",
      signal: AbortSignal.timeout(15000),
    })
    if (response.status === 429 || response.status >= 500) {
      if (attempt === maxRetries) {
        throw new Error(`Request failed: ${response.status} ${response.statusText}`)
      }
      const jitter = Math.floor(Math.random() * 500)
      await new Promise((r) => setTimeout(r, delay + jitter))
      delay = Math.min(delay * 2, 8000)
      continue
    }
    if (response.status === 404) return ""
    if (!response.ok) {
      throw new Error(`Request failed: ${response.status} ${response.statusText}`)
    }
    return response.text()
  }
  throw new Error("Request failed after max retries")
}

export function stripTags(html: string): string {
  return html
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;|&#160;/g, " ")
    .replace(/&#(\d+);/g, (_m, code) => String.fromCharCode(Number(code)))
    .replace(/&aacute;/g, "á").replace(/&Aacute;/g, "Á")
    .replace(/&eacute;/g, "é").replace(/&Eacute;/g, "É")
    .replace(/&iacute;/g, "í").replace(/&Iacute;/g, "Í")
    .replace(/&oacute;/g, "ó").replace(/&Oacute;/g, "Ó")
    .replace(/&uacute;/g, "ú").replace(/&Uacute;/g, "Ú")
    .replace(/&ntilde;/g, "ñ").replace(/&Ntilde;/g, "Ñ")
    .replace(/&uuml;/g, "ü").replace(/&Uuml;/g, "Ü")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/\s+/g, " ")
    .trim()
}

/** Lowercase + strip accents, so "formacion" matches "Formación". */
export function normalize(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
}

export function queryTerms(query: string): string[] {
  return normalize(query).split(/\s+/).filter((t) => t.length > 1)
}

/** Which query terms appear in `haystack` (accent-insensitive). */
export function matchedTerms(query: string, haystack: string): string[] {
  const text = normalize(haystack)
  return queryTerms(query).filter((t) => text.includes(t))
}

export function extractTitle(html: string, fallback: string): string {
  const match = html.match(/<title[^>]*>([^<]+)<\/title>/i)
  if (!match) return fallback
  const title = match[1].replace(/\s*\|\s*Servicio Público de Empleo Estatal\s*$/i, "").trim()
  return title || fallback
}

/** Short excerpt of `text` around the first matched term (or the head). */
export function excerpt(text: string, query: string, length = 320): string {
  const terms = queryTerms(query)
  const lower = normalize(text)
  let index = -1
  for (const term of terms) {
    const at = lower.indexOf(term)
    if (at !== -1 && (index === -1 || at < index)) index = at
  }
  if (index === -1) return text.slice(0, length)
  const start = Math.max(0, index - 80)
  const slice = text.slice(start, start + length).trim()
  return `${start > 0 ? "…" : ""}${slice}${start + length < text.length ? "…" : ""}`
}

/** Build one course-entry result from a fetched framework page. */
export function parseSepePage(page: SepePage, html: string, query: string): SepeCourseResult {
  const text = stripTags(html)
  const matched = matchedTerms(query, `${page.title} ${page.note} ${text}`)
  return {
    id: page.id,
    title: extractTitle(html, page.title),
    provider: "SEPE",
    company: "SEPE",
    date: null,
    location: "España (nacional)",
    ccaa: "España (nacional)",
    province: null,
    modality: null,
    hours: null,
    start_date: null,
    enrol_deadline: null,
    cost: null,
    certificate: null,
    url: page.url,
    description: excerpt(text, query),
    matched_terms: matched,
  }
}

export function findPage(idOrUrl: string): SepePage | null {
  const wanted = idOrUrl.trim().toLowerCase()
  return (
    PAGES.find((p) => p.id === wanted || p.url.toLowerCase() === wanted) ||
    PAGES.find((p) => p.url.toLowerCase().includes(wanted)) ||
    null
  )
}
