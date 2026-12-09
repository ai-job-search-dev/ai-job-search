// Events view: the append-only event log from /api/events. Every field is
// untrusted text and is escaped; role ids link to the role detail view.

import { escapeHtml } from "../lib/sanitize.mjs";
import { createApi } from "../lib/api.mjs";

function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

/** Seqs retracted by a retract event (its value, or note, names the target). */
export function computeRetractedSeqs(events) {
  const retracted = new Set();
  for (const event of Array.isArray(events) ? events : []) {
    if (trim(event?.type) !== "retract") continue;
    const raw = trim(event?.value) || trim(event?.note);
    if (/^\d+$/.test(raw)) retracted.add(Number(raw));
  }
  return retracted;
}

export function isRetractedEvent(event, retractedSeqs) {
  if (trim(event?.type) === "retract") return true;
  const seq = Number(event?.seq);
  return retractedSeqs ? retractedSeqs.has(seq) : false;
}

export function filterEvents(events, { id = "", type = "" } = {}) {
  return (Array.isArray(events) ? events : []).filter((event) => {
    if (trim(id) && trim(event?.id) !== trim(id)) return false;
    if (trim(type) && trim(event?.type) !== trim(type)) return false;
    return true;
  });
}

export function eventTypes(events) {
  const types = new Set();
  for (const event of Array.isArray(events) ? events : []) {
    const type = trim(event?.type);
    if (type) types.add(type);
  }
  return [...types].sort((a, b) => a.localeCompare(b));
}

/** The since_seq cursor for loading the next chunk: the greatest seq loaded. */
export function nextEventsCursor(events) {
  let cursor = null;
  for (const event of Array.isArray(events) ? events : []) {
    const seq = Number(event?.seq);
    if (Number.isFinite(seq)) cursor = cursor === null ? seq : Math.max(cursor, seq);
  }
  return cursor;
}

export function renderEventsHtml(events, { id = "", type = "", hasMore = false, roleIds = [] } = {}) {
  const list = Array.isArray(events) ? events : [];
  const retracted = computeRetractedSeqs(list);
  const types = eventTypes(list);
  const rows = list
    .map((event) => {
      const rowClass = isRetractedEvent(event, retracted) ? " class='retracted'" : "";
      const roleId = trim(event?.id);
      const idCell = roleId
        ? `<a href="#/role/${esc(encodeURIComponent(roleId))}">${esc(roleId)}</a>`
        : "";
      return (
        `<tr${rowClass}><td class="num">${esc(event?.seq ?? "")}</td><td>${esc(event?.date || "")}</td>` +
        `<td>${idCell}</td><td>${esc(event?.type || "")}</td><td>${esc(event?.field || "")}</td>` +
        `<td>${esc(event?.value || "")}</td><td>${esc(event?.note || "")}</td><td>${esc(event?.artifact || "")}</td>` +
        `<td>${esc(event?.commit || "")}</td><td>${esc(event?.writer || "")}</td></tr>`
      );
    })
    .join("");
  const roleOptions = (Array.isArray(roleIds) ? [...roleIds] : [])
    .sort((a, b) => String(a).localeCompare(String(b)))
    .map((rid) => `<option value="${esc(rid)}"${trim(rid) === trim(id) ? " selected" : ""}>${esc(rid)}</option>`)
    .join("");
  const typeOptions = types
    .map((t) => `<option value="${esc(t)}"${t === trim(type) ? " selected" : ""}>${esc(t)}</option>`)
    .join("");
  return [
    `<section aria-labelledby="h-events"><h2 id="h-events">Events</h2>`,
    `<div class="filters">`,
    `<label>Role<select id="events-role"><option value="">All roles</option>${roleOptions}</select></label>`,
    `<label>Role id<input id="events-role-text" type="search" placeholder="Role id" value="${esc(id)}"></label>`,
    `<label>Event type<select id="events-type"><option value="">All types</option>${typeOptions}</select></label>`,
    `</div>`,
    list.length
      ? `<div class="table-wrap"><table class="data"><thead><tr>` +
        `<th scope="col">Seq</th><th scope="col">Date</th><th scope="col">Id</th><th scope="col">Type</th>` +
        `<th scope="col">Field</th><th scope="col">Value</th><th scope="col">Note</th><th scope="col">Artifact</th>` +
        `<th scope="col">Commit</th><th scope="col">Writer</th></tr></thead><tbody>${rows}</tbody></table></div>`
      : `<p class="empty">No events match.</p>`,
    hasMore ? `<p><button type="button" id="events-more">Load older</button></p>` : "",
    `</section>`,
  ].join("");
}

/** Mount the Events view; returns a cleanup function. */
export async function mountEvents(container, { api = createApi(), roleIds = [], navigate = null } = {}) {
  if (!container) return () => {};
  let loaded = [];
  let hasMore = false;
  let cursor = null;
  let cleanup = () => {};

  async function load({ append = false, sinceSeq = null } = {}) {
    const roleEl = container.querySelector?.("#events-role");
    const typeEl = container.querySelector?.("#events-type");
    const id = trim(roleEl?.value || container.querySelector?.("#events-role-text")?.value || "");
    const params = { limit: 200 };
    if (id) params.id = id;
    if (sinceSeq !== null && sinceSeq !== undefined) params.since_seq = sinceSeq;
    const data = await api.getEvents(params);
    const page = Array.isArray(data?.events) ? data.events : [];
    loaded = append ? [...loaded, ...page] : page;
    hasMore = Boolean(data?.has_more);
    cursor = nextEventsCursor(loaded);
    const type = trim(typeEl?.value || "");
    container.innerHTML = renderEventsHtml(filterEvents(loaded, { type }), {
      id,
      type,
      hasMore,
      roleIds,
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
    on("#events-role", "change", () => void load());
    on("#events-type", "change", () => {
      const type = trim(container.querySelector?.("#events-type")?.value || "");
      const role = trim(container.querySelector?.("#events-role-text")?.value || "");
      container.innerHTML = renderEventsHtml(filterEvents(loaded, { type }), { id: role, type, hasMore, roleIds });
      wire();
    });
    on("#events-more", "click", () => void load({ append: true, sinceSeq: cursor }));
    cleanup = () => {
      for (const fn of listeners) fn();
    };
  }

  container.innerHTML = `<p class="muted">Loading events…</p>`;
  try {
    await load();
  } catch (error) {
    container.innerHTML = `<p class="empty">Could not load events: ${esc(error?.message || error)}</p>`;
  }
  void navigate;
  return () => cleanup();
}
