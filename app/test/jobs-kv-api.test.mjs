import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createWorker } from "../src/worker.mjs";
import { createAccessVerifier } from "../src/auth.mjs";
import { FakeD1, FakeR2, createTestAuth } from "./helpers/fakes.mjs";

const MIGRATION = readFileSync(new URL("../migrations/0001_initial.sql", import.meta.url), "utf8");
const BASE = "https://dashboard.example.com";

function migrate() {
  return new FakeD1().exec(MIGRATION);
}

async function setup() {
  const auth = await createTestAuth();
  const env = {
    CF_ACCESS_TEAM_DOMAIN: auth.teamDomain,
    CF_ACCESS_AUD: auth.aud,
    CF_ACCESS_SERVICE_TOKEN_CLIENT_ID: auth.serviceClientId,
    DB: migrate(),
    FILES: new FakeR2(),
  };
  const worker = createWorker({ verifier: createAccessVerifier({ fetchFn: auth.fetchFn }) });
  const browser = await auth.signJwt({ email: "reader@example.com", sub: "user-1" });
  const service = await auth.signJwt({ common_name: auth.serviceClientId, email: undefined, sub: "" });
  const wrongService = await auth.signJwt({ common_name: "some-other-client", email: undefined, sub: "" });
  return { auth, env, worker, browser, service, wrongService };
}

function request(path, { method = "GET", token, headers = {}, body } = {}) {
  const merged = new Headers(headers);
  if (token) merged.set("Cf-Access-Jwt-Assertion", token);
  return new Request(`${BASE}${path}`, { method, headers: merged, body });
}

async function batch(worker, env, token, ops) {
  return worker.fetch(
    request("/api/jobs/batch", {
      method: "POST",
      token,
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ops }),
    }),
    env,
  );
}

function jobEntry(overrides = {}) {
  return {
    title: "Security Analyst",
    company: "Acme",
    url: "https://example.com/jobs/1",
    status: "new",
    remote_status: "remote",
    first_seen: "2026-12-01",
    ...overrides,
  };
}

async function seedJobs(worker, env, service, entries) {
  const ops = entries.map(([key, entry]) => ({ op: "upsert", key, entry }));
  const res = await batch(worker, env, service, ops);
  assert.equal(res.status, 200);
  return res.json();
}

async function getJob(worker, env, token, path) {
  return worker.fetch(request(path, { token }), env);
}

async function kvPut(worker, env, token, ns, key, body) {
  return worker.fetch(
    request(`/api/kv/${ns}/${key}`, {
      method: "PUT",
      token,
      headers: { "content-type": "application/json" },
      body: typeof body === "string" ? body : JSON.stringify(body),
    }),
    env,
  );
}

test("auth matrix: reads need any Access JWT, writes need the service token", async () => {
  const { env, worker, browser, service, wrongService } = await setup();
  await seedJobs(worker, env, service, [["job-1", jobEntry()]]);

  for (const [method, path] of [
    ["GET", "/api/jobs"],
    ["GET", "/api/jobs/job-1"],
    ["POST", "/api/jobs/batch"],
    ["GET", "/api/kv/system"],
    ["PUT", "/api/kv/system/cursor"],
    ["DELETE", "/api/kv/system/cursor"],
  ]) {
    const res = await worker.fetch(request(path, { method }), env);
    assert.equal(res.status, 401, `${method} ${path} without a token`);
  }

  assert.equal((await worker.fetch(request("/api/jobs", { token: browser }), env)).status, 200);
  assert.equal((await worker.fetch(request("/api/jobs/job-1", { token: browser }), env)).status, 200);
  assert.equal(
    (await batch(worker, env, browser, [{ op: "upsert", key: "x", entry: jobEntry() }])).status,
    403,
  );
  assert.equal((await kvPut(worker, env, browser, "system", "cursor", { value: 1 })).status, 403);
  assert.equal(
    (await worker.fetch(request("/api/kv/system/cursor", { method: "DELETE", token: browser }), env)).status,
    403,
  );

  assert.equal(
    (await batch(worker, env, wrongService, [{ op: "upsert", key: "y", entry: jobEntry() }])).status,
    403,
  );
  assert.equal((await kvPut(worker, env, wrongService, "system", "c2", { value: 1 })).status, 403);

  assert.equal((await batch(worker, env, service, [{ op: "upsert", key: "z", entry: jobEntry() }])).status, 200);
  assert.equal((await kvPut(worker, env, service, "system", "c3", { value: 1 })).status, 200);
});

test("GET /api/jobs paginates with limit/after/next and HEAD has no body", async () => {
  const { env, worker, browser, service } = await setup();
  await seedJobs(
    worker,
    env,
    service,
    [1, 2, 3, 4, 5].map((n) => [`job-${n}`, jobEntry({ title: `Job ${n}` })]),
  );

  const seen = [];
  let after = null;
  let pages = 0;
  while (true) {
    const qs = after ? `?limit=2&after=${encodeURIComponent(after)}` : "?limit=2";
    const res = await getJob(worker, env, browser, `/api/jobs${qs}`);
    assert.equal(res.status, 200);
    const data = await res.json();
    pages += 1;
    for (const row of data.jobs) {
      seen.push(row.key);
      assert.equal(row.entry.title, `Job ${row.key.slice(-1)}`);
      assert.equal(row.deleted_at, null);
      assert.ok(row.updated_at);
    }
    if (data.next === null) break;
    after = data.next;
    assert.ok(pages < 10, "pagination must terminate");
  }
  assert.deepEqual(seen, ["job-1", "job-2", "job-3", "job-4", "job-5"]);
  assert.equal(pages, 3);

  const head = await worker.fetch(request("/api/jobs", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");
  assert.match(head.headers.get("content-type"), /^application\/json/);
});

test("GET /api/jobs validates limit and min_score and applies filters", async () => {
  const { env, worker, browser, service } = await setup();
  await seedJobs(worker, env, service, [
    ["job-a", jobEntry({ status: "new", rank_score: 40, remote_status: "onsite", title: "A" })],
    ["job-b", jobEntry({ status: "ranked", rank_score: 82.6, remote_status: "remote", title: "B" })],
    ["job-c", jobEntry({ status: "ranked", rank_score: 90, remote: true, remote_status: undefined, workplace: undefined, title: "C" })],
  ]);

  for (const qs of ["?limit=0", "?limit=501", "?limit=abc", "?limit=1.5", "?min_score=abc", "?min_score=1.5"]) {
    const res = await getJob(worker, env, browser, `/api/jobs${qs}`);
    assert.equal(res.status, 400, qs);
    assert.equal((await res.json()).error, "invalid_query", qs);
  }

  const ranked = await (await getJob(worker, env, browser, "/api/jobs?status=ranked")).json();
  assert.deepEqual(ranked.jobs.map((r) => r.key), ["job-b", "job-c"]);
  assert.equal(ranked.jobs[0].rank_score, 83, "rank_score is rounded with Math.round");

  const strong = await (await getJob(worker, env, browser, "/api/jobs?min_score=85")).json();
  assert.deepEqual(strong.jobs.map((r) => r.key), ["job-c"]);

  const remote = await (await getJob(worker, env, browser, "/api/jobs?remote_status=remote")).json();
  assert.deepEqual(remote.jobs.map((r) => r.key), ["job-b", "job-c"]);

  // Deterministic changed_since via direct timestamp edits.
  await env.DB.prepare("UPDATE jobs SET updated_at = ?1 WHERE key = ?2").bind("2026-01-01T00:00:00.000Z", "job-a").run();
  await env.DB.prepare("UPDATE jobs SET updated_at = ?1 WHERE key = ?2").bind("2026-06-01T00:00:00.000Z", "job-b").run();
  await env.DB.prepare("UPDATE jobs SET updated_at = ?1 WHERE key = ?2").bind("2026-12-01T00:00:00.000Z", "job-c").run();
  const changed = await (
    await getJob(worker, env, browser, "/api/jobs?changed_since=2026-03-01T00:00:00.000Z")
  ).json();
  assert.deepEqual(changed.jobs.map((r) => r.key), ["job-b", "job-c"]);
});

test("derived columns follow remote_status > workplace > remote precedence", async () => {
  const { env, worker, browser, service } = await setup();
  await seedJobs(worker, env, service, [
    ["k1", { title: "T1", company: "Co", status: "new", remote_status: "hybrid", workplace: "onsite", remote: "remote" }],
    ["k2", { title: "T2", company: "Co", status: "new", workplace: "onsite", remote: "remote" }],
    ["k3", { title: "T3", company: "Co", status: "new", remote: "field" }],
    ["k4", { title: "T4", company: "Co", status: "new", remote: true }],
    ["k5", { title: "T5", company: "Co", status: "new", remote: false, rank_score: "high" }],
  ]);
  const data = await (await getJob(worker, env, browser, "/api/jobs")).json();
  const byKey = Object.fromEntries(data.jobs.map((r) => [r.key, r]));
  assert.equal(byKey.k1.remote_status, "hybrid");
  assert.equal(byKey.k2.remote_status, "onsite");
  assert.equal(byKey.k3.remote_status, "field");
  assert.equal(byKey.k4.remote_status, "remote");
  assert.equal(byKey.k5.remote_status, "");
  assert.equal(byKey.k5.rank_score, null);
});

test("GET /api/jobs/:key handles encoding, 404, soft deletes and HEAD", async () => {
  const { env, worker, browser, service } = await setup();
  await seedJobs(worker, env, service, [
    ["plain", jobEntry({ title: "Plain" })],
    ["job key/with slash", jobEntry({ title: "Spaced" })],
  ]);

  const got = await getJob(worker, env, browser, `/api/jobs/${encodeURIComponent("job key/with slash")}`);
  assert.equal(got.status, 200);
  const body = await got.json();
  assert.equal(body.key, "job key/with slash");
  assert.equal(body.entry.title, "Spaced");

  assert.equal((await getJob(worker, env, browser, "/api/jobs/missing")).status, 404);
  const bad = await getJob(worker, env, browser, "/api/jobs/%ZZ");
  assert.equal(bad.status, 400);
  assert.equal((await bad.json()).error, "invalid_key");

  const head = await worker.fetch(request("/api/jobs/plain", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");

  const del = await batch(worker, env, service, [{ op: "delete", key: "plain" }]);
  assert.equal(del.status, 200);
  assert.equal((await getJob(worker, env, browser, "/api/jobs/plain")).status, 404);
  const included = await getJob(worker, env, browser, "/api/jobs/plain?include_deleted=1");
  assert.equal(included.status, 200);
  const includedBody = await included.json();
  assert.ok(includedBody.deleted_at);
  assert.equal(includedBody.entry.title, "Plain");

  const listDefault = await (await getJob(worker, env, browser, "/api/jobs")).json();
  assert.deepEqual(listDefault.jobs.map((r) => r.key), ["job key/with slash"]);
  const listAll = await (await getJob(worker, env, browser, "/api/jobs?include_deleted=true")).json();
  assert.deepEqual(listAll.jobs.map((r) => r.key), ["job key/with slash", "plain"]);
});

test("POST /api/jobs/batch validates ops, keys, entries and sizes", async () => {
  const { env, worker, service } = await setup();

  const expect400 = async (ops, label) => {
    const res = await batch(worker, env, service, ops);
    assert.equal(res.status, 400, label);
    assert.equal((await res.json()).error, "invalid_batch", label);
  };
  await expect400([], "empty ops");
  await expect400(
    Array.from({ length: 101 }, (_, i) => ({ op: "upsert", key: `k${i}`, entry: jobEntry() })),
    "101 ops",
  );
  await expect400([{ op: "merge", key: "a", entry: jobEntry() }], "bad op");
  await expect400([{ op: "upsert", key: "", entry: jobEntry() }], "empty key");
  await expect400([{ op: "upsert", key: "x".repeat(513), entry: jobEntry() }], "long key");
  await expect400(
    [
      { op: "upsert", key: "dup", entry: jobEntry() },
      { op: "delete", key: "dup" },
    ],
    "duplicate key",
  );
  await expect400([{ op: "upsert", key: "a", entry: ["nope"] }], "array entry");
  await expect400([{ op: "upsert", key: "a", entry: jobEntry(), expect_updated_at: 42 }], "bad expect type");

  const big = await batch(worker, env, service, [
    { op: "upsert", key: "big", entry: jobEntry({ blob: "x".repeat(1048576 + 1) }) },
  ]);
  assert.equal(big.status, 413);
  assert.equal((await big.json()).error, "payload_too_large");

  const tooBigBody = await worker.fetch(
    request("/api/jobs/batch", {
      method: "POST",
      token: service,
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ops: [{ op: "upsert", key: "huge", entry: jobEntry({ blob: "y".repeat(2200000) }) }] }),
    }),
    env,
  );
  assert.equal(tooBigBody.status, 413);

  const list = await env.DB.prepare("SELECT key FROM jobs").all();
  assert.deepEqual(list.results, []);
});

test("batch optimistic concurrency: one stale expect rolls back the whole batch with 409 conflicts", async () => {
  const { env, worker, browser, service } = await setup();
  const seeded = await seedJobs(worker, env, service, [
    ["job-a", jobEntry({ title: "A1" })],
    ["job-b", jobEntry({ title: "B1" })],
    ["job-c", jobEntry({ title: "C1" })],
  ]);
  const baseUpdated = seeded.updated_at;

  const res = await batch(worker, env, service, [
    { op: "upsert", key: "job-a", entry: jobEntry({ title: "A2" }), expect_updated_at: baseUpdated },
    { op: "upsert", key: "job-b", entry: jobEntry({ title: "B2" }), expect_updated_at: "1970-01-01T00:00:00.000Z" },
    { op: "upsert", key: "job-c", entry: jobEntry({ title: "C2" }), expect_updated_at: baseUpdated },
  ]);
  assert.equal(res.status, 409);
  const payload = await res.json();
  assert.equal(payload.error, "conflict");
  assert.equal(payload.conflicts.length, 1);
  assert.equal(payload.conflicts[0].key, "job-b");
  assert.equal(payload.conflicts[0].expected_updated_at, "1970-01-01T00:00:00.000Z");
  assert.equal(payload.conflicts[0].actual_updated_at, baseUpdated);
  assert.equal(payload.conflicts[0].deleted_at, null);
  assert.equal(payload.conflicts[0].entry.title, "B1");

  for (const [key, title] of [["job-a", "A1"], ["job-b", "B1"], ["job-c", "C1"]]) {
    const got = await (await getJob(worker, env, browser, `/api/jobs/${key}`)).json();
    assert.equal(got.entry.title, title, `${key} must be rolled back`);
    assert.equal(got.updated_at, baseUpdated);
  }
});

test("batch expect_updated_at null means insert-if-absent (and succeeds after a soft delete)", async () => {
  const { env, worker, browser, service } = await setup();
  await seedJobs(worker, env, service, [["active", jobEntry({ title: "Live" })]]);

  const clash = await batch(worker, env, service, [
    { op: "upsert", key: "active", entry: jobEntry({ title: "Overwrite" }), expect_updated_at: null },
  ]);
  assert.equal(clash.status, 409);
  const clashBody = await clash.json();
  assert.equal(clashBody.conflicts[0].key, "active");
  assert.equal(clashBody.conflicts[0].expected_updated_at, null);
  assert.ok(clashBody.conflicts[0].actual_updated_at);
  assert.equal((await (await getJob(worker, env, browser, "/api/jobs/active")).json()).entry.title, "Live");

  const fresh = await batch(worker, env, service, [
    { op: "upsert", key: "brand-new", entry: jobEntry(), expect_updated_at: null },
  ]);
  assert.equal(fresh.status, 200);
  const freshBody = await fresh.json();
  assert.equal(freshBody.ok, true);
  assert.equal(freshBody.applied, 1);
  assert.equal(freshBody.results[0].key, "brand-new");

  await batch(worker, env, service, [{ op: "delete", key: "active" }]);
  const revived = await batch(worker, env, service, [
    { op: "upsert", key: "active", entry: jobEntry({ title: "Revived" }), expect_updated_at: null },
  ]);
  assert.equal(revived.status, 200);
  const revivedJob = await (await getJob(worker, env, browser, "/api/jobs/active")).json();
  assert.equal(revivedJob.entry.title, "Revived");
  assert.equal(revivedJob.deleted_at, null);
});

test("wrong methods on jobs routes answer 405 with Allow", async () => {
  const { env, worker, service } = await setup();
  const list = await worker.fetch(request("/api/jobs", { method: "PUT", token: service, body: "{}" }), env);
  assert.equal(list.status, 405);
  assert.equal(list.headers.get("allow"), "GET, HEAD");

  const single = await worker.fetch(request("/api/jobs/job-1", { method: "DELETE", token: service }), env);
  assert.equal(single.status, 405);
  assert.equal(single.headers.get("allow"), "GET, HEAD");

  const batchRes = await worker.fetch(request("/api/jobs/batch", { method: "GET", token: service }), env);
  assert.equal(batchRes.status, 405);
  assert.equal(batchRes.headers.get("allow"), "POST");
});

test("kv put/get/list/delete round trip with expect_updated_at guards", async () => {
  const { env, worker, browser, service } = await setup();

  const put = await kvPut(worker, env, service, "system", "cursor", { value: { at: 1 } });
  assert.equal(put.status, 200);
  const putBody = await put.json();
  assert.equal(putBody.ok, true);
  assert.deepEqual(putBody.value, { at: 1 });

  const got = await worker.fetch(request("/api/kv/system/cursor", { token: browser }), env);
  assert.equal(got.status, 200);
  assert.deepEqual(await got.json(), {
    ns: "system",
    key: "cursor",
    value: { at: 1 },
    updated_at: putBody.updated_at,
  });

  const list = await (await worker.fetch(request("/api/kv/system", { token: browser }), env)).json();
  assert.deepEqual(list, {
    ns: "system",
    items: [{ key: "cursor", value: { at: 1 }, updated_at: putBody.updated_at }],
  });

  const head = await worker.fetch(request("/api/kv/system", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");

  // Insert-if-absent guard fails when the row exists.
  const nullClash = await kvPut(worker, env, service, "system", "cursor", {
    value: { at: 2 },
    expect_updated_at: null,
  });
  assert.equal(nullClash.status, 409);
  const nullBody = await nullClash.json();
  assert.equal(nullBody.error, "conflict");
  assert.deepEqual(nullBody.current.value, { at: 1 });

  // A stale string guard fails and reports the current row.
  const stale = await kvPut(worker, env, service, "system", "cursor", {
    value: { at: 3 },
    expect_updated_at: "1970-01-01T00:00:00.000Z",
  });
  assert.equal(stale.status, 409);
  assert.equal((await stale.json()).current.updated_at, putBody.updated_at);

  // The correct guard succeeds.
  const guarded = await kvPut(worker, env, service, "system", "cursor", {
    value: { at: 4 },
    expect_updated_at: putBody.updated_at,
  });
  assert.equal(guarded.status, 200);
  assert.deepEqual((await guarded.json()).value, { at: 4 });

  // Null guard inserts a fresh key.
  const fresh = await kvPut(worker, env, service, "system", "fresh", { value: [1, 2], expect_updated_at: null });
  assert.equal(fresh.status, 200);

  const deleted = await worker.fetch(request("/api/kv/system/cursor", { method: "DELETE", token: service }), env);
  assert.equal(deleted.status, 200);
  assert.deepEqual(await deleted.json(), { ok: true, deleted: true, ns: "system", key: "cursor" });
  assert.equal((await worker.fetch(request("/api/kv/system/cursor", { token: browser }), env)).status, 404);

  const deletedAgain = await worker.fetch(request("/api/kv/system/cursor", { method: "DELETE", token: service }), env);
  assert.equal((await deletedAgain.json()).deleted, false);
});

test("kv enforces the exact 64 KiB value cap, missing value, and ns/key validation", async () => {
  const { env, worker, browser, service } = await setup();

  const exact = "x".repeat(65534); // JSON.stringify adds the two quotes: 65536 bytes.
  const ok = await kvPut(worker, env, service, "system", "exact", { value: exact });
  assert.equal(ok.status, 200);

  const over = await kvPut(worker, env, service, "system", "over", { value: "x".repeat(65535) });
  assert.equal(over.status, 413);
  assert.equal((await over.json()).error, "payload_too_large");

  const missing = await kvPut(worker, env, service, "system", "novalue", { expect_updated_at: null });
  assert.equal(missing.status, 400);

  for (const path of [
    "/api/kv/bad%20ns/cursor",
    "/api/kv/system/bad%2Fkey",
    `/api/kv/system/${"k".repeat(129)}`,
    "/api/kv//cursor",
    "/api/kv/system/bad%ZZ",
  ]) {
    const res = await worker.fetch(
      request(path, { method: "PUT", token: service, headers: { "content-type": "application/json" }, body: JSON.stringify({ value: 1 }) }),
      env,
    );
    assert.equal(res.status, 400, path);
    assert.equal((await res.json()).error, "invalid_key", path);
  }

  const badMethod = await worker.fetch(request("/api/kv/system", { method: "POST", token: service, body: "{}" }), env);
  assert.equal(badMethod.status, 405);
  assert.equal(badMethod.headers.get("allow"), "GET, HEAD");
  assert.equal((await worker.fetch(request("/api/kv/system/cursor", { token: browser }), env)).status, 404);
});
