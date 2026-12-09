# workingstudentjobs.de Jobs API - URL Reference

Official, documented, free public API. No key. Docs: https://www.workingstudentjobs.de/developers.
OpenAPI 3.1: https://www.workingstudentjobs.de/openapi.json. Everything below was verified live on
2026-12-08.

## Access and terms

| | |
|---|---|
| Base | `https://www.workingstudentjobs.de/api/v1` |
| Auth | none |
| `ref` | `ref=<app>` on every request is "strongly recommended" so the site can reach maintainers before changes. Without it, replies carry a reminder in `meta.notice` and the `X-API-Notice` header. This CLI sends `ref=ai-job-search`. Pattern `^[A-Za-z0-9._-]{1,64}$`. |
| Rate limit | 60 requests/minute/IP. On 429 wait `Retry-After` seconds. Headers: `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`. |
| Caching | Responses cached up to 1 hour; `ETag` / `If-None-Match` supported (304). |
| Stability | v1 stable since 2026-11-07, additive changes only; stays 6 months after a v2 ships. |
| User-Agent | `Mozilla/5.0 (compatible; workingstudentjobs-cli/1.0)` - accepted. |

**Terms** (https://www.workingstudentjobs.de/terms, "Last updated: October 2026"):
- Section 5: prohibits "automated scraping or data extraction beyond normal browsing, **except
  through the public API (section 6)**".
- Section 6: the API may be used free of charge, including in commercial apps, provided as is.
  Conditions: show each job with the `url` or `apply_url` the API returns as its link; do not use
  it to re-host the listings as a competing job board; do not get around the rate limit (e.g. by
  spreading requests over many IPs). No rights are granted in third-party job content. The site may
  change, limit or end the API and may block access that breaks these conditions.

**robots.txt** (fetched 2026-12-08): `User-agent: *` - `Allow: /`, `Disallow: /admin/`,
`Disallow: /api/`, **`Allow: /api/v1/jobs$`**, `Disallow: /apply/`, `Disallow: /cdn-cgi/`,
`Disallow: /go/`. Named AI agents (ClaudeBot, Claude-User, GPTBot, ...) get `Allow: /` with only
`/apply/` and `/go/` disallowed. `Content-Signal: ai-train=yes, search=yes, ai-input=yes`.
`llms.txt` says: "Use this instead of scraping pages."

The CLI only requests `/api/v1/jobs` and `/api/v1/jobs/{id}`, never HTML pages, `/apply/` or `/go/`.

## List jobs

```
GET /api/v1/jobs
```

| Param | Meaning |
|---|---|
| `limit` | 1-300, default 100. The CLI uses 300. |
| `cursor` | Opaque. Follow `links.next`; never build it. |
| `city` | City slugs, comma separated, max 20 (`/api/v1/cities` lists them with counts). German spellings of big cities (`muenchen`, `koeln`, `nuernberg`, `hannover`, `braunschweig`) work, with or without umlauts. |
| `field` | Comma list, max 15: `tech, finance, marketing, operations, hr, design, legal, engineering, research, consulting, logistics, healthcare, education, sales, gastronomy-hospitality`. Unknown value -> 400 `invalid_parameter`. |
| `type` | `working_student`, `internship` (comma list). |
| `language` | `en` (English is enough) or `de` (German required). |
| `remote` | `remote`, `hybrid`, `onsite` (comma list). |
| `since` | ISO 8601 date or date-time; jobs **first seen** at or after it. For syncing the API suggests last poll minus 72 h, dedupe by id. |
| `ref` | App name, see above. |

**No keyword parameter.** The website's `q` search is not in the API, so keywords are matched
client-side.

Response:

```
{
  "data": [ Job, ... ],                       // newest first
  "links": { "self": "...", "next": "...?cursor=..." },   // next absent on the last page
  "meta": { "limit": 300, "count": 28, "api_version": "1.0", "notice"?: "..." }
}
```

No total count is reported. Observed: `field=tech&city=berlin&since=<14 days>` -> 27-28 jobs on
one page; `field=tech&since=<7 days>` -> 301 jobs over two pages.

## One job

```
GET /api/v1/jobs/{id}        // id is a UUID
```

`{ "data": Job, "meta": {...} }`. **301** = merged into another live listing (follow `Location`,
which stays under `/api/v1/jobs/`). **404** `{"error":{"code":"not_found","message":"No job with this id."}}`.
**410** = closed.

## Job object (fields used by the CLI)

| Field | Notes |
|---|---|
| `id` | UUID |
| `slug`, `title` | |
| `url` | Job page on the site, keeps `ref`. Used as the result URL. |
| `apply_url` | `/apply/<id>` redirect to the employer. robots.txt-disallowed; not emitted. |
| `company` | `{ name, slug, url, logo_url, website_domain }` or null |
| `location` | `{ city, city_slug, state, state_code, country_code, postal_code, latitude, longitude }` or null |
| `types` | `["working_student"]`, `["internship"]` or both |
| `field`, `sub_field` | e.g. `tech` / `software-engineering`, `ai-ml` |
| `working_mode` | `remote`, `hybrid`, `onsite` |
| `salary` | `{ min, max, currency, period }` or null |
| `skills` | string array (AI-extracted) |
| `languages` | `{ german: required\|optional\|not_required, english: required\|not_required }` |
| `sponsored` | paid listing |
| `details` | null in list responses; filled by `/jobs/{id}`: `study_fields`, `study_fields_or_comparable`, `study_levels`, `min_semester`, `enrolment`, `german_level`, `english_level`, `other_languages`, `hours_per_week`, `start`, `duration_months`, `internship_type`, `remote_days_max`, `benefits`, `cover_letter`, `transcripts`, `prior_experience` |
| `posted_at`, `first_seen_at`, `expires_at` | ISO date-times |

**Not in the API:** the full description and the original posting link (stated in `llms.txt`).

## Errors

`{"error":{"code","message"}}` with 400 (`invalid_parameter`), 404 (`not_found`), 429.
The CLI maps the API code to `API_<CODE>` on stderr, e.g. `API_INVALID_PARAMETER`.
