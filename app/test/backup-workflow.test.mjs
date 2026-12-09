import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { backupObjectKey, isBackupStale, readBackupStatus, runD1Backup } from "../src/backup.mjs";
import { createWorker } from "../src/worker.mjs";
import { createAccessVerifier } from "../src/auth.mjs";
import { FakeD1, FakeR2, createTestAuth } from "./helpers/fakes.mjs";

const MIGRATION = readFileSync(new URL("../migrations/0001_initial.sql", import.meta.url), "utf8");
const BASE = "https://dashboard.example.com";
const SQL = "-- job-search dump\nCREATE TABLE t (id INTEGER);\nINSERT INTO t VALUES (1);\n";
const FIXED_NOW = new Date("2026-12-09T04:05:00.000Z");

async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function fakeStep() {
  const calls = [];
  return {
    calls,
    async do(name, fn) {
      calls.push(name);
      return fn();
    },
    async sleep(name, duration) {
      calls.push(`${name}:${duration}`);
    },
  };
}

function backupEnv() {
  return {
    BACKUPS: new FakeR2(),
    DB: new FakeD1().exec(MIGRATION),
    CF_ACCOUNT_ID: "acct",
    CF_D1_DATABASE_ID: "db-id",
    CF_D1_EXPORT_TOKEN: "export-token-value",
  };
}

// A fake Cloudflare export API + signed-URL download. `polls` is how many
// "in progress" replies precede completion; `failStatus`/`errorStatus` fail.
function exportFetch({ polls = 2, failStatus = null, errorStatus = false } = {}) {
  const calls = { export: 0, download: 0, bodies: [], urls: [], auth: [] };
  const fetchFn = async (url, init = {}) => {
    calls.urls.push(String(url));
    if (String(url).includes("/d1/database/")) {
      calls.export += 1;
      calls.auth.push((init.headers || {}).Authorization);
      const body = JSON.parse(init.body || "{}");
      calls.bodies.push(body);
      if (failStatus) {
        return new Response(JSON.stringify({ success: false, errors: [{ message: "boom" }] }), { status: failStatus });
      }
      if (errorStatus) {
        return new Response(JSON.stringify({ success: true, result: { status: "error" } }), { status: 200 });
      }
      if (calls.export <= polls) {
        return new Response(
          JSON.stringify({ success: true, result: { status: "in-progress", current_bookmark: `bookmark-${calls.export}` } }),
          { status: 200 },
        );
      }
      return new Response(
        JSON.stringify({
          success: true,
          result: { status: "complete", signed_url: "https://download.example/dump.sql", current_bookmark: "bookmark-final" },
        }),
        { status: 200 },
      );
    }
    calls.download += 1;
    return new Response(SQL, { status: 200 });
  };
  return { fetchFn, calls };
}

test("backupObjectKey uses the UTC date", () => {
  assert.equal(backupObjectKey(new Date("2026-12-09T04:05:00.000Z")), "backups/2026-12-09.sql");
  assert.equal(backupObjectKey(new Date("2026-01-01T00:30:00.000Z")), "backups/2026-01-01.sql");
});

test("isBackupStale: missing or unparseable is stale with null age; otherwise rounded hours", () => {
  const now = new Date("2026-12-09T12:00:00.000Z");
  assert.deepEqual(isBackupStale(null, now), { stale: true, age_hours: null });
  assert.deepEqual(isBackupStale("not-a-date", now), { stale: true, age_hours: null });
  assert.deepEqual(isBackupStale("2026-12-09T10:30:00.000Z", now), { stale: false, age_hours: 1.5 });
  assert.deepEqual(isBackupStale("2026-12-07T11:00:00.000Z", now), { stale: true, age_hours: 49 });
});

test("runD1Backup polls, downloads, stores at backups/YYYY-MM-DD.sql and records kv status", async () => {
  const env = backupEnv();
  const { fetchFn, calls } = exportFetch({ polls: 2 });
  const step = fakeStep();
  const result = await runD1Backup({ env, step, fetchFn, now: () => FIXED_NOW });

  const bytes = new TextEncoder().encode(SQL);
  const sha = await sha256Hex(bytes);
  assert.deepEqual(result, {
    ok: true,
    key: "backups/2026-12-09.sql",
    sha256: sha,
    size: bytes.byteLength,
    bookmark: "bookmark-final",
    completed_at: FIXED_NOW.toISOString(),
  });

  const stored = env.BACKUPS.objects.get("backups/2026-12-09.sql");
  assert.ok(stored, "dump stored in the backups bucket");
  assert.equal(new TextDecoder().decode(stored.bytes), SQL);
  assert.equal(stored.httpMetadata.contentType, "application/sql");
  assert.deepEqual(stored.customMetadata, { sha256: sha, bookmark: "bookmark-final", database_id: "db-id" });

  const row = await env.DB.prepare("SELECT value_json, updated_at FROM kv WHERE ns = 'system' AND key = 'last_backup'").first();
  assert.ok(row);
  assert.deepEqual(JSON.parse(row.value_json), {
    key: "backups/2026-12-09.sql",
    date: "2026-12-09",
    completed_at: FIXED_NOW.toISOString(),
    sha256: sha,
    size: bytes.byteLength,
    bookmark: "bookmark-final",
  });

  // Well under the Workflows Free 50-subrequest cap: 1 start + 2 polls + 1 download.
  assert.equal(calls.export, 3);
  assert.equal(calls.download, 1);
  assert.ok(calls.export + calls.download < 50);
  assert.ok(calls.auth.every((a) => a === "Bearer export-token-value"));
  assert.deepEqual(calls.bodies[0], { output_format: "polling" });
  assert.deepEqual(step.calls, [
    "start-d1-export",
    "wait-export-0:5 seconds",
    "poll-export-0",
    "wait-export-1:5 seconds",
    "poll-export-1",
    "save-d1-dump",
    "record-backup-status",
  ]);
});

test("runD1Backup completes without polling when the first reply is already complete", async () => {
  const env = backupEnv();
  const { fetchFn, calls } = exportFetch({ polls: 0 });
  const result = await runD1Backup({ env, step: fakeStep(), fetchFn, now: () => FIXED_NOW });
  assert.equal(result.ok, true);
  assert.equal(calls.export, 1);
});

test("runD1Backup supports Cloudflare nested at_bookmark and result.signed_url shape", async () => {
  const env = backupEnv();
  const pollBodies = [];
  let stage = 0;
  const fetchFn = async (url, init = {}) => {
    if (String(url).includes("/d1/database/")) {
      pollBodies.push(JSON.parse(init.body || "{}"));
      stage += 1;
      if (stage === 1) {
        return new Response(
          JSON.stringify({ success: true, result: { status: "active", at_bookmark: "bm-nested-1" } }),
          { status: 200 },
        );
      }
      return new Response(
        JSON.stringify({
          success: true,
          result: {
            status: "complete",
            at_bookmark: "bm-nested-2",
            result: { filename: "dump.sql", signed_url: "https://downloads.example/nested.sql" },
          },
        }),
        { status: 200 },
      );
    }
    return new Response(SQL, { status: 200 });
  };

  const result = await runD1Backup({ env, step: fakeStep(), fetchFn, now: () => FIXED_NOW });
  assert.equal(result.ok, true);
  assert.equal(result.bookmark, "bm-nested-2");
  assert.deepEqual(pollBodies[1], { output_format: "polling", current_bookmark: "bm-nested-1" });
});

test("runD1Backup fails loudly on export HTTP 500 without touching R2 or kv", async () => {
  const env = backupEnv();
  const { fetchFn } = exportFetch({ failStatus: 500 });
  await assert.rejects(runD1Backup({ env, step: fakeStep(), fetchFn, now: () => FIXED_NOW }), /export request failed.*boom|HTTP 500/);
  assert.equal(env.BACKUPS.objects.size, 0);
  assert.equal(await env.DB.prepare("SELECT value_json FROM kv WHERE ns = 'system' AND key = 'last_backup'").first(), null);
});

test("runD1Backup fails loudly on status \"error\" without touching R2 or kv", async () => {
  const env = backupEnv();
  const { fetchFn } = exportFetch({ errorStatus: true });
  await assert.rejects(runD1Backup({ env, step: fakeStep(), fetchFn, now: () => FIXED_NOW }), /status "error"/);
  assert.equal(env.BACKUPS.objects.size, 0);
  assert.equal(await env.DB.prepare("SELECT value_json FROM kv WHERE ns = 'system' AND key = 'last_backup'").first(), null);
});

test("runD1Backup fails loudly when polling is exhausted before a signed_url", async () => {
  const env = backupEnv();
  const { fetchFn, calls } = exportFetch({ polls: 99 });
  await assert.rejects(
    runD1Backup({ env, step: fakeStep(), fetchFn, now: () => FIXED_NOW, maxPolls: 3 }),
    /did not complete within 3 polls/,
  );
  assert.equal(calls.export, 4, "start plus three polls");
  assert.equal(env.BACKUPS.objects.size, 0);
  assert.equal(await env.DB.prepare("SELECT value_json FROM kv WHERE ns = 'system' AND key = 'last_backup'").first(), null);
});

test("runD1Backup names missing bindings without echoing the token", async () => {
  const env = backupEnv();
  delete env.CF_D1_EXPORT_TOKEN;
  await assert.rejects(runD1Backup({ env, step: fakeStep(), now: () => FIXED_NOW }), (error) => {
    assert.match(error.message, /CF_D1_EXPORT_TOKEN/);
    assert.doesNotMatch(error.message, /export-token-value/);
    return true;
  });
  const env2 = backupEnv();
  delete env2.BACKUPS;
  await assert.rejects(runD1Backup({ env: env2, step: fakeStep(), now: () => FIXED_NOW }), /BACKUPS/);
});

test("readBackupStatus: no row -> null, stale, null age", async () => {
  const db = new FakeD1().exec(MIGRATION);
  assert.deepEqual(await readBackupStatus(db, FIXED_NOW), { last_backup: null, stale: true, age_hours: null });
});

// --- /api/backup-status over the Worker ---

async function setup() {
  const auth = await createTestAuth();
  const env = {
    CF_ACCESS_TEAM_DOMAIN: auth.teamDomain,
    CF_ACCESS_AUD: auth.aud,
    CF_ACCESS_SERVICE_TOKEN_CLIENT_ID: auth.serviceClientId,
    DB: new FakeD1().exec(MIGRATION),
    FILES: new FakeR2(),
  };
  const worker = createWorker({ verifier: createAccessVerifier({ fetchFn: auth.fetchFn }) });
  const browser = await auth.signJwt({ email: "reader@example.com", sub: "user-1" });
  const service = await auth.signJwt({ common_name: auth.serviceClientId, email: undefined, sub: "" });
  return { auth, env, worker, browser, service };
}

function request(path, { method = "GET", token } = {}) {
  const headers = new Headers();
  if (token) headers.set("Cf-Access-Jwt-Assertion", token);
  return new Request(`${BASE}${path}`, { method, headers });
}

async function seedBackup(db, completedAt) {
  const record = { key: "backups/2026-12-09.sql", date: "2026-12-09", completed_at: completedAt, sha256: "a".repeat(64), size: 42, bookmark: "b-1" };
  await db
    .prepare("INSERT INTO kv (ns, key, value_json, updated_at) VALUES ('system', 'last_backup', ?1, ?2)")
    .bind(JSON.stringify(record), completedAt)
    .run();
  return record;
}

test("GET /api/backup-status with no backup: null, stale true, age null", async () => {
  const { env, worker, browser } = await setup();
  const res = await worker.fetch(request("/api/backup-status", { token: browser }), env);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { last_backup: null, stale: true, age_hours: null });
});

test("GET /api/backup-status: fresh (<48h) is not stale, old (>48h) is stale, HEAD has no body", async () => {
  const { env, worker, browser } = await setup();
  const nowIso = new Date().toISOString();
  const fresh = await seedBackup(env.DB, nowIso);
  const res = await worker.fetch(request("/api/backup-status", { token: browser }), env);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.deepEqual(body.last_backup, fresh);
  assert.equal(body.stale, false);
  assert.equal(typeof body.age_hours, "number");

  const head = await worker.fetch(request("/api/backup-status", { method: "HEAD", token: browser }), env);
  assert.equal(head.status, 200);
  assert.equal(await head.text(), "");

  const old = await setup();
  await seedBackup(old.env.DB, new Date(Date.now() - 49 * 3600 * 1000).toISOString());
  const staleRes = await old.worker.fetch(request("/api/backup-status", { token: old.browser }), old.env);
  const staleBody = await staleRes.json();
  assert.equal(staleBody.stale, true);
  assert.ok(staleBody.age_hours > 48);
});

test("POST /api/backup-status answers 405 with Allow: GET, HEAD; browser JWT reads 200", async () => {
  const { env, worker, browser, service } = await setup();
  assert.equal((await worker.fetch(request("/api/backup-status", { token: browser }), env)).status, 200);
  const res = await worker.fetch(request("/api/backup-status", { method: "POST", token: service }), env);
  assert.equal(res.status, 405);
  assert.equal(res.headers.get("allow"), "GET, HEAD");
  assert.equal((await res.json()).error, "method_not_allowed");
});

test("entry.mjs and backup-workflow.mjs wire the Workflow class (checked as text; Node has no cloudflare:workers)", () => {
  const entry = readFileSync(new URL("../src/entry.mjs", import.meta.url), "utf8");
  assert.match(entry, /from "\.\/worker\.mjs"/);
  assert.match(entry, /export \{ D1BackupWorkflow \} from "\.\/backup-workflow\.mjs"/);
  assert.match(entry, /export default worker/);
  const workflow = readFileSync(new URL("../src/backup-workflow.mjs", import.meta.url), "utf8");
  assert.match(workflow, /from "cloudflare:workers"/);
  assert.match(workflow, /class D1BackupWorkflow extends WorkflowEntrypoint/);
  assert.match(workflow, /runD1Backup\(\{ env: this\.env, step, event \}\)/);
  const backup = readFileSync(new URL("../src/backup.mjs", import.meta.url), "utf8");
  assert.doesNotMatch(backup, /from\s+"cloudflare:workers"/, "pure backup logic stays importable by Node tests");
});
