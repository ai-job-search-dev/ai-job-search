// Role detail view (#/role/:id): metadata, linked posting, company
// research, chronological events, and pack files. All third-party text is
// escaped or rendered through the safe markdown renderer.

import { escapeHtml, renderSafeMarkdown, safeHttpUrl } from "../lib/sanitize.mjs";
import { createApi } from "../lib/api.mjs";
import { renderJobCardHtml } from "./jobs.mjs";
import { fileUrl } from "../lib/api.mjs";

function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

/** A URL-safe slug for a company name (kv keys allow [A-Za-z0-9._-]). */
export function companySlug(company) {
  const slug = String(company ?? "")
    .normalize("NFC")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 128);
  return slug || "company";
}

export function roleCompText(role) {
  if (trim(role?.comp)) return trim(role.comp);
  const min = role?.comp_min;
  const max = role?.comp_max;
  if (min !== undefined && min !== null && min !== "" || max !== undefined && max !== null && max !== "") {
    const currency = trim(role?.comp_currency);
    const range =
      min !== undefined && min !== null && min !== "" && max !== undefined && max !== null && max !== ""
        ? `${min}–${max}`
        : `${min ?? max}`;
    return currency ? `${range} ${currency}` : range;
  }
  return "";
}

/** Metadata badges present on the role, in display order. */
export function roleBadges(role) {
  const fields = [
    ["Status", role?.status],
    ["Fit", role?.fit],
    ["Company", role?.company],
    ["Role", role?.role],
    ["Location", role?.location_mode],
    ["Work auth", role?.work_auth],
    ["Comp", roleCompText(role)],
    ["Validated", role?.validated_on],
  ];
  return fields
    .filter(([, value]) => value !== undefined && value !== null && String(value).trim() !== "")
    .map(([label, value]) => `<span class="badge">${esc(label)}: ${esc(value)}</span>`);
}

export function renderResearchHtml(value) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "string") {
    return `<div class="research">${renderSafeMarkdown(value)}</div>`;
  }
  if (typeof value === "object") {
    const rows = Object.entries(value)
      .filter(([, v]) => v !== null && v !== undefined && v !== "")
      .map(([key, v]) => {
        const text = typeof v === "object" ? JSON.stringify(v, null, 2) : String(v);
        return `<dt>${esc(key)}</dt><dd>${esc(text)}</dd>`;
      })
      .join("");
    return rows ? `<dl class="research">${rows}</dl>` : "";
  }
  return `<p>${esc(value)}</p>`;
}

export function renderRoleEventsHtml(events) {
  const list = Array.isArray(events) ? events : [];
  if (!list.length) return `<p class="empty">No events for this role.</p>`;
  const rows = list
    .map((event) => {
      const retractClass = trim(event?.type) === "retract" ? " class='retracted'" : "";
      return (
        `<tr${retractClass}><td class="num">${esc(event?.seq ?? "")}</td><td>${esc(event?.date || "")}</td>` +
        `<td>${esc(event?.type || "")}</td><td>${esc(event?.field || "")}</td><td>${esc(event?.value || "")}</td>` +
        `<td>${esc(event?.note || "")}</td><td>${esc(event?.artifact || "")}</td><td>${esc(event?.commit || "")}</td>` +
        `<td>${esc(event?.writer || "")}</td></tr>`
      );
    })
    .join("");
  return (
    `<div class="table-wrap"><table class="data"><thead><tr>` +
    `<th scope="col">Seq</th><th scope="col">Date</th><th scope="col">Type</th><th scope="col">Field</th>` +
    `<th scope="col">Value</th><th scope="col">Note</th><th scope="col">Artifact</th><th scope="col">Commit</th><th scope="col">Writer</th>` +
    `</tr></thead><tbody>${rows}</tbody></table></div>`
  );
}

export function renderPackFilesHtml(files, roleId) {
  const list = Array.isArray(files) ? files : [];
  if (!list.length) return "";
  const items = list
    .map((file) => {
      const doc = trim(file?.doc || file?.r2_key);
      const href = `#/packs/${esc(encodeURIComponent(roleId || file?.owner_id || ""))}`;
      return `<li><a href="${href}">${esc(doc)}</a> <span class="muted">(${esc(fileUrl(file?.r2_key || ""))})</span></li>`;
    })
    .join("");
  return `<section aria-labelledby="h-role-packs"><h3 id="h-role-packs">Pack files</h3><ul>${items}</ul></section>`;
}

/**
 * Pure role detail rendering. `job` is a /api/jobs entry (linked posting),
 * `research` the company_research kv value, `events` the role's events, and
 * `files` the pack's file rows.
 */
export function renderRoleHtml(role, { job = null, research = null, events = [], files = [] } = {}) {
  const safeRole = role && typeof role === "object" ? role : {};
  const title = trim(safeRole.role) || trim(safeRole.company) || String(safeRole.id || "Role");
  const badges = roleBadges(safeRole).join(" ");
  const url = safeHttpUrl(safeRole.url || safeRole.listing_url || "");
  const jobCard = job
    ? `<section aria-labelledby="h-role-job"><h3 id="h-role-job">Linked posting</h3>${renderJobCardHtml(job, { roles: [safeRole] })}</section>`
    : "";
  const researchHtml = renderResearchHtml(research);
  const researchCard = researchHtml
    ? `<section aria-labelledby="h-role-research"><h3 id="h-role-research">Company research</h3>${researchHtml}</section>`
    : "";
  const notes = trim(safeRole.notes)
    ? `<section aria-labelledby="h-role-notes"><h3 id="h-role-notes">Notes</h3><div>${renderSafeMarkdown(String(safeRole.notes))}</div></section>`
    : "";
  return [
    `<section aria-labelledby="h-role-title">`,
    `<h2 id="h-role-title">${esc(title)}</h2>`,
    safeRole.company ? `<p class="muted">${esc(safeRole.company)}</p>` : "",
    badges ? `<p class="badges">${badges}</p>` : "",
    url ? `<p><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">Posting</a></p>` : "",
    jobCard,
    researchCard,
    notes,
    `<section aria-labelledby="h-role-events"><h3 id="h-role-events">Events</h3>${renderRoleEventsHtml(events)}</section>`,
    renderPackFilesHtml(files, safeRole.id),
    `</section>`,
  ].join("");
}

/** Mount the role detail view; returns a cleanup function. */
export async function mountRole(container, roleId, { api = createApi() } = {}) {
  if (!container) return () => {};
  container.innerHTML = `<p class="muted">Loading role…</p>`;
  try {
    const role = await api.getRole(roleId);
    let job = null;
    if (trim(role?.job_key)) {
      try {
        job = await api.getJob(role.job_key);
      } catch {
        job = null;
      }
    }
    let research = null;
    try {
      const kv = await api.getKv("company_research", companySlug(role?.company));
      research = kv?.value ?? null;
    } catch {
      research = null;
    }
    let events = [];
    try {
      const data = await api.getEvents({ id: role?.id || roleId, limit: 500 });
      events = Array.isArray(data?.events) ? data.events : [];
    } catch {
      events = [];
    }
    let files = [];
    try {
      const data = await api.getFiles({ owner_kind: "role", owner_id: role?.id || roleId });
      files = Array.isArray(data?.files) ? data.files : [];
    } catch {
      files = [];
    }
    container.innerHTML = renderRoleHtml(role, { job, research, events, files });
  } catch (error) {
    container.innerHTML = `<p class="empty">Could not load role: ${esc(error?.message || error)}</p>`;
  }
  return () => {};
}
