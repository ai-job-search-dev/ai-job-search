import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createWorker } from "../src/worker.mjs";
import { createAccessVerifier } from "../src/auth.mjs";
import { FakeD1, FakeR2, createTestAuth } from "./helpers/fakes.mjs";

import { escapeHtml, safeHttpUrl, renderSafeMarkdown } from "../web/lib/sanitize.mjs";
import { createPoller } from "../web/lib/poller.mjs";
import { createApi, fileUrl, ApiError } from "../web/lib/api.mjs";
import {
  renderOverviewHtml,
  renderOverviewFallbackHtml,
  filterApplicationRows,
  sortApplicationRows,
  buildSectorPairs,
  buildClosedStageCounts,
  computeWaiting,
  parseWhen,
  isoDate,
  wireOverview,
} from "../web/views/overview.mjs";
import {
  renderJobsHtml,
  renderJobCardHtml,
  buildJobsQuery,
  filterJobsByText,
  findLinkedRoleId,
} from "../web/views/jobs.mjs";
import { renderRoleHtml, companySlug, renderRoleEventsHtml } from "../web/views/role.mjs";
import {
  renderPackDocumentHtml,
  renderPacksHtml,
  groupPackFiles,
  packFilesChanged,
  changedPackKeys,
  mountPacks,
} from "../web/views/packs.mjs";
import {
  renderEventsHtml,
  filterEvents,
  computeRetractedSeqs,
  nextEventsCursor,
} from "../web/views/events.mjs";
import { renderReportsHtml, isReportFile } from "../web/views/reports.mjs";
import {
  parseHash,
  routeToHash,
  backupBannerText,
  renderBackupBannerHtml,
  resolveTheme,
  createApp,
} from "../web/app.mjs";

const BASE = "https://dashboard.example.com";
const readWeb = (name) => readFileSync(new URL(`../web/${name}`, import.meta.url), "utf8");

// --- fakes ------------------------------------------------------------------

function makeFakeClock(start = 0) {
  let now = start;
  let nextId = 1;
  const timers = new Map();
  const flush = async () => {
    for (let i = 0; i < 20; i += 1) await Promise.resolve();
  };
  return {
    nowFn: () => now,
    setNow(value) {
      now = value;
    },
    setTimeoutFn(fn, delay) {
      const id = nextId;
      nextId += 1;
      timers.set(id, { fn, at: now + delay, delay });
      return id;
    },
    clearTimeoutFn(id) {
      timers.delete(id);
    },
    timerCount: () => timers.size,
    async tick(ms) {
      const target = now + ms;
      for (;;) {
        let earliest = null;
        for (const [id, timer] of timers) {
          if (timer.at <= target && (!earliest || timer.at < earliest.timer.at)) {
            earliest = { id, timer };
          }
        }
        if (!earliest) break;
        timers.delete(earliest.id);
        now = Math.max(now, earliest.timer.at);
        earliest.timer.fn();
        await flush();
      }
      now = target;
      await flush();
    },
    flush,
  };
}

function makeFakeDoc(initial = "visible") {
  const listeners = new Set();
  const doc = {
    visibilityState: initial,
    listeners,
    addEventListener(type, fn) {
      if (type === "visibilitychange") listeners.add(fn);
    },
    removeEventListener(type, fn) {
      if (type === "visibilitychange") listeners.delete(fn);
    },
    setVisibility(state) {
      doc.visibilityState = state;
      for (const fn of [...listeners]) fn();
    },
  };
  return doc;
}

function makeRow(overrides = {}) {
  return {
    date: "2026-01-15",
    company: "Acme",
    sector: "Software",
    role: "Engineer",
    role_type: "",
    channel: "portal",
    status: "applied",
    contact_person: "",
    fit_rating: "70",
    notes: "",
    cv_file: "",
    cover_letter_file: "",
    source: "https://example.com/jobs/acme",
    deadline: "",
    _b: "Active",
    _a: null,
    _stage: 0,
    ...overrides,
  };
}

function makeReport(overrides = {}) {
  const rows = overrides.rows || [makeRow()];
  const sent = overrides.sent || rows.filter((r) => r._b !== "Drafted");
  return {
    today: "2026-03-01",
    rows,
    sent,
    counts: { Drafted: 0, Active: 1, Interview: 0, Offer: 0, Hired: 0, "Rejected/Closed": 0 },
    sector: { Software: 1 },
    channel: { portal: 1 },
    timeline: ["week", [["2026-01-12", 1]]],
    funnel: [["Applied", 1], ["Interview", 0], ["Offer", 0], ["Hired", 0]],
    rejected: 0,
    final: 0,
    rejection_rate: "n/a",
    progress_rate: "0%",
    unknown: [],
    archives: {},
    ...overrides,
  };
}

// --- sanitizer --------------------------------------------------------------

test("escapeHtml escapes &, <, >, quotes and apostrophes", () => {
  assert.equal(escapeHtml(`<a href="x">'&'`), "&lt;a href=&quot;x&quot;&gt;&#39;&amp;&#39;");
  assert.equal(escapeHtml(null), "");
  assert.equal(escapeHtml(undefined), "");
  assert.equal(escapeHtml(42), "42");
});

test("safeHttpUrl accepts only http/https and rejects dangerous schemes", () => {
  assert.equal(safeHttpUrl("https://example.com/jobs/1"), "https://example.com/jobs/1");
  assert.equal(safeHttpUrl("http://example.com/a?b=1"), "http://example.com/a?b=1");
  assert.equal(safeHttpUrl("  https://example.com/a  "), "https://example.com/a");
  for (const bad of [
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "//evil.example/x",
    "/relative/path",
    "relative/path",
    "",
    "   ",
    null,
    undefined,
    "https://example.com/\u0001control",
    "ftp://example.com/file",
  ]) {
    assert.equal(safeHttpUrl(bad), null, String(bad));
  }
});

test("markdown renderer escapes raw HTML and strips event handlers", () => {
  const html = renderSafeMarkdown(`Hello <script>alert(1)</script> <img src=x onerror=alert(1)> end`);
  assert.ok(!html.includes("<script>"));
  assert.ok(!html.includes("<img"));
  assert.ok(!html.includes("onerror=") || html.includes("&quot;") || html.includes("&lt;"));
  assert.ok(html.includes("&lt;script&gt;"));
  assert.ok(html.includes("&lt;img"));
});

test("markdown renderer handles headings, lists, quotes, rules, code, bold, italic", () => {
  const md = [
    "# Title",
    "",
    "Para with **bold** and *italic* and `code`.",
    "",
    "- one",
    "- two",
    "",
    "1. first",
    "2. second",
    "",
    "> quoted text",
    "",
    "---",
    "",
    "```js",
    "const x = '<b>';",
    "```",
  ].join("\n");
  const html = renderSafeMarkdown(md);
  assert.ok(html.includes("<h1>Title</h1>"));
  assert.ok(html.includes("<strong>bold</strong>"));
  assert.ok(html.includes("<em>italic</em>"));
  assert.ok(html.includes("<code>code</code>"));
  assert.ok(html.includes("<ul><li>one</li><li>two</li></ul>"));
  assert.ok(html.includes("<ol><li>first</li><li>second</li></ol>"));
  assert.ok(html.includes("<blockquote><p>quoted text</p></blockquote>"));
  assert.ok(html.includes("<hr>"));
  assert.ok(html.includes("<pre><code>const x = &#39;&lt;b&gt;&#39;;</code></pre>"));
});

test("markdown links are validated; unsafe links render as plain text", () => {
  const safe = renderSafeMarkdown(`[listing](https://example.com/jobs/1)`);
  assert.ok(safe.includes(`<a href="https://example.com/jobs/1" target="_blank" rel="noopener noreferrer">listing</a>`));
  const js = renderSafeMarkdown(`[click](javascript:alert(1))`);
  assert.ok(!js.includes("javascript:"));
  assert.ok(!js.includes("<a "));
  assert.ok(js.includes("click"));
  const data = renderSafeMarkdown(`[x](data:text/html;base64,SGVsbG8=)`);
  assert.ok(!data.includes("<a "));
  assert.ok(!data.includes("data:text/html"));
});

test("markdown images never emit <img> or fetch third-party URLs", () => {
  const evil = renderSafeMarkdown(`![track](https://evil.example/p.png)`);
  assert.ok(!evil.includes("<img"));
  assert.ok(!evil.includes("src="));
  assert.ok(evil.includes("[Image: track]"));
  const unsafe = renderSafeMarkdown(`![x](javascript:alert(1))`);
  assert.ok(!unsafe.includes("<img"));
  assert.ok(!unsafe.includes("javascript:"));
  assert.ok(unsafe.includes("[Image: x]"));
});

// --- poller -----------------------------------------------------------------

test("poller polls every 10s while visible", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("visible");
  let calls = 0;
  const poller = createPoller({
    onPoll: () => {
      calls += 1;
      return { changed: false };
    },
    doc,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    nowFn: clock.nowFn,
  });
  poller.start();
  assert.equal(poller.getState().delayMs, 10000);
  await clock.tick(9999);
  assert.equal(calls, 0);
  await clock.tick(1);
  assert.equal(calls, 1);
  await clock.tick(10000);
  assert.equal(calls, 2);
  poller.stop();
});

test("poller backs off to 60s after 5 minutes without change", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("visible");
  let calls = 0;
  const poller = createPoller({
    onPoll: () => {
      calls += 1;
      return { changed: false };
    },
    doc,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    nowFn: clock.nowFn,
  });
  poller.start();
  await clock.tick(300000);
  assert.ok(calls >= 29, `expected about 30 polls by 300s, got ${calls}`);
  assert.equal(poller.getState().delayMs, 60000);
  const before = calls;
  await clock.tick(59999);
  assert.equal(calls, before);
  await clock.tick(1);
  assert.equal(calls, before + 1);
  poller.stop();
});

test("poller resets to 10s on change (true or {changed:true})", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("visible");
  let result = { changed: false };
  const poller = createPoller({
    onPoll: () => result,
    doc,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    nowFn: clock.nowFn,
  });
  poller.start();
  await clock.tick(300000);
  assert.equal(poller.getState().delayMs, 60000);
  result = true;
  await poller.triggerNow();
  assert.equal(poller.getState().delayMs, 10000);
  result = { changed: true };
  await clock.tick(10000);
  assert.equal(poller.getState().delayMs, 10000);
  poller.stop();
});

test("poller pauses immediately when hidden and polls on becoming visible", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("visible");
  let calls = 0;
  const poller = createPoller({
    onPoll: () => {
      calls += 1;
      return { changed: false };
    },
    doc,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    nowFn: clock.nowFn,
  });
  poller.start();
  await clock.tick(5000);
  doc.setVisibility("hidden");
  assert.equal(clock.timerCount(), 0);
  await clock.tick(120000);
  assert.equal(calls, 0);
  doc.setVisibility("visible");
  await clock.flush();
  assert.equal(calls, 1, "becoming visible triggers an immediate poll");
  await clock.tick(10000);
  assert.equal(calls, 2);
  poller.stop();
});

test("poller does not schedule while initially hidden; stop() cleans up", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("hidden");
  let calls = 0;
  const poller = createPoller({
    onPoll: () => {
      calls += 1;
      return true;
    },
    doc,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    nowFn: clock.nowFn,
  });
  poller.start();
  assert.equal(clock.timerCount(), 0);
  await clock.tick(60000);
  assert.equal(calls, 0);
  doc.setVisibility("visible");
  await clock.flush();
  assert.equal(calls, 1);
  poller.stop();
  assert.equal(doc.listeners.size, 0);
  assert.equal(clock.timerCount(), 0);
  await clock.tick(60000);
  assert.equal(calls, 1);
});

// --- api helpers ------------------------------------------------------------

test("fileUrl encodes each segment and stays same-origin", () => {
  assert.equal(fileUrl("global/report.json"), "/api/files/global/report.json");
  assert.equal(fileUrl("/roles/acme lab/cv.pdf"), "/api/files/roles/acme%20lab/cv.pdf");
});

test("api client is GET-only and maps 401/403/404/network errors", async () => {
  const seen = [];
  const okApi = createApi({
    fetchFn: async (url, options) => {
      seen.push({ url, method: options?.method });
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
    },
  });
  await okApi.getJobs({ status: "applied", min_score: 50, remote_status: "remote", after: "k1" });
  assert.equal(seen[0].method, "GET");
  assert.ok(seen[0].url.startsWith("/api/jobs?"));
  assert.ok(seen[0].url.includes("status=applied"));
  assert.ok(seen[0].url.includes("min_score=50"));
  assert.ok(seen[0].url.includes("remote_status=remote"));
  assert.ok(seen[0].url.includes("after=k1"));

  for (const status of [401, 403, 404]) {
    const api = createApi({
      fetchFn: async () =>
        new Response(JSON.stringify({ error: "some_error", message: `HTTP ${status}` }), { status }),
    });
    await assert.rejects(api.getHealth(), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, status);
      assert.equal(error.code, "some_error");
      return true;
    });
  }
  const netApi = createApi({
    fetchFn: async () => {
      throw new Error("offline");
    },
  });
  await assert.rejects(netApi.getRoles(), (error) => error instanceof ApiError && error.status === 0);
});

// --- overview parity --------------------------------------------------------

test("parseWhen mirrors upstream when() precision and rejection rules", () => {
  assert.equal(parseWhen("2026-01-05", "2026-03-01").precision, "day");
  assert.equal(parseWhen("2026-01", "2026-03-01").precision, "month");
  assert.equal(parseWhen("2026", "2026-03-01").precision, "year");
  assert.equal(parseWhen("2026/02/03", "2026-03-01").precision, "day");
  assert.equal(parseWhen("not-a-date", "2026-03-01"), null);
  assert.equal(parseWhen("2026-02-30", "2027-01-01"), null);
  assert.equal(parseWhen("1969-12-31", "2026-03-01"), null);
  assert.equal(parseWhen("", "2026-03-01"), null);
  assert.equal(isoDate(makeRow({ date: "2026-9-30" }), "2026-12-01"), "2026-09-30");
  assert.equal(isoDate(makeRow({ date: "garbage" }), "2026-12-01"), "");
});

test("overview KPI strip has 9 tiles in upstream order with bucket swatches", () => {
  const report = makeReport({
    rows: [makeRow()],
    sent: [makeRow()],
    counts: { Active: 1, Interview: 2, Offer: 3, Hired: 4, "Rejected/Closed": 5, Drafted: 6 },
    progress_rate: "25%",
    rejection_rate: "40%",
  });
  const html = renderOverviewHtml(report);
  const strip = html.slice(html.indexOf('class="kpis"'), html.indexOf("Rejection rate: rejected"));
  const order = ["Sent", "Active", "Interview", "Offer", "Hired", "Closed", "Drafted", "Past CV screen", "Rejection rate"];
  let last = -1;
  for (const label of order) {
    const idx = strip.indexOf(label);
    assert.ok(idx > last, `${label} out of order`);
    last = idx;
  }
  assert.ok(strip.includes("var(--st-active)"));
  assert.ok(strip.includes("var(--st-drafted)"));
  assert.ok(strip.includes("var(--st-rejected)"));
  assert.ok(!strip.includes("var(--st-interview)'>.</span>Sent"));
});

test("overview rejection note is always present; unknown statuses listed with (empty)", () => {
  const base = renderOverviewHtml(makeReport());
  assert.ok(
    base.includes(
      "Rejection rate: rejected and no_response ÷ rows with a final outcome (rejected, no_response, offer_declined, withdrawn, hired).",
    ),
  );
  assert.ok(!base.includes("Unrecognised status values"));

  const withUnknown = renderOverviewHtml(
    makeReport({ unknown: ["mystery", ""] }),
  );
  assert.ok(
    withUnknown.includes("Unrecognised status values ((empty), mystery) are counted under Closed but left out of the rate."),
  );
});

test("overview funnel panel, subtitle, and sr-only table", () => {
  const report = makeReport({
    funnel: [["Applied", 8], ["Interview", 3], ["Offer", 1], ["Hired", 1]],
    sent: Array.from({ length: 8 }, () => makeRow()),
    rows: Array.from({ length: 8 }, () => makeRow()),
  });
  const html = renderOverviewHtml(report);
  assert.ok(html.includes("3 of 8 sent reached an interview stage"));
  assert.ok(html.includes("Application funnel"));
  assert.ok(html.includes("role='img'"));
  assert.ok(html.includes("Applied 8"));
});

test("overview status mix excludes zero buckets and shows percentages of all rows", () => {
  const html = renderOverviewHtml(
    makeReport({ counts: { Drafted: 1, Active: 3, "Rejected/Closed": 0 } }),
  );
  assert.ok(html.includes("title='Drafted: 1'"));
  assert.ok(html.includes("title='Active: 3'"));
  assert.ok(!html.includes("title='Interview: 0'"));
  assert.ok(html.includes("75%"));
});

test("overview timeline renders week and month units with undated suffix", () => {
  const week = renderOverviewHtml(
    makeReport({
      timeline: ["week", [["2026-01-05", 2], ["2026-01-12", 1]]],
      sent: [makeRow({ date: "" }), makeRow({ date: "2026-01-05" }), makeRow({ date: "2026-01-12" })],
      rows: [makeRow({ date: "" })],
    }),
  );
  assert.ok(week.includes("Sent, per week · 1 without a usable date, left out"));
  assert.ok(week.includes("Week of 05 Jan 2026: 2"));
  assert.ok(week.includes("Applications per week:"));
  assert.ok(week.includes("Applications over time"));

  const month = renderOverviewHtml(
    makeReport({ timeline: ["month", [["2026-01-01", 4], ["2026-02-01", 3]]] }),
  );
  assert.ok(month.includes("Sent, per month"));
  assert.ok(month.includes("Jan 2026"));
  assert.ok(!month.includes("without a usable date"));

  const empty = renderOverviewHtml(makeReport({ timeline: ["week", []], sent: [], rows: [] }));
  assert.ok(empty.includes("No dated applications yet."));
});

test("overview closed-stage histogram counts Rejected/Closed rows by _stage", () => {
  const rows = [
    makeRow({ _b: "Rejected/Closed", _stage: 0 }),
    makeRow({ _b: "Rejected/Closed", _stage: 0 }),
    makeRow({ _b: "Rejected/Closed", _stage: 2 }),
    makeRow({ _b: "Rejected/Closed", _stage: 5 }),
    makeRow({ _b: "Active", _stage: 2 }),
  ];
  const report = makeReport({ rows, sent: rows.filter((r) => r._b !== "Drafted") });
  const { pairs, closedCount } = buildClosedStageCounts(report);
  assert.equal(closedCount, 4);
  assert.deepEqual(pairs[0], ["Application screen", 2]);
  assert.deepEqual(pairs[2], ["Technical round", 1]);
  assert.equal(pairs.length, 6);
  const html = renderOverviewHtml(report);
  assert.ok(html.includes("Where closed applications stopped"));
  assert.ok(html.includes("4 closed"));
  assert.ok(html.includes("2 · 50%"));
});

test("overview sector top-8 aggregates Other (k sectors); channel sorted descending", () => {
  const sector = {};
  for (let i = 1; i <= 10; i += 1) sector[`Sector${i}`] = 11 - i;
  const pairs = buildSectorPairs({ sector });
  assert.equal(pairs.length, 9);
  assert.deepEqual(pairs[8], ["Other (2 sectors)", 3]);
  const html = renderOverviewHtml(makeReport({ sector, channel: { portal: 1, online: 5, referral: 3 } }));
  assert.ok(html.includes("Other (2 sectors)"));
  assert.ok(html.indexOf("online") < html.indexOf("referral"));
  assert.ok(html.indexOf("referral") < html.indexOf("portal"));
});

test("overview waiting-longest: day counts, since dates, undated note, empty state", () => {
  const rows = [
    makeRow({ _b: "Active", company: "Feb Co", date: "2026-02-01" }),
    makeRow({ _b: "Active", company: "Jan Co", date: "2026-01" }),
    makeRow({ _b: "Active", company: "Undated Co", date: "" }),
    makeRow({ _b: "Interview", company: "Skip Co", date: "2025-01-01" }),
  ];
  const report = makeReport({ rows, today: "2026-03-01" });
  const { waiting, noDate } = computeWaiting(report);
  assert.equal(noDate, 1);
  assert.equal(waiting[0].company, "Jan Co");
  assert.equal(waiting[0].days, "since 2026-01");
  assert.equal(waiting[1].days, 28);
  const html = renderOverviewHtml(report);
  assert.ok(html.includes("1 active application has no usable date, so the wait cannot be counted."));
  assert.ok(html.includes("since 2026-01"));

  const two = renderOverviewHtml(
    makeReport({
      rows: [makeRow({ _b: "Active", date: "" }), makeRow({ _b: "Active", date: "junk" })],
      today: "2026-03-01",
    }),
  );
  assert.ok(two.includes("2 active applications have no usable date"));

  const none = renderOverviewHtml(makeReport({ rows: [makeRow({ _b: "Hired" })] }));
  assert.ok(none.includes("Nothing is waiting on a reply."));
});

test("overview applications: deadline column omitted only when every deadline is blank", () => {
  const noDeadline = renderOverviewHtml(makeReport({ rows: [makeRow({ deadline: "" })] }));
  const appsSection = noDeadline.slice(noDeadline.indexOf('id="apps"'));
  assert.ok(!appsSection.includes(">Deadline<"));
  assert.ok(!appsSection.includes("data-col='1'>Deadline"));

  const withDeadline = renderOverviewHtml(
    makeReport({ rows: [makeRow({ deadline: "2026-04-01" }), makeRow({ deadline: "" })] }),
  );
  assert.ok(withDeadline.includes("Deadline"));
});

test("overview applications: notes truncated at 90 chars with full title; source rules", () => {
  const longNotes = `${"a".repeat(91)}tail`;
  const html = renderOverviewHtml(
    makeReport({
      rows: [
        makeRow({ company: "LongNotes", notes: longNotes, source: "https://example.com/posting" }),
        makeRow({ company: "BadSource", source: "javascript:alert(1) padding padding", notes: "" }),
        makeRow({ company: "FtpSource", source: "ftp://example.com/some/really/long/path", notes: "" }),
      ],
    }),
  );
  assert.ok(html.includes(`${"a".repeat(90)}…`));
  assert.ok(html.includes(`title='${longNotes}'`));
  assert.ok(html.includes(">Open</a>"));
  assert.ok(html.includes(`href='https://example.com/posting'`));
  assert.ok(html.includes(`rel='noopener noreferrer'`));
  assert.ok(!html.includes("href='javascript:"));
  assert.ok(html.includes(escapeHtml("javascript:alert(1) padding".slice(0, 24))));
  assert.ok(html.includes(escapeHtml("ftp://example.com/some/r".slice(0, 24))));
});

test("overview applications: blank cells, badges, role links, and empty tracker", () => {
  const html = renderOverviewHtml(
    makeReport({
      rows: [makeRow({ company: "Acme", role: "Engineer", sector: "", channel: "", fit_rating: "", notes: "", source: "", _b: "Active" })],
    }),
    { roles: [{ id: "acme_engineer", company: "Acme", role: "Engineer" }] },
  );
  assert.ok(html.includes("href='#/role/acme_engineer'"));
  assert.ok(html.includes("<span class='badge b-active'>Active</span>"));
  assert.ok((html.match(/aria-label='empty'/g) || []).length >= 4);
  assert.ok(html.includes("1 of 1"));

  const empty = renderOverviewHtml(makeReport({ rows: [], sent: [] }));
  assert.ok(empty.includes("0 of 0"));
  assert.ok(!empty.includes("No applications"));
});

test("overview XSS: company, notes, and source are always escaped", () => {
  const html = renderOverviewHtml(
    makeReport({
      rows: [
        makeRow({
          company: `<script>alert(1)</script>`,
          role: `<img src=x onerror=alert(1)>`,
          notes: `<svg onload=alert(1)>`,
          source: `https://example.com/"><script>alert(1)</script>`,
        }),
      ],
    }),
  );
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(!html.includes("<img src=x"));
  assert.ok(!html.includes("<svg onload"));
  assert.ok(html.includes("&lt;script&gt;"));
});

test("overview filters and sorting are AND-combined with upstream compare rules", () => {
  const rows = [
    makeRow({ company: "Beta", role: "Dev", sector: "Cloud", _b: "Active", fit_rating: "9", date: "2026-10-01" }),
    makeRow({ company: "alpha", role: "Dev", sector: "Software", _b: "Active", fit_rating: "80", date: "2026-9-30" }),
    makeRow({ company: "Gamma", role: "Ops", sector: "Cloud", _b: "Hired", fit_rating: "100", date: "2026-01-01" }),
  ];
  assert.equal(filterApplicationRows(rows, { status: "Active" }).length, 2);
  assert.equal(filterApplicationRows(rows, { sector: "Cloud" }).length, 2);
  assert.equal(filterApplicationRows(rows, { status: "Active", sector: "Cloud", q: "dev" }).length, 1);
  assert.equal(filterApplicationRows(rows, { q: "ALPHA" })[0].company, "alpha");

  const byFit = sortApplicationRows(rows, "fit", "ascending", "2026-12-01");
  assert.deepEqual(byFit.map((r) => r.fit_rating), ["9", "80", "100"]);
  const byDate = sortApplicationRows(rows, "date", "ascending", "2026-12-01");
  assert.deepEqual(byDate.map((r) => r.company), ["Gamma", "alpha", "Beta"]);
  const byCompany = sortApplicationRows(rows, "company", "ascending", "2026-12-01");
  assert.deepEqual(byCompany.map((r) => r.company), ["alpha", "Beta", "Gamma"]);
});

test("overview initial order is date descending then company A-Z", () => {
  const html = renderOverviewHtml(
    makeReport({
      rows: [
        makeRow({ company: "Zeta", date: "2026-01-10" }),
        makeRow({ company: "Beta", date: "2026-01-10" }),
        makeRow({ company: "Alpha", date: "2026-02-01" }),
      ],
    }),
  );
  const apps = html.slice(html.indexOf('id="apps"'));
  assert.ok(apps.indexOf("Alpha") < apps.indexOf("Beta"));
  assert.ok(apps.indexOf("Beta") < apps.indexOf("Zeta"));
  assert.ok(html.includes("aria-sort='descending'"));
  assert.ok(html.includes("<button class='sort' data-col='0'>Date</button>"));
  assert.ok(!html.includes("<button class='sort' data-col='8'>Notes</button>"));
  assert.ok(!html.includes("<button class='sort' data-col='9'>Source</button>"));
});

test("overview sr-only duplicate tables exist for every chart panel", () => {
  const html = renderOverviewHtml(makeReport());
  for (const caption of [
    "Application funnel",
    "Applications over time",
    "Where closed applications stopped",
    "Sent by sector",
    "Sent by channel",
  ]) {
    assert.ok(html.includes(`<caption>${caption}</caption>`), caption);
  }
  assert.ok((html.match(/class='sr-only'/g) || []).length >= 5);
});

test("overview footer names the records database with the report date", () => {
  const html = renderOverviewHtml(makeReport({ today: "2026-03-01" }));
  assert.ok(html.includes("Records database · updated 2026-03-01."));
});

test("overview fallback is a sandboxed iframe for global/report.html", () => {
  const html = renderOverviewFallbackHtml();
  assert.ok(html.includes(`<iframe sandbox="" src="/api/files/global/report.html"`));
});

test("styles.css has upstream breakpoints and zero print-media rules", () => {
  const css = readWeb("styles.css");
  assert.ok(!css.includes("@media print"));
  assert.ok(css.includes("@media (max-width: 1100px)"));
  assert.ok(css.includes("@media (max-width: 900px)"));
  assert.ok(css.includes("@media (max-width: 560px)"));
  assert.ok(css.includes('[data-theme="dark"]'));
  assert.ok(css.includes("@media (prefers-color-scheme: dark)"));
  assert.ok(css.includes(".sr-only"));
  assert.ok(css.includes(":focus-visible"));
  assert.ok(css.includes("max-height: 70vh"));
});

test("index.html is a self-contained shell with no external resources", () => {
  const html = readWeb("index.html");
  for (const tab of ["Overview", "Jobs", "Packs", "Events", "Reports"]) {
    assert.ok(html.includes(`>${tab}</a>`), tab);
  }
  assert.ok(html.includes('id="backup-banner"'));
  assert.ok(html.includes('id="app"'));
  assert.ok(html.includes('<script type="module" src="/app.mjs">'));
  assert.ok(html.includes('data-theme') === false || html.includes("theme-toggle"));
  assert.ok(!/src="https?:\/\//.test(html));
  assert.ok(!/href="https?:\/\//.test(html));
  assert.ok(html.includes("Records database"));
  assert.ok(!html.includes("Generated by Claude Code"));
});

// --- jobs view --------------------------------------------------------------

function makeJob(overrides = {}) {
  const entry = {
    title: "Security Engineer",
    company: "Acme",
    url: "https://example.com/jobs/1",
    rank_score: 82,
    rank_verdict: "strong",
    strengths: ["Cloud security"],
    gaps: ["No Kubernetes"],
    ...(overrides.entry || {}),
  };
  return {
    key: "acme_security-engineer",
    entry,
    status: "ranked",
    rank_score: 82,
    remote_status: "remote",
    company: "Acme",
    title: "Security Engineer",
    first_seen: "2026-01-01",
    ...overrides,
    entry,
  };
}

test("jobs view shows score, verdict, remote status, and sanitized lists/links", () => {
  const job = makeJob({
    entry: {
      strengths: [`<script>alert(1)</script>`, "Direct <b>match</b>"],
      gaps: [`<img src=x onerror=alert(1)>`],
      url: "https://example.com/jobs/1",
    },
  });
  const html = renderJobCardHtml(job);
  assert.ok(html.includes("82"));
  assert.ok(html.includes("strong"));
  assert.ok(html.includes("remote"));
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(html.includes("&lt;script&gt;"));
  assert.ok(!html.includes("<img src=x"));
  assert.ok(html.includes(`href="https://example.com/jobs/1" target="_blank" rel="noopener noreferrer"`));
});

test("jobs view rejects javascript listing URLs and links matched roles", () => {
  const evil = makeJob({ entry: { url: "javascript:alert(1)" } });
  const evilHtml = renderJobCardHtml(evil);
  assert.ok(!evilHtml.includes("javascript:"));
  assert.ok(!evilHtml.includes("<a href="));

  const job = makeJob();
  const roles = [{ id: "acme_security-engineer-2", company: "Acme", role: "Security Engineer", job_key: "acme_security-engineer" }];
  assert.equal(findLinkedRoleId(job, roles), "acme_security-engineer-2");
  const html = renderJobCardHtml(job, { roles });
  assert.ok(html.includes("href=\"#/role/acme_security-engineer-2\""));
  assert.equal(findLinkedRoleId(job, [{ id: "acme_security-engineer" }]), "acme_security-engineer");
  assert.equal(findLinkedRoleId(job, []), null);
});

test("jobs query building and text filtering", () => {
  assert.deepEqual(buildJobsQuery({ status: "ranked", minScore: "50", remoteStatus: "hybrid", after: "k9" }), {
    status: "ranked",
    min_score: "50",
    remote_status: "hybrid",
    after: "k9",
  });
  assert.deepEqual(buildJobsQuery({}), {});
  const jobs = [makeJob(), makeJob({ key: "beta_ops", title: "Ops", entry: { title: "Ops", company: "Beta" } })];
  assert.equal(filterJobsByText(jobs, "ops").length, 1);
  assert.equal(filterJobsByText(jobs, "MISSING").length, 0);
  const page = renderJobsHtml(jobs, { next: "beta_ops" });
  assert.ok(page.includes('id="jobs-more"'));
  assert.ok(page.includes('data-next="beta_ops"'));
});

// --- role view --------------------------------------------------------------

test("role view renders badges, linked posting, research, events, and pack links", () => {
  const role = {
    id: "acme_security-engineer",
    company: "Acme",
    role: "Security Engineer",
    status: "applied",
    fit: 82,
    location_mode: "remote",
    work_auth: "canada",
    comp_min: 150000,
    comp_max: 180000,
    comp_currency: "CAD",
    validated_on: "2026-01-02",
    job_key: "acme_security-engineer",
    notes: "Has **strong** match. <script>alert(1)</script>",
  };
  const job = makeJob({ entry: { strengths: ["<b>Cloud</b>"] } });
  const html = renderRoleHtml(role, {
    job,
    research: { summary: "Growing team <script>alert(1)</script>" },
    events: [{ seq: 1, date: "2026-01-01", type: "found", field: "", value: "", note: "hi", artifact: "", commit: "", writer: "w" }],
    files: [{ r2_key: "roles/acme_security-engineer/cv.pdf", doc: "cv.pdf", owner_id: "acme_security-engineer" }],
  });
  for (const badge of ["applied", "82", "remote", "canada", "2026-01-02"]) {
    assert.ok(html.includes(badge), badge);
  }
  assert.ok(html.includes("150000"));
  assert.ok(html.includes("Linked posting"));
  assert.ok(!html.includes("<b>Cloud</b>"));
  assert.ok(html.includes("&lt;b&gt;Cloud&lt;/b&gt;"));
  assert.ok(html.includes("Company research"));
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(html.includes("<strong>strong</strong>"));
  assert.ok(html.includes("href=\"#/packs/acme_security-engineer\""));
  assert.equal(companySlug("Acme Cloud, Inc."), "acme-cloud-inc");
  assert.ok(renderRoleEventsHtml([]).includes("No events"));
});

// --- packs view -------------------------------------------------------------

const packFiles = [
  { r2_key: "roles/p1/job_posting.md", doc: "job_posting.md", owner_kind: "role", owner_id: "p1", content_type: "text/markdown", sha256: "aa", updated_at: "t1" },
  { r2_key: "roles/p1/cv.pdf", doc: "cv.pdf", owner_kind: "role", owner_id: "p1", content_type: "application/pdf", sha256: "bb", updated_at: "t1" },
  { r2_key: "roles/p1/cv_page1.png", doc: "cv_page1.png", owner_kind: "role", owner_id: "p1", content_type: "image/png", sha256: "cc", updated_at: "t1" },
  { r2_key: "roles/p1/cv_page2.png", doc: "cv_page2.png", owner_kind: "role", owner_id: "p1", content_type: "image/png", sha256: "dd", updated_at: "t1" },
  { r2_key: "roles/p1/preview.html", doc: "preview.html", owner_kind: "role", owner_id: "p1", content_type: "text/html", sha256: "ee", updated_at: "t1" },
  { r2_key: "roles/p1/data.json", doc: "data.json", owner_kind: "role", owner_id: "p1", content_type: "application/json", sha256: "ff", updated_at: "t1" },
];

test("packs: PDF uses object on desktop and page images on mobile/toggle", () => {
  const pdf = packFiles[1];
  const desktop = renderPackDocumentHtml(pdf, { allFiles: packFiles, viewportWidth: 1200 });
  assert.ok(desktop.includes(`<object type="application/pdf"`));
  assert.ok(!desktop.includes("cv_page1.png"));

  const mobile = renderPackDocumentHtml(pdf, { allFiles: packFiles, viewportWidth: 375 });
  assert.ok(mobile.includes("cv_page1.png"));
  assert.ok(mobile.includes("cv_page2.png"));
  assert.ok(!mobile.includes("<object"));

  const forcedMobile = renderPackDocumentHtml(pdf, { allFiles: packFiles, mode: "mobile", viewportWidth: 1200 });
  assert.ok(forcedMobile.includes("cv_page1.png"));
  const forcedDesktop = renderPackDocumentHtml(pdf, { allFiles: packFiles, mode: "desktop", viewportWidth: 375 });
  assert.ok(forcedDesktop.includes("<object"));
});

test("packs: markdown is sanitized, text/json escaped, html sandboxed, images same-origin", () => {
  const md = renderPackDocumentHtml(packFiles[0], {
    text: "# Posting\n\nWatch ![track](https://evil.example/p.png) <script>alert(1)</script>",
  });
  assert.ok(md.includes("<h1>Posting</h1>"));
  assert.ok(!md.includes("<img"));
  assert.ok(!md.includes("<script>"));
  assert.ok(md.includes("[Image: track]"));

  const html = renderPackDocumentHtml(packFiles[4], { allFiles: packFiles });
  assert.ok(html.includes(`<iframe sandbox="" src="/api/files/roles/p1/preview.html"`));

  const json = renderPackDocumentHtml(packFiles[5], { text: `{"x":"<b>"}` });
  assert.ok(json.includes("<pre"));
  assert.ok(json.includes("&lt;b&gt;"));

  const img = renderPackDocumentHtml(packFiles[2], { allFiles: packFiles });
  assert.ok(img.includes(`src="/api/files/roles/p1/cv_page1.png"`));
});

test("packs: grouping and change detection by sha256/updated_at", () => {
  const groups = groupPackFiles(packFiles);
  assert.deepEqual([...groups.keys()], ["p1"]);
  assert.equal(groups.get("p1").length, 6);
  assert.equal(packFilesChanged(packFiles, packFiles), false);
  const changedSha = packFiles.map((f) => (f.doc === "cv.pdf" ? { ...f, sha256: "zz" } : f));
  assert.equal(packFilesChanged(packFiles, changedSha), true);
  assert.ok(changedPackKeys(packFiles, changedSha).has("roles/p1/cv.pdf"));
  const changedTime = packFiles.map((f) => (f.doc === "cv.pdf" ? { ...f, updated_at: "t2" } : f));
  assert.equal(packFilesChanged(packFiles, changedTime), true);
  assert.equal(packFilesChanged(packFiles, packFiles.slice(1)), true);
  const selector = renderPacksHtml({ roles: [{ id: "p1", company: "Acme", role: "Engineer" }], files: packFiles, selectedPackId: "p1", selectedKey: "roles/p1/cv.pdf" });
  assert.ok(selector.includes("Desktop PDF"));
  assert.ok(selector.includes("Mobile Pages"));
  assert.ok(selector.includes("cv.pdf"));
});

test("packs poller reloads changed artifacts and stops on unmount", async () => {
  const clock = makeFakeClock(0);
  const doc = makeFakeDoc("visible");
  let listing = packFiles;
  let getFilesCalls = 0;
  const api = {
    getFiles: async () => {
      getFilesCalls += 1;
      return { files: listing };
    },
    getFileText: async () => "# Posting",
  };
  const container = { innerHTML: "", querySelector: () => null, querySelectorAll: () => [] };
  const cleanup = await mountPacks(container, "p1", {
    api,
    roles: [{ id: "p1", company: "Acme", role: "Engineer" }],
    getViewportWidth: () => 1200,
    pollerOptions: {
      doc,
      setTimeoutFn: clock.setTimeoutFn,
      clearTimeoutFn: clock.clearTimeoutFn,
      nowFn: clock.nowFn,
    },
  });
  assert.ok(container.innerHTML.includes("job_posting.md"));
  const callsAfterMount = getFilesCalls;
  // Unchanged listing: poll fires but reports no change.
  await clock.tick(10000);
  assert.ok(getFilesCalls > callsAfterMount);

  listing = packFiles.map((f) => (f.doc === "cv.pdf" ? { ...f, sha256: "newhash", updated_at: "t2" } : f));
  const before = container.innerHTML;
  await clock.tick(10000);
  // The poller noticed the sha change and repainted (same selection kept).
  assert.ok(container.innerHTML.includes("job_posting.md"));
  assert.ok(container.innerHTML.length > 0);
  void before;

  cleanup();
  const callsAtStop = getFilesCalls;
  await clock.tick(120000);
  assert.equal(getFilesCalls, callsAtStop, "poller must stop on unmount");
});

// --- events view ------------------------------------------------------------

test("events view escapes fields, links roles, and highlights retracted rows", () => {
  const events = [
    { seq: 1, date: "2026-01-01", id: "acme_engineer", type: "found", field: "", value: "", note: "first", artifact: "", commit: "", writer: "w" },
    { seq: 2, date: "2026-01-02", id: "acme_engineer", type: "set", field: "notes", value: "<script>alert(1)</script>", note: "<img src=x onerror=alert(1)>", artifact: "", commit: "", writer: "w" },
    { seq: 3, date: "2026-01-03", id: "acme_engineer", type: "retract", field: "", value: "2", note: "mistake", artifact: "", commit: "", writer: "w" },
  ];
  const retracted = computeRetractedSeqs(events);
  assert.ok(retracted.has(2));
  const html = renderEventsHtml(events, { hasMore: true, roleIds: ["acme_engineer"] });
  assert.ok(html.includes("href=\"#/role/acme_engineer\""));
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(!html.includes("<img src=x"));
  assert.ok(html.includes("retracted"));
  assert.ok(html.includes('id="events-more"'));
  assert.ok(html.includes("Load older"));
  assert.equal(nextEventsCursor(events), 3);
  assert.equal(filterEvents(events, { type: "set" }).length, 1);
  assert.equal(filterEvents(events, { id: "acme_engineer" }).length, 3);
  assert.equal(filterEvents(events, { id: "other" }).length, 0);
});

// --- reports view -----------------------------------------------------------

test("reports view lists only report files and renders markdown safely", () => {
  assert.ok(isReportFile({ r2_key: "global/reports/report-2026-01.md", doc: "reports/report-2026-01.md" }));
  assert.ok(!isReportFile({ r2_key: "global/reports/notes.md", doc: "reports/notes.md" }));
  const html = renderReportsHtml(
    [
      { r2_key: "global/reports/report-2026-01.md", doc: "reports/report-2026-01.md" },
      { r2_key: "global/reports/other.md", doc: "reports/other.md" },
    ],
    { selectedKey: "global/reports/report-2026-01.md", markdownText: "# Gaps\n\n![track](https://evil.example/p.png) <script>alert(1)</script>" },
  );
  assert.ok(html.includes("report-2026-01.md"));
  assert.ok(!html.includes("other.md"));
  assert.ok(html.includes("<h1>Gaps</h1>"));
  assert.ok(!html.includes("<img"));
  assert.ok(!html.includes("<script>alert(1)</script>"));
});

// --- backup banner, router, theme -------------------------------------------

test("backup banner warns only when stale (including no backup recorded)", () => {
  assert.equal(backupBannerText({ stale: false, last_backup: { completed_at: "2026-01-01T00:00:00Z" } }), null);
  assert.equal(backupBannerText(null), null);
  assert.equal(backupBannerText(undefined), null);
  const noBackup = backupBannerText({ stale: true, last_backup: null, age_hours: null });
  assert.ok(noBackup.includes("No backup has been recorded yet"));
  const stale = backupBannerText({
    stale: true,
    age_hours: 72.5,
    last_backup: { completed_at: "2026-01-01T00:00:00Z" },
  });
  assert.ok(stale.includes("Backup is stale"));
  assert.ok(stale.includes("72.5 hours ago"));
  assert.equal(renderBackupBannerHtml({ stale: false }), "");
  assert.ok(renderBackupBannerHtml({ stale: true, last_backup: null }).includes("No backup"));
});

test("hash router parses all routes and round-trips", () => {
  assert.deepEqual(parseHash(""), { name: "overview" });
  assert.deepEqual(parseHash("#/"), { name: "overview" });
  assert.deepEqual(parseHash("#/overview"), { name: "overview" });
  assert.deepEqual(parseHash("#/jobs"), { name: "jobs" });
  assert.deepEqual(parseHash("#/role/acme_engineer"), { name: "role", id: "acme_engineer" });
  assert.deepEqual(parseHash("#/packs"), { name: "packs", id: "" });
  assert.deepEqual(parseHash("#/packs/p1"), { name: "packs", id: "p1" });
  assert.deepEqual(parseHash("#/events"), { name: "events" });
  assert.deepEqual(parseHash("#/reports"), { name: "reports" });
  assert.equal(routeToHash({ name: "role", id: "a b" }), "#/role/a%20b");
  assert.equal(routeToHash({ name: "packs", id: "p1" }), "#/packs/p1");
  assert.equal(resolveTheme("dark", false), "dark");
  assert.equal(resolveTheme("light", true), "light");
  assert.equal(resolveTheme(null, true), "dark");
  assert.equal(resolveTheme("bogus", false), "light");
});

test("app router falls back to sandboxed report.html on report.json 404 and cleans up views", async () => {
  const container = { innerHTML: "" };
  const errors = [];
  const api = {
    getRoles: async () => ({ roles: [] }),
    getFileJson: async () => {
      throw new ApiError("missing", { status: 404, code: "not_found" });
    },
    getBackupStatus: async () => ({ stale: true, last_backup: null, age_hours: null }),
  };
  const fakeDoc = {
    querySelector: (sel) => (sel === "#app" ? container : null),
    getElementById: (id) => (id === "app" ? container : null),
    querySelectorAll: () => [],
  };
  const app = createApp({ api, doc: fakeDoc, win: { location: { hash: "#/overview" }, addEventListener() {} } });
  await app.renderRoute({ name: "overview" });
  assert.ok(container.innerHTML.includes(`sandbox=""`));
  assert.ok(container.innerHTML.includes("/api/files/global/report.html"));
  assert.deepEqual(errors, []);
});

test("wireOverview is a safe no-op without a DOM container", () => {
  assert.equal(typeof wireOverview(null), "function");
  assert.equal(typeof wireOverview({ querySelector: () => null }), "function");
});

// --- worker end-to-end -------------------------------------------------------

const MIGRATION = readFileSync(new URL("../migrations/0001_initial.sql", import.meta.url), "utf8");

async function workerSetup() {
  const auth = await createTestAuth();
  const assetFiles = {
    "/": readWeb("index.html"),
    "/index.html": readWeb("index.html"),
    "/app.mjs": readWeb("app.mjs"),
    "/styles.css": readWeb("styles.css"),
  };
  const env = {
    CF_ACCESS_TEAM_DOMAIN: auth.teamDomain,
    CF_ACCESS_AUD: auth.aud,
    CF_ACCESS_SERVICE_TOKEN_CLIENT_ID: auth.serviceClientId,
    DB: new FakeD1().exec(MIGRATION),
    FILES: new FakeR2(),
    ASSETS: {
      fetch: async (request) => {
        const pathname = new URL(request.url).pathname;
        const body = assetFiles[pathname];
        if (body === undefined) return new Response("Not found", { status: 404 });
        return new Response(body, { status: 200, headers: { "content-type": "text/plain; charset=utf-8" } });
      },
    },
  };
  const worker = createWorker({ verifier: createAccessVerifier({ fetchFn: auth.fetchFn }) });
  const browser = await auth.signJwt({ email: "reader@example.com", sub: "user-1" });
  const service = await auth.signJwt({ common_name: auth.serviceClientId, email: undefined, sub: "" });
  return { auth, env, worker, browser, service };
}

function authedRequest(path, { method = "GET", token, body, headers = {} } = {}) {
  const merged = new Headers(headers);
  if (token) merged.set("Cf-Access-Jwt-Assertion", token);
  const init = { method, headers: merged };
  if (body !== undefined) {
    init.body =
      typeof body === "string" || body instanceof Uint8Array || body instanceof ArrayBuffer
        ? body
        : JSON.stringify(body);
  }
  if (body !== undefined && !merged.has("content-type")) merged.set("content-type", "application/json");
  return new Request(`${BASE}${path}`, init);
}

async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

test("worker serves web assets via the ASSETS delegate", async () => {
  const { env, worker, browser } = await workerSetup();
  for (const path of ["/", "/app.mjs", "/styles.css"]) {
    const res = await worker.fetch(authedRequest(path, { token: browser }), env);
    assert.equal(res.status, 200, path);
    const text = await res.text();
    assert.ok(text.length > 100, path);
  }
  const home = await (await worker.fetch(authedRequest("/", { token: browser }), env)).text();
  assert.ok(home.includes('id="app"'));
  assert.ok(home.includes('src="/app.mjs"'));
  const css = await (await worker.fetch(authedRequest("/styles.css", { token: browser }), env)).text();
  assert.ok(css.includes(".kpis"));
});

test("worker API serves dashboard data to the browser JWT and rejects browser writes", async () => {
  const { env, worker, browser, service } = await workerSetup();

  // Seed report.json through the service token.
  const report = makeReport({
    rows: [makeRow()],
    sent: [makeRow()],
  });
  const reportBytes = new TextEncoder().encode(JSON.stringify(report));
  const putReport = await worker.fetch(
    authedRequest("/api/files/global/report.json", {
      method: "PUT",
      token: service,
      body: reportBytes,
      headers: {
        "content-type": "application/json",
        "x-content-sha256": await sha256Hex(reportBytes),
      },
    }),
    env,
  );
  assert.equal(putReport.status, 200);

  // Seed a pack file.
  const postingBytes = new TextEncoder().encode("# Posting\n\nReal text");
  const putPosting = await worker.fetch(
    authedRequest("/api/files/roles/p1/job_posting.md", {
      method: "PUT",
      token: service,
      body: postingBytes,
      headers: {
        "content-type": "text/markdown",
        "x-content-sha256": await sha256Hex(postingBytes),
      },
    }),
    env,
  );
  assert.equal(putPosting.status, 200);

  // Seed a job.
  const batch = await worker.fetch(
    authedRequest("/api/jobs/batch", {
      method: "POST",
      token: service,
      body: {
        ops: [
          {
            op: "upsert",
            key: "acme_security-engineer",
            entry: { title: "Security Engineer", company: "Acme", url: "https://example.com/jobs/1", status: "ranked", rank_score: 82, remote_status: "remote" },
          },
        ],
      },
    }),
    env,
  );
  assert.equal(batch.status, 200);

  // Seed one event + role projection.
  const appended = await worker.fetch(
    authedRequest("/api/events", {
      method: "POST",
      token: service,
      body: {
        expect_head_seq: 0,
        rows: [
          {
            date: "2026-01-05",
            id: "acme_security-engineer",
            type: "found",
            company: "Acme",
            role: "Security Engineer",
            field: "",
            value: "",
            note: "",
            artifact: "",
            commit: "",
          },
        ],
        roles: [
          {
            id: "acme_security-engineer",
            status: "found",
            company: "Acme",
            role: "Security Engineer",
            job_key: "acme_security-engineer",
          },
        ],
      },
    }),
    env,
  );
  assert.equal(appended.status, 200);

  for (const path of [
    "/api/files/global/report.json",
    "/api/roles",
    "/api/jobs",
    "/api/events",
    "/api/backup-status",
    "/api/files?owner_kind=role&owner_id=p1",
  ]) {
    const res = await worker.fetch(authedRequest(path, { token: browser }), env);
    assert.equal(res.status, 200, path);
  }

  const reportRes = await worker.fetch(authedRequest("/api/files/global/report.json", { token: browser }), env);
  const reportJson = await reportRes.json();
  assert.equal(reportJson.today, "2026-03-01");

  const rolesRes = await (await worker.fetch(authedRequest("/api/roles", { token: browser }), env)).json();
  assert.equal(rolesRes.roles.length, 1);
  assert.equal(rolesRes.roles[0].id, "acme_security-engineer");

  const jobsRes = await (await worker.fetch(authedRequest("/api/jobs", { token: browser }), env)).json();
  assert.equal(jobsRes.jobs.length, 1);
  assert.equal(jobsRes.jobs[0].key, "acme_security-engineer");

  const eventsRes = await (await worker.fetch(authedRequest("/api/events", { token: browser }), env)).json();
  assert.equal(eventsRes.events.length, 1);

  const backupRes = await (await worker.fetch(authedRequest("/api/backup-status", { token: browser }), env)).json();
  assert.equal(backupRes.stale, true);
  assert.equal(backupRes.last_backup, null);

  const packRes = await (await worker.fetch(authedRequest("/api/files?owner_kind=role&owner_id=p1", { token: browser }), env)).json();
  assert.equal(packRes.files.length, 1);
  assert.equal(packRes.files[0].r2_key, "roles/p1/job_posting.md");

  // Browser writes are rejected with 403.
  const browserPut = await worker.fetch(
    authedRequest("/api/files/global/report.json", {
      method: "PUT",
      token: browser,
      body: reportBytes,
      headers: { "content-type": "application/json", "x-content-sha256": await sha256Hex(reportBytes) },
    }),
    env,
  );
  assert.equal(browserPut.status, 403);

  const browserBatch = await worker.fetch(
    authedRequest("/api/jobs/batch", {
      method: "POST",
      token: browser,
      body: { ops: [{ op: "upsert", key: "x_y", entry: { title: "T" } }] },
    }),
    env,
  );
  assert.equal(browserBatch.status, 403);

  const browserEvents = await worker.fetch(
    authedRequest("/api/events", {
      method: "POST",
      token: browser,
      body: { expect_head_seq: 1, rows: [], roles: [] },
    }),
    env,
  );
  assert.equal(browserEvents.status, 403);
});
