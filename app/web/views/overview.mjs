// Overview view: a presentation-only port of upstream tools/html_report.py
// over the report payload from tools/report_data.load() (normalized to
// global/report.json by tools/records/report_gen.py). Every figure comes
// from the payload; this module only cuts (top-8), orders, and formats.

import { escapeHtml, safeHttpUrl } from "../lib/sanitize.mjs";

export const STATUS_ORDER = ["Drafted", "Active", "Interview", "Offer", "Hired", "Rejected/Closed"];
export const STAGES = [
  "Application screen",
  "Recruiter screen",
  "Technical round",
  "Case or presentation",
  "Final round",
  "Offer",
  "Hired",
];
export const KEY = {
  Drafted: "drafted",
  Active: "active",
  Interview: "interview",
  Offer: "offer",
  Hired: "hired",
  "Rejected/Closed": "rejected",
};

export const BLANK = "<span class='muted' aria-label='empty'>—</span>";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/**
 * Mirror of report_data.when(): (period start, precision) for a YYYY,
 * YYYY-MM or YYYY-MM-DD date (- or / separated), else null. Unparseable,
 * pre-1970, and more than a year in the future dates are rejected.
 * `today` is an ISO date string (defaults to the real today).
 */
export function parseWhen(value, today) {
  const text = String(value ?? "").trim();
  const match = text.match(/^(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?$/);
  if (!match) return null;
  const [, yearText, monthText, dayText] = match;
  const year = Number(yearText);
  const month = monthText === undefined ? 1 : Number(monthText);
  const day = dayText === undefined ? 1 : Number(dayText);
  const date = new Date(Date.UTC(year, month - 1, day));
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month - 1 ||
    date.getUTCDate() !== day
  ) {
    return null;
  }
  const todayDate = today ? parseIsoDay(today) : startOfTodayUtc();
  if (!todayDate) return null;
  const min = Date.UTC(1970, 0, 1);
  const max = todayDate.getTime() + 366 * 86400000;
  if (date.getTime() < min || date.getTime() > max) return null;
  const precision = dayText !== undefined ? "day" : monthText !== undefined ? "month" : "year";
  return { date, precision, iso: isoDay(date) };
}

export function parseIsoDay(text) {
  const match = String(text ?? "").match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
  if (!match) return null;
  return new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
}

function startOfTodayUtc() {
  const now = new Date();
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
}

export function isoDay(date) {
  const y = date.getUTCFullYear();
  const m = String(date.getUTCMonth() + 1).padStart(2, "0");
  const d = String(date.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

/** Chronological sort key mirroring html_report.iso_date(). */
export function isoDate(row, today) {
  const parsed = parseWhen(row?.date, today);
  return parsed ? parsed.iso : "";
}

export function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

function asArray(value) {
  if (Array.isArray(value)) return value;
  if (value instanceof Set) return [...value];
  return [];
}

/** The sorted unknown-status list, with blank shown as (empty). */
export function unknownList(report) {
  const unknown = asArray(report?.unknown);
  return [...unknown].sort((a, b) => String(a).localeCompare(String(b))).map((s) => (s ? String(s) : "(empty)")).join(", ");
}

/** The undated suffix for the timeline subtitle, or "" when all are dated. */
export function undatedSuffix(sent, today) {
  const rows = Array.isArray(sent) ? sent : [];
  const n = rows.filter((r) => !parseWhen(r?.date, today)).length;
  return n ? ` · ${n} without a usable date, left out` : "";
}

/** A visually-hidden table duplicating a chart's figures for screen readers. */
export function hiddenTable(caption, pairs) {
  const body = (pairs || [])
    .map(([k, v]) => `<tr><th scope='row'>${esc(k)}</th><td>${esc(v)}</td></tr>`)
    .join("");
  return `<table class='sr-only'><caption>${esc(caption)}</caption>${body}</table>`;
}

/** CSS horizontal bars: pairs are [label, value]; pct shown when total given. */
export function hbars(pairs, { total = null, varName = "--accent" } = {}) {
  const list = pairs || [];
  const mx = Math.max(...list.map(([, v]) => Number(v) || 0), 0) || 1;
  const label = list.map(([k, v]) => `${k} ${v}`).join(", ");
  const rows = list
    .map(([k, v]) => {
      const value = Number(v) || 0;
      const pct = total ? ` · ${Math.round((value / total) * 100)}%` : "";
      const width = (value / mx) * 100;
      return (
        `<div class='hb-row'><span class='lbl'>${esc(k)}</span>` +
        `<span class='hb-track'><span class='hb-fill' style='width:${width.toFixed(1)}%;background:var(${varName})'></span></span>` +
        `<span class='val'>${esc(value)}${pct}</span></div>`
      );
    })
    .join("");
  return `<div class='hbars' role='img' aria-label='${esc(label)}'>${rows}</div>`;
}

function formatTimelinePeriod(dateIso, unit) {
  const date = parseIsoDay(dateIso) || new Date(Date.UTC(1970, 0, 1));
  const day = String(date.getUTCDate()).padStart(2, "0");
  const month = MONTHS[date.getUTCMonth()];
  const year = date.getUTCFullYear();
  if (unit === "week") return `${day} ${month}`;
  if (unit === "month") return `${month} ${year}`;
  return `${year}`;
}

function timelineFullName(dateIso, unit) {
  const date = parseIsoDay(dateIso) || new Date(Date.UTC(1970, 0, 1));
  if (unit === "week") {
    const day = String(date.getUTCDate()).padStart(2, "0");
    return `Week of ${day} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}`;
  }
  return formatTimelinePeriod(dateIso, unit);
}

function timelinePoint(item) {
  if (Array.isArray(item)) return [String(item[0]), Number(item[1]) || 0];
  if (item && typeof item === "object") {
    return [String(item.date || item.period || item[0] || ""), Number(item.count ?? item.value ?? 0) || 0];
  }
  return [String(item ?? ""), 0];
}

function normalizeTimeline(report) {
  const timeline = report?.timeline;
  if (Array.isArray(timeline) && timeline.length === 2 && Array.isArray(timeline[1])) {
    return {
      unit: String(timeline[0] || "week"),
      pairs: timeline[1].map(timelinePoint),
    };
  }
  if (timeline && typeof timeline === "object" && Array.isArray(timeline.points)) {
    return { unit: String(timeline.unit || "week"), pairs: timeline.points.map(timelinePoint) };
  }
  return { unit: "week", pairs: [] };
}

/** Inline SVG vertical bars for the timeline, plus its (name, count) pairs. */
export function overTime(report) {
  const { unit, pairs } = normalizeTimeline(report);
  if (!pairs.length) {
    return { svg: "<p class='empty'>No dated applications yet.</p>", pairs: [], unit };
  }
  const mx = Math.max(...pairs.map(([, c]) => c), 0) || 1;
  const width = 520;
  const height = 180;
  const base = 150;
  const left = 28;
  const col = (width - left) / pairs.length;
  const bw = Math.min(col * 0.62, 34);
  const step = Math.ceil(pairs.length / 7);
  const aria =
    `Applications per ${unit}: ` + pairs.map(([d, c]) => `${timelineFullName(d, unit)} ${c}`).join(", ");
  const parts = [`<svg class='chart' viewBox='0 0 ${width} ${height}' role='img' aria-label='${esc(aria)}'>`];
  for (const g of [0, 0.5, 1]) {
    const y = base - (base - 12) * g;
    parts.push(
      `<line x1='${left}' x2='${width}' y1='${y.toFixed(1)}' y2='${y.toFixed(1)}' class='grid'/>` +
        `<text x='${left - 6}' y='${(y + 4).toFixed(1)}' class='tick' text-anchor='end'>${Math.round(mx * g)}</text>`,
    );
  }
  pairs.forEach(([dateIso, count], index) => {
    const x = left + index * col + (col - bw) / 2;
    const bh = ((base - 12) * count) / mx;
    parts.push(
      `<rect x='${x.toFixed(1)}' y='${(base - bh).toFixed(1)}' width='${bw.toFixed(1)}' height='${bh.toFixed(1)}' rx='3' style='fill:var(--st-active)'><title>${esc(timelineFullName(dateIso, unit))}: ${esc(count)}</title></rect>`,
    );
    if (count) {
      parts.push(
        `<text x='${(x + bw / 2).toFixed(1)}' y='${(base - bh - 5).toFixed(1)}' class='val' text-anchor='middle'>${esc(count)}</text>`,
      );
    }
    if (index % step === 0) {
      parts.push(
        `<text x='${(x + bw / 2).toFixed(1)}' y='${base + 18}' class='tick' text-anchor='middle'>${esc(formatTimelinePeriod(dateIso, unit))}</text>`,
      );
    }
  });
  parts.push("</svg>");
  return {
    svg: parts.join(""),
    pairs: pairs.map(([d, c]) => [timelineFullName(d, unit), c]),
    unit,
  };
}

/** Stacked status-mix bar plus legend over STATUS_ORDER (nonzero only). */
export function statusMix(counts) {
  const safeCounts = counts && typeof counts === "object" ? counts : {};
  const total = STATUS_ORDER.reduce((sum, s) => sum + (Number(safeCounts[s]) || 0), 0) || 1;
  const segs = [];
  const legend = [];
  for (const status of STATUS_ORDER) {
    const value = Number(safeCounts[status]) || 0;
    if (!value) continue;
    const pct = (value / total) * 100;
    segs.push(
      `<span class='seg' style='width:${pct.toFixed(2)}%;background:var(--st-${KEY[status]})' title='${esc(status)}: ${esc(value)}'></span>`,
    );
    legend.push(
      `<li><span class='sw' style='background:var(--st-${KEY[status]})'></span>${esc(status)}<span class='num'>${esc(value)}</span><span class='muted num'>${Math.round(pct)}%</span></li>`,
    );
  }
  const label =
    "Status mix: " +
    STATUS_ORDER.filter((s) => Number(safeCounts[s])).map((s) => `${safeCounts[s]} ${s}`).join(", ");
  return (
    `<div class='stack' role='img' aria-label='${esc(label)}'>${segs.join("")}</div>` +
    `<ul class='legend'>${legend.join("")}</ul>`
  );
}

function counterPairs(counter) {
  if (!counter || typeof counter !== "object") return [];
  if (counter instanceof Map) return [...counter.entries()].map(([k, v]) => [String(k), Number(v) || 0]);
  if (Array.isArray(counter)) {
    return counter.map((item) =>
      Array.isArray(item)
        ? [String(item[0]), Number(item[1]) || 0]
        : [String(item?.label ?? item?.name ?? ""), Number(item?.count ?? item?.value ?? 0) || 0],
    );
  }
  return Object.entries(counter).map(([k, v]) => [k, Number(v) || 0]);
}

/** Descending by count (stable, mirroring Counter.most_common order). */
export function sortedCounterPairs(counter) {
  return counterPairs(counter).sort((a, b) => b[1] - a[1]);
}

/** Top-8 sectors plus an aggregated Other bucket, per html_report.render(). */
export function buildSectorPairs(report) {
  const top = sortedCounterPairs(report?.sector);
  if (top.length <= 8) return top;
  const otherCount = top.length - 8;
  const otherTotal = top.slice(8).reduce((sum, [, v]) => sum + v, 0);
  return [...top.slice(0, 8), [`Other (${otherCount} sectors)`, otherTotal]];
}

export function buildChannelPairs(report) {
  return sortedCounterPairs(report?.channel);
}

/** Where closed applications stopped: Rejected/Closed rows by _stage (0..5). */
export function buildClosedStageCounts(report) {
  const rows = Array.isArray(report?.rows) ? report.rows : [];
  const closed = rows.filter((r) => r?._b === "Rejected/Closed");
  const pairs = STAGES.slice(0, 6).map((stage, index) => [
    stage,
    closed.filter((r) => Number(r?._stage) === index).length,
  ]);
  return { pairs, closedCount: closed.length };
}

/**
 * The waiting-longest computation: Active rows with a usable date, oldest
 * first (top 8), plus the undated-Active count.
 */
export function computeWaiting(report) {
  const rows = Array.isArray(report?.rows) ? report.rows : [];
  const todayText = String(report?.today || "");
  const todayDate = parseIsoDay(todayText) || startOfTodayUtc();
  const dated = [];
  let noDate = 0;
  for (const row of rows) {
    if (!row || row._b !== "Active") continue;
    const parsed = parseWhen(row.date, todayText || undefined);
    if (!parsed) {
      noDate += 1;
      continue;
    }
    dated.push({ row, parsed });
  }
  dated.sort((a, b) => a.parsed.date.getTime() - b.parsed.date.getTime());
  const waiting = dated.slice(0, 8).map(({ row, parsed }) => {
    let days;
    if (parsed.precision === "day") {
      days = Math.max(Math.round((todayDate.getTime() - parsed.date.getTime()) / 86400000), 0);
    } else {
      days = `since ${trim(row.date)}`;
    }
    return { company: row.company || "", role: row.role || "", days };
  });
  return { waiting, noDate };
}

export function waitingRowsHtml(report) {
  const { waiting, noDate } = computeWaiting(report);
  let html = waiting
    .map(
      ({ company, role, days }) =>
        `<tr><td>${esc(company)}</td><td>${esc(role)}</td><td class='num right'>${esc(days)}</td></tr>`,
    )
    .join("");
  if (noDate) {
    html +=
      `<tr><td colspan='3' class='empty'>${esc(noDate)} active application` +
      `${noDate > 1 ? "s have" : " has"} no usable date, so the wait cannot be counted.</td></tr>`;
  }
  if (!html) {
    html = "<tr><td colspan='3' class='empty'>Nothing is waiting on a reply.</td></tr>";
  }
  return html;
}

// --- applications table ----------------------------------------------------

export function showDeadlineColumn(rows) {
  return (Array.isArray(rows) ? rows : []).some((r) => trim(r?.deadline));
}

export function applicationColumns(rows) {
  const cols = [
    { name: "Date", key: "date", sortable: true, className: "" },
    ...(showDeadlineColumn(rows) ? [{ name: "Deadline", key: "deadline", sortable: true, className: "" }] : []),
    { name: "Company", key: "company", sortable: true, className: "" },
    { name: "Role", key: "role", sortable: true, className: "" },
    { name: "Sector", key: "sector", sortable: true, className: "" },
    { name: "Channel", key: "channel", sortable: true, className: "" },
    { name: "Status", key: "status", sortable: true, className: "" },
    { name: "Fit", key: "fit", sortable: true, className: "right" },
    { name: "Notes", key: "notes", sortable: false, className: "" },
    { name: "Source", key: "source", sortable: false, className: "" },
  ];
  return cols;
}

export function sectorOptions(rows) {
  const sectors = new Set();
  for (const row of Array.isArray(rows) ? rows : []) {
    const sector = trim(row?.sector);
    if (sector) sectors.add(sector);
  }
  return [...sectors].sort((a, b) => a.localeCompare(b));
}

function rowText(row) {
  return `${row?.company || ""} ${row?.role || ""} ${trim(row?.sector)}`.toLowerCase();
}

/** AND-combined status/sector/search filter over report rows (pure). */
export function filterApplicationRows(rows, { status = "", sector = "", q = "" } = {}) {
  const query = String(q || "").trim().toLowerCase();
  return (Array.isArray(rows) ? rows : []).filter((row) => {
    if (status && row?._b !== status) return false;
    if (sector && trim(row?.sector) !== sector) return false;
    if (query && !rowText(row).includes(query)) return false;
    return true;
  });
}

function fitSortValue(row) {
  const fit = trim(row?.fit_rating);
  return /^\d+$/.test(fit) ? Number(fit) : Number.NEGATIVE_INFINITY;
}

/** Compare two rows for a column key (date ISO, fit numeric, text lowercased). */
export function compareApplicationRows(a, b, key, today) {
  if (key === "date") {
    const x = isoDate(a, today);
    const y = isoDate(b, today);
    return x < y ? -1 : x > y ? 1 : 0;
  }
  if (key === "fit") {
    const x = fitSortValue(a);
    const y = fitSortValue(b);
    return x < y ? -1 : x > y ? 1 : 0;
  }
  const field =
    key === "company"
      ? a?.company
      : key === "role"
        ? a?.role
        : key === "sector"
          ? trim(a?.sector)
          : key === "channel"
            ? trim(a?.channel)
            : key === "status"
              ? a?._b
              : key === "deadline"
                ? trim(a?.deadline)
                : "";
  const other =
    key === "company"
      ? b?.company
      : key === "role"
        ? b?.role
        : key === "sector"
          ? trim(b?.sector)
          : key === "channel"
            ? trim(b?.channel)
            : key === "status"
              ? b?._b
              : key === "deadline"
                ? trim(b?.deadline)
                : "";
  const x = String(field ?? "").toLowerCase();
  const y = String(other ?? "").toLowerCase();
  return x < y ? -1 : x > y ? 1 : 0;
}

export function sortApplicationRows(rows, key, direction = "ascending", today) {
  const factor = direction === "descending" ? -1 : 1;
  return [...(Array.isArray(rows) ? rows : [])].sort(
    (a, b) => compareApplicationRows(a, b, key, today) * factor,
  );
}

/** Initial order: company A–Z, then date descending (stable). */
export function initialSortRows(rows, today) {
  const byCompany = sortApplicationRows(rows, "company", "ascending", today);
  return sortApplicationRows(byCompany, "date", "descending", today);
}

/** Folder-key form of "company role", mirroring report_data.folder_name(). */
export function folderName(company, role) {
  const text = `${company ?? ""} ${role ?? ""}`
    .normalize("NFC")
    .toLowerCase()
    .replace(/ /g, "_");
  const kept = [...text].filter((ch) => /[\p{L}\p{N}_]/u.test(ch)).join("");
  return kept.replace(/_+/g, "_").replace(/^_+|_+$/g, "");
}

function buildRoleIndex(roles) {
  const byPair = new Map();
  const byFolder = new Map();
  const list = Array.isArray(roles) ? roles : Array.isArray(roles?.roles) ? roles.roles : [];
  for (const role of list) {
    if (!role || typeof role !== "object") continue;
    const id = role.id ? String(role.id) : "";
    if (!id) continue;
    const pair = `${trim(role.company).toLowerCase()}\u0000${trim(role.role).toLowerCase()}`;
    if (!byPair.has(pair)) byPair.set(pair, id);
    const folder = folderName(role.company, role.role);
    if (folder && !byFolder.has(folder)) byFolder.set(folder, id);
  }
  return { byPair, byFolder };
}

export function findRoleIdForRow(row, roleIndex) {
  if (!roleIndex) return null;
  const pair = `${trim(row?.company).toLowerCase()}\u0000${trim(row?.role).toLowerCase()}`;
  if (roleIndex.byPair.has(pair)) return roleIndex.byPair.get(pair);
  const folder = folderName(row?.company, row?.role);
  if (folder && roleIndex.byFolder.has(folder)) return roleIndex.byFolder.get(folder);
  return null;
}

function blank(value) {
  return value ? esc(value) : BLANK;
}

function applicationRowHtml(row, { showDeadline, roleIndex, today }) {
  const notes = trim(row?.notes);
  const short = notes.length > 90 ? `${notes.slice(0, 90)}…` : notes;
  const src = trim(row?.source);
  const safeSrc = safeHttpUrl(src);
  const srcCell = safeSrc
    ? `<a href='${esc(safeSrc)}' rel='noopener noreferrer' target='_blank'>Open</a>`
    : src
      ? esc(src.slice(0, 24))
      : BLANK;
  const fit = trim(row?.fit_rating);
  const deadline = trim(row?.deadline);
  const sector = trim(row?.sector);
  const channel = trim(row?.channel);
  const bucket = String(row?._b || "");
  const roleId = findRoleIdForRow(row, roleIndex);
  const companyCell = roleId
    ? `<strong><a href='#/role/${esc(encodeURIComponent(roleId))}'>${esc(row?.company || "")}</a></strong>`
    : `<strong>${esc(row?.company || "")}</strong>`;
  const cells = [
    `<td class='num' data-v='${esc(isoDate(row, today))}'>${blank(trim(row?.date))}</td>`,
    showDeadline ? `<td class='num' data-v='${esc(deadline)}'>${blank(deadline)}</td>` : "",
    `<td data-v='${esc(String(row?.company || "").toLowerCase())}'>${companyCell}</td>`,
    `<td data-v='${esc(String(row?.role || "").toLowerCase())}'>${blank(row?.role)}</td>`,
    `<td data-v='${esc(sector.toLowerCase())}'>${blank(sector)}</td>`,
    `<td data-v='${esc(channel.toLowerCase())}'>${blank(channel)}</td>`,
    `<td data-v='${esc(bucket)}'><span class='badge b-${esc(KEY[bucket] || "rejected")}'>${esc(bucket)}</span></td>`,
    `<td class='num right' data-v='${esc(/^\d+$/.test(fit) ? fit.padStart(3, "0") : "")}'>${blank(fit)}</td>`,
    `<td class='notes' title='${esc(notes)}'>${blank(short)}</td>`,
    `<td>${srcCell}</td>`,
  ].join("");
  return (
    `<tr data-status='${esc(bucket)}' data-sector='${esc(sector)}' ` +
    `data-text='${esc(rowText(row))}'>${cells}</tr>`
  );
}

/**
 * Render the full Overview section from a report payload. Presentation only:
 * all counts come from the payload itself (report_data.load() output).
 */
export function renderOverviewHtml(report, { roles = [] } = {}) {
  const safeReport = report && typeof report === "object" ? report : {};
  const rows = Array.isArray(safeReport.rows) ? safeReport.rows : [];
  const sent = Array.isArray(safeReport.sent) ? safeReport.sent : [];
  const counts = safeReport.counts && typeof safeReport.counts === "object" ? safeReport.counts : {};
  const today = String(safeReport.today || "");
  const roleIndex = buildRoleIndex(roles);

  const funnelPairs = counterPairs(safeReport.funnel);
  const funnelTotal = funnelPairs.length && funnelPairs[0][1] ? funnelPairs[0][1] : null;
  const interviews = funnelPairs.length > 1 ? funnelPairs[1][1] : 0;

  const kpis = [
    ["Sent", sent.length, ""],
    ["Active", Number(counts.Active) || 0, "active"],
    ["Interview", Number(counts.Interview) || 0, "interview"],
    ["Offer", Number(counts.Offer) || 0, "offer"],
    ["Hired", Number(counts.Hired) || 0, "hired"],
    ["Closed", Number(counts["Rejected/Closed"]) || 0, "rejected"],
    ["Drafted", Number(counts.Drafted) || 0, "drafted"],
    ["Past CV screen", safeReport.progress_rate ?? "n/a", ""],
    ["Rejection rate", safeReport.rejection_rate ?? "n/a", ""],
  ];
  const kpiHtml = kpis
    .map(
      ([label, value, key]) =>
        `<div class='kpi'><span class='kpi-label'>` +
        `${key ? `<span class='sw' style='background:var(--st-${key})'></span>` : ""}` +
        `${esc(label)}</span><span class='kpi-value num'>${esc(value)}</span></div>`,
    )
    .join("");

  const unknown =
    `<p class='muted small'>Rejection rate: rejected and no_response ÷ rows with a final outcome ` +
    `(rejected, no_response, offer_declined, withdrawn, hired).` +
    (asArray(safeReport.unknown).length
      ? ` Unrecognised status values (${esc(unknownList(safeReport))}) are counted under Closed but left out of the rate.`
      : "") +
    `</p>`;

  const time = overTime(safeReport);
  const timelineSubtitle = `Sent, per ${esc(time.unit)}${esc(undatedSuffix(sent, today || undefined))}`;
  const { pairs: stoppedPairs, closedCount } = buildClosedStageCounts(safeReport);
  const sectorPairs = buildSectorPairs(safeReport);
  const channelPairs = buildChannelPairs(safeReport);

  const sortedRows = initialSortRows(rows, today || undefined);
  const deadlineShown = showDeadlineColumn(rows);
  const cols = applicationColumns(rows);
  const thead = cols
    .map((col, index) => {
      const ariaSort = index === 0 ? " aria-sort='descending'" : "";
      const cls = col.className ? ` class='${col.className}'` : "";
      const inner = col.sortable ? `<button class='sort' data-col='${index}'>${esc(col.name)}</button>` : esc(col.name);
      return `<th scope='col'${cls}${ariaSort}>${inner}</th>`;
    })
    .join("");
  const body = sortedRows
    .map((row) => applicationRowHtml(row, { showDeadline: deadlineShown, roleIndex, today: today || undefined }))
    .join("");
  const statusOpts = STATUS_ORDER.map((s) => `<option>${esc(s)}</option>`).join("");
  const sectorOpts = sectorOptions(rows)
    .map((s) => `<option>${esc(s)}</option>`)
    .join("");

  return [
    `<section id="overview" aria-labelledby="h-overview">`,
    `<h2 id="h-overview" class="sr-only">Overview</h2>`,
    `<div class="kpis">${kpiHtml}</div>`,
    unknown,
    `</section>`,
    `<section id="pipeline" aria-labelledby="h-pipeline">`,
    `<h2 id="h-pipeline">Pipeline</h2>`,
    `<div class="grid-2">`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">Funnel</h3><p>${esc(interviews)} of ${esc(sent.length)} sent reached an interview stage</p></div>${hbars(funnelPairs, { total: funnelTotal, varName: "--st-active" })}${hiddenTable("Application funnel", funnelPairs)}</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">Status mix</h3><p>All rows, including drafts</p></div>${statusMix(counts)}</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">Applications over time</h3><p>${timelineSubtitle}</p></div>${time.svg}${hiddenTable("Applications over time", time.pairs)}</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">Where closed applications stopped</h3><p>${esc(closedCount)} closed</p></div>${hbars(stoppedPairs, { total: closedCount || null, varName: "--st-rejected" })}${hiddenTable("Where closed applications stopped", stoppedPairs)}</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">By sector</h3><p>Sent, top 8</p></div>${hbars(sectorPairs, { total: sent.length || null })}${hiddenTable("Sent by sector", sectorPairs)}</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">By channel</h3><p>Sent</p></div>${hbars(channelPairs, { total: sent.length || null })}${hiddenTable("Sent by channel", channelPairs)}</div>`,
    `</div>`,
    `<div class="panel"><div class="panel-head"><h3 class="h3">Waiting longest for a reply</h3><p>Follow-up candidates</p></div><div class="table-wrap" style="max-height:none"><table class="data"><thead><tr><th scope="col">Company</th><th scope="col">Role</th><th scope="col" class="right">Days waiting</th></tr></thead><tbody>${waitingRowsHtml(safeReport)}</tbody></table></div></div>`,
    `</section>`,
    `<section id="applications" aria-labelledby="h-apps">`,
    `<div class="panel"><div class="panel-head"><h2 id="h-apps">Applications</h2><p>Newest first</p></div>`,
    `<div class="filters">`,
    `<label>Status<select id="f-status"><option value="">All statuses</option>${statusOpts}</select></label>`,
    `<label>Sector<select id="f-sector"><option value="">All sectors</option>${sectorOpts}</select></label>`,
    `<label>Search<input id="f-q" type="search" placeholder="Company, role or sector"></label>`,
    `<span class="count" id="count" aria-live="polite">${esc(rows.length)} of ${esc(rows.length)}</span>`,
    `</div>`,
    `<div class="table-wrap"><table class="data" id="apps"><thead><tr>${thead}</tr></thead><tbody>${body}</tbody></table></div>`,
    `</div></section>`,
    `<footer>Records database · updated ${esc(today)}.</footer>`,
  ].join("\n");
}

/** The fallback shown when report.json is missing: the upstream HTML, sandboxed. */
export function renderOverviewFallbackHtml() {
  return (
    `<section aria-labelledby="h-overview-fallback"><h2 id="h-overview-fallback">Overview</h2>` +
    `<p class="muted">The structured report is not available yet; showing the generated report page.</p>` +
    `<iframe sandbox="" src="/api/files/global/report.html" title="Application dashboard report" class="report-frame"></iframe></section>`
  );
}

/**
 * Wire the Applications filters and column sorting inside a container element
 * (duck-typed DOM; safe to call when the elements are absent).
 */
export function wireOverview(container) {
  if (!container || typeof container.querySelector !== "function") return () => {};
  const tbody = container.querySelector("#apps tbody");
  const statusInput = container.querySelector("#f-status");
  const sectorInput = container.querySelector("#f-sector");
  const searchInput = container.querySelector("#f-q");
  const count = container.querySelector("#count");
  if (!tbody || !statusInput || !sectorInput || !searchInput || !count) return () => {};

  const rowList = () => Array.from(tbody.rows || tbody.querySelectorAll?.("tr") || []);
  const rows = rowList();

  function applyFilter() {
    const q = String(searchInput.value || "").trim().toLowerCase();
    let shown = 0;
    for (const row of rows) {
      const ok =
        (!statusInput.value || row.dataset?.status === statusInput.value) &&
        (!sectorInput.value || row.dataset?.sector === sectorInput.value) &&
        (!q || String(row.dataset?.text || "").indexOf(q) !== -1);
      row.hidden = !ok;
      if (ok) shown += 1;
    }
    count.textContent = `${shown} of ${rows.length}`;
  }

  const cleanupListeners = [];
  for (const input of [statusInput, sectorInput, searchInput]) {
    const handler = () => applyFilter();
    input.addEventListener?.("input", handler);
    cleanupListeners.push(() => input.removeEventListener?.("input", handler));
  }

  const sortableButtons = container.querySelectorAll?.("#apps .sort") || [];
  for (const button of sortableButtons) {
    const handler = () => {
      const th = button.parentElement;
      const col = Number(button.dataset?.col ?? button.getAttribute?.("data-col") ?? 0);
      const dir = th?.getAttribute?.("aria-sort") === "ascending" ? "descending" : "ascending";
      for (const header of container.querySelectorAll?.("#apps th") || []) {
        header.removeAttribute?.("aria-sort");
      }
      th?.setAttribute?.("aria-sort", dir);
      const sorted = [...rows].sort((a, b) => {
        const x = a.cells?.[col]?.dataset?.v || "";
        const y = b.cells?.[col]?.dataset?.v || "";
        return (x < y ? -1 : x > y ? 1 : 0) * (dir === "ascending" ? 1 : -1);
      });
      rows.length = 0;
      rows.push(...sorted);
      for (const row of sorted) tbody.appendChild(row);
    };
    button.addEventListener?.("click", handler);
    cleanupListeners.push(() => button.removeEventListener?.("click", handler));
  }

  return () => {
    for (const cleanup of cleanupListeners) cleanup();
  };
}
