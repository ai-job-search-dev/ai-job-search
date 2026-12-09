import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createWorker } from "../src/worker.mjs";
import { createAccessVerifier } from "../src/auth.mjs";
import { FakeD1, FakeR2, createTestAuth } from "./helpers/fakes.mjs";

const MIGRATION = readFileSync(new URL("../migrations/0001_initial.sql", import.meta.url), "utf8");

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
  };
  const worker = createWorker({ verifier: createAccessVerifier({ fetchFn: auth.fetchFn }) });
  return { auth, env, worker };
}

function request(path, { method = "GET", token, headers = {} } = {}) {
  const merged = new Headers(headers);
  if (token) merged.set("Cf-Access-Jwt-Assertion", token);
  return new Request(`https://dashboard.example.com${path}`, { method, headers: merged });
}

const health = (token, method = "GET") => request("/api/health", { method, token });

test("missing Access JWT is rejected with 401", async () => {
  const { env, worker } = await setup();
  const res = await worker.fetch(health(undefined), env);
  assert.equal(res.status, 401);
  assert.equal((await res.json()).error, "unauthorized");
});

test("malformed and badly signed Access JWTs are rejected with 401", async () => {
  const { auth, env, worker } = await setup();
  assert.equal((await worker.fetch(health("not.a.jwt"), env)).status, 401);

  const foreign = await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  );
  const forged = await auth.signJwt({}, { keyOverride: foreign.privateKey });
  assert.equal((await worker.fetch(health(forged), env)).status, 401);
});

test("expired Access JWT is rejected with 401", async () => {
  const { auth, env, worker } = await setup();
  const token = await auth.signJwt({}, { expired: true });
  assert.equal((await worker.fetch(health(token), env)).status, 401);
});

test("wrong audience or wrong issuer is rejected with 401", async () => {
  const { auth, env, worker } = await setup();
  const wrongAud = await auth.signJwt({ aud: "some-other-aud" });
  assert.equal((await worker.fetch(health(wrongAud), env)).status, 401);
  const wrongIss = await auth.signJwt({ iss: "https://other.example" });
  assert.equal((await worker.fetch(health(wrongIss), env)).status, 401);
});

test("a browser session can read /api/health", async () => {
  const { auth, env, worker } = await setup();
  const token = await auth.signJwt({ email: "reader@example.com", sub: "user-1" });
  const res = await worker.fetch(health(token), env);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, schema_version: 1, auth: { kind: "browser" } });
});

test("a browser session cannot write", async () => {
  const { auth, env, worker } = await setup();
  const token = await auth.signJwt({ email: "reader@example.com", sub: "user-1" });
  assert.equal((await worker.fetch(health(token, "POST"), env)).status, 403);
  assert.equal((await worker.fetch(request("/api/events", { method: "POST", token }), env)).status, 403);
});

test("a service token with the wrong common_name cannot write", async () => {
  const { auth, env, worker } = await setup();
  const token = await auth.signJwt({ common_name: "some-other-client", email: undefined, sub: "" });
  assert.equal((await worker.fetch(health(token, "POST"), env)).status, 403);
});

test("the configured service token reads and is allowed past the write check", async () => {
  const { auth, env, worker } = await setup();
  const token = await auth.signJwt({ common_name: auth.serviceClientId, email: undefined, sub: "" });

  const read = await worker.fetch(health(token), env);
  assert.equal(read.status, 200);
  assert.deepEqual(await read.json(), { ok: true, schema_version: 1, auth: { kind: "service_token" } });

  // A write from the service token passes authentication, then hits 405 on health.
  const badMethod = await worker.fetch(health(token, "POST"), env);
  assert.equal(badMethod.status, 405);
  assert.equal(badMethod.headers.get("allow"), "GET, HEAD");
});

test("an unknown kid refreshes the JWKS once, then the cache is reused", async () => {
  const { auth, env, worker } = await setup();
  const first = await auth.signJwt({});
  assert.equal((await worker.fetch(health(first), env)).status, 200);
  assert.equal(auth.jwksFetchCount, 1);

  // Same kid: served from the cache, no new fetch.
  assert.equal((await worker.fetch(health(first), env)).status, 200);
  assert.equal(auth.jwksFetchCount, 1);

  // Rotation publishes a new kid: one refetch, then cached again.
  const rotatedKid = await auth.rotateKey();
  const rotated = await auth.signJwt({}, { kid: rotatedKid });
  assert.equal((await worker.fetch(health(rotated), env)).status, 200);
  assert.equal(auth.jwksFetchCount, 2);

  assert.equal((await worker.fetch(health(rotated), env)).status, 200);
  assert.equal(auth.jwksFetchCount, 2);
});

test("non-API requests are delegated to the ASSETS binding", async () => {
  const { env, worker } = await setup();
  const seen = [];
  const assets = {
    async fetch(req) {
      seen.push(new URL(req.url).pathname);
      return new Response("asset", { status: 200 });
    },
  };
  const res = await worker.fetch(request("/index.html"), { ...env, ASSETS: assets });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), "asset");
  assert.deepEqual(seen, ["/index.html"]);

  const missing = await worker.fetch(request("/index.html"), env);
  assert.equal(missing.status, 404);
});

test("0001_initial.sql creates the expected tables, indexes and seed rows", async () => {
  const db = migrate();
  const tables = (await db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all()).results.map((row) => row.name);
  for (const table of ["meta", "batch_guard", "events", "jobs", "roles", "kv", "files"]) {
    assert.ok(tables.includes(table), `missing table ${table}`);
  }
  const indexes = (await db.prepare("SELECT name FROM sqlite_master WHERE type = 'index'").all()).results.map((row) => row.name);
  for (const index of ["idx_events_date_seq", "idx_events_id_date_seq", "idx_jobs_status", "idx_roles_job_key", "idx_files_owner"]) {
    assert.ok(indexes.includes(index), `missing index ${index}`);
  }
  assert.equal((await db.prepare("SELECT value FROM meta WHERE key = 'schema_version'").first()).value, "1");
  assert.equal((await db.prepare("SELECT ok FROM batch_guard WHERE id = 1").first()).ok, 1);
});

test("batch_guard rejects a bad write and batch() rolls the whole batch back", async () => {
  const db = migrate();
  await assert.rejects(
    db.batch([
      db.prepare("INSERT INTO kv (ns, key, value_json, updated_at) VALUES (?, ?, ?, ?)").bind("test", "k", "{}", "now"),
      db.prepare("UPDATE batch_guard SET ok = 0 WHERE id = 1"),
    ]),
    /CHECK|constraint/i,
  );
  assert.equal((await db.prepare("SELECT * FROM kv WHERE ns = 'test'").all()).results.length, 0);
  assert.equal((await db.prepare("SELECT ok FROM batch_guard WHERE id = 1").first()).ok, 1);
});

test("FakeR2 preserves exact binary bytes for buffers and streams", async () => {
  const r2 = new FakeR2();
  const payload = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x00, 0xff, 0xfe, 0x80]);
  await r2.put("roles/test/cv.pdf", payload, { httpMetadata: { contentType: "application/pdf" } });
  const got = await r2.get("roles/test/cv.pdf");
  assert.deepEqual(new Uint8Array(await got.arrayBuffer()), payload);

  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(payload.subarray(0, 4));
      controller.enqueue(payload.subarray(4));
      controller.close();
    },
  });
  await r2.put("roles/test/stream.bin", stream);
  const streamed = await r2.get("roles/test/stream.bin");
  const streamedBytes = new Uint8Array(await new Response(streamed.body).arrayBuffer());
  assert.deepEqual(streamedBytes, payload);
});
