// Read-only fetch helpers for the dashboard API. Every helper issues GET
// requests only; the browser principal may never write (the Worker answers
// 403 for browser writes regardless).

/** An error carrying the HTTP status and the Worker's error code, when any. */
export class ApiError extends Error {
  constructor(message, { status = 0, code = null, body = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

/** The same-origin URL that serves an R2 object through /api/files. */
export function fileUrl(r2Key) {
  const key = String(r2Key ?? "").replace(/^\/+/, "");
  return `/api/files/${key.split("/").map(encodeURIComponent).join("/")}`;
}

function queryString(params = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/**
 * Build the API client around an injectable fetch (defaults to the global
 * fetch, which sends the browser's Access cookie/session headers).
 */
export function createApi({ fetchFn = (...args) => fetch(...args), baseUrl = "" } = {}) {
  async function requestJson(path) {
    let response;
    try {
      response = await fetchFn(`${baseUrl}${path}`, {
        method: "GET",
        headers: { accept: "application/json" },
      });
    } catch (error) {
      throw new ApiError(`Network error while requesting ${path}: ${error?.message || error}`, {
        status: 0,
        code: "network_error",
      });
    }
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    if (!response.ok) {
      const code = body && typeof body.error === "string" ? body.error : null;
      const message =
        (body && typeof body.message === "string" && body.message) ||
        `Request to ${path} failed with HTTP ${response.status}.`;
      throw new ApiError(message, { status: response.status, code, body });
    }
    return body;
  }

  async function requestText(path) {
    let response;
    try {
      response = await fetchFn(`${baseUrl}${path}`, { method: "GET" });
    } catch (error) {
      throw new ApiError(`Network error while requesting ${path}: ${error?.message || error}`, {
        status: 0,
        code: "network_error",
      });
    }
    if (!response.ok) {
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      const code = body && typeof body.error === "string" ? body.error : null;
      throw new ApiError(
        (body && body.message) || `Request to ${path} failed with HTTP ${response.status}.`,
        { status: response.status, code, body },
      );
    }
    return response.text();
  }

  return {
    getHealth: () => requestJson("/api/health"),
    getBackupStatus: () => requestJson("/api/backup-status"),
    getRoles: (params = {}) => requestJson(`/api/roles${queryString(params)}`),
    getRole: (id) => requestJson(`/api/roles/${encodeURIComponent(String(id))}`),
    getJobs: (params = {}) => requestJson(`/api/jobs${queryString(params)}`),
    getJob: (key) => requestJson(`/api/jobs/${encodeURIComponent(String(key))}`),
    getEvents: (params = {}) => requestJson(`/api/events${queryString(params)}`),
    getFiles: (params = {}) => requestJson(`/api/files${queryString(params)}`),
    getKv: (ns, key) =>
      requestJson(`/api/kv/${encodeURIComponent(String(ns))}${key === undefined || key === null ? "" : `/${encodeURIComponent(String(key))}`}`),
    getFileJson: (r2Key) => requestJson(fileUrl(r2Key)),
    getFileText: (r2Key) => requestText(fileUrl(r2Key)),
    fileUrl,
  };
}

const defaultApi = createApi();

export const getHealth = defaultApi.getHealth;
export const getBackupStatus = defaultApi.getBackupStatus;
export const getRoles = defaultApi.getRoles;
export const getRole = defaultApi.getRole;
export const getJobs = defaultApi.getJobs;
export const getJob = defaultApi.getJob;
export const getEvents = defaultApi.getEvents;
export const getFiles = defaultApi.getFiles;
export const getKv = defaultApi.getKv;
export const getFileJson = defaultApi.getFileJson;
export const getFileText = defaultApi.getFileText;
