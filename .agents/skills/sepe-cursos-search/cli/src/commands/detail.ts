import { excerpt, extractTitle, findPage, htmlFetch, stripTags } from "../helpers.js"

export interface DetailOpts {
  id: string
  format: "json" | "plain"
}

export async function runDetail(opts: DetailOpts): Promise<number> {
  const page = findPage(opts.id)
  if (!page) {
    process.stderr.write(
      JSON.stringify({ error: `Unknown SEPE page: ${opts.id}`, code: "BAD_ID" }) + "\n",
    )
    return 1
  }
  try {
    const html = await htmlFetch(page.url)
    if (!html) {
      process.stderr.write(JSON.stringify({ error: "Page not found", code: "NOT_FOUND" }) + "\n")
      return 1
    }
    const text = stripTags(html)
    const detail = {
      id: page.id,
      title: extractTitle(html, page.title),
      provider: "SEPE",
      ccaa: "España (nacional)",
      url: page.url,
      note: page.note,
      description: excerpt(text, page.title, 2000),
    }

    if (opts.format === "plain") {
      const lines = [detail.title, `${detail.provider} · ${detail.ccaa}`, "", detail.description || "", "", `URL: ${detail.url}`].filter(
        (l) => l !== "",
      )
      process.stdout.write(lines.join("\n") + "\n")
    } else {
      process.stdout.write(JSON.stringify(detail, null, 2) + "\n")
    }
    return 0
  } catch (e) {
    process.stderr.write(
      JSON.stringify({ error: e instanceof Error ? e.message : String(e), code: "DETAIL_FAILED" }) +
        "\n",
    )
    return 1
  }
}
