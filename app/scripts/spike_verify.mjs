#!/usr/bin/env node
// Spike verification runner for the records API (no dependencies).
//
//   node scripts/spike_verify.mjs --url https://dashboard.example.com --mode s1 [--iterations 100]
//   node scripts/spike_verify.mjs --url https://dashboard.example.com --mode s2 [--iterations 10]
//   ... [--single-header] [--no-auth-headers]
//
// S1 is the concurrent-write race: two writers post with the same expect_head_seq; exactly one must
// win and the other must get 409 with the new head_seq (never a silent overwrite or a 5xx).
// S2 is a latency benchmark that also reminds you to read CPU time in the Workers dashboard
// (the Free plan allows 10 ms CPU per request).
//
// Phase 0 note: /api/health is implemented now; /api/events arrives in PR 6 (Phase 4) and
// /api/jobs in PR 5 (Phase 3). S1 needs /api/events, so it fails cleanly with a 404 until then.
//
// Secrets: CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET are read from the environment only. They
// are never printed, and error messages name a missing variable without showing any value.

import { fileURLToPath } from "node:url";

export class SpikeError extends Error {
  constructor(message) {
    super(message);
    this.name = "SpikeError";
  }
}

/** Build the Access headers for a request. Never includes secret values in an error message. */
export function buildAuthHeaders(env = {}, { singleHeader = false, noAuthHeaders = false } = {}) {
  if (noAuthHeaders) return {};
  const id = env.CF_ACCESS_CLIENT_ID;
  const secret = env.CF_ACCESS_CLIENT_SECRET;
  const missing = [id ? null : "CF_ACCESS_CLIENT_ID", secret ? null : "CF_ACCESS_CLIENT_SECRET"].filter(Boolean);
  if (missing.length) {
    throw new SpikeError(`Missing ${missing.join(", ")}. Set the Access service token in the environment (never in the repo).`);
  }
  if (singleHeader) {
    return {
      Authorization: JSON.stringify({
        "cf-access-client-id": id,
        "cf-access-client-secret": secret,
      }),
    };
  }
  return { "CF-Access-Client-Id": id, "CF-Access-Client-Secret": secret };
}

async function readJson(res) {
  try {
    return await res.json();
  } catch {
    return {};
  }
}

async function drain(res) {
  try {
    if (typeof res.text === "function") await res.text();
  } catch {
    /* body already read or empty */
  }
}

/** The head_seq field from a response body, accepting the shapes the API has used. */
export function headSeq(body) {
  if (!body || typeof body !== "object") return null;
  const candidates = [body.head_seq, body.headSeq, body.data?.head_seq, body.data?.headSeq, body.meta?.head_seq];
  for (const value of candidates) {
    if (Number.isInteger(value)) return value;
    if (typeof value === "string" && /^\d+$/.test(value)) return Number(value);
  }
  return null;
}

const rootOf = (baseUrl) => String(baseUrl || "").replace(/\/+$/, "");

function eventPayload(expectHeadSeq, roleId) {
  return {
    expect_head_seq: expectHeadSeq,
    rows: [
      {
        date: new Date().toISOString().slice(0, 10),
        id: roleId,
        type: "set",
        company: "Spike",
        role: roleId,
        field: "status",
        value: "drafted",
        note: "spike_verify S1",
        artifact: "",
        commit: "",
      },
    ],
    roles: [],
  };
}

async function postEvent(fetchFn, url, headers, expectHeadSeq, roleId) {
  const res = await fetchFn(url, {
    method: "POST",
    headers: { ...headers, "content-type": "application/json" },
    body: JSON.stringify(eventPayload(expectHeadSeq, roleId)),
  });
  return { status: res.status, body: await readJson(res) };
}

/**
 * S1: run `iterations` pairs of concurrent writes, each pair with the same expect_head_seq.
 * Invariant per pair: exactly one 200/201 (advancing the head by one) and one 409 whose body
 * reports the new head_seq. The final head must be initialHead + iterations.
 */
export async function runSpikeS1({ baseUrl, iterations = 100, headers = {}, fetchFn = fetch, log = () => {} }) {
  if (!Number.isInteger(iterations) || iterations < 1) throw new SpikeError("iterations must be a positive integer.");
  const eventsUrl = `${rootOf(baseUrl)}/api/events`;

  const initialRes = await fetchFn(`${eventsUrl}?limit=1`, { method: "GET", headers });
  const initialBody = await readJson(initialRes);
  if (!initialRes.ok) {
    throw new SpikeError(`S1 needs GET /api/events (PR 6 / Phase 4); the server returned HTTP ${initialRes.status}. Nothing was written.`);
  }
  const initialHead = headSeq(initialBody);
  if (initialHead === null) throw new SpikeError("GET /api/events did not return a head_seq.");

  let head = initialHead;
  for (let i = 0; i < iterations; i += 1) {
    const expected = head;
    const pair = await Promise.all([
      postEvent(fetchFn, eventsUrl, headers, expected, `spike-s1-${i}-a`),
      postEvent(fetchFn, eventsUrl, headers, expected, `spike-s1-${i}-b`),
    ]);
    const winners = pair.filter((r) => r.status === 200 || r.status === 201);
    const conflicts = pair.filter((r) => r.status === 409);
    const statuses = pair.map((r) => r.status).join(", ");
    if (winners.length !== 1 || conflicts.length !== 1) {
      throw new SpikeError(`S1 iteration ${i + 1} broke the race invariant: statuses ${statuses}; expected exactly one 2xx and one 409.`);
    }
    const conflictHead = conflicts.map((r) => headSeq(r.body)).find((v) => v !== null);
    if (conflictHead !== expected + 1) {
      throw new SpikeError(`S1 iteration ${i + 1}: the 409 reported head_seq ${conflictHead ?? "(missing)"}, expected ${expected + 1}.`);
    }
    const winnerHead = winners.map((r) => headSeq(r.body)).find((v) => v !== null);
    if (winnerHead !== undefined && winnerHead !== expected + 1) {
      throw new SpikeError(`S1 iteration ${i + 1}: the winner reported head_seq ${winnerHead}, expected ${expected + 1}.`);
    }
    head = expected + 1;
    log(`S1 ${i + 1}/${iterations}: head_seq ${expected} -> ${head} (one 2xx, one 409)`);
  }

  const finalRes = await fetchFn(`${eventsUrl}?limit=1`, { method: "GET", headers });
  const finalHead = headSeq(await readJson(finalRes));
  if (finalHead !== initialHead + iterations) {
    throw new SpikeError(`S1 head_seq did not advance exactly once per iteration: ${initialHead} + ${iterations} != ${finalHead ?? "(missing)"}.`);
  }
  return { ok: true, initialHead, finalHead, iterations };
}

/** Nearest-rank percentile of a numeric sample. */
export function percentile(values, p) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.max(1, Math.ceil((p / 100) * sorted.length));
  return sorted[Math.min(sorted.length, rank) - 1];
}

function summarize(times) {
  return {
    samples: times.length,
    p50: percentile(times, 50),
    p95: percentile(times, 95),
    max: times.length ? Math.max(...times) : null,
  };
}

const round = (v) => (v === null ? "-" : `${Math.round(v * 100) / 100}`);

/**
 * S2: measure round-trip latency for the read endpoints and a write probe. Endpoints that do not
 * exist yet are kept in the table with their status (pre-Phase-3 / pre-Phase-4), not treated as a
 * failure. CPU time is not measurable from the client: read it in the Workers dashboard.
 */
export async function runSpikeS2({ baseUrl, headers = {}, fetchFn = fetch, samples = 10, now = () => performance.now(), log = () => {} }) {
  if (!Number.isInteger(samples) || samples < 1) throw new SpikeError("samples must be a positive integer.");
  const root = rootOf(baseUrl);
  const targets = [
    { name: "GET /api/health", path: "/api/health", init: { method: "GET" } },
    { name: "GET /api/jobs?limit=100", path: "/api/jobs?limit=100", init: { method: "GET" }, phase: "Phase 3" },
    { name: "POST /api/events", path: "/api/events", init: { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ expect_head_seq: -1, rows: [], roles: [] }) }, phase: "Phase 4" },
  ];

  const results = [];
  for (const target of targets) {
    const times = [];
    let status = null;
    for (let i = 0; i < samples; i += 1) {
      const start = now();
      const res = await fetchFn(`${root}${target.path}`, { ...target.init, headers: { ...headers, ...(target.init.headers || {}) } });
      times.push(now() - start);
      status = res.status;
      await drain(res);
    }
    const available = status !== 404 && status !== 501;
    const row = { name: target.name, status, available, phase: target.phase, ...summarize(times) };
    results.push(row);
    log(`${row.name}: HTTP ${row.status}${row.available ? "" : ` (not available yet${row.phase ? `, ${row.phase}` : ""})`} - p50 ${round(row.p50)} ms, p95 ${round(row.p95)} ms, max ${round(row.max)} ms`);
  }

  const markdown = [
    "| Probe | HTTP | Available | p50 (ms) | p95 (ms) | max (ms) |",
    "| --- | --- | --- | --- | --- | --- |",
    ...results.map((r) => `| ${r.name} | ${r.status} | ${r.available ? "yes" : `no${r.phase ? ` (${r.phase})` : ""}`} | ${round(r.p50)} | ${round(r.p95)} | ${round(r.max)} |`),
  ].join("\n");
  log(`\n${markdown}`);
  log("\nReminder: read CPU time for the same requests in the Cloudflare Workers dashboard. The Free plan allows 10 ms CPU per request; wall-clock round trip includes network latency.");
  return { results, markdown };
}

/** Parse the spike CLI flags. */
export function parseArgs(argv) {
  const args = { url: null, mode: null, iterations: null, singleHeader: false, noAuthHeaders: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--single-header") args.singleHeader = true;
    else if (arg === "--no-auth-headers") args.noAuthHeaders = true;
    else if (["--url", "--mode", "--iterations"].includes(arg)) {
      const value = argv[++i];
      if (value === undefined) throw new SpikeError(`${arg} needs a value.`);
      if (arg === "--iterations") {
        if (!/^\d+$/.test(value) || Number(value) < 1) throw new SpikeError("--iterations must be a positive integer.");
        args.iterations = Number(value);
      } else args[arg.slice(2)] = value;
    } else throw new SpikeError(`Unknown argument ${arg}.`);
  }
  if (!args.url) throw new SpikeError("--url is required (for example https://dashboard.example.com).");
  if (!["s1", "s2"].includes(args.mode)) throw new SpikeError("--mode is required: s1 or s2.");
  return args;
}

async function main(argv) {
  const args = parseArgs(argv);
  const headers = buildAuthHeaders(process.env, { singleHeader: args.singleHeader, noAuthHeaders: args.noAuthHeaders });
  const options = { baseUrl: args.url, headers };
  if (args.mode === "s1") {
    const result = await runSpikeS1({ ...options, iterations: args.iterations ?? 100, log: console.log });
    console.log(`S1 PASS: head_seq ${result.initialHead} -> ${result.finalHead} over ${result.iterations} concurrent pairs.`);
  } else {
    await runSpikeS2({ ...options, samples: args.iterations ?? 10, log: console.log });
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch((error) => {
    console.error(error instanceof SpikeError ? `error: ${error.message}` : error);
    process.exit(1);
  });
}
