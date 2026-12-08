// Shared database and HTTP helpers for the Worker.
// D1 speaks SQLite; these helpers keep the route code free of boilerplate.

/** An error that a route can turn into an HTTP response. */
export class HttpError extends Error {
  constructor(status, error, message) {
    super(message);
    this.name = "HttpError";
    this.status = status;
    this.error = error;
  }
}

/** A JSON response. */
export function jsonResponse(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", ...headers },
  });
}

/** A JSON error response: { error, message, ...extra }. */
export function errorResponse(status, error, message, extra = {}, headers = {}) {
  return jsonResponse({ error, message, ...extra }, status, headers);
}

const encoder = new TextEncoder();

/**
 * Parse a JSON request body, refusing invalid JSON (400) and bodies larger than
 * maxBytes (413) with typed HttpErrors.
 */
export async function readJsonBody(request, maxBytes = 1048576) {
  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > maxBytes) {
    throw new HttpError(413, "payload_too_large", `The request body must be at most ${maxBytes} bytes.`);
  }
  const text = await request.text();
  if (encoder.encode(text).length > maxBytes) {
    throw new HttpError(413, "payload_too_large", `The request body must be at most ${maxBytes} bytes.`);
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new HttpError(400, "invalid_json", "The request body is not valid JSON.");
  }
}

/** The schema version stored in meta, as an integer, or null when unset. */
export async function getSchemaVersion(db) {
  const row = await db.prepare("SELECT value FROM meta WHERE key = 'schema_version'").first();
  if (!row) return null;
  const version = Number.parseInt(row.value, 10);
  return Number.isNaN(version) ? null : version;
}
