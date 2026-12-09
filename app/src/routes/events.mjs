// /api/events: the append-only event log. The Worker only shape-checks rows
// and stores them; all lifecycle validation lives in tools/tracker.py, which
// folds the log into role projections and writes them back in the same batch.
// A stale expect_head_seq flips batch_guard.ok to 0, the CHECK constraint
// fails, and D1 rolls the whole batch (events + roles) back.

import { HttpError, errorResponse, jsonResponse, readJsonBody } from "../db.mjs";

const MAX_BODY_BYTES = 2097152; // 2 MiB
const MAX_ROWS = 500;
const ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,127}$/;
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const EVENT_COLUMNS = ["seq", "date", "id", "type", "company", "role", "field", "value", "note", "artifact", '"commit"', "writer", "created_at"];
const OPTIONAL_FIELDS = ["company", "role", "field", "value", "note", "artifact", "commit"];

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isRealDate(value) {
  if (typeof value !== "string" || !DATE_PATTERN.test(value)) return false;
  const [year, month, day] = value.split("-").map(Number);
  if (month < 1 || month > 12 || day < 1) return false;
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return day <= days[month - 1];
}

function invalidEvent(message) {
  return new HttpError(400, "invalid_event", message);
}

/** Shape-check one event row and return it with every column present. */
export function validateEventRow(row) {
  if (!isPlainObject(row)) throw invalidEvent("Each event row must be an object.");
  if (!isRealDate(row.date)) throw invalidEvent("Each event row date must be a YYYY-MM-DD date.");
  if (typeof row.id !== "string" || !ID_PATTERN.test(row.id)) {
    throw invalidEvent("Each event row id must match [a-z0-9][a-z0-9_-]{0,127}.");
  }
  if (typeof row.type !== "string" || row.type.trim() === "") {
    throw invalidEvent("Each event row type must be a non-empty string.");
  }
  const normalized = { date: row.date, id: row.id, type: row.type };
  for (const field of OPTIONAL_FIELDS) {
    const value = row[field];
    if (value === undefined) {
      normalized[field] = "";
    } else if (typeof value !== "string") {
      throw invalidEvent(`Event row field ${field} must be a string.`);
    } else {
      normalized[field] = value;
    }
  }
  return normalized;
}

/** Shape-check one role projection; the stored JSON keeps the object as sent. */
export function validateRoleProjection(role, errorFactory = invalidEvent) {
  if (!isPlainObject(role)) throw errorFactory("Each role must be an object.");
  if (typeof role.id !== "string" || !ID_PATTERN.test(role.id)) {
    throw errorFactory("Each role id must match [a-z0-9][a-z0-9_-]{0,127}.");
  }
  for (const field of ["status", "company", "role"]) {
    if (typeof role[field] !== "string") throw errorFactory(`Role field ${field} must be a string.`);
  }
  if (role.job_key !== undefined && typeof role.job_key !== "string") {
    throw errorFactory("Role field job_key must be a string.");
  }
  return {
    id: role.id,
    status: role.status,
    company: role.company,
    role: role.role,
    job_key: role.job_key === undefined ? "" : role.job_key,
  };
}

function parseSinceSeq(url) {
  const raw = url.searchParams.get("since_seq");
  if (raw === null) return null;
  if (!/^\d+$/.test(raw)) {
    throw new HttpError(400, "invalid_query", "since_seq must be a non-negative integer.");
  }
  return Number(raw);
}

function parseLimit(url) {
  const raw = url.searchParams.get("limit");
  if (raw === null) return 500;
  if (!/^-?\d+$/.test(raw)) {
    throw new HttpError(400, "invalid_query", "limit must be an integer between 1 and 2000.");
  }
  const limit = Number(raw);
  if (limit < 1 || limit > 2000) {
    throw new HttpError(400, "invalid_query", "limit must be an integer between 1 and 2000.");
  }
  return limit;
}

async function headSeq(env) {
  const row = await env.DB.prepare("SELECT COALESCE(MAX(seq), 0) AS head_seq FROM events").first();
  return row ? Number(row.head_seq) : 0;
}

async function handleList(request, env, method) {
  const url = new URL(request.url);
  const sinceSeq = parseSinceSeq(url);
  const limit = parseLimit(url);
  const head = await headSeq(env);

  const clauses = [];
  const params = [];
  const addParam = (value) => {
    params.push(value);
    return `?${params.length}`;
  };
  const roleId = url.searchParams.get("id");
  if (roleId !== null) clauses.push(`id = ${addParam(roleId)}`);
  if (sinceSeq !== null) clauses.push(`seq > ${addParam(sinceSeq)}`);
  const where = clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "";
  const limitPlaceholder = `?${params.length + 1}`;
  const { results } = await env.DB.prepare(
    `SELECT ${EVENT_COLUMNS.join(", ")} FROM events${where} ORDER BY date ASC, seq ASC LIMIT ${limitPlaceholder}`,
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
  return jsonResponse({ head_seq: head, events: page, has_more: hasMore });
}

async function handlePost(request, env, auth) {
  const body = await readJsonBody(request, MAX_BODY_BYTES);
  if (!isPlainObject(body)) throw invalidEvent("The request body must be a JSON object.");
  const expect = body.expect_head_seq;
  if (typeof expect !== "number" || !Number.isInteger(expect) || expect < 0) {
    throw invalidEvent("expect_head_seq must be a non-negative integer.");
  }
  if (!Array.isArray(body.rows) || body.rows.length < 1 || body.rows.length > MAX_ROWS) {
    throw invalidEvent(`rows must be an array of 1-${MAX_ROWS} event objects.`);
  }
  const roleInputs = body.roles === undefined ? [] : body.roles;
  if (!Array.isArray(roleInputs)) throw invalidEvent("roles must be an array of role objects.");
  const rows = body.rows.map(validateEventRow);
  const roles = roleInputs.map((role) => ({
    projection: validateRoleProjection(role),
    json: JSON.stringify(role),
  }));

  const writer =
    (auth && auth.principal && (auth.principal.commonName || auth.principal.email)) || "";
  const nowIso = new Date().toISOString();
  const statements = [
    env.DB.prepare(
      "UPDATE batch_guard SET ok = CASE WHEN (SELECT COALESCE(MAX(seq), 0) FROM events) = ?1 THEN 1 ELSE 0 END WHERE id = 1",
    ).bind(expect),
  ];
  for (const row of rows) {
    statements.push(
      env.DB.prepare(
        `INSERT INTO events (date, id, type, company, role, field, value, note, artifact, "commit", writer, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)`,
      ).bind(
        row.date, row.id, row.type, row.company, row.role, row.field, row.value, row.note,
        row.artifact, row.commit, writer, nowIso,
      ),
    );
  }
  for (const { projection, json } of roles) {
    statements.push(
      env.DB.prepare(
        `INSERT INTO roles (id, role_json, status, company, role, job_key, head_seq)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, (SELECT COALESCE(MAX(seq), 0) FROM events))
         ON CONFLICT(id) DO UPDATE SET
           role_json = excluded.role_json,
           status = excluded.status,
           company = excluded.company,
           role = excluded.role,
           job_key = excluded.job_key,
           head_seq = excluded.head_seq`,
      ).bind(projection.id, json, projection.status, projection.company, projection.role, projection.job_key),
    );
  }

  try {
    await env.DB.batch(statements);
  } catch (error) {
    const message = String(error?.message || error || "");
    if (!/check|constraint/i.test(message)) throw error;
    return errorResponse(409, "conflict", "Events log changed concurrently.", { head_seq: await headSeq(env) });
  }

  const { results } = await env.DB.prepare(
    "SELECT seq FROM events WHERE seq > ?1 ORDER BY seq ASC",
  )
    .bind(expect)
    .all();
  return jsonResponse({
    ok: true,
    head_seq: await headSeq(env),
    inserted: rows.length,
    seqs: (results || []).map((row) => row.seq),
  });
}

/**
 * Dispatch an authenticated /api/events request. Throws HttpError, which the
 * Worker's top-level handler turns into JSON.
 */
export async function handleEventsRequest(request, env, pathname, auth) {
  const method = String(request.method || "GET").toUpperCase();
  if (pathname !== "/api/events") {
    return errorResponse(404, "not_found", `No API route for ${pathname}.`);
  }
  if (method === "GET" || method === "HEAD") return handleList(request, env, method);
  if (method === "POST") return handlePost(request, env, auth);
  return errorResponse(405, "method_not_allowed", "Use GET, HEAD or POST on /api/events.", {}, { allow: "GET, HEAD, POST" });
}
