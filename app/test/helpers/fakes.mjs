// Test doubles for the Worker's bindings, plus a self-contained Access JWT signer.
// Nothing here contains a key: the RS256 keypairs are generated at test time.

import { DatabaseSync } from "node:sqlite";

const encoder = new TextEncoder();

function bytesToB64url(bytes) {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let binary = "";
  for (const byte of view) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function textToB64url(text) {
  return bytesToB64url(encoder.encode(text));
}

const ROW_RETURNING = /^\s*(?:select|with|pragma|explain)\b/i;

/** One prepared statement, bound or not. */
class FakeD1Statement {
  constructor(db, sql, params = []) {
    this.db = db;
    this.sql = sql;
    this.params = params;
  }

  bind(...params) {
    return new FakeD1Statement(this.db, this.sql, params);
  }

  _execute() {
    const statement = this.db.prepare(this.sql);
    if (ROW_RETURNING.test(this.sql)) {
      const results = statement.all(...this.params);
      return { success: true, results, meta: { changes: 0, last_row_id: 0 } };
    }
    const info = statement.run(...this.params);
    return {
      success: true,
      results: [],
      meta: { changes: Number(info.changes), last_row_id: Number(info.lastInsertRowid) },
    };
  }

  async all() {
    const result = this._execute();
    return { ...result, results: result.results || [] };
  }

  async first(column) {
    const { results } = this._execute();
    const row = results[0];
    if (!row) return null;
    return column ? row[column] : row;
  }

  async run() {
    return this._execute();
  }
}

/** A D1 binding backed by Node's built-in in-memory SQLite. */
export class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
  }

  /** Apply raw SQL (a migration file, for example). */
  exec(sql) {
    this.db.exec(sql);
    return this;
  }

  prepare(sql) {
    return new FakeD1Statement(this.db, sql);
  }

  /** D1 batch(): all statements or none, in one immediate transaction. */
  async batch(statements) {
    const list = Array.from(statements);
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const results = list.map((statement) => statement._execute());
      this.db.exec("COMMIT");
      return results;
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  close() {
    this.db.close();
  }
}

async function toBytes(value) {
  if (value === null || value === undefined) return new Uint8Array(0);
  if (typeof value === "string") return encoder.encode(value);
  if (value instanceof Uint8Array) return new Uint8Array(value);
  if (value instanceof ArrayBuffer) return new Uint8Array(value.slice(0));
  if (ArrayBuffer.isView(value)) {
    return new Uint8Array(value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength));
  }
  if (typeof value.getReader === "function") {
    const reader = value.getReader();
    const chunks = [];
    let total = 0;
    while (true) {
      const { done, value: chunk } = await reader.read();
      if (done) break;
      const part = chunk instanceof Uint8Array ? chunk : new Uint8Array(chunk);
      chunks.push(part);
      total += part.byteLength;
    }
    const out = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      out.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return out;
  }
  throw new TypeError("Unsupported R2 body type");
}

/** A minimal R2 binding backed by a Map, preserving exact binary bytes. */
export class FakeR2 {
  constructor() {
    this.objects = new Map();
  }

  async put(key, value, options = {}) {
    const bytes = await toBytes(value);
    const size = bytes.byteLength;
    const etag = `"${key.replace(/[^A-Za-z0-9]/g, "")}-${size}"`;
    this.objects.set(key, {
      bytes,
      size,
      etag,
      httpMetadata: options.httpMetadata,
      customMetadata: options.customMetadata,
    });
    return { key, size, etag };
  }

  async get(key) {
    const stored = this.objects.get(key);
    if (!stored) return null;
    const copyBytes = () => new Uint8Array(stored.bytes);
    return {
      key,
      size: stored.size,
      etag: stored.etag,
      httpMetadata: stored.httpMetadata,
      customMetadata: stored.customMetadata,
      get body() {
        const slice = copyBytes();
        return new ReadableStream({
          start(controller) {
            controller.enqueue(slice);
            controller.close();
          },
        });
      },
      async text() {
        return new TextDecoder().decode(stored.bytes);
      },
      async json() {
        return JSON.parse(new TextDecoder().decode(stored.bytes));
      },
      async arrayBuffer() {
        return copyBytes().buffer;
      },
    };
  }

  async head(key) {
    const stored = this.objects.get(key);
    return stored
      ? { key, size: stored.size, etag: stored.etag, httpMetadata: stored.httpMetadata, customMetadata: stored.customMetadata }
      : null;
  }

  async delete(key) {
    this.objects.delete(key);
  }

  async list(options = {}) {
    const prefix = options.prefix || "";
    const keys = [...this.objects.keys()].filter((key) => key.startsWith(prefix)).sort();
    const limited = options.limit ? keys.slice(0, options.limit) : keys;
    return {
      objects: limited.map((key) => {
        const stored = this.objects.get(key);
        return { key, size: stored.size, etag: stored.etag };
      }),
      truncated: false,
      delimitedPrefixes: [],
    };
  }
}

async function generateRsaKeyPair() {
  return crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  );
}

/**
 * A test Access setup: RS256 keypairs generated at runtime, a fetchFn serving
 * the JWKS, signJwt() to mint tokens, and rotateKey() to simulate rotation.
 */
export async function createTestAuth({
  teamDomain = "test-team.cloudflareaccess.com",
  aud = "test-aud-tag",
  serviceClientId = "svc-client-example",
} = {}) {
  const keys = new Map();
  const counters = { jwksFetches: 0, keys: 0 };
  let currentKid = null;

  async function addKey() {
    counters.keys += 1;
    const kid = `test-key-${counters.keys}`;
    const pair = await generateRsaKeyPair();
    const publicJwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
    keys.set(kid, { kid, privateKey: pair.privateKey, publicJwk: { ...publicJwk, kid, alg: "RS256", use: "sig" } });
    currentKid = kid;
    return kid;
  }

  await addKey();

  const fetchFn = async (url) => {
    if (!String(url).endsWith("/cdn-cgi/access/certs")) {
      return new Response("not found", { status: 404 });
    }
    counters.jwksFetches += 1;
    return new Response(JSON.stringify({ keys: [...keys.values()].map((entry) => entry.publicJwk) }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  /**
   * Sign an Access JWT. claims override the defaults; expired backdates exp;
   * keyOverride signs with another private key (to forge a bad signature).
   */
  async function signJwt(claims = {}, { kid = currentKid, expired = false, keyOverride } = {}) {
    const entry = keys.get(kid);
    if (!entry && !keyOverride) throw new Error(`unknown test kid: ${kid}`);
    const nowSeconds = Math.floor(Date.now() / 1000);
    const payload = {
      iss: `https://${teamDomain}`,
      aud,
      email: "reader@example.com",
      sub: "user-1",
      iat: nowSeconds,
      exp: expired ? nowSeconds - 60 : nowSeconds + 3600,
      ...claims,
    };
    const header = { alg: "RS256", typ: "JWT", kid };
    const signingInput = `${textToB64url(JSON.stringify(header))}.${textToB64url(JSON.stringify(payload))}`;
    const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", keyOverride || entry.privateKey, encoder.encode(signingInput));
    return `${signingInput}.${bytesToB64url(signature)}`;
  }

  return {
    teamDomain,
    aud,
    serviceClientId,
    fetchFn,
    signJwt,
    rotateKey: addKey,
    get currentKid() {
      return currentKid;
    },
    get jwksFetchCount() {
      return counters.jwksFetches;
    },
  };
}
