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
  return { auth, env, worker, browser, service };
}

function request(path, { method = "GET", token, headers = {}, body } = {}) {
  const merged = new Headers(headers);
  if (token) merged.set("Cf-Access-Jwt-Assertion", token);
  return new Request(`${BASE}${path}`, { method, headers: merged, body });
}

async function postEvents(worker, env, token, payload) {
  return worker.fetch(
    request("/api/events", {
      method: "POST",
      token,
      headers: { "content-type": "application/json" },
      body: typeof payload === "string" ? payload : JSON.stringify(payload),
    }),
    env,
  );
}

async function getHead(worker, env, token) {
  const res = await worker.fetch(request("/api/events?limit=1", { token }), env);
  assert.equal(res.status, 200);
  return (await res.json()).head_seq;
}

function ev(overrides = {}) {
  return {
    date: "2026-01-01",
    id: "acme_role",
    type: "found",
    company: "Acme",
    role: "Security Architect",
    ...overrides,
  };
}

function roleProjection(overrides = {}) {
  return {
    id: "acme_role",
    company: "Acme",
    role: "Security Architect",
    status: "found",
    found_on: "2026-01-01",
    history: [{ date: "2026-01-01", status: "found" }],
    actions: [],
    events: [],
    ...overrides,
  };
}

test("auth matrix: event/role reads need any JWT, writes need the service token", async () => {
  const { env, worker, browser, service } = await setup();
  const seeded = await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev()],
    roles: [roleProjection()],
  });
  assert.equal(seeded.status, 200);

  for (const [method, path] of [
    ["GET", "/api/events"],
    ["GET", "/api/roles"],
    ["GET", "/api/roles/acme_role"],
    ["POST", "/api/events"],
    ["PUT", "/api/roles/rebuild"],
  ]) {
    const res = await worker.fetch(request(path, method === "GET" ? { method } : { method, body: "{}" }), env);
    assert.equal(res.status, 401, `${method} ${path} without a token`);
  }

  assert.equal((await worker.fetch(request("/api/events", { token: browser }), env)).status, 200);
  assert.equal((await worker.fetch(request("/api/roles", { token: browser }), env)).status, 200);
  assert.equal((await worker.fetch(request("/api/roles/acme_role", { token: browser }), env)).status, 200);
  assert.equal(
    (await postEvents(worker, env, browser, { expect_head_seq: 1, rows: [ev({ type: "validated" })] })).status,
    403,
  );
  assert.equal(
    (
      await worker.fetch(
        request("/api/roles/rebuild", {
          method: "PUT",
          token: browser,
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ roles: [] }),
        }),
        env,
      )
    ).status,
    403,
  );

  const ok = await postEvents(worker, env, service, {
    expect_head_seq: 1,
    rows: [ev({ type: "validated", date: "2026-01-02" })],
  });
  assert.equal(ok.status, 200);
});

test("GET /api/events orders by (date, seq) and honours id/since_seq/limit/head_seq", async () => {
  const { env, worker, browser, service } = await setup();
  const first = await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [
      ev({ date: "2026-01-03", id: "acme_role" }),
      ev({ date: "2026-01-01", id: "beta_role", company: "Beta", role: "Analyst" }),
      ev({ date: "2026-01-02", id: "acme_role", type: "set", field: "url", value: "https://example.com/j" }),
    ],
  });
  assert.equal(first.status, 200);
  const firstBody = await first.json();
  assert.deepEqual(firstBody, { ok: true, head_seq: 3, inserted: 3, seqs: [1, 2, 3] });

  const all = await (await worker.fetch(request("/api/events", { token: browser }), env)).json();
  assert.equal(all.head_seq, 3);
  assert.equal(all.has_more, false);
  assert.deepEqual(all.events.map((e) => e.seq), [2, 3, 1], "(date, seq) order, not insertion order");
  assert.equal(all.events[0].id, "beta_role");

  const byId = await (await worker.fetch(request("/api/events?id=acme_role", { token: browser }), env)).json();
  assert.deepEqual(byId.events.map((e) => e.seq), [3, 1]);

  const since = await (await worker.fetch(request("/api/events?since_seq=1", { token: browser }), env)).json();
  assert.deepEqual(since.events.map((e) => e.seq), [2, 3]);

  const paged = await (await worker.fetch(request("/api/events?limit=2", { token: browser }), env)).json();
  assert.deepEqual(paged.events.map((e) => e.seq), [2, 3]);
  assert.equal(paged.has_more, true);

  for (const qs of ["?since_seq=-1", "?since_seq=abc", "?since_seq=1.5", "?limit=0", "?limit=2001", "?limit=abc"]) {
    const res = await worker.fetch(request(`/api/events${qs}`, { token: browser }), env);
    assert.equal(res.status, 400, qs);
    assert.equal((await res.json()).error, "invalid_query", qs);
  }

  const head = await worker.fetch(request("/api/events", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");
  assert.match(head.headers.get("content-type"), /^application\/json/);
});

test("POST /api/events validates shapes, caps the body, and stamps the writer", async () => {
  const { auth, env, worker, service } = await setup();

  const expect400 = async (payload, label) => {
    const res = await postEvents(worker, env, service, payload);
    assert.equal(res.status, 400, label);
    assert.equal((await res.json()).error, "invalid_event", label);
  };
  await expect400({ rows: [ev()] }, "missing expect_head_seq");
  await expect400({ expect_head_seq: -1, rows: [ev()] }, "negative expect");
  await expect400({ expect_head_seq: 0.5, rows: [ev()] }, "fractional expect");
  await expect400({ expect_head_seq: 0, rows: [] }, "empty rows");
  await expect400({ expect_head_seq: 0, rows: [ev(), ev(), ev()], roles: "nope" }, "roles not an array");
  await expect400({ expect_head_seq: 0, rows: [ev({ date: "2026-1-01" })] }, "unpadded date");
  await expect400({ expect_head_seq: 0, rows: [ev({ date: "2026-02-30" })] }, "impossible date");
  await expect400({ expect_head_seq: 0, rows: [ev({ date: "" })] }, "empty date");
  await expect400({ expect_head_seq: 0, rows: [ev({ id: "Bad Id" })] }, "bad id");
  await expect400({ expect_head_seq: 0, rows: [ev({ id: "" })] }, "empty id");
  await expect400({ expect_head_seq: 0, rows: [ev({ type: "" })] }, "empty type");
  await expect400({ expect_head_seq: 0, rows: [ev({ value: 42 })] }, "non-string value");
  await expect400(
    { expect_head_seq: 0, rows: [ev()], roles: [{ id: "acme_role", status: "found" }] },
    "role missing company/role",
  );
  await expect400(
    { expect_head_seq: 0, rows: [ev()], roles: [{ id: "Bad", status: "found", company: "Acme", role: "Architect" }] },
    "role bad id",
  );

  const tooBig = await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev({ note: "x".repeat(2097153) })],
  });
  assert.equal(tooBig.status, 413);
  assert.equal((await tooBig.json()).error, "payload_too_large");

  const good = await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev()],
    roles: [roleProjection({ job_key: "job-1" })],
  });
  assert.equal(good.status, 200);
  const writerRow = await env.DB.prepare("SELECT writer FROM events WHERE seq = 1").first();
  assert.equal(writerRow.writer, auth.serviceClientId);
  const roleRow = await env.DB.prepare("SELECT job_key, head_seq, status FROM roles WHERE id = 'acme_role'").first();
  assert.equal(roleRow.job_key, "job-1");
  assert.equal(roleRow.head_seq, 1);
  assert.equal(roleRow.status, "found");
});

test("POST /api/events with a stale expect_head_seq returns 409 and writes nothing", async () => {
  const { env, worker, browser, service } = await setup();
  await postEvents(worker, env, service, { expect_head_seq: 0, rows: [ev()], roles: [roleProjection()] });

  const stale = await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev({ type: "validated", date: "2026-01-02" })],
    roles: [roleProjection({ status: "considering" })],
  });
  assert.equal(stale.status, 409);
  const body = await stale.json();
  assert.equal(body.error, "conflict");
  assert.equal(body.head_seq, 1);

  const events = await (await worker.fetch(request("/api/events", { token: browser }), env)).json();
  assert.equal(events.events.length, 1);
  const role = await (await worker.fetch(request("/api/roles/acme_role", { token: browser }), env)).json();
  assert.equal(role.status, "found", "the stale role projection must not land");
});

test("100 concurrent POSTs with the same expect_head_seq: exactly one wins each round", async () => {
  const { env, worker, browser, service } = await setup();
  let wins = 0;
  let conflicts = 0;
  for (let round = 1; round <= 100; round += 1) {
    const head = await getHead(worker, env, browser);
    assert.equal(head, wins, `head before round ${round}`);
    const attempt = (suffix) =>
      postEvents(worker, env, service, {
        expect_head_seq: head,
        rows: [ev({ id: "race_role", type: "set", field: "notes", value: `race-${round}-${suffix}`, date: "2026-01-01" })],
      });
    const [a, b] = await Promise.all([attempt("a"), attempt("b")]);
    const statuses = [a.status, b.status].sort();
    assert.deepEqual(statuses, [200, 409], `round ${round}`);
    wins += 1;
    conflicts += 1;
  }
  assert.equal(wins, 100);
  assert.equal(conflicts, 100);
  assert.equal(await getHead(worker, env, browser), 100);
});

test("GET /api/roles and /api/roles/:id return projections with head_seq and filters", async () => {
  const { env, worker, browser, service } = await setup();
  await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev(), ev({ id: "beta_role", company: "Beta", role: "Analyst" })],
    roles: [
      roleProjection({ job_key: "job-1" }),
      roleProjection({ id: "beta_role", company: "Beta", role: "Analyst", status: "skipped", job_key: "job-2" }),
    ],
  });

  const all = await (await worker.fetch(request("/api/roles", { token: browser }), env)).json();
  assert.deepEqual(all.roles.map((r) => r.id), ["acme_role", "beta_role"]);
  assert.equal(all.roles[0].head_seq, 2);
  assert.equal(all.roles[0].job_key, "job-1");

  const byStatus = await (await worker.fetch(request("/api/roles?status=skipped", { token: browser }), env)).json();
  assert.deepEqual(byStatus.roles.map((r) => r.id), ["beta_role"]);

  const byJobKey = await (await worker.fetch(request("/api/roles?job_key=job-1", { token: browser }), env)).json();
  assert.deepEqual(byJobKey.roles.map((r) => r.id), ["acme_role"]);

  const one = await worker.fetch(request("/api/roles/beta_role", { token: browser }), env);
  assert.equal(one.status, 200);
  const oneBody = await one.json();
  assert.equal(oneBody.company, "Beta");
  assert.equal(oneBody.head_seq, 2);

  assert.equal((await worker.fetch(request("/api/roles/missing_role", { token: browser }), env)).status, 404);
  const badEncoding = await worker.fetch(request("/api/roles/%ZZ", { token: browser }), env);
  assert.equal(badEncoding.status, 400);

  const head = await worker.fetch(request("/api/roles", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");
});

test("PUT /api/roles/rebuild replaces projections, guards on expect_head_seq, validates roles", async () => {
  const { env, worker, browser, service } = await setup();
  await postEvents(worker, env, service, {
    expect_head_seq: 0,
    rows: [ev()],
    roles: [roleProjection()],
  });

  const rebuild = (payload, token = service) =>
    worker.fetch(
      request("/api/roles/rebuild", {
        method: "PUT",
        token,
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
      }),
      env,
    );

  const stale = await rebuild({
    expect_head_seq: 0,
    roles: [roleProjection({ id: "other_role", company: "Other", role: "Analyst", head_seq: 99 })],
  });
  assert.equal(stale.status, 409);
  assert.equal((await stale.json()).head_seq, 1);
  const stillThere = await (await worker.fetch(request("/api/roles/acme_role", { token: browser }), env)).json();
  assert.equal(stillThere.id, "acme_role", "a stale rebuild must not delete the projections");

  const ok = await rebuild({
    expect_head_seq: 1,
    roles: [
      roleProjection({ id: "gamma_role", company: "Gamma", role: "Engineer", status: "drafted", head_seq: 7 }),
      roleProjection({ id: "delta_role", company: "Delta", role: "Manager", status: "found" }),
    ],
  });
  assert.equal(ok.status, 200);
  const okBody = await ok.json();
  assert.deepEqual({ ok: okBody.ok, count: okBody.count, head_seq: okBody.head_seq }, { ok: true, count: 2, head_seq: 1 });

  const list = await (await worker.fetch(request("/api/roles", { token: browser }), env)).json();
  assert.deepEqual(list.roles.map((r) => r.id), ["delta_role", "gamma_role"]);
  const gamma = list.roles.find((r) => r.id === "gamma_role");
  assert.equal(gamma.head_seq, 7, "an explicit positive head_seq is honoured");
  const delta = list.roles.find((r) => r.id === "delta_role");
  assert.equal(delta.head_seq, 1, "otherwise head_seq is the events head");

  const unguarded = await rebuild({ roles: [] });
  assert.equal(unguarded.status, 200);
  assert.equal((await unguarded.json()).count, 0);

  const invalid = await rebuild({ roles: [{ id: "x_role" }] });
  assert.equal(invalid.status, 400);
  const notArray = await rebuild({ roles: "nope" });
  assert.equal(notArray.status, 400);
});

test("wrong methods on events/roles routes answer 405 with Allow", async () => {
  const { env, worker, service } = await setup();

  const events = await worker.fetch(request("/api/events", { method: "DELETE", token: service }), env);
  assert.equal(events.status, 405);
  assert.equal(events.headers.get("allow"), "GET, HEAD, POST");

  const roles = await worker.fetch(request("/api/roles", { method: "POST", token: service, body: "{}" }), env);
  assert.equal(roles.status, 405);
  assert.equal(roles.headers.get("allow"), "GET, HEAD");

  const single = await worker.fetch(request("/api/roles/acme_role", { method: "PUT", token: service, body: "{}" }), env);
  assert.equal(single.status, 405);
  assert.equal(single.headers.get("allow"), "GET, HEAD");

  const rebuild = await worker.fetch(request("/api/roles/rebuild", { token: service }), env);
  assert.equal(rebuild.status, 405);
  assert.equal(rebuild.headers.get("allow"), "PUT");
});
