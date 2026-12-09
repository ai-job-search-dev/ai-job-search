// /api/kv/:ns[/:key]: small namespaced JSON documents. Writes may carry an
// expect_updated_at guard, enforced with the same batch_guard trick as
// /api/jobs/batch so a concurrent write fails the whole batch.

import { HttpError, errorResponse, jsonResponse, readJsonBody } from "../db.mjs";

const PREFIX = "/api/kv/";
const SEGMENT = /^[A-Za-z0-9._-]{1,128}$/;
const MAX_VALUE_BYTES = 65536;

const encoder = new TextEncoder();

function decodeSegment(part) {
  try {
    return decodeURIComponent(part);
  } catch {
    throw new HttpError(400, "invalid_key", "The key contains invalid percent encoding.");
  }
}

function validateSegment(value, what) {
  if (!SEGMENT.test(value)) {
    throw new HttpError(400, "invalid_key", `The ${what} must match [A-Za-z0-9._-] (1-128 characters).`);
  }
  return value;
}

function parseRoute(pathname) {
  const raw = pathname.slice(PREFIX.length);
  const parts = raw.split("/").map(decodeSegment);
  if (parts.length < 1 || parts.length > 2) {
    throw new HttpError(400, "invalid_key", "Expected /api/kv/:ns or /api/kv/:ns/:key.");
  }
  const ns = validateSegment(parts[0], "namespace");
  const key = parts.length === 2 ? validateSegment(parts[1], "key") : null;
  return { ns, key };
}

function parseValue(valueJson) {
  try {
    return JSON.parse(valueJson);
  } catch {
    return null;
  }
}

function rowToItem(row) {
  return { key: row.key, value: parseValue(row.value_json), updated_at: row.updated_at };
}

async function handleList(request, env, ns, method) {
  const { results } = await env.DB.prepare(
    "SELECT ns, key, value_json, updated_at FROM kv WHERE ns = ?1 ORDER BY key ASC",
  )
    .bind(ns)
    .all();
  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse({ ns, items: (results || []).map(rowToItem) });
}

async function handleGet(request, env, ns, key, method) {
  const row = await env.DB.prepare(
    "SELECT ns, key, value_json, updated_at FROM kv WHERE ns = ?1 AND key = ?2",
  )
    .bind(ns, key)
    .first();
  if (!row) {
    throw new HttpError(404, "not_found", `No kv entry for ${ns}/${key}.`);
  }
  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse({ ns, key, value: parseValue(row.value_json), updated_at: row.updated_at });
}

async function handlePut(request, env, ns, key) {
  const body = await readJsonBody(request);
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    throw new HttpError(400, "invalid_body", "The request body must be a JSON object.");
  }
  if (!("value" in body)) {
    throw new HttpError(400, "invalid_body", "The request body must carry a value.");
  }
  const hasExpect = "expect_updated_at" in body;
  if (hasExpect && body.expect_updated_at !== null && typeof body.expect_updated_at !== "string") {
    throw new HttpError(400, "invalid_body", "expect_updated_at must be null or a string.");
  }
  let valueJson;
  try {
    valueJson = JSON.stringify(body.value);
  } catch {
    throw new HttpError(400, "invalid_body", "The value must be serializable JSON.");
  }
  if (valueJson === undefined) {
    throw new HttpError(400, "invalid_body", "The value must be serializable JSON.");
  }
  if (encoder.encode(valueJson).length > MAX_VALUE_BYTES) {
    throw new HttpError(413, "payload_too_large", `A kv value must be at most ${MAX_VALUE_BYTES} bytes.`);
  }

  const nowIso = new Date().toISOString();
  const upsert = env.DB.prepare(
    `INSERT INTO kv (ns, key, value_json, updated_at) VALUES (?1, ?2, ?3, ?4)
     ON CONFLICT(ns, key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at`,
  ).bind(ns, key, valueJson, nowIso);

  if (hasExpect) {
    const guard =
      body.expect_updated_at === null
        ? env.DB.prepare(
            "UPDATE batch_guard SET ok = CASE WHEN (SELECT 1 FROM kv WHERE ns = ?1 AND key = ?2) IS NULL THEN 1 ELSE 0 END WHERE id = 1",
          ).bind(ns, key)
        : env.DB.prepare(
            "UPDATE batch_guard SET ok = CASE WHEN (SELECT updated_at FROM kv WHERE ns = ?1 AND key = ?2) IS ?3 THEN 1 ELSE 0 END WHERE id = 1",
          ).bind(ns, key, body.expect_updated_at);
    try {
      await env.DB.batch([guard, upsert]);
    } catch (error) {
      const message = String(error?.message || error || "");
      if (!/check|constraint/i.test(message)) throw error;
      const row = await env.DB.prepare(
        "SELECT ns, key, value_json, updated_at FROM kv WHERE ns = ?1 AND key = ?2",
      )
        .bind(ns, key)
        .first();
      const current = row
        ? { ns: row.ns, key: row.key, value: parseValue(row.value_json), updated_at: row.updated_at }
        : null;
      return errorResponse(409, "conflict", "KV entry changed concurrently.", { current });
    }
  } else {
    await upsert.run();
  }

  return jsonResponse({ ok: true, ns, key, value: body.value, updated_at: nowIso });
}

async function handleDelete(env, ns, key) {
  const result = await env.DB.prepare("DELETE FROM kv WHERE ns = ?1 AND key = ?2").bind(ns, key).run();
  return jsonResponse({ ok: true, deleted: Number(result.meta?.changes || 0) > 0, ns, key });
}

/**
 * Dispatch an authenticated /api/kv request. Throws HttpError, which the
 * Worker's top-level handler turns into JSON.
 */
export async function handleKvRequest(request, env, pathname) {
  const method = String(request.method || "GET").toUpperCase();
  const { ns, key } = parseRoute(pathname);

  if (key === null) {
    if (method !== "GET" && method !== "HEAD") {
      return errorResponse(405, "method_not_allowed", "Use GET or HEAD on /api/kv/:ns.", {}, { allow: "GET, HEAD" });
    }
    return handleList(request, env, ns, method);
  }

  switch (method) {
    case "PUT":
      return handlePut(request, env, ns, key);
    case "GET":
    case "HEAD":
      return handleGet(request, env, ns, key, method);
    case "DELETE":
      return handleDelete(env, ns, key);
    default:
      return errorResponse(
        405,
        "method_not_allowed",
        `Use GET, HEAD, PUT or DELETE on ${pathname}.`,
        {},
        { allow: "GET, HEAD, PUT, DELETE" },
      );
  }
}
