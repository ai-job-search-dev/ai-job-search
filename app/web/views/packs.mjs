// Packs view: a pack selector plus a live document viewer for a role's
// artifacts. PDFs render inline on desktop and as page images on narrow
// screens (or via the mode toggle); markdown renders through the safe
// renderer; HTML previews are sandboxed iframes. A visibility-aware poller
// watches the file index and reloads only changed artifacts.

import { escapeHtml, renderSafeMarkdown } from "../lib/sanitize.mjs";
import { createApi, fileUrl } from "../lib/api.mjs";
import { createPoller } from "../lib/poller.mjs";

function esc(value) {
  return escapeHtml(value ?? "");
}

function trim(value) {
  return String(value ?? "").trim();
}

export function fileDoc(file) {
  return trim(file?.doc || file?.r2_key);
}

export function fileExtension(file) {
  const doc = fileDoc(file).toLowerCase();
  const name = doc.split("/").pop() || "";
  const dot = name.lastIndexOf(".");
  return dot === -1 ? "" : name.slice(dot + 1);
}

export function isPdfFile(file) {
  return (
    fileExtension(file) === "pdf" ||
    String(file?.content_type || "").toLowerCase().startsWith("application/pdf") ||
    file?.kind === "pdf"
  );
}

export function isHtmlFile(file) {
  return (
    fileExtension(file) === "html" ||
    String(file?.content_type || "").toLowerCase().startsWith("text/html") ||
    file?.kind === "html"
  );
}

export function isMarkdownFile(file) {
  const ext = fileExtension(file);
  return (
    ext === "md" ||
    String(file?.content_type || "").toLowerCase().startsWith("text/markdown") ||
    file?.kind === "markdown" ||
    file?.kind === "report"
  );
}

export function isTextFile(file) {
  const ext = fileExtension(file);
  return ext === "txt" || ext === "json" || String(file?.content_type || "").toLowerCase().startsWith("text/plain");
}

export function isJsonFile(file) {
  return fileExtension(file) === "json" || String(file?.content_type || "").toLowerCase().startsWith("application/json");
}

export function isImageFile(file) {
  return (
    ["png", "jpg", "jpeg", "webp", "gif"].includes(fileExtension(file)) ||
    String(file?.content_type || "").toLowerCase().startsWith("image/")
  );
}

function stemOf(doc) {
  const name = String(doc || "").split("/").pop() || "";
  const dot = name.lastIndexOf(".");
  return dot === -1 ? name : name.slice(0, dot);
}

function pageNumber(doc) {
  const match = String(doc || "").match(/_page(\d+)\./i);
  return match ? Number(match[1]) : 0;
}

/** Page images belonging to a PDF: same folder, stem + _pageN.png. */
export function pageImagesForPdf(pdfFile, allFiles) {
  const pdfDoc = fileDoc(pdfFile);
  const folder = pdfDoc.includes("/") ? pdfDoc.slice(0, pdfDoc.lastIndexOf("/")) : "";
  const stem = stemOf(pdfDoc).toLowerCase();
  return (Array.isArray(allFiles) ? allFiles : [])
    .filter((file) => {
      if (!isImageFile(file)) return false;
      const doc = fileDoc(file);
      if (!/_page\d+\./i.test(doc)) return false;
      const fileFolder = doc.includes("/") ? doc.slice(0, doc.lastIndexOf("/")) : "";
      if (folder && fileFolder !== folder) return false;
      const fileStem = stemOf(doc).replace(/_page\d+$/i, "").toLowerCase();
      return fileStem === stem;
    })
    .sort((a, b) => pageNumber(fileDoc(a)) - pageNumber(fileDoc(b)) || fileDoc(a).localeCompare(fileDoc(b)));
}

/**
 * Whether to show page images for a PDF: explicit mobile mode, or auto mode
 * below the 768px breakpoint.
 */
export function usePageImages({ mode = "auto", viewportWidth = null } = {}) {
  if (mode === "mobile") return true;
  if (mode === "desktop") return false;
  if (typeof viewportWidth === "number") return viewportWidth < 768;
  return false;
}

export function renderPackDocumentHtml(file, { allFiles = [], mode = "auto", viewportWidth = null, text = null } = {}) {
  if (!file) return `<p class="empty">Select a document.</p>`;
  const doc = fileDoc(file);
  const url = fileUrl(file.r2_key || doc);
  const title = esc(doc);

  if (isPdfFile(file)) {
    if (usePageImages({ mode, viewportWidth })) {
      const pages = pageImagesForPdf(file, allFiles);
      if (pages.length) {
        const images = pages
          .map(
            (page) =>
              `<img class="pack-page" src="${esc(fileUrl(page.r2_key || fileDoc(page)))}" alt="${esc(fileDoc(page))} page ${esc(pageNumber(fileDoc(page)) || "")}">`,
          )
          .join("");
        return `<div class="pack-pages" data-mode="mobile">${images}</div>`;
      }
    }
    return (
      `<object type="application/pdf" data="${esc(url)}" class="pack-pdf" aria-label="${title}">` +
      `<iframe src="${esc(url)}" title="${title}" class="pack-pdf"></iframe></object>` +
      `<p><a href="${esc(url)}">Download PDF</a></p>`
    );
  }

  if (isHtmlFile(file)) {
    return `<iframe sandbox="" src="${esc(url)}" title="${title}" class="pack-frame"></iframe>`;
  }

  if (isImageFile(file)) {
    return `<img class="pack-page" src="${esc(url)}" alt="${title}">`;
  }

  if (isMarkdownFile(file)) {
    if (typeof text === "string") {
      return `<article class="pack-doc">${renderSafeMarkdown(text)}</article>`;
    }
    return `<p class="muted">Loading ${esc(doc)}…</p>`;
  }

  if (isTextFile(file) || isJsonFile(file)) {
    if (typeof text === "string") {
      return `<pre class="pack-doc">${esc(text)}</pre>`;
    }
    return `<p class="muted">Loading ${esc(doc)}…</p>`;
  }

  return `<p><a href="${esc(url)}">${esc(doc)}</a></p>`;
}

/** Group file rows by owner_id (pack id), preserving first-seen order. */
export function groupPackFiles(files) {
  const groups = new Map();
  for (const file of Array.isArray(files) ? files : []) {
    const ownerId = trim(file?.owner_id) || trim(String(file?.r2_key || "").split("/")[1]);
    if (!ownerId) continue;
    if (!groups.has(ownerId)) groups.set(ownerId, []);
    groups.get(ownerId).push(file);
  }
  return groups;
}

export function packFileMap(files) {
  const map = new Map();
  for (const file of Array.isArray(files) ? files : []) {
    const key = trim(file?.r2_key) || fileDoc(file);
    if (key) map.set(key, file);
  }
  return map;
}

/** True when any r2_key was added/removed or its sha256/updated_at changed. */
export function packFilesChanged(previousFiles, nextFiles) {
  const previous = packFileMap(previousFiles);
  const next = packFileMap(nextFiles);
  if (previous.size !== next.size) return true;
  for (const [key, file] of next) {
    const before = previous.get(key);
    if (!before) return true;
    if (String(before.sha256 || "") !== String(file?.sha256 || "")) return true;
    if (String(before.updated_at || "") !== String(file?.updated_at || "")) return true;
  }
  return false;
}

/** r2_keys whose row changed (or appeared/disappeared) between two listings. */
export function changedPackKeys(previousFiles, nextFiles) {
  const previous = packFileMap(previousFiles);
  const next = packFileMap(nextFiles);
  const changed = new Set();
  for (const [key, file] of next) {
    const before = previous.get(key);
    if (!before || String(before.sha256 || "") !== String(file?.sha256 || "") || String(before.updated_at || "") !== String(file?.updated_at || "")) {
      changed.add(key);
    }
  }
  for (const key of previous.keys()) {
    if (!next.has(key)) changed.add(key);
  }
  return changed;
}

export function renderPacksHtml({
  roles = [],
  files = [],
  selectedPackId = "",
  selectedKey = "",
  documentHtml = "",
  mode = "auto",
} = {}) {
  const groups = groupPackFiles(files);
  const packIds = [];
  for (const role of Array.isArray(roles) ? roles : []) {
    const id = trim(role?.id);
    if (id && !packIds.includes(id)) packIds.push(id);
  }
  for (const id of groups.keys()) {
    if (!packIds.includes(id)) packIds.push(id);
  }
  const options = packIds
    .map((id) => {
      const role = (roles || []).find((r) => trim(r?.id) === id);
      const label = role ? `${trim(role.company) || id} — ${trim(role.role) || id}` : id;
      return `<option value="${esc(id)}"${id === selectedPackId ? " selected" : ""}>${esc(label)}</option>`;
    })
    .join("");
  const packFiles = selectedPackId ? groups.get(selectedPackId) || [] : [];
  const docLinks = packFiles
    .map((file) => {
      const key = trim(file?.r2_key) || fileDoc(file);
      const active = key === selectedKey ? " aria-current='true'" : "";
      return `<li><button type="button" class="pack-doc-link" data-r2-key="${esc(key)}"${active}>${esc(fileDoc(file))}</button></li>`;
    })
    .join("");
  return [
    `<section aria-labelledby="h-packs"><h2 id="h-packs">Packs</h2>`,
    `<div class="filters"><label>Pack<select id="pack-select"><option value="">Select a pack</option>${options}</select></label>`,
    `<span class="pack-mode" role="group" aria-label="Document mode">`,
    `<button type="button" data-pack-mode="desktop"${mode === "desktop" ? " aria-pressed='true'" : ""}>Desktop PDF</button>`,
    `<button type="button" data-pack-mode="mobile"${mode === "mobile" ? " aria-pressed='true'" : ""}>Mobile Pages</button>`,
    `</span></div>`,
    selectedPackId
      ? `<div class="pack-layout"><nav aria-label="Pack documents"><ul class="pack-docs">${docLinks}</ul></nav><div class="pack-viewer" id="pack-viewer">${documentHtml}</div></div>`
      : `<p class="muted">Select a pack to view its documents.</p>`,
    `</section>`,
  ].join("");
}

/**
 * Mount the Packs view with live polling. Returns a cleanup function that
 * always stops the poller (the router calls it on navigation away).
 */
export async function mountPacks(container, initialPackId = "", { api = createApi(), roles = [], pollerOptions = {}, getViewportWidth = null } = {}) {
  if (!container) return () => {};
  let disposed = false;
  let currentPackId = trim(initialPackId);
  let currentFiles = [];
  let selectedFile = null;
  let mode = "auto";
  let poller = null;

  const viewportWidth = () => {
    if (typeof getViewportWidth === "function") return getViewportWidth();
    if (typeof globalThis.window?.innerWidth === "number") return globalThis.window.innerWidth;
    return null;
  };

  async function renderDocument(file) {
    if (!file) return "";
    let text = null;
    if (isMarkdownFile(file) || isTextFile(file) || isJsonFile(file)) {
      try {
        text = await api.getFileText(file.r2_key || fileDoc(file));
      } catch {
        text = "";
      }
    }
    if (disposed) return "";
    return renderPackDocumentHtml(file, { allFiles: currentFiles, mode, viewportWidth: viewportWidth(), text });
  }

  async function refreshViewer(preserveScroll = true) {
    const viewer = container.querySelector?.("#pack-viewer");
    const scrollTop = preserveScroll ? viewer?.scrollTop || 0 : 0;
    const docHtml = await renderDocument(selectedFile);
    if (disposed) return;
    const html = renderPacksHtml({
      roles,
      files: allFiles.length ? allFiles : currentFiles,
      selectedPackId: currentPackId,
      selectedKey: selectedFile ? trim(selectedFile.r2_key) || fileDoc(selectedFile) : "",
      documentHtml: docHtml,
      mode,
    });
    container.innerHTML = html;
    const nextViewer = container.querySelector?.("#pack-viewer");
    if (nextViewer && preserveScroll) nextViewer.scrollTop = scrollTop;
    wire();
  }

  let allFiles = [];
  // Selector data: every role pack's files come from one listing call so the
  // selector is populated even before a pack is chosen.
  try {
    const data = await api.getFiles({ owner_kind: "role" });
    allFiles = Array.isArray(data?.files) ? data.files : [];
  } catch {
    allFiles = [];
  }
  if (disposed) return () => {};

  async function loadPack(packId) {
    currentPackId = trim(packId);
    selectedFile = null;
    if (!currentPackId) {
      currentFiles = [];
      container.innerHTML = renderPacksHtml({ roles, files: allFiles, selectedPackId: "", documentHtml: "", mode });
      wire();
      return;
    }
    try {
      const data = await api.getFiles({ owner_kind: "role", owner_id: currentPackId });
      currentFiles = Array.isArray(data?.files) ? data.files : [];
    } catch {
      currentFiles = groupsFallback(currentPackId);
    }
    allFiles = [...allFiles.filter((f) => trim(f.owner_id) !== currentPackId), ...currentFiles];
    // Default to the posting/evaluation document when present, else first PDF.
    selectedFile =
      currentFiles.find((f) => fileDoc(f).toLowerCase() === "job_posting.md") ||
      currentFiles.find((f) => isPdfFile(f)) ||
      currentFiles[0] ||
      null;
    await refreshViewer(false);
  }

  function groupsFallback(packId) {
    return groupPackFiles(allFiles).get(packId) || [];
  }

  function wire() {
    const select = container.querySelector?.("#pack-select");
    const onSelect = () => void loadPack(select?.value || "");
    select?.addEventListener?.("change", onSelect);
    for (const button of container.querySelectorAll?.(".pack-doc-link") || []) {
      const handler = () => {
        const key = button.getAttribute?.("data-r2-key") || button.dataset?.r2Key || "";
        selectedFile = currentFiles.find((f) => (trim(f.r2_key) || fileDoc(f)) === key) || selectedFile;
        void refreshViewer(false);
      };
      button.addEventListener?.("click", handler);
    }
    for (const button of container.querySelectorAll?.("[data-pack-mode]") || []) {
      const handler = () => {
        mode = button.getAttribute?.("data-pack-mode") || "auto";
        void refreshViewer(true);
      };
      button.addEventListener?.("click", handler);
    }
  }

  container.innerHTML = renderPacksHtml({ roles, files: allFiles, selectedPackId: currentPackId, documentHtml: "", mode });

  poller = createPoller({
    baseIntervalMs: pollerOptions.baseIntervalMs ?? 10000,
    backoffIntervalMs: pollerOptions.backoffIntervalMs ?? 60000,
    idleBackoffMs: pollerOptions.idleBackoffMs ?? 300000,
    doc: pollerOptions.doc,
    setTimeoutFn: pollerOptions.setTimeoutFn,
    clearTimeoutFn: pollerOptions.clearTimeoutFn,
    nowFn: pollerOptions.nowFn,
    onPoll: async () => {
      if (!currentPackId || disposed) return { changed: false };
      let data;
      try {
        data = await api.getFiles({ owner_kind: "role", owner_id: currentPackId });
      } catch {
        return { changed: false };
      }
      const nextFiles = Array.isArray(data?.files) ? data.files : [];
      if (!packFilesChanged(currentFiles, nextFiles)) return { changed: false };
      const changedKeys = changedPackKeys(currentFiles, nextFiles);
      currentFiles = nextFiles;
      allFiles = [...allFiles.filter((f) => trim(f.owner_id) !== currentPackId), ...nextFiles];
      // Keep the currently selected document if it still exists (refreshing
      // its bytes when its own hash changed); scroll is preserved by
      // refreshViewer. Polling never changes the selected document.
      const selectedKey = selectedFile ? trim(selectedFile.r2_key) || fileDoc(selectedFile) : "";
      if (selectedFile && changedKeys.has(selectedKey)) {
        selectedFile = nextFiles.find((f) => (trim(f.r2_key) || fileDoc(f)) === selectedKey) || selectedFile;
      }
      await refreshViewer(true);
      return { changed: true };
    },
  });

  await loadPack(currentPackId);
  if (!disposed) poller.start();

  return () => {
    disposed = true;
    poller?.stop();
  };
}
