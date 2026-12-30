// Pure TypeScript safe Markdown renderer (zero external CDNs, strict XSS escaping, no inline handlers)

export function escapeHtml(str: string): string {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** How a citation written by the model is matched with the passages that were really given to it. */
export interface CiteContext {
  /** Index of the passage, or -1 when no passage supports the citation. */
  find: (label: string) => number;
  unknownTitle: string;
}

let citeContext: CiteContext | null = null;

function renderCites(escaped: string, held: string[]): string {
  if (!citeContext) return escaped;
  const ctx = citeContext;
  // Only the form asked for in the prompt: [File name, p.3] or [File name, L.4-9].
  return escaped.replace(/\[([^[\]\n]{1,200}?),\s*((?:p|L)\.\s?\d+(?:\s?[-–]\s?\d+)?)\]/g, (_m, name: string, loc: string) => {
    const at = ctx.find(`${unescapeHtml(name)}, ${loc}`);
    held.push(
      at >= 0
        ? `<button type="button" class="cite" data-cite="${at}">${loc}</button>`
        : `<span class="cite unknown" title="${escapeHtml(ctx.unknownTitle)}">${name}, ${loc}</span>`
    );
    return `\u0000CT${held.length - 1}\u0000`;
  });
}

function unescapeHtml(s: string): string {
  return s
    .replace(/&#39;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, ">")
    .replace(/&lt;/g, "<")
    .replace(/&amp;/g, "&");
}

function renderInline(escaped: string): string {
  const inlineCodes: string[] = [];
  const cites: string[] = [];
  let s = escaped.replace(/`([^`\n]+)`/g, (_m, code: string) => {
    const idx = inlineCodes.length;
    inlineCodes.push(`<code>${code}</code>`);
    return `\u0000IC${idx}\u0000`;
  });

  s = renderCites(s, cites);

  // Neutralize external links into safe non-navigating references
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_m, label: string, href: string) => {
    return `<strong>${label}</strong> <span class="text-fg-subtle text-xs font-mono">(${href})</span>`;
  });

  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");

  s = s.replace(/\u0000CT(\d+)\u0000/g, (_m, i: string) => cites[Number(i)] || "");
  s = s.replace(/\u0000IC(\d+)\u0000/g, (_m, i: string) => inlineCodes[Number(i)] || "");
  return s;
}

/** The cells of a line such as `| a | b |`; `\|` is a bar inside a cell. */
const cells = (line: string) =>
  line
    .trim()
    .replace(/^\||(?<!\\)\|$/g, "")
    .split(/(?<!\\)\|/)
    .map((cell) => cell.trim().replace(/\\\|/g, "|"));

/** A table is a line of cells followed by a line of dashes. */
const isTableAt = (lines: string[], i: number) =>
  lines[i].trim().startsWith("|") && /^\|(?:\s*:?-+:?\s*\|)*\s*:?-+:?\s*\|?$/.test((lines[i + 1] ?? "").trim());

export function renderSafeMarkdownHtml(rawText: string, cites: CiteContext | null = null): string {
  citeContext = cites;
  // NUL marks the internal placeholders: the model must not be able to write one.
  const text = String(rawText || "").replace(/\u0000/g, "").replace(/\r\n/g, "\n");
  if (!text.trim()) return "";

  const codeBlocks: Array<{ lang: string; code: string }> = [];
  let processed = text.replace(/```([a-zA-Z0-9_+-]*)[ \t]*\n([\s\S]*?)```/g, (_m, lang: string, code: string) => {
    const idx = codeBlocks.length;
    codeBlocks.push({ lang: lang || "text", code: code.replace(/\n$/, "") });
    return `\n\u0000CB${idx}\u0000\n`;
  });

  const openIdx = processed.indexOf("```");
  if (openIdx !== -1) {
    const rest = processed.slice(openIdx + 3);
    const nlIdx = rest.indexOf("\n");
    const lang = nlIdx !== -1 ? rest.slice(0, nlIdx).trim() || "text" : "text";
    const code = nlIdx !== -1 ? rest.slice(nlIdx + 1) : rest;
    const idx = codeBlocks.length;
    codeBlocks.push({ lang, code });
    processed = `${processed.slice(0, openIdx)}\n\u0000CB${idx}\u0000\n`;
  }

  const lines = processed.split("\n");
  const htmlOut: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    const cbMatch = /^\u0000CB(\d+)\u0000$/.exec(trimmed);
    if (cbMatch) {
      const blk = codeBlocks[Number(cbMatch[1])];
      htmlOut.push(
        `<pre><div class="text-[11px] font-mono text-fg-subtle mb-1">${escapeHtml(blk.lang)}</div><code>${escapeHtml(blk.code)}</code></pre>`
      );
      i++;
      continue;
    }

    const hMatch = /^(#{1,3})\s+(.*)$/.exec(trimmed);
    if (hMatch) {
      const level = hMatch[1].length;
      htmlOut.push(`<h${level}>${renderInline(escapeHtml(hMatch[2]))}</h${level}>`);
      i++;
      continue;
    }

    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      htmlOut.push(`<blockquote>${quoteLines.map((q) => renderInline(escapeHtml(q))).join("<br />")}</blockquote>`);
      continue;
    }

    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInline(escapeHtml(lines[i].trim().replace(/^[-*+]\s+/, "")))}</li>`);
        i++;
      }
      htmlOut.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInline(escapeHtml(lines[i].trim().replace(/^\d+\.\s+/, "")))}</li>`);
        i++;
      }
      htmlOut.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    if (isTableAt(lines, i)) {
      const columns = cells(trimmed).length;
      const row = (line: string, tag: "th" | "td") =>
        `<tr>${Array.from({ length: columns }, (_, c) => `<${tag}>${renderInline(escapeHtml(cells(line)[c] ?? ""))}</${tag}>`).join("")}</tr>`;
      const head = row(trimmed, "th");
      const body: string[] = [];
      for (i += 2; i < lines.length && lines[i].trim().startsWith("|"); i++) body.push(row(lines[i], "td"));
      htmlOut.push(`<div class="scroll-x"><table><thead>${head}</thead><tbody>${body.join("")}</tbody></table></div>`);
      continue;
    }

    // Paragraph
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !isTableAt(lines, i) &&
      !/^\u0000CB\d+\u0000$/.test(lines[i].trim()) &&
      !/^(#{1,3})\s+/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !/^[-*+]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim())
    ) {
      paraLines.push(renderInline(escapeHtml(lines[i])));
      i++;
    }
    htmlOut.push(`<p>${paraLines.join("<br />")}</p>`);
  }

  return htmlOut.join("\n");
}

export function extractThinkSegments(rawText: string): { thinking: string; visible: string } {
  const thinkParts: string[] = [];
  let visible = String(rawText || "").replace(/<think>([\s\S]*?)<\/think>/gi, (_m, inner: string) => {
    if (inner.trim()) thinkParts.push(inner.trim());
    return "";
  });
  // Some community models close the reasoning without having opened it.
  const closed = visible.search(/<\/think>/i);
  if (closed !== -1) {
    const before = visible.slice(0, closed).trim();
    if (/[\p{L}\p{N}]/u.test(before)) thinkParts.push(before);
    visible = visible.slice(closed + 8);
  }
  const openIdx = visible.toLowerCase().indexOf("<think>");
  if (openIdx !== -1) {
    const partial = visible.slice(openIdx + 7).trim();
    if (partial) thinkParts.push(partial);
    visible = visible.slice(0, openIdx);
  }
  return {
    thinking: thinkParts.join("\n\n").trim(),
    visible: visible.trimStart(),
  };
}
