// Pure sanitizers for untrusted third-party text (posting text, strengths,
// gaps, notes, evaluation markdown, source URLs). Everything here escapes
// first and never emits raw HTML, inline handlers, third-party images, or
// non-http(s) links — and it never fetches a URL found in the text.

const ESCAPES = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

/** Escape &, <, >, " and ' for safe interpolation into HTML text or attributes. */
export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ESCAPES[ch]);
}

/**
 * Parse `raw` as an absolute URL and return its normalized href only for
 * http: and https:. Rejects javascript:, data:, vbscript:, protocol-relative
 * URLs, relative URLs, control characters, and anything unparseable.
 */
export function safeHttpUrl(raw) {
  if (raw === null || raw === undefined) return null;
  const text = String(raw).trim();
  if (!text) return null;
  if (/[\u0000-\u001f\u007f]/.test(text)) return null;
  if (text.startsWith("//")) return null;
  let url;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return null;
  return url.href;
}

// --- inline markdown -------------------------------------------------------

function findClosing(text, start, needle) {
  return text.indexOf(needle, start);
}

function parseLinkTarget(text, openBracket) {
  // text[openBracket] is '['; find ](url) allowing a simple quoted title.
  const closeBracket = text.indexOf("]", openBracket + 1);
  if (closeBracket === -1 || text[closeBracket + 1] !== "(") return null;
  const closeParen = text.indexOf(")", closeBracket + 2);
  if (closeParen === -1) return null;
  const rawTarget = text.slice(closeBracket + 2, closeParen).trim();
  const match = rawTarget.match(/^(\S+)(?:\s+["'].*["'])?$/);
  const url = match ? match[1] : rawTarget;
  return {
    label: text.slice(openBracket + 1, closeBracket),
    url,
    end: closeParen + 1,
  };
}

/** Render inline markdown from raw text; every literal character is escaped. */
export function renderInlineMarkdown(text) {
  const input = String(text ?? "");
  let html = "";
  let i = 0;
  while (i < input.length) {
    const rest = input.slice(i);

    // Code span: `code`
    if (input[i] === "`") {
      const ticks = input.startsWith("``", i) ? 2 : 1;
      const marker = ticks === 2 ? "``" : "`";
      const close = findClosing(input, i + ticks, marker);
      if (close !== -1) {
        html += `<code>${escapeHtml(input.slice(i + ticks, close))}</code>`;
        i = close + ticks;
        continue;
      }
    }

    // Image: ![alt](url) — never an <img>; a safe URL becomes a plain link
    // around the "[Image: alt]" text, an unsafe one stays plain text.
    if (rest.startsWith("![")) {
      const parsed = parseLinkTarget(input, i + 1);
      if (parsed) {
        const label = `[Image: ${parsed.label}]`;
        const safe = safeHttpUrl(parsed.url);
        html += safe
          ? `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
          : escapeHtml(label);
        i = parsed.end;
        continue;
      }
    }

    // Link: [label](url)
    if (input[i] === "[") {
      const parsed = parseLinkTarget(input, i);
      if (parsed) {
        const safe = safeHttpUrl(parsed.url);
        html += safe
          ? `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${renderInlineMarkdown(parsed.label)}</a>`
          : renderInlineMarkdown(parsed.label);
        i = parsed.end;
        continue;
      }
    }

    // Bold: **text** or __text__
    if (rest.startsWith("**") || rest.startsWith("__")) {
      const marker = rest.slice(0, 2);
      const close = findClosing(input, i + 2, marker);
      if (close > i + 2) {
        html += `<strong>${renderInlineMarkdown(input.slice(i + 2, close))}</strong>`;
        i = close + 2;
        continue;
      }
    }

    // Italic: *text* or _text_
    if (input[i] === "*" || input[i] === "_") {
      const marker = input[i];
      const close = findClosing(input, i + 1, marker);
      if (close > i + 1) {
        html += `<em>${renderInlineMarkdown(input.slice(i + 1, close))}</em>`;
        i = close + 1;
        continue;
      }
    }

    html += escapeHtml(input[i]);
    i += 1;
  }
  return html;
}

// --- block markdown --------------------------------------------------------

const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const ORDERED = /^\s*\d+[.)]\s+(.*)$/;
const UNORDERED = /^\s*[-*+]\s+(.*)$/;
const BLOCKQUOTE = /^\s*>\s?(.*)$/;
const HORIZONTAL_RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
const FENCE = /^\s*```/;

function isSpecialLine(line) {
  return (
    FENCE.test(line) ||
    HEADING.test(line) ||
    HORIZONTAL_RULE.test(line) ||
    BLOCKQUOTE.test(line) ||
    UNORDERED.test(line) ||
    ORDERED.test(line)
  );
}

/**
 * Render a safe subset of markdown to HTML. Supports headings, fenced code
 * blocks, blockquotes, unordered and ordered lists, horizontal rules, inline
 * code, bold, italic, and validated links. Images never become <img> tags.
 * No raw HTML ever passes through.
 */
export function renderSafeMarkdown(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];

    if (line.trim() === "") {
      i += 1;
      continue;
    }

    // Fenced code block
    if (FENCE.test(line)) {
      const body = [];
      i += 1;
      while (i < lines.length && !FENCE.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1; // closing fence
      blocks.push(`<pre><code>${escapeHtml(body.join("\n"))}</code></pre>`);
      continue;
    }

    // Horizontal rule
    if (HORIZONTAL_RULE.test(line)) {
      blocks.push("<hr>");
      i += 1;
      continue;
    }

    // Heading
    const heading = line.match(HEADING);
    if (heading) {
      const level = heading[1].length;
      blocks.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }

    // Blockquote: consecutive `>` lines form one block
    if (BLOCKQUOTE.test(line)) {
      const parts = [];
      while (i < lines.length && BLOCKQUOTE.test(lines[i])) {
        parts.push(lines[i].match(BLOCKQUOTE)[1]);
        i += 1;
      }
      blocks.push(`<blockquote><p>${renderInlineMarkdown(parts.join(" "))}</p></blockquote>`);
      continue;
    }

    // Unordered list
    if (UNORDERED.test(line)) {
      const items = [];
      while (i < lines.length && UNORDERED.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].match(UNORDERED)[1])}</li>`);
        i += 1;
      }
      blocks.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (ORDERED.test(line)) {
      const items = [];
      while (i < lines.length && ORDERED.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].match(ORDERED)[1])}</li>`);
        i += 1;
      }
      blocks.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // Paragraph: consecutive plain lines
    const parts = [];
    while (i < lines.length && lines[i].trim() !== "" && !isSpecialLine(lines[i])) {
      parts.push(lines[i].trim());
      i += 1;
    }
    if (parts.length) {
      blocks.push(`<p>${renderInlineMarkdown(parts.join(" "))}</p>`);
    } else {
      i += 1;
    }
  }
  return blocks.join("\n");
}
