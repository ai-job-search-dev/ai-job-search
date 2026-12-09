// Reports view: upskill reports listed from /api/files
// (owner_kind=global, owner_id=reports) and rendered as safe markdown.

import { escapeHtml, renderSafeMarkdown } from "../lib/sanitize.mjs";
import { createApi } from "../lib/api.mjs";

function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

export function reportName(file) {
  const doc = trim(file?.doc || file?.r2_key);
  return doc.split("/").pop() || doc;
}

export function isReportFile(file) {
  const name = reportName(file).toLowerCase();
  const key = trim(file?.r2_key).toLowerCase();
  return name.startsWith("report-") && name.endsWith(".md") || key.startsWith("global/reports/report-");
}

export function renderReportsHtml(files, { selectedKey = "", markdownText = null } = {}) {
  const list = (Array.isArray(files) ? files : []).filter(isReportFile);
  const items = list
    .map((file) => {
      const key = trim(file?.r2_key) || trim(file?.doc);
      const active = key === selectedKey ? " aria-current='true'" : "";
      return `<li><button type="button" class="report-link" data-r2-key="${esc(key)}"${active}>${esc(reportName(file))}</button></li>`;
    })
    .join("");
  const body =
    typeof markdownText === "string"
      ? `<article class="pack-doc">${renderSafeMarkdown(markdownText)}</article>`
      : `<p class="muted">Select a report.</p>`;
  return [
    `<section aria-labelledby="h-reports"><h2 id="h-reports">Reports</h2>`,
    list.length ? `<nav aria-label="Reports"><ul class="report-list">${items}</ul></nav>` : `<p class="empty">No reports yet.</p>`,
    `<div class="report-viewer">${body}</div>`,
    `</section>`,
  ].join("");
}

/** Mount the Reports view; returns a cleanup function. */
export async function mountReports(container, { api = createApi() } = {}) {
  if (!container) return () => {};
  let cleanup = () => {};
  let files = [];
  let selected = null;

  async function show(file) {
    selected = file;
    let text = "";
    try {
      text = await api.getFileText(file?.r2_key || file?.doc);
    } catch {
      text = "";
    }
    container.innerHTML = renderReportsHtml(files, {
      selectedKey: trim(file?.r2_key) || trim(file?.doc),
      markdownText: text,
    });
    wire();
  }

  function wire() {
    const listeners = [];
    for (const button of container.querySelectorAll?.(".report-link") || []) {
      const handler = () => {
        const key = button.getAttribute?.("data-r2-key") || button.dataset?.r2Key || "";
        const file = files.find((f) => (trim(f?.r2_key) || trim(f?.doc)) === key);
        if (file) void show(file);
      };
      button.addEventListener?.("click", handler);
      listeners.push(() => button.removeEventListener?.("click", handler));
    }
    cleanup = () => {
      for (const fn of listeners) fn();
    };
  }

  container.innerHTML = `<p class="muted">Loading reports…</p>`;
  try {
    const data = await api.getFiles({ owner_kind: "global", owner_id: "reports" });
    files = Array.isArray(data?.files) ? data.files : [];
  } catch (error) {
    container.innerHTML = `<p class="empty">Could not load reports: ${esc(error?.message || error)}</p>`;
    return () => {};
  }
  const first = files.find(isReportFile) || null;
  if (first) {
    await show(first);
  } else {
    container.innerHTML = renderReportsHtml(files, {});
    wire();
  }
  return () => cleanup();
}
