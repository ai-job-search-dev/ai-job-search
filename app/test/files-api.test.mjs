import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createWorker } from "../src/worker.mjs";
import { createAccessVerifier } from "../src/auth.mjs";
import { FakeD1, FakeR2, createTestAuth } from "./helpers/fakes.mjs";

const MIGRATION = readFileSync(new URL("../migrations/0001_initial.sql", import.meta.url), "utf8");
const MAX_FILE_BYTES = 26214400;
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

async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function putFile(
  worker,
  env,
  token,
  path,
  bytes,
  { contentType = "application/pdf", sha256, sourceSha, gitPath, headers = {} } = {},
) {
  const merged = new Headers(headers);
  if (contentType !== null) merged.set("content-type", contentType);
  const digest = sha256 === undefined ? await sha256Hex(bytes) : sha256;
  if (digest !== null) merged.set("x-content-sha256", digest);
  if (sourceSha !== undefined) merged.set("x-source-sha256", sourceSha);
  if (gitPath !== undefined) merged.set("x-git-path", gitPath);
  merged.set("Cf-Access-Jwt-Assertion", token);
  return worker.fetch(
    new Request(`${BASE}${path}`, { method: "PUT", headers: merged, body: bytes }),
    env,
  );
}

const countFiles = async (env) => (await env.DB.prepare("SELECT r2_key FROM files").all()).results.length;

test("auth matrix: reads need any Access JWT, writes need the service token", async () => {
  const { env, worker, browser, service, wrongService } = await setup();
  const bytes = new TextEncoder().encode("%PDF-1.4 example");

  for (const method of ["GET", "PUT", "DELETE"]) {
    const res = await worker.fetch(request("/api/files", { method }), env);
    assert.equal(res.status, 401, `${method} without a token`);
  }

  const seeded = await putFile(worker, env, service, "/api/files/roles/acme/cv.pdf", bytes);
  assert.equal(seeded.status, 200);

  assert.equal((await worker.fetch(request("/api/files", { token: browser }), env)).status, 200);
  assert.equal((await worker.fetch(request("/api/files/roles/acme/cv.pdf", { token: browser }), env)).status, 200);
  assert.equal((await worker.fetch(request("/api/files", { method: "PUT", token: browser }), env)).status, 403);
  assert.equal(
    (await worker.fetch(request("/api/files/roles/acme/cv.pdf", { method: "DELETE", token: browser }), env)).status,
    403,
  );

  const wrong = await putFile(worker, env, wrongService, "/api/files/roles/acme/wrong.pdf", bytes);
  assert.equal(wrong.status, 403);

  const allowed = await putFile(worker, env, service, "/api/files/roles/acme/ok.pdf", bytes);
  assert.equal(allowed.status, 200);
});

test("key validation rejects traversal, empty segments, backslashes, control chars and long keys", async () => {
  const { env, worker, service } = await setup();
  const bytes = new TextEncoder().encode("hello");

  const bad = [
    "/api/files/foo/bar.pdf",
    "/api/files/roles/only-owner",
    "/api/files/postings/only-job",
    "/api/files/roles/../secret.pdf",
    "/api/files/roles/a//b.pdf",
    "/api/files/roles/a/%5Cb.pdf",
    "/api/files/roles/%00control.pdf",
    "/api/files/roles/%ZZ.pdf",
    `/api/files/roles/${"a".repeat(520)}.pdf`,
  ];
  for (const path of bad) {
    const res = await putFile(worker, env, service, path, bytes, { contentType: "text/plain" });
    assert.equal(res.status, 400, path);
    assert.equal((await res.json()).error, "invalid_key", path);
  }

  for (const path of [
    "/api/files/roles/acme/cv.pdf",
    "/api/files/postings/job-1/posting.md",
    "/api/files/global/reports/report-1.md",
  ]) {
    const res = await putFile(worker, env, service, path, bytes, { contentType: "text/plain" });
    assert.equal(res.status, 200, path);
  }
});

test("only allowlisted content types are stored", async () => {
  const { env, worker, service } = await setup();
  const bytes = new TextEncoder().encode("payload");

  for (const contentType of ["application/x-msdownload", "garbage", null]) {
    const res = await putFile(worker, env, service, "/api/files/roles/acme/bad.bin", bytes, { contentType });
    assert.equal(res.status, 415, String(contentType));
    assert.equal((await res.json()).error, "unsupported_media_type");
  }

  const allowed = [
    ["application/pdf", "cv.pdf"],
    ["image/png", "cv.png"],
    ["text/html", "cv.html"],
    ["text/markdown", "notes.md"],
    ["application/json", "data.json"],
    ["text/plain", "notes.txt"],
  ];
  for (const [contentType, name] of allowed) {
    const res = await putFile(worker, env, service, `/api/files/roles/acme/${name}`, bytes, { contentType });
    assert.equal(res.status, 200, contentType);
  }
  assert.equal(await countFiles(env), allowed.length);
});

test("the 25 MiB limit is enforced for a declared length and for the real body", async () => {
  const { env, worker, service } = await setup();

  const declared = {
    method: "PUT",
    url: `${BASE}/api/files/roles/acme/big.pdf`,
    headers: new Headers({
      "content-type": "application/pdf",
      "content-length": String(MAX_FILE_BYTES + 1),
      "x-content-sha256": "0".repeat(64),
      "Cf-Access-Jwt-Assertion": service,
    }),
    arrayBuffer: async () => new ArrayBuffer(0),
  };
  const tooBigDeclared = await worker.fetch(declared, env);
  assert.equal(tooBigDeclared.status, 413);
  assert.equal((await tooBigDeclared.json()).error, "payload_too_large");

  const huge = new Uint8Array(MAX_FILE_BYTES + 1);
  const tooBig = await putFile(worker, env, service, "/api/files/roles/acme/huge.pdf", huge, {
    sha256: "0".repeat(64),
  });
  assert.equal(tooBig.status, 413);

  assert.equal(await countFiles(env), 0);
  assert.equal(env.FILES.objects.size, 0);
});

test("x-content-sha256 is required, well formed and must match the body", async () => {
  const { env, worker, service } = await setup();
  const bytes = new TextEncoder().encode("payload");

  const missing = await putFile(worker, env, service, "/api/files/roles/acme/a.pdf", bytes, { sha256: null });
  assert.equal(missing.status, 400);
  assert.equal((await missing.json()).error, "missing_sha256");

  const invalid = await putFile(worker, env, service, "/api/files/roles/acme/a.pdf", bytes, { sha256: "ABC" });
  assert.equal(invalid.status, 400);
  assert.equal((await invalid.json()).error, "invalid_sha256");

  const mismatched = await putFile(worker, env, service, "/api/files/roles/acme/a.pdf", bytes, {
    sha256: "0".repeat(64),
  });
  assert.equal(mismatched.status, 400);
  assert.equal((await mismatched.json()).error, "sha256_mismatch");

  const badSource = await putFile(worker, env, service, "/api/files/roles/acme/a.pdf", bytes, {
    sourceSha: "not-a-hash",
  });
  assert.equal(badSource.status, 400);
  assert.equal((await badSource.json()).error, "invalid_source_sha256");

  assert.equal(await countFiles(env), 0);
  assert.equal(env.FILES.objects.size, 0);
});

test("an unchanged hash skips both R2 and D1", async () => {
  const { env, worker, service } = await setup();
  const bytes = new TextEncoder().encode("stable bytes");
  let puts = 0;
  const originalPut = env.FILES.put.bind(env.FILES);
  env.FILES.put = async (...args) => {
    puts += 1;
    return originalPut(...args);
  };

  const first = await putFile(worker, env, service, "/api/files/roles/acme/cv.pdf", bytes, {
    sourceSha: "a".repeat(64),
    gitPath: "documents/applications/acme/cv.pdf",
  });
  assert.equal(first.status, 200);
  const firstBody = await first.json();
  assert.equal(firstBody.skipped, false);
  assert.equal(puts, 1);

  const second = await putFile(worker, env, service, "/api/files/roles/acme/cv.pdf", bytes, {
    sourceSha: "a".repeat(64),
    gitPath: "documents/applications/acme/cv.pdf",
  });
  assert.equal(second.status, 200);
  const secondBody = await second.json();
  assert.equal(secondBody.skipped, true);
  assert.equal(secondBody.updated_at, firstBody.updated_at);
  assert.equal(puts, 1, "the second PUT must not touch R2");
});

test("GET and HEAD serve the stored bytes with cache and safety headers", async () => {
  const { env, worker, browser, service } = await setup();
  const bytes = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x00, 0xff, 0xfe, 0x80]);
  const sha = await sha256Hex(bytes);
  await putFile(worker, env, service, "/api/files/roles/acme/cv.pdf", bytes);

  const got = await worker.fetch(request("/api/files/roles/acme/cv.pdf", { token: browser }), env);
  assert.equal(got.status, 200);
  assert.deepEqual(new Uint8Array(await got.arrayBuffer()), bytes, "binary identity");
  assert.equal(got.headers.get("etag"), `"${sha}"`);
  assert.equal(got.headers.get("cache-control"), "private, no-cache");
  assert.equal(got.headers.get("x-content-type-options"), "nosniff");
  assert.equal(got.headers.get("content-security-policy"), null);
  assert.equal(got.headers.get("content-length"), String(bytes.byteLength));

  for (const value of [`"${sha}"`, `W/"${sha}"`, `"other", "${sha}"`, "*"]) {
    const res = await worker.fetch(
      request("/api/files/roles/acme/cv.pdf", { token: browser, headers: { "if-none-match": value } }),
      env,
    );
    assert.equal(res.status, 304, value);
    assert.equal(await res.text(), "");
  }
  const stale = await worker.fetch(
    request("/api/files/roles/acme/cv.pdf", { token: browser, headers: { "if-none-match": '"stale"' } }),
    env,
  );
  assert.equal(stale.status, 200);

  const head = await worker.fetch(request("/api/files/roles/acme/cv.pdf", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");
  assert.equal(head.headers.get("content-length"), String(bytes.byteLength));
  assert.equal(head.headers.get("etag"), `"${sha}"`);
});

test("only HTML responses get the sandbox CSP", async () => {
  const { env, worker, browser, service } = await setup();
  const html = new TextEncoder().encode("<html><body>hi</body></html>");
  await putFile(worker, env, service, "/api/files/roles/acme/cv.html", html, { contentType: "text/html" });
  const res = await worker.fetch(request("/api/files/roles/acme/cv.html", { token: browser }), env);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-security-policy"), "sandbox");
});

test("GET /api/files filters by owner and HEAD returns no body", async () => {
  const { env, worker, browser, service } = await setup();
  const bytes = new TextEncoder().encode("x");
  await putFile(worker, env, service, "/api/files/roles/p1/cv.pdf", bytes);
  await putFile(worker, env, service, "/api/files/roles/p2/cv.pdf", bytes);
  await putFile(worker, env, service, "/api/files/global/report.md", bytes, { contentType: "text/markdown" });

  const filtered = await worker.fetch(
    request("/api/files?owner_kind=role&owner_id=p1", { token: browser }),
    env,
  );
  assert.equal(filtered.status, 200);
  const { files } = await filtered.json();
  assert.equal(files.length, 1);
  assert.equal(files[0].r2_key, "roles/p1/cv.pdf");
  assert.equal(files[0].owner_kind, "role");
  assert.equal(files[0].owner_id, "p1");

  const all = await (await worker.fetch(request("/api/files", { token: browser }), env)).json();
  assert.deepEqual(
    all.files.map((row) => row.r2_key),
    ["global/report.md", "roles/p1/cv.pdf", "roles/p2/cv.pdf"],
  );

  const invalid = await worker.fetch(request("/api/files?owner_kind=bogus", { token: browser }), env);
  assert.equal(invalid.status, 400);
  assert.equal((await invalid.json()).error, "invalid_query");

  const head = await worker.fetch(request("/api/files", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");
  assert.match(head.headers.get("content-type"), /^application\/json/);
});

test("DELETE removes the object from R2 and the row from D1", async () => {
  const { env, worker, browser, service } = await setup();
  const bytes = new TextEncoder().encode("gone soon");
  await putFile(worker, env, service, "/api/files/roles/acme/cv.pdf", bytes);

  const deleted = await worker.fetch(
    request("/api/files/roles/acme/cv.pdf", { method: "DELETE", token: service }),
    env,
  );
  assert.equal(deleted.status, 200);
  assert.deepEqual(await deleted.json(), { ok: true, deleted: true, r2_key: "roles/acme/cv.pdf" });
  assert.equal(await env.FILES.get("roles/acme/cv.pdf"), null);
  assert.equal((await worker.fetch(request("/api/files/roles/acme/cv.pdf", { token: browser }), env)).status, 404);

  const again = await worker.fetch(
    request("/api/files/roles/acme/cv.pdf", { method: "DELETE", token: service }),
    env,
  );
  assert.equal((await again.json()).deleted, false);
});

test("unsupported methods on /api/files answer 405 with Allow", async () => {
  const { env, worker, service } = await setup();
  const res = await worker.fetch(request("/api/files", { method: "POST", token: service }), env);
  assert.equal(res.status, 405);
  assert.equal(res.headers.get("allow"), "GET, HEAD");
});
