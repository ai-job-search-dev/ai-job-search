// Client-side hash router and app shell wiring. Importing this module in
// Node (tests) is side-effect free: the bootstrap at the bottom only runs
// in a browser document that contains the app shell.

import { createApi } from "./lib/api.mjs";
import { escapeHtml } from "./lib/sanitize.mjs";
import { renderOverviewHtml, renderOverviewFallbackHtml, wireOverview } from "./views/overview.mjs";
import { mountJobs } from "./views/jobs.mjs";
import { mountRole } from "./views/role.mjs";
import { mountPacks } from "./views/packs.mjs";
import { mountEvents } from "./views/events.mjs";
import { mountReports } from "./views/reports.mjs";

export function parseHash(hash) {
  const raw = String(hash ?? "").replace(/^#/, "");
  const path = raw.startsWith("/") ? raw : `/${raw}`;
  const segments = path.split("/").filter(Boolean).map((part) => {
    try {
      return decodeURIComponent(part);
    } catch {
      return part;
    }
  });
  if (segments.length === 0) return { name: "overview" };
  const [head, param] = segments;
  switch (head) {
    case "overview":
      return { name: "overview" };
    case "jobs":
      return { name: "jobs" };
    case "role":
      return param ? { name: "role", id: param } : { name: "overview" };
    case "packs":
      return { name: "packs", id: param || "" };
    case "events":
      return { name: "events" };
    case "reports":
      return { name: "reports" };
    default:
      return { name: "overview" };
  }
}

export function routeToHash(route) {
  if (!route) return "#/overview";
  if (route.name === "role" && route.id) return `#/role/${encodeURIComponent(route.id)}`;
  if (route.name === "packs") return route.id ? `#/packs/${encodeURIComponent(route.id)}` : "#/packs";
  return `#/${route.name}`;
}

/** Banner text for a backup-status payload, or null when the backup is fresh. */
export function backupBannerText(status) {
  if (!status || typeof status !== "object" || status.stale !== true) return null;
  const last = status.last_backup;
  const completedAt = last && typeof last === "object" ? last.completed_at || last.completedAt : null;
  if (!completedAt && !last) {
    return "No backup has been recorded yet. The records database may be at risk — check the backup status.";
  }
  const age =
    typeof status.age_hours === "number" && Number.isFinite(status.age_hours)
      ? ` (${status.age_hours} hours ago)`
      : "";
  return `Backup is stale${age}. The last recorded backup may be out of date — check the backup status.`;
}

export function renderBackupBannerHtml(status) {
  const text = backupBannerText(status);
  if (!text) return "";
  return escapeHtml(text);
}

export function resolveTheme(savedTheme, prefersDark) {
  if (savedTheme === "dark" || savedTheme === "light") return savedTheme;
  return prefersDark ? "dark" : "light";
}

/** Apply a theme to a document element and persist it when storage allows. */
export function applyTheme(theme, { docElement, storage = null, toggleButton = null } = {}) {
  const value = theme === "dark" ? "dark" : "light";
  docElement?.setAttribute?.("data-theme", value);
  toggleButton?.setAttribute?.("aria-checked", String(value === "dark"));
  try {
    storage?.setItem?.("dash-theme", value);
  } catch {
    // Storage may be unavailable (private mode); the theme still applies.
  }
  return value;
}

export function initTheme({ doc = globalThis.document, storage = null, toggleButton = null } = {}) {
  const docElement = doc?.documentElement;
  if (!docElement) return "light";
  let saved = null;
  try {
    saved = storage?.getItem?.("dash-theme") ?? globalThis.localStorage?.getItem?.("dash-theme") ?? null;
  } catch {
    saved = null;
  }
  let prefersDark = false;
  try {
    prefersDark = Boolean(
      globalThis.matchMedia?.("(prefers-color-scheme: dark)")?.matches,
    );
  } catch {
    prefersDark = false;
  }
  const initial = resolveTheme(saved, prefersDark);
  docElement.setAttribute("data-theme", initial);
  toggleButton?.setAttribute?.("aria-checked", String(initial === "dark"));
  return initial;
}

export function toggleTheme({ doc = globalThis.document, storage = null, toggleButton = null } = {}) {
  const docElement = doc?.documentElement;
  if (!docElement) return "light";
  const current = docElement.getAttribute?.("data-theme");
  const next = current === "dark" ? "light" : "dark";
  return applyTheme(next, { docElement, storage, toggleButton });
}

async function refreshBackupBanner(api, bannerEl) {
  if (!bannerEl) return null;
  try {
    const status = await api.getBackupStatus();
    const text = backupBannerText(status);
    if (text) {
      bannerEl.hidden = false;
      bannerEl.textContent = text;
    } else {
      bannerEl.hidden = true;
      bannerEl.textContent = "";
    }
    return status;
  } catch {
    bannerEl.hidden = true;
    bannerEl.textContent = "";
    return null;
  }
}

function setActiveNav(doc, routeName) {
  for (const link of doc.querySelectorAll?.("nav a[data-route]") || []) {
    const name = link.getAttribute?.("data-route");
    if (name === routeName || (routeName === "role" && name === "jobs") || (routeName === "packs" && name === "packs")) {
      link.setAttribute?.("aria-current", "page");
    } else {
      link.removeAttribute?.("aria-current");
    }
  }
}

export function createApp({ api = createApi(), doc = globalThis.document, win = globalThis } = {}) {
  let currentCleanup = null;
  let rolesCache = null;
  let renderSeq = 0;

  async function loadRoles() {
    if (rolesCache) return rolesCache;
    try {
      const data = await api.getRoles();
      rolesCache = Array.isArray(data?.roles) ? data.roles : [];
    } catch {
      rolesCache = [];
    }
    return rolesCache;
  }

  async function renderRoute(route) {
    const seq = ++renderSeq;
    const appEl = doc.querySelector?.("#app") || doc.getElementById?.("app");
    if (!appEl) return;
    // Always tear down the previous view first — this is what stops the
    // Packs poller whenever the user navigates away from Packs.
    currentCleanup?.();
    currentCleanup = null;
    setActiveNav(doc, route.name);

    try {
      if (route.name === "overview") {
        const roles = await loadRoles();
        if (seq !== renderSeq) return;
        let report = null;
        try {
          report = await api.getFileJson("global/report.json");
        } catch (error) {
          if (seq !== renderSeq) return;
          if (error && error.status === 404) {
            appEl.innerHTML = renderOverviewFallbackHtml();
            return;
          }
          throw error;
        }
        if (seq !== renderSeq) return;
        appEl.innerHTML = renderOverviewHtml(report, { roles });
        currentCleanup = wireOverview(appEl);
        return;
      }
      if (route.name === "jobs") {
        const roles = await loadRoles();
        if (seq !== renderSeq) return;
        const cleanup = await mountJobs(appEl, { api, roles });
        if (seq !== renderSeq) {
          cleanup?.();
          return;
        }
        currentCleanup = cleanup;
        return;
      }
      if (route.name === "role") {
        const cleanup = await mountRole(appEl, route.id, { api });
        if (seq !== renderSeq) {
          cleanup?.();
          return;
        }
        currentCleanup = cleanup;
        return;
      }
      if (route.name === "packs") {
        const roles = await loadRoles();
        if (seq !== renderSeq) return;
        const cleanup = await mountPacks(appEl, route.id || "", { api, roles });
        if (seq !== renderSeq) {
          cleanup?.();
          return;
        }
        currentCleanup = cleanup;
        return;
      }
      if (route.name === "events") {
        const roles = await loadRoles();
        if (seq !== renderSeq) return;
        const roleIds = roles.map((r) => r?.id).filter(Boolean);
        const cleanup = await mountEvents(appEl, { api, roleIds });
        if (seq !== renderSeq) {
          cleanup?.();
          return;
        }
        currentCleanup = cleanup;
        return;
      }
      if (route.name === "reports") {
        const cleanup = await mountReports(appEl, { api });
        if (seq !== renderSeq) {
          cleanup?.();
          return;
        }
        currentCleanup = cleanup;
        return;
      }
      if (seq !== renderSeq) return;
      appEl.innerHTML = renderOverviewFallbackHtml();
    } catch (error) {
      if (seq !== renderSeq) return;
      appEl.innerHTML = `<p class="empty">Something went wrong: ${escapeHtml(error?.message || error)}</p>`;
    }
  }

  function start() {
    const initial = parseHash(win.location?.hash || "");
    void renderRoute(initial);
    win.addEventListener?.("hashchange", () => {
      void renderRoute(parseHash(win.location?.hash || ""));
    });
    const bannerEl = doc.querySelector?.("#backup-banner");
    void refreshBackupBanner(api, bannerEl);
    const themeButton = doc.querySelector?.("#theme-toggle") || doc.querySelector?.("#theme");
    const storage = (() => {
      try {
        return win.localStorage || null;
      } catch {
        return null;
      }
    })();
    initTheme({ doc, storage, toggleButton: themeButton });
    themeButton?.addEventListener?.("click", () => {
      toggleTheme({ doc, storage, toggleButton: themeButton });
    });
    return api;
  }

  return {
    start,
    renderRoute,
    getCleanup: () => currentCleanup,
  };
}

// Browser bootstrap (no-op under Node tests: there is no document shell).
if (typeof globalThis.document !== "undefined" && globalThis.document?.getElementById?.("app")) {
  const boot = () => createApp().start();
  if (globalThis.document.readyState === "loading") {
    globalThis.document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
}
