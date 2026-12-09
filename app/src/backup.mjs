// Daily D1 backup: pure logic, kept free of the "cloudflare:workers" import
// so it can be unit-tested with plain Node. The Workflow entrypoint in
// backup-workflow.mjs delegates here.
//
// Cloudflare Workflows Free allows at most 50 external subrequests per
// invocation step budget, so polling is capped well below that (maxPolls <= 20).

export function backupObjectKey(now = new Date()) {
  const d = now instanceof Date ? now : new Date(now);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(d.getUTCDate()).padStart(2, "0");
  return `backups/${yyyy}-${mm}-${dd}.sql`;
}

export function isBackupStale(lastBackupIso, now = new Date(), maxAgeHours = 48) {
  if (!lastBackupIso) return { stale: true, age_hours: null };
  const parsed = Date.parse(lastBackupIso);
  if (Number.isNaN(parsed)) return { stale: true, age_hours: null };
  const nowTime = now instanceof Date ? now.getTime() : Date.parse(now);
  const ageHours = (nowTime - parsed) / 3600000;
  return { stale: ageHours > maxAgeHours, age_hours: Math.round(ageHours * 100) / 100 };
}

function toHex(buffer) {
  return [...new Uint8Array(buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function requireEnv(env) {
  const missing = [];
  if (!env || !env.BACKUPS) missing.push("BACKUPS");
  if (!env || !env.DB) missing.push("DB");
  if (!env || !env.CF_ACCOUNT_ID) missing.push("CF_ACCOUNT_ID");
  if (!env || !env.CF_D1_DATABASE_ID) missing.push("CF_D1_DATABASE_ID");
  if (!env || !env.CF_D1_EXPORT_TOKEN) missing.push("CF_D1_EXPORT_TOKEN");
  if (missing.length) {
    // Names only: never echo any binding or token value.
    throw new Error(`D1 backup is not configured: missing ${missing.join(", ")}.`);
  }
}

function exportResult(payload) {
  if (!payload || typeof payload !== "object") return {};
  return payload.result && typeof payload.result === "object" ? payload.result : payload;
}

async function postExport(fetchFn, env, body) {
  const accountId = env.CF_ACCOUNT_ID;
  const dbId = env.CF_D1_DATABASE_ID;
  const url = `https://api.cloudflare.com/client/v4/accounts/${accountId}/d1/database/${dbId}/export`;
  const res = await fetchFn(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.CF_D1_EXPORT_TOKEN}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  if (!res.ok) {
    const detail =
      payload && Array.isArray(payload.errors) && payload.errors.length
        ? payload.errors.map((e) => e.message || "error").join("; ")
        : `HTTP ${res.status}`;
    throw new Error(`D1 export request failed: ${detail}`);
  }
  if (payload && payload.success === false) {
    const detail = Array.isArray(payload.errors) && payload.errors.length
      ? payload.errors.map((e) => e.message || "error").join("; ")
      : "the export API reported failure";
    throw new Error(`D1 export request failed: ${detail}`);
  }
  return exportResult(payload);
}

export async function runD1Backup({ env, step, fetchFn = fetch, now = () => new Date(), maxPolls = 20, event } = {}) {
  void event;
  requireEnv(env);
  const pollLimit = Math.max(0, Math.min(Number(maxPolls) || 0, 20));
  const workflowStep = step && typeof step.do === "function"
    ? step
    : { do: async (_name, fn) => fn(), sleep: async () => {} };
  const sleepFn = typeof workflowStep.sleep === "function"
    ? workflowStep.sleep.bind(workflowStep)
    : async () => {};

  const startedAt = now();
  const key = backupObjectKey(startedAt);
  const date = key.slice("backups/".length, -".sql".length);

  let result = await workflowStep.do("start-d1-export", async () =>
    postExport(fetchFn, env, { output_format: "polling" }),
  );

  let polls = 0;
  while (!result || result.status !== "complete") {
    if (result && result.status === "error") {
      throw new Error("D1 export failed: the export API reported status \"error\".");
    }
    if (polls >= pollLimit) {
      throw new Error(`D1 export did not complete within ${pollLimit} polls (no signed_url received).`);
    }
    const currentBookmark = result?.at_bookmark || result?.current_bookmark;
    await sleepFn(`wait-export-${polls}`, "5 seconds");
    result = await workflowStep.do(`poll-export-${polls}`, async () =>
      postExport(fetchFn, env, { output_format: "polling", current_bookmark: currentBookmark }),
    );
    polls += 1;
    if (result && result.status === "error") {
      throw new Error("D1 export failed: the export API reported status \"error\".");
    }
  }

  const signedUrl = result?.result?.signed_url || result?.signed_url;
  const bookmark = result?.at_bookmark || result?.current_bookmark || "";
  if (!signedUrl) {
    throw new Error("D1 export completed without a signed_url; cannot download the dump.");
  }

  const saved = await workflowStep.do("save-d1-dump", async () => {
    const res = await fetchFn(signedUrl);
    if (!res.ok) {
      throw new Error(`Downloading the D1 dump failed: HTTP ${res.status}.`);
    }
    const bytes = new Uint8Array(await res.arrayBuffer());
    if (bytes.byteLength === 0) {
      throw new Error("Downloading the D1 dump failed: the dump was empty.");
    }
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const sha256 = toHex(digest);
    await env.BACKUPS.put(key, bytes, {
      httpMetadata: { contentType: "application/sql" },
      customMetadata: { sha256, bookmark, database_id: env.CF_D1_DATABASE_ID },
    });
    return { sha256, size: bytes.byteLength };
  });

  const completedAtDate = now();
  const completed_at = (completedAtDate instanceof Date ? completedAtDate : new Date(completedAtDate)).toISOString();
  const record = { key, date, completed_at, sha256: saved.sha256, size: saved.size, bookmark };

  await workflowStep.do("record-backup-status", async () => {
    await env.DB.prepare(
      "INSERT INTO kv (ns, key, value_json, updated_at) VALUES ('system', 'last_backup', ?1, ?2) " +
        "ON CONFLICT(ns, key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
    )
      .bind(JSON.stringify(record), completed_at)
      .run();
  });

  return { ok: true, key, sha256: saved.sha256, size: saved.size, bookmark, completed_at };
}

export async function readBackupStatus(db, now = new Date(), maxAgeHours = 48) {
  if (!db || typeof db.prepare !== "function") {
    return { last_backup: null, stale: true, age_hours: null };
  }
  let row = null;
  try {
    row = await db.prepare("SELECT value_json, updated_at FROM kv WHERE ns = 'system' AND key = 'last_backup'").first();
  } catch {
    return { last_backup: null, stale: true, age_hours: null };
  }
  if (!row) return { last_backup: null, stale: true, age_hours: null };
  let parsed = null;
  if (typeof row.value_json === "string") {
    try {
      parsed = JSON.parse(row.value_json);
    } catch {
      parsed = null;
    }
  } else if (row.value_json && typeof row.value_json === "object") {
    parsed = row.value_json;
  }
  const completedAt = parsed && typeof parsed === "object"
    ? parsed.completed_at || parsed.completedAt || row.updated_at
    : row.updated_at;
  const freshness = isBackupStale(completedAt, now, maxAgeHours);
  return { last_backup: parsed, stale: freshness.stale, age_hours: freshness.age_hours };
}
