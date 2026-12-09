// The dashboard Worker: a small JSON API in front of D1/R2, with static assets
// (the dashboard page) served by the ASSETS binding for everything else.

import { authenticateRequest, createAccessVerifier } from "./auth.mjs";
import { HttpError, errorResponse, getSchemaVersion, jsonResponse } from "./db.mjs";
import { handleEventsRequest } from "./routes/events.mjs";
import { handleFilesRequest } from "./routes/files.mjs";
import { handleJobsRequest } from "./routes/jobs.mjs";
import { handleRolesRequest } from "./routes/roles.mjs";
import { handleKvRequest } from "./routes/kv.mjs";
import { readBackupStatus } from "./backup.mjs";

const isApiPath = (pathname) => pathname === "/api" || pathname.startsWith("/api/");

export function createWorker({ verifier, fetchFn } = {}) {
  const accessVerifier = verifier || createAccessVerifier({ fetchFn });

  async function fetch(request, env = {}) {
    const pathname = new URL(request.url).pathname;

    if (isApiPath(pathname)) {
      const auth = await authenticateRequest(request, env, accessVerifier);
      if (!auth.ok) return errorResponse(auth.status, auth.error, auth.message);

      try {
        if (pathname === "/api/health") {
          const method = String(request.method || "GET").toUpperCase();
          if (method !== "GET" && method !== "HEAD") {
            return errorResponse(405, "method_not_allowed", "Use GET for /api/health.", {}, { allow: "GET, HEAD" });
          }
          const schemaVersion = await getSchemaVersion(env.DB);
          return jsonResponse({
            ok: true,
            schema_version: schemaVersion,
            auth: { kind: auth.principal.isServiceToken ? "service_token" : "browser" },
          });
        }

        if (pathname === "/api/backup-status") {
          const method = String(request.method || "GET").toUpperCase();
          if (method !== "GET" && method !== "HEAD") {
            return errorResponse(405, "method_not_allowed", "Use GET for /api/backup-status.", {}, { allow: "GET, HEAD" });
          }
          const status = await readBackupStatus(env.DB);
          if (method === "HEAD") {
            return new Response(null, { status: 200, headers: { "content-type": "application/json; charset=utf-8" } });
          }
          return jsonResponse(status);
        }

        if (pathname === "/api/jobs" || pathname === "/api/jobs/batch" || pathname.startsWith("/api/jobs/")) {
          return await handleJobsRequest(request, env, pathname);
        }

        if (pathname.startsWith("/api/kv/")) {
          return await handleKvRequest(request, env, pathname);
        }

        if (pathname === "/api/events") {
          return await handleEventsRequest(request, env, pathname, auth);
        }

        if (pathname === "/api/roles" || pathname.startsWith("/api/roles/")) {
          return await handleRolesRequest(request, env, pathname);
        }

        if (pathname === "/api/files" || pathname.startsWith("/api/files/")) {
          return await handleFilesRequest(request, env, pathname);
        }
      } catch (error) {
        if (error instanceof HttpError) return errorResponse(error.status, error.error, error.message);
        throw error;
      }

      return errorResponse(404, "not_found", `No API route for ${pathname}.`);
    }

    if (env.ASSETS && typeof env.ASSETS.fetch === "function") {
      return env.ASSETS.fetch(request);
    }
    return new Response("Not found", { status: 404 });
  }

  return { fetch };
}

export default createWorker();
