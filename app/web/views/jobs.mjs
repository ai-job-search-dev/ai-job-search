// Jobs view: ranked postings from /api/jobs. Posting-derived text
// (strengths, gaps, verdicts, URLs) is untrusted: always escaped or
// validated through safeHttpUrl before it reaches the DOM.

import { escapeHtml, safeHttpUrl } from "../lib/sanitize.mjs";
import { createApi } from "../lib/api.mjs";

function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

function entryOf(job) {
  return job && typeof job.entry === "object" && job.entry !== null ? job.entry : {};
}

export function jobTitle(job) {
  return trim(job?.title || entryOf(job).title);
}

export function jobCompany(job) {
  return trim(job?.company || entryOf(job).company);
}

export function jobScore(job) {
  const entry = entryOf(job);
  const candidates = [job?.rank_score, entry.rank_score, entry.score];
  for (const candidate of candidates) {
    if (typeof candidate === "number" && Number.isFinite(candidate)) return candidate;
  }
  return null;
}

export function jobVerdict(job) {
  const entry = entryOf(job);
  return trim(entry.rank_verdict || entry.verdict || job?.verdict || job?.status);
}

export function jobRemoteStatus(job) {
  const entry = entryOf(job);
  const remote = job?.remote_status ?? entry.remote_status ?? entry.workplace ?? entry.remote;
  if (typeof remote === "boolean") return remote ? "remote" : "";
  return trim(
    remote ||
      entry.location_verdict ||
      entry.location ||
      "",
  );
}

export function jobListingUrl(job) {
  const entry = entryOf(job);
  return safeHttpUrl(entry.url || entry.listing_url || job?.url || job?.listing_url || "");
}

/** Query params for GET /api/jobs from the filter state. */
export function buildJobsQuery({ status = "", minScore = "", remoteStatus = "", after = "", limit = "" } = {}) {
  const params = {};
  if (trim(status)) params.status = trim(status);
  const min = minScore === "" || minScore === null || minScore === undefined ? "" : String(minScore).trim();
  if (min !== "" && /^-?\d+$/.test(min)) params.min_score = min;
  if (trim(remoteStatus)) params.remote_status = trim(remoteStatus);
  if (trim(after)) params.after = trim(after);
  if (limit !== "" && limit !== null && limit !== undefined) params.limit = String(limit);
  return params;
}

/** Client-side text search over company, title, and key. */
export function filterJobsByText(jobs, query) {
  const q = String(query || "").trim().toLowerCase();
  const list = Array.isArray(jobs) ? jobs : [];
  if (!q) return [...list];
  return list.filter((job) => {
    const haystack = `${jobCompany(job)} ${jobTitle(job)} ${trim(job?.key)}`.toLowerCase();
    return haystack.includes(q);
  });
}

export function distinctValues(jobs, pick) {
  const values = new Set();
  for (const job of Array.isArray(jobs) ? jobs : []) {
    const value = trim(pick(job));
    if (value) values.add(value);
  }
  return [...values].sort((a, b) => a.localeCompare(b));
}

export function findLinkedRoleId(job, roles) {
  const jobKey = trim(job?.key);
  if (!jobKey) return null;
  const list = Array.isArray(roles) ? roles : Array.isArray(roles?.roles) ? roles.roles : [];
  for (const role of list) {
    if (!role || typeof role !== "object") continue;
    if (trim(role.job_key) === jobKey) return String(role.id);
    if (trim(role.id) === jobKey) return String(role.id);
  }
  return null;
}

function bulletList(items) {
  const list = (Array.isArray(items) ? items : []).map((item) => trim(item)).filter(Boolean);
  if (!list.length) return "";
  return `<ul>${list.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`;
}

export function renderJobCardHtml(job, { roles = [] } = {}) {
  const entry = entryOf(job);
  const title = jobTitle(job);
  const company = jobCompany(job);
  const score = jobScore(job);
  const verdict = jobVerdict(job);
  const remote = jobRemoteStatus(job);
  const url = jobListingUrl(job);
  const roleId = findLinkedRoleId(job, roles);
  const badges = [];
  if (score !== null) badges.push(`<span class="badge">Score ${esc(score)}</span>`);
  if (verdict) badges.push(`<span class="badge">${esc(verdict)}</span>`);
  if (remote) badges.push(`<span class="badge">${esc(remote)}</span>`);
  if (trim(job?.status) && trim(job.status) !== verdict) {
    badges.push(`<span class="badge">${esc(job.status)}</span>`);
  }
  const strengths = bulletList(entry.strengths);
  const gaps = bulletList(entry.gaps);
  return [
    `<article class="job-card panel">`,
    `<h3>${esc(title) || esc(job?.key || "")}</h3>`,
    company ? `<p class="muted">${esc(company)}</p>` : "",
    badges.length ? `<p class="badges">${badges.join(" ")}</p>` : "",
    url ? `<p><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">View listing</a></p>` : "",
    strengths ? `<h4>Strengths</h4>${strengths}` : "",
    gaps ? `<h4>Gaps</h4>${gaps}` : "",
    roleId
      ? `<p><a href="#/role/${esc(encodeURIComponent(roleId))}">View linked role</a></p>`
      : "",
    `</article>`,
  ].join("");
}

export function renderJobsHtml(jobsOrData, { roles = [], next = null, filters = {} } = {}) {
  const jobs = Array.isArray(jobsOrData) ? jobsOrData : jobsOrData?.jobs || [];
  const cursor = next ?? jobsOrData?.next ?? null;
  const visible = filterJobsByText(jobs, filters?.q || filters?.search || "");
  const statuses = distinctValues(jobs, (j) => j?.status || entryOf(j).status);
  const statusOpts = statuses
    .map((s) => `<option value="${esc(s)}"${filters?.status === s ? " selected" : ""}>${esc(s)}</option>`)
    .join("");
  const remoteOptions = ["remote", "hybrid", "onsite"]
    .map(
      (s) =>
        `<option value="${s}"${filters?.remote_status === s || filters?.remoteStatus === s ? " selected" : ""}>${s}</option>`,
    )
    .join("");
  const cards = visible.map((job) => renderJobCardHtml(job, { roles })).join("");
  return [
    `<section aria-labelledby="h-jobs"><h2 id="h-jobs">Jobs</h2>`,
    `<div class="filters" id="jobs-filters">`,
    `<label>Status<select id="job-status"><option value="">All statuses</option>${statusOpts}</select></label>`,
    `<label>Minimum score<input id="job-min-score" type="number" inputmode="numeric" value="${esc(filters?.min_score ?? filters?.minScore ?? "")}"></label>`,
    `<label>Remote status<select id="job-remote"><option value="">Any</option>${remoteOptions}</select></label>`,
    `<label>Search<input id="job-q" type="search" placeholder="Company, title or key" value="${esc(filters?.q || "")}"></label>`,
    `</div>`,
    visible.length ? `<div class="job-grid">${cards}</div>` : `<p class="empty">No jobs match.</p>`,
    cursor ? `<p><button type="button" id="jobs-more" data-next="${esc(cursor)}">Load more</button></p>` : "",
    `</section>`,
  ].join("");
}

/** Mount the Jobs view; returns a cleanup function. */
export async function mountJobs(container, { api = createApi(), roles = [] } = {}) {
  if (!container) return () => {};
  let cleanup = () => {};
  let loaded = [];
  let next = null;

  async function load({ append = false, after = "" } = {}) {
    const statusInput = container.querySelector?.("#job-status");
    const minInput = container.querySelector?.("#job-min-score");
    const remoteInput = container.querySelector?.("#job-remote");
    const params = buildJobsQuery({
      status: append ? container.dataset?.status || "" : statusInput?.value || "",
      minScore: append ? container.dataset?.minScore || "" : minInput?.value || "",
      remoteStatus: append ? container.dataset?.remoteStatus || "" : remoteInput?.value || "",
      after,
      limit: 100,
    });
    const data = await api.getJobs(params);
    const page = Array.isArray(data?.jobs) ? data.jobs : [];
    loaded = append ? [...loaded, ...page] : page;
    next = data?.next ?? null;
    const q = container.querySelector?.("#job-q")?.value || "";
    if (statusInput) container.dataset.status = statusInput.value;
    if (minInput) container.dataset.minScore = minInput.value;
    if (remoteInput) container.dataset.remoteStatus = remoteInput.value;
    container.innerHTML = renderJobsHtml(loaded, {
      roles,
      next,
      filters: { status: params.status || "", min_score: params.min_score || "", remote_status: params.remote_status || "", q },
    });
    wire();
  }

  function wire() {
    const listeners = [];
    const on = (selector, event, handler) => {
      const el = container.querySelector?.(selector);
      if (!el) return;
      el.addEventListener?.(event, handler);
      listeners.push(() => el.removeEventListener?.(event, handler));
    };
    on("#job-status", "change", () => void load());
    on("#job-min-score", "change", () => void load());
    on("#job-remote", "change", () => void load());
    on("#job-q", "input", () => {
      const qEl = container.querySelector?.("#job-q");
      const grid = container.querySelector?.(".job-grid");
      if (grid) {
        const q = qEl?.value || "";
        grid.innerHTML = filterJobsByText(loaded, q)
          .map((job) => renderJobCardHtml(job, { roles }))
          .join("");
      }
    });
    on("#jobs-more", "click", () => void load({ append: true, after: next || "" }));
    cleanup = () => {
      for (const fn of listeners) fn();
    };
  }

  container.innerHTML = `<p class="muted">Loading jobs…</p>`;
  try {
    await load();
  } catch (error) {
    container.innerHTML = `<p class="empty">Could not load jobs: ${esc(error?.message || error)}</p>`;
  }
  return () => cleanup();
}
