// Cloudflare Access JWT verification with the native WebCrypto API.
// No dependencies: the Workers runtime (and Node) provide crypto.subtle.

const CERT_PATH = "/cdn-cgi/access/certs";
const JWKS_ALG = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };

/** A verification failure with a stable code the HTTP layer can map. */
export class AccessAuthError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "AccessAuthError";
    this.code = code;
  }
}

/** A team domain as a bare host: no scheme, no trailing slash, lowercase. */
export function normalizeTeamDomain(value) {
  return String(value || "")
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/\/+$/, "");
}

function b64urlToBytes(value) {
  const input = String(value);
  const padded = input.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (input.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function decodeJsonSegment(segment, what) {
  let text;
  try {
    text = new TextDecoder().decode(b64urlToBytes(segment));
  } catch {
    throw new AccessAuthError("malformed_token", `The Access JWT ${what} is not valid base64url.`);
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new AccessAuthError("malformed_token", `The Access JWT ${what} is not valid JSON.`);
  }
}

function importJwk(jwk) {
  // Only the public members: a JWKS key may carry use/key_ops the importer rejects.
  return crypto.subtle.importKey(
    "jwk",
    { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: "RS256", ext: true },
    JWKS_ALG,
    false,
    ["verify"],
  );
}

/**
 * Build an Access JWT verifier. Keys are cached by kid per team domain, and the
 * certificate endpoint is fetched only on a cache miss (including an unknown
 * kid, which is how key rotation is picked up) - at most once per verification.
 */
export function createAccessVerifier({
  fetchFn = fetch,
  clockSkewSeconds = 0,
  now = () => Math.floor(Date.now() / 1000),
} = {}) {
  const keysByDomain = new Map();

  async function fetchKeys(teamDomain) {
    let response;
    try {
      response = await fetchFn(`https://${teamDomain}${CERT_PATH}`);
    } catch {
      throw new AccessAuthError("certs_unavailable", "Could not reach the Access certificate endpoint.");
    }
    if (!response || !response.ok) {
      throw new AccessAuthError("certs_unavailable", "The Access certificate endpoint did not return keys.");
    }
    let body;
    try {
      body = await response.json();
    } catch {
      throw new AccessAuthError("certs_unavailable", "The Access certificate endpoint returned invalid JSON.");
    }
    const imported = new Map();
    for (const jwk of Array.isArray(body?.keys) ? body.keys : []) {
      if (!jwk || jwk.kty !== "RSA" || !jwk.kid || !jwk.n || !jwk.e) continue;
      imported.set(jwk.kid, await importJwk(jwk));
    }
    keysByDomain.set(teamDomain, imported);
    return imported;
  }

  async function keyFor(teamDomain, kid) {
    const cached = keysByDomain.get(teamDomain);
    if (cached?.has(kid)) return cached.get(kid);
    // Unknown kid (or a cold cache): refresh once, which also handles rotation.
    const refreshed = await fetchKeys(teamDomain);
    return refreshed.get(kid) || null;
  }

  /**
   * Verify a token against env.CF_ACCESS_TEAM_DOMAIN and env.CF_ACCESS_AUD.
   * Returns the principal, or throws an AccessAuthError.
   */
  async function verify(token, env = {}) {
    if (typeof token !== "string" || token.trim() === "") {
      throw new AccessAuthError("missing_token", "The Cf-Access-Jwt-Assertion header is missing.");
    }
    const parts = token.split(".");
    if (parts.length !== 3) {
      throw new AccessAuthError("malformed_token", "The Access JWT must have three dot-separated parts.");
    }
    const [headerSegment, payloadSegment, signatureSegment] = parts;
    const header = decodeJsonSegment(headerSegment, "header");
    const claims = decodeJsonSegment(payloadSegment, "payload");
    if (header.alg !== "RS256") {
      throw new AccessAuthError("unsupported_algorithm", "Only RS256 Access JWTs are accepted.");
    }
    if (!header.kid) {
      throw new AccessAuthError("malformed_token", "The Access JWT header has no kid.");
    }
    const teamDomain = normalizeTeamDomain(env.CF_ACCESS_TEAM_DOMAIN);
    if (!teamDomain) {
      throw new AccessAuthError("misconfigured", "CF_ACCESS_TEAM_DOMAIN is not set.");
    }
    const key = await keyFor(teamDomain, header.kid);
    if (!key) {
      throw new AccessAuthError("unknown_kid", "The Access JWT names a key the certificate endpoint does not publish.");
    }
    const data = new TextEncoder().encode(`${headerSegment}.${payloadSegment}`);
    let valid = false;
    try {
      valid = await crypto.subtle.verify(JWKS_ALG, key, b64urlToBytes(signatureSegment), data);
    } catch {
      throw new AccessAuthError("malformed_token", "The Access JWT signature could not be checked.");
    }
    if (!valid) {
      throw new AccessAuthError("invalid_signature", "The Access JWT signature is invalid.");
    }
    if (claims.iss !== `https://${teamDomain}`) {
      throw new AccessAuthError("invalid_issuer", "The Access JWT issuer does not match the team domain.");
    }
    const audience = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
    if (!env.CF_ACCESS_AUD || !audience.includes(env.CF_ACCESS_AUD)) {
      throw new AccessAuthError("invalid_audience", "The Access JWT audience does not match CF_ACCESS_AUD.");
    }
    if (typeof claims.exp !== "number") {
      throw new AccessAuthError("malformed_token", "The Access JWT has no exp claim.");
    }
    const nowSeconds = now();
    if (nowSeconds >= claims.exp + clockSkewSeconds) {
      throw new AccessAuthError("token_expired", "The Access JWT has expired.");
    }
    if (typeof claims.nbf === "number" && nowSeconds + clockSkewSeconds < claims.nbf) {
      throw new AccessAuthError("token_not_yet_valid", "The Access JWT is not valid yet.");
    }
    const commonName = typeof claims.common_name === "string" ? claims.common_name : "";
    const email = typeof claims.email === "string" ? claims.email : "";
    return {
      isServiceToken: Boolean(commonName) && !email,
      commonName,
      email,
      sub: typeof claims.sub === "string" ? claims.sub : "",
      claims,
    };
  }

  return { verify };
}

/** True only for the configured Access service token, never for a browser session. */
export function isServiceTokenWriter(principal, env = {}) {
  const clientId = env.CF_ACCESS_SERVICE_TOKEN_CLIENT_ID;
  return Boolean(clientId) && Boolean(principal) && principal.commonName === clientId && !principal.email;
}

/**
 * Authenticate an /api/* request and enforce that writes come from the service
 * token. Returns { ok: true, principal } or { ok: false, status, error, message }.
 */
export async function authenticateRequest(request, env = {}, verifier) {
  if (!verifier || typeof verifier.verify !== "function") {
    return { ok: false, status: 500, error: "server_misconfigured", message: "No Access verifier is configured." };
  }
  const token = request.headers.get("Cf-Access-Jwt-Assertion");
  let principal;
  try {
    principal = await verifier.verify(token, env);
  } catch (error) {
    if (error instanceof AccessAuthError && (error.code === "misconfigured" || error.code === "certs_unavailable")) {
      return { ok: false, status: 500, error: "server_misconfigured", message: error.message };
    }
    const message = error instanceof AccessAuthError ? error.message : "The Access JWT could not be verified.";
    return { ok: false, status: 401, error: "unauthorized", message };
  }
  const method = String(request.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD" && !isServiceTokenWriter(principal, env)) {
    return {
      ok: false,
      status: 403,
      error: "forbidden",
      message: "This endpoint only accepts writes from the Access service token.",
    };
  }
  return { ok: true, principal };
}
