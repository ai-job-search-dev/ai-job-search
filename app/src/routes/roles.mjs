// /api/roles: the folded role projections written alongside the event log.
// list/get return the stored role_json plus the row's head_seq; rebuild
// replaces every projection in one batch, optionally guarded by the same
// batch_guard optimistic check as /api/events.

import { HttpError, errorResponse, jsonResponse, readJsonBody } from "../db.mjs";
import { validateRoleProjection } from "./events.mjs";

const PREFIX = "/api/roles/";
const REBUILD_PATH = "/api/roles/rebuild";
const MAX_BODY_BYTES = 2097152; // 2 MiB
const COLUMNS = "id, role_json, status, company, role, job_key, head_seq";

function parseRoleJson(text) {
  try {
    const value = JSON.parse(text);
    return value !== null && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch {
    return {};
  }
}

function rowToRole(row) {
  return { ...parseRoleJson(row.role_json), head_seq: row.head_seq };
}

async function headSeq(env) {
  const row = await env.DB.prepare("SELECT COALESCE(MAX(seq), 0) AS head_seq FROM events").first();
  return row ? Number(row.head_seq) : 0;
}

async function handleList(request, env, method) {
  const url = new URL(request.url);
  const clauses = [];
  const params = [];
  const addParam = (value) => {
    params.push(value);
    return `?${params.length}`;
  };
  for (const field of ["status", "job_key"]) {
    const value = url.searchParams.get(field);
    if (value !== null) clauses.push(`${field} = ${addParam(value)}`);
  }
  const where = clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "";
  const { results } = await env.DB.prepare(`SELECT ${COLUMNS} FROM roles${where} ORDER BY id ASC`)
    .bind(...params)
    .all();
  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse({ roles: (results || []).map(rowToRole) });
}

async function handleGet(request, env, pathname, method) {
  const raw = pathname.slice(PREFIX.length);
  let id;
  try {
    id = decodeURIComponent(raw);
  } catch {
    throw new HttpError(400, "invalid_key", "The id contains invalid percent encoding.");
  }
  if (!id) throw new HttpError(400, "invalid_key", "The id must not be empty.");
  const row = await env.DB.prepare(`SELECT ${COLUMNS} FROM roles WHERE id = ?1`).bind(id).first();
  if (!row) throw new HttpError(404, "not_found", `No role for ${id}.`);
  if (method === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  }
  return jsonResponse(rowToRole(row));
}

function invalidRole(message) {
  return new HttpError(400, "invalid_role", message);
}

async function handleRebuild(request, env) {
  const body = await readJsonBody(request, MAX_BODY_BYTES);
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    throw invalidRole("The request body must be a JSON object.");
  }
  if (!Array.isArray(body.roles)) throw invalidRole("roles must be an array of role objects.");
  const roles = body.roles.map((role) => ({
    projection: validateRoleProjection(role, invalidRole),
    json: JSON.stringify(role),
    explicitHeadSeq:
      typeof role.head_seq === "number" && Number.isInteger(role.head_seq) && role.head_seq > 0
        ? role.head_seq
        : null,
  }));

  const hasExpect = "expect_head_seq" in body;
  if (hasExpect && (typeof body.expect_head_seq !== "number" || !Number.isInteger(body.expect_head_seq) || body.expect_head_seq < 0)) {
    throw invalidRole("expect_head_seq must be a non-negative integer.");
  }

  const statements = [];
  if (hasExpect) {
    statements.push(
      env.DB.prepare(
        "UPDATE batch_guard SET ok = CASE WHEN (SELECT COALESCE(MAX(seq), 0) FROM events) = ?1 THEN 1 ELSE 0 END WHERE id = 1",
      ).bind(body.expect_head_seq),
    );
  }
  statements.push(env.DB.prepare("DELETE FROM roles"));
  for (const { projection, json, explicitHeadSeq } of roles) {
    const headValue = explicitHeadSeq === null ? "(SELECT COALESCE(MAX(seq), 0) FROM events)" : `?${7}`;
    statements.push(
      env.DB.prepare(
        `INSERT INTO roles (id, role_json, status, company, role, job_key, head_seq)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ${headValue})`,
      ).bind(
        ...(explicitHeadSeq === null
          ? [projection.id, json, projection.status, projection.company, projection.role, projection.job_key]
          : [projection.id, json, projection.status, projection.company, projection.role, projection.job_key, explicitHeadSeq]),
      ),
    );
  }

  try {
    await env.DB.batch(statements);
  } catch (error) {
    const message = String(error?.message || error || "");
    if (!/check|constraint/i.test(message)) throw error;
    return errorResponse(409, "conflict", "Events log changed concurrently.", { head_seq: await headSeq(env) });
  }
  return jsonResponse({ ok: true, count: roles.length, head_seq: await headSeq(env) });
}

/**
 * Dispatch an authenticated /api/roles request. Throws HttpError, which the
 * Worker's top-level handler turns into JSON.
 */
export async function handleRolesRequest(request, env, pathname) {
  const method = String(request.method || "GET").toUpperCase();

  if (pathname === "/api/roles") {
    if (method !== "GET" && method !== "HEAD") {
      return errorResponse(405, "method_not_allowed", "Use GET or HEAD on /api/roles.", {}, { allow: "GET, HEAD" });
    }
    return handleList(request, env, method);
  }

  if (pathname === REBUILD_PATH) {
    if (method !== "PUT") {
      return errorResponse(405, "method_not_allowed", "Use PUT on /api/roles/rebuild.", {}, { allow: "PUT" });
    }
    return handleRebuild(request, env);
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
