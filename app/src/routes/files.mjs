// /api/files: the R2 artifact store, indexed in the D1 `files` table.
// Keys are caller-chosen paths under roles/, postings/ or global/, so every
// segment is validated before it can reach R2 or a SQL parameter.

import { HttpError, errorResponse, jsonResponse } from "../db.mjs";

const PREFIX = "/api/files/";
const MAX_FILE_BYTES = 26214400; // 25 MiB
const MAX_KEY_LENGTH = 512;
const OWNER_KINDS = ["role", "job", "global"];
const KEY_PREFIXES = ["roles/", "postings/", "global/"];

// The media types a caller may store. Everything else (an executable, a ZIP,
// an unknown blob) is refused, because these files are served back to a
// browser later.
const CONTENT_TYPES = new Set([
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
  "text/html",
  "text/markdown",
  "text/plain",
  "application/json",
]);

const FILE_COLUMNS =
  "r2_key, owner_kind, owner_id, doc, kind, git_path, sha256, size, content_type, source_sha256, updated_at";

const HEX_SHA256 = /^[0-9a-f]{64}$/;

/** Lowercase hex for a WebCrypto digest. */
function toHex(buffer) {
  return [...new Uint8Array(buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

/**
 * Decode and validate the key after /api/files/. Percent-decodes each segment
 * (so an encoded slash cannot smuggle in a new segment shape), then rejects
 * anything that could escape the R2 prefix, reach a parent directory, or hold
 * control characters.
 */
export function parseFileRoute(pathname) {
  if (!pathname.startsWith(PREFIX)) {
    throw new HttpError(400, "invalid_key", "Expected a key after /api/files/.");
  }
  const raw = pathname.slice(PREFIX.length);
  const segments = [];
  for (const part of raw.split("/")) {
    try {
      segments.push(decodeURIComponent(part));
    } catch {
      throw new HttpError(400, "invalid_key", "The key contains invalid percent encoding.");
    }
  }
  const key = segments.join("/");
  if (key.length === 0 || key.length > MAX_KEY_LENGTH) {
    throw new HttpError(400, "invalid_key", `The key must be 1-${MAX_KEY_LENGTH} characters.`);
  }
  if (key.includes("\\")) {
    throw new HttpError(400, "invalid_key", "The key must not contain a backslash.");
  }
  if (/[\u0000-\u001f\u007f]/.test(key)) {
    throw new HttpError(400, "invalid_key", "The key must not contain control characters.");
  }
  const keySegments = key.split("/");
  if (keySegments.some((segment) => segment === "" || segment === "." || segment === "..")) {
    throw new HttpError(400, "invalid_key", "The key must not contain empty, '.' or '..' segments.");
  }
  if (!KEY_PREFIXES.some((prefix) => key.startsWith(prefix) && key.length > prefix.length)) {
    throw new HttpError(400, "invalid_key", `The key must start with one of: ${KEY_PREFIXES.join(", ")}.`);
  }
  if ((keySegments[0] === "roles" || keySegments[0] === "postings") && keySegments.length < 3) {
    throw new HttpError(400, "invalid_key", `Keys under ${keySegments[0]}/ must include an owner id and document path.`);
  }
  return key;
}

/** The normalized media type: lowercase base, trimmed parameters, or null. */
function normalizeContentType(request) {
  const raw = request.headers.get("content-type") || "";
  const [base, ...params] = raw.split(";");
  const normalizedBase = base.trim().toLowerCase();
  if (!CONTENT_TYPES.has(normalizedBase)) return null;
  const cleaned = params.map((param) => param.trim()).filter(Boolean);
  return [normalizedBase, ...cleaned].join("; ");
}

/** Split an R2 key into its default owner fields. */
export function deriveOwner(r2Key) {
  const parts = r2Key.split("/");
  if (parts[0] === "roles") {
    return { owner_kind: "role", owner_id: parts[1], doc: parts.slice(2).join("/") };
  }
  if (parts[0] === "postings") {
    return { owner_kind: "job", owner_id: parts[1], doc: parts.slice(2).join("/") };
  }
  return { owner_kind: "global", owner_id: "global", doc: parts.slice(1).join("/") };
}

/** A best-effort kind label from the media type, falling back to the extension. */
function inferKind(contentType, r2Key) {
  const base = contentType.split(";")[0].trim().toLowerCase();
  if (base === "application/pdf") return "pdf";
  if (base.startsWith("image/")) return "image";
  if (base === "text/html" || base === "application/xhtml+xml") return "html";
  if (base === "text/markdown") return "markdown";
  if (base === "application/json") return "json";
  if (base === "text/plain") {
    const extension = r2Key.toLowerCase().split(".").pop();
    if (extension === "md") return "markdown";
    if (extension === "json") return "json";
    if (extension === "html") return "html";
    return "text";
  }
  return "file";
}

/** The header value, or the fallback when the header is absent. */
function headerOr(request, name, fallback) {
  const value = request.headers.get(name);
  return value === null ? fallback : value;
}

function parseGitPath(request) {
  const gitPath = headerOr(request, "x-git-path", "");
  if (
    gitPath.length > MAX_KEY_LENGTH ||
    gitPath.startsWith("/") ||
    gitPath.includes("\\") ||
    gitPath.split("/").includes("..")
  ) {
    throw new HttpError(400, "invalid_git_path", "x-git-path must be a relative POSIX path without '..'.");
  }
  return gitPath;
}

function parseSourceSha(request) {
  const value = headerOr(request, "x-source-sha256", "");
  if (value !== "" && !HEX_SHA256.test(value)) {
    throw new HttpError(400, "invalid_source_sha256", "x-source-sha256 must be 64 lowercase hex characters.");
  }
  return value;
}

async function handleList(request, env, method) {
  const url = new URL(request.url);
  const ownerKind = url.searchParams.get("owner_kind");
  const ownerId = url.searchParams.get("owner_id");
  if (ownerKind !== null && !OWNER_KINDS.includes(ownerKind)) {
    throw new HttpError(400, "invalid_query", `owner_kind must be one of: ${OWNER_KINDS.join(", ")}.`);
  }

  const clauses = [];
  const params = [];
  if (ownerKind !== null) {
    clauses.push("owner_kind = ?");
    params.push(ownerKind);
  }
  if (ownerId !== null) {
    clauses.push("owner_id = ?");
    params.push(ownerId);
  }
  const where = clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "";
  const { results } = await env.DB.prepare(
    `SELECT ${FILE_COLUMNS} FROM files${where} ORDER BY r2_key ASC`,
  )
    .bind(...params)
    .all();

  if (method === "HEAD") {
    return new Response(null, { status: 200, headers: { "content-type": "application/json; charset=utf-8" } });
  }
  return jsonResponse({ files: results || [] });
}

async function handlePut(request, env, r2Key) {
  const contentType = normalizeContentType(request);
  if (!contentType) {
    throw new HttpError(415, "unsupported_media_type", "The file's Content-Type is not allowed.");
  }

  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > MAX_FILE_BYTES) {
    throw new HttpError(413, "payload_too_large", `The file must be at most ${MAX_FILE_BYTES} bytes.`);
  }
  const bytes = new Uint8Array(await request.arrayBuffer());
  if (bytes.byteLength > MAX_FILE_BYTES) {
    throw new HttpError(413, "payload_too_large", `The file must be at most ${MAX_FILE_BYTES} bytes.`);
  }

  const contentSha = request.headers.get("x-content-sha256");
  if (contentSha === null || contentSha === "") {
    throw new HttpError(400, "missing_sha256", "x-content-sha256 is required.");
  }
  if (!HEX_SHA256.test(contentSha)) {
    throw new HttpError(400, "invalid_sha256", "x-content-sha256 must be 64 lowercase hex characters.");
  }
  const actualSha = toHex(await crypto.subtle.digest("SHA-256", bytes));
  if (actualSha !== contentSha) {
    throw new HttpError(400, "sha256_mismatch", "x-content-sha256 does not match the request body.");
  }

  const sourceSha = parseSourceSha(request);
  const gitPath = parseGitPath(request);

  const derived = deriveOwner(r2Key);
  let ownerKind = headerOr(request, "x-owner-kind", derived.owner_kind);
  if (!OWNER_KINDS.includes(ownerKind)) {
    throw new HttpError(400, "invalid_owner_kind", `owner_kind must be one of: ${OWNER_KINDS.join(", ")}.`);
  }
  const ownerId = headerOr(request, "x-owner-id", derived.owner_id);
  const doc = headerOr(request, "x-doc", derived.doc);
  const kind = headerOr(request, "x-kind", inferKind(contentType, r2Key));

  const existing = await env.DB.prepare(`SELECT ${FILE_COLUMNS} FROM files WHERE r2_key = ?1`)
    .bind(r2Key)
    .first();
  if (
    existing &&
    existing.sha256 === contentSha &&
    existing.source_sha256 === sourceSha &&
    existing.git_path === gitPath &&
    existing.content_type === contentType &&
    existing.owner_kind === ownerKind &&
    existing.owner_id === ownerId &&
    existing.doc === doc &&
    existing.kind === kind
  ) {
    return jsonResponse({
      ok: true,
      skipped: true,
      r2_key: r2Key,
      sha256: contentSha,
      size: bytes.byteLength,
      updated_at: existing.updated_at,
    });
  }

  await env.FILES.put(r2Key, bytes, {
    httpMetadata: { contentType },
    customMetadata: { sha256: contentSha, source_sha256: sourceSha, git_path: gitPath },
  });

  const updatedAt = new Date().toISOString();
  await env.DB.prepare(
    `INSERT INTO files (${FILE_COLUMNS}) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)
     ON CONFLICT(r2_key) DO UPDATE SET
       owner_kind = excluded.owner_kind,
       owner_id = excluded.owner_id,
       doc = excluded.doc,
       kind = excluded.kind,
       git_path = excluded.git_path,
       sha256 = excluded.sha256,
       size = excluded.size,
       content_type = excluded.content_type,
       source_sha256 = excluded.source_sha256,
       updated_at = excluded.updated_at`,
  )
    .bind(r2Key, ownerKind, ownerId, doc, kind, gitPath, contentSha, bytes.byteLength, contentType, sourceSha, updatedAt)
    .run();

  return jsonResponse({
    ok: true,
    skipped: false,
    r2_key: r2Key,
    sha256: contentSha,
    size: bytes.byteLength,
    updated_at: updatedAt,
  });
}

/** True when an If-None-Match value names this etag (`*`, weak and list forms). */
export function etagMatches(header, etag) {
  if (!header) return false;
  for (const part of header.split(",")) {
    let tag = part.trim();
    if (!tag) continue;
    if (tag === "*") return true;
    if (tag.startsWith("W/")) tag = tag.slice(2);
    if (tag === etag) return true;
  }
  return false;
}

async function handleGet(request, env, r2Key, method) {
  const row = await env.DB.prepare(`SELECT ${FILE_COLUMNS} FROM files WHERE r2_key = ?1`).bind(r2Key).first();
  if (!row) {
    throw new HttpError(404, "not_found", `No file record for ${r2Key}.`);
  }

  const etag = `"${row.sha256}"`;
  const headers = {
    "content-type": row.content_type,
    etag,
    "cache-control": "private, no-cache",
    "x-content-type-options": "nosniff",
  };
  if (row.content_type.startsWith("text/html") || row.content_type.startsWith("application/xhtml")) {
    headers["content-security-policy"] = "sandbox";
  }

  if (etagMatches(request.headers.get("if-none-match"), etag)) {
    return new Response(null, { status: 304, headers });
  }

  const object = await env.FILES.get(r2Key);
  if (!object) {
    throw new HttpError(404, "not_found", `No stored object for ${r2Key}.`);
  }
  headers["content-length"] = String(row.size);
  return new Response(method === "HEAD" ? null : object.body, { status: 200, headers });
}

async function handleDelete(env, r2Key) {
  await env.FILES.delete(r2Key);
  const result = await env.DB.prepare("DELETE FROM files WHERE r2_key = ?1").bind(r2Key).run();
  return jsonResponse({ ok: true, deleted: Number(result.meta?.changes || 0) > 0, r2_key: r2Key });
}

/**
 * Dispatch an authenticated /api/files request. Throws HttpError, which the
 * Worker's top-level handler turns into JSON.
 */
export async function handleFilesRequest(request, env, pathname) {
  const method = String(request.method || "GET").toUpperCase();

  if (pathname === "/api/files") {
    if (method !== "GET" && method !== "HEAD") {
      return errorResponse(405, "method_not_allowed", "Use GET or HEAD on /api/files.", {}, { allow: "GET, HEAD" });
    }
    return handleList(request, env, method);
  }

  const r2Key = parseFileRoute(pathname);
  switch (method) {
    case "PUT":
      return handlePut(request, env, r2Key);
    case "GET":
    case "HEAD":
      return handleGet(request, env, r2Key, method);
    case "DELETE":
      return handleDelete(env, r2Key);
    default:
      return errorResponse(405, "method_not_allowed", `Use GET, HEAD, PUT or DELETE on ${pathname}.`, {}, {
        allow: "GET, HEAD, PUT, DELETE",
      });
  }
}
