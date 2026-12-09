// /api/jobs: one row per seen-job posting, with the full entry in entry_json
// and the dashboard filter columns derived from it at write time. Batch writes
// use the batch_guard row for optimistic concurrency: a stale
// expect_updated_at flips ok to 0, the CHECK constraint fails, and D1 rolls
// the whole batch back.

import { HttpError, errorResponse, jsonResponse, readJsonBody } from "../db.mjs";

const PREFIX = "/api/jobs/";
const MAX_BODY_BYTES = 2097152; // 2 MiB
const MAX_ENTRY_BYTES = 1048576; // 1 MiB
const MAX_OPS = 100;
const MAX_KEY_LENGTH = 512;
const COLUMNS =
  "key, entry_json, status, rank_score, remote_status, company, title, first_seen, updated_at, deleted_at";

const encoder = new TextEncoder();

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function parseEntry(entryJson) {
  try {
    return JSON.parse(entryJson);
  } catch {
    return null;
  }
}

function rowToJob(row) {
  return {
    key: row.key,
    entry: parseEntry(row.entry_json),
    status: row.status,
    rank_score: row.rank_score,
    remote_status: row.remote_status,
    company: row.company,
    title: row.title,
    first_seen: row.first_seen,
    updated_at: row.updated_at,
    deleted_at: row.deleted_at,
  };
}

function includeDeleted(url) {
  const value = url.searchParams.get("include_deleted");
  return value === "1" || value === "true";
}

function parseLimit(url) {
  const raw = url.searchParams.get("limit");
  if (raw === null) return 100;
  if (!/^-?\d+$/.test(raw)) {
    throw new HttpError(400, "invalid_query", "limit must be an integer between 1 and 500.");
  }
  const limit = Number(raw);
  if (limit < 1 || limit > 500) {
    throw new HttpError(400, "invalid_query", "limit must be an integer between 1 and 500.");
  }
  return limit;
}

function parseMinScore(url) {
  const raw = url.searchParams.get("min_score");
  if (raw === null) return null;
  if (!/^-?\d+$/.test(raw)) {
    throw new HttpError(400, "invalid_query", "min_score must be an integer.");
  }
  return Number(raw);
}

/** Numbered placeholders (?1, ?2, ...) for a batch of bind values. */
function placeholders(count) {
  return Array.from({ length: count }, (_, index) => `?${index + 1}`).join(", ");
}

async function handleList(request, env, method) {
  const url = new URL(request.url);
  const limit = parseLimit(url);
  const minScore = parseMinScore(url);

  const clauses = [];
  const params = [];
  const addParam = (value) => {
    params.push(value);
    return `?${params.length}`;
  };
  if (!includeDeleted(url)) clauses.push("deleted_at IS NULL");
  const status = url.searchParams.get("status");
  if (status !== null) clauses.push(`status = ${addParam(status)}`);
  if (minScore !== null) clauses.push(`rank_score >= ${addParam(minScore)}`);
  const remoteStatus = url.searchParams.get("remote_status");
  if (remoteStatus !== null) clauses.push(`remote_status = ${addParam(remoteStatus)}`);
  const changedSince = url.searchParams.get("changed_since");
  if (changedSince !== null) clauses.push(`updated_at > ${addParam(changedSince)}`);
  const after = url.searchParams.get("after");
  if (after !== null) clauses.push(`key > ${addParam(after)}`);

  const where = clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "";
  const limitPlaceholder = `?${params.length + 1}`;
  const { results } = await env.DB.prepare(
    `SELECT ${COLUMNS} FROM jobs${where} ORDER BY key ASC LIMIT ${limitPlaceholder}`,
  )
    .bind(...params, limit + 1)
    .all();

  const rows = results || [];
  const hasMore = rows.length > limit;
  const page = hasMore ? rows.slice(0, limit) : rows;

  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse({
    jobs: page.map(rowToJob),
    next: hasMore && page.length ? page[page.length - 1].key : null,
  });
}

async function handleGet(request, env, pathname, method) {
  const raw = pathname.slice(PREFIX.length);
  let key;
  try {
    key = decodeURIComponent(raw);
  } catch {
    throw new HttpError(400, "invalid_key", "The key contains invalid percent encoding.");
  }
  if (!key) {
    throw new HttpError(400, "invalid_key", "The key must not be empty.");
  }
  const url = new URL(request.url);
  const where = includeDeleted(url) ? "key = ?1" : "key = ?1 AND deleted_at IS NULL";
  const row = await env.DB.prepare(`SELECT ${COLUMNS} FROM jobs WHERE ${where}`).bind(key).first();
  if (!row) {
    throw new HttpError(404, "not_found", `No job for ${key}.`);
  }
  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse(rowToJob(row));
}

function deriveColumns(entry) {
  return {
    status: typeof entry.status === "string" ? entry.status : "",
    rank_score:
      typeof entry.rank_score === "number" && Number.isFinite(entry.rank_score)
        ? Math.round(entry.rank_score)
        : null,
    remote_status: String(
      entry.remote_status ??
        entry.workplace ??
        (typeof entry.remote === "string"
          ? entry.remote
          : entry.remote === true
            ? "remote"
            : ""),
    ),
    company: typeof entry.company === "string" ? entry.company : "",
    title: typeof entry.title === "string" ? entry.title : "",
    first_seen: typeof entry.first_seen === "string" ? entry.first_seen : "",
  };
}

async function handleBatch(request, env) {
  const body = await readJsonBody(request, MAX_BODY_BYTES);
  if (!isPlainObject(body) || !Array.isArray(body.ops) || body.ops.length < 1 || body.ops.length > MAX_OPS) {
    throw new HttpError(400, "invalid_batch", `Expected { ops: [...] } with 1-${MAX_OPS} operations.`);
  }

  const seenKeys = new Set();
  const validated = [];
  for (const op of body.ops) {
    if (!isPlainObject(op)) {
      throw new HttpError(400, "invalid_batch", "Each operation must be an object.");
    }
    if (op.op !== "upsert" && op.op !== "delete") {
      throw new HttpError(400, "invalid_batch", 'Each operation op must be "upsert" or "delete".');
    }
    if (typeof op.key !== "string" || op.key.length === 0 || op.key.length > MAX_KEY_LENGTH) {
      throw new HttpError(
        400,
        "invalid_batch",
        `Each operation key must be a non-empty string of at most ${MAX_KEY_LENGTH} characters.`,
      );
    }
    if (seenKeys.has(op.key)) {
      throw new HttpError(400, "invalid_batch", `Duplicate key in batch: ${op.key}.`);
    }
    seenKeys.add(op.key);
    const hasExpect = "expect_updated_at" in op;
    if (hasExpect && op.expect_updated_at !== null && typeof op.expect_updated_at !== "string") {
      throw new HttpError(400, "invalid_batch", "expect_updated_at must be null or a string.");
    }
    let entryJson = null;
    let derived = null;
    if (op.op === "upsert") {
      if (!isPlainObject(op.entry)) {
        throw new HttpError(400, "invalid_batch", "An upsert entry must be a JSON object.");
      }
      entryJson = JSON.stringify(op.entry);
      if (entryJson === undefined) {
        throw new HttpError(400, "invalid_batch", "An upsert entry must be serializable JSON.");
      }
      if (encoder.encode(entryJson).length > MAX_ENTRY_BYTES) {
        throw new HttpError(413, "payload_too_large", "A single job entry must be at most 1 MiB.");
      }
      derived = deriveColumns(op.entry);
    }
    validated.push({ op: op.op, key: op.key, hasExpect, expect: op.expect_updated_at, entryJson, derived });
  }

  const nowIso = new Date().toISOString();
  const statements = [];
  for (const item of validated) {
    if (!item.hasExpect) continue;
    if (item.expect === null) {
      statements.push(
        env.DB.prepare(
          "UPDATE batch_guard SET ok = CASE WHEN (SELECT deleted_at IS NULL FROM jobs WHERE key = ?1) IS 1 THEN 0 ELSE 1 END WHERE id = 1",
        ).bind(item.key),
      );
    } else {
      statements.push(
        env.DB.prepare(
          "UPDATE batch_guard SET ok = CASE WHEN (SELECT updated_at FROM jobs WHERE key = ?1 AND deleted_at IS NULL) IS ?2 THEN 1 ELSE 0 END WHERE id = 1",
        ).bind(item.key, item.expect),
      );
    }
  }
  for (const item of validated) {
    if (item.op === "upsert") {
      statements.push(
        env.DB.prepare(
          `INSERT INTO jobs (key, entry_json, status, rank_score, remote_status, company, title, first_seen, updated_at, deleted_at)
           VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, NULL)
           ON CONFLICT(key) DO UPDATE SET
             entry_json = excluded.entry_json,
             status = excluded.status,
             rank_score = excluded.rank_score,
             remote_status = excluded.remote_status,
             company = excluded.company,
             title = excluded.title,
             first_seen = excluded.first_seen,
             updated_at = excluded.updated_at,
             deleted_at = NULL`,
        ).bind(
          item.key,
          item.entryJson,
          item.derived.status,
          item.derived.rank_score,
          item.derived.remote_status,
          item.derived.company,
          item.derived.title,
          item.derived.first_seen,
          nowIso,
        ),
      );
    } else {
      statements.push(
        env.DB.prepare("UPDATE jobs SET deleted_at = ?2, updated_at = ?2 WHERE key = ?1 AND deleted_at IS NULL").bind(
          item.key,
          nowIso,
        ),
      );
    }
  }

  try {
    await env.DB.batch(statements);
  } catch (error) {
    const message = String(error?.message || error || "");
    if (!/check|constraint/i.test(message)) throw error;
    const keys = validated.map((item) => item.key);
    const { results } = await env.DB.prepare(
      `SELECT ${COLUMNS} FROM jobs WHERE key IN (${placeholders(keys.length)})`,
    )
      .bind(...keys)
      .all();
    const byKey = new Map((results || []).map((row) => [row.key, row]));
    const conflicts = [];
    for (const item of validated) {
      if (!item.hasExpect) continue;
      const row = byKey.get(item.key);
      const actual = row && row.deleted_at === null ? row.updated_at : null;
      if (actual !== item.expect) {
        conflicts.push({
          key: item.key,
          expected_updated_at: item.expect,
          actual_updated_at: actual,
          deleted_at: row ? row.deleted_at : null,
          entry: row ? parseEntry(row.entry_json) : null,
        });
      }
    }
    return errorResponse(409, "conflict", "One or more jobs changed concurrently.", { conflicts });
  }

  return jsonResponse({
    ok: true,
    updated_at: nowIso,
    applied: validated.length,
    results: validated.map((item) => ({ key: item.key, op: item.op, updated_at: nowIso })),
  });
}

/**
 * Dispatch an authenticated /api/jobs request. Throws HttpError, which the
 * Worker's top-level handler turns into JSON.
 */
export async function handleJobsRequest(request, env, pathname) {
  const method = String(request.method || "GET").toUpperCase();

  if (pathname === "/api/jobs") {
    if (method !== "GET" && method !== "HEAD") {
      return errorResponse(405, "method_not_allowed", "Use GET or HEAD on /api/jobs.", {}, { allow: "GET, HEAD" });
    }
    return handleList(request, env, method);
  }

  if (pathname === "/api/jobs/batch") {
    if (method !== "POST") {
      return errorResponse(405, "method_not_allowed", "Use POST on /api/jobs/batch.", {}, { allow: "POST" });
    }
    return handleBatch(request, env);
  }

  if (pathname.startsWith(PREFIX)) {
    if (method !== "GET" && method !== "HEAD") {
      return errorResponse(
        405,
        "method_not_allowed",
        `Use GET or HEAD on ${pathname}.`,
        {},
        { allow: "GET, HEAD" },
      );
    }
    return handleGet(request, env, pathname, method);
  }

  return errorResponse(404, "not_found", `No API route for ${pathname}.`);
}
