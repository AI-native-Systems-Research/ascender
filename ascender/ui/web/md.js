// A small Markdown reader for the helper's replies: headings, paragraphs,
// lists (nested by indent), code blocks, quotes, tables, rules, and inline
// `code`, **bold**, *italic* and [links](to the web).
//
// parse() turns text into plain objects; render() makes them into elements
// with the page's h(). Text is only ever set as text, never as HTML, so a
// reply cannot put markup or script in the page. A link is kept only for
// http(s) or the page's own "#/" addresses. parse() imports nothing, so a
// test can run it outside a browser.

const FENCE = /^\s*(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

function indentOf(line) {
  const m = /^[ \t]*/.exec(line)[0];
  return m.replace(/\t/g, "    ").length;
}

function cells(line) {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map((c) => inline(c.trim().replace(/\\\|/g, "|")));
}

function startsBlock(line, next) {
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || ITEM.test(line) ||
    QUOTE.test(line) || (line.includes("|") && next !== undefined && TABLE_SEP.test(next));
}

// The blocks of `text`: [{t: "p"|"h"|"code"|"list"|"quote"|"table"|"hr", ...}].
export function parse(text) {
  return blocks(String(text || "").replace(/\r\n?/g, "\n").split("\n"));
}

function blocks(lines) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    let m = FENCE.exec(line);
    if (m) {
      // A fence not closed yet (a reply still coming) runs to the end.
      const mark = m[1];
      const body = [];
      i++;
      while (i < lines.length && !(lines[i].trim().startsWith(mark[0].repeat(mark.length)) &&
        /^\s*[`~]+\s*$/.test(lines[i]))) body.push(lines[i++]);
      i++;
      out.push({ t: "code", lang: m[2] || "", text: body.join("\n") });
      continue;
    }
    m = HEADING.exec(line);
    if (m) { out.push({ t: "h", level: m[1].length, c: inline(m[2]) }); i++; continue; }
    if (RULE.test(line)) { out.push({ t: "hr" }); i++; continue; }
    if (QUOTE.test(line)) {
      const body = [];
      while (i < lines.length && QUOTE.test(lines[i])) body.push(QUOTE.exec(lines[i++])[1]);
      out.push({ t: "quote", c: blocks(body) });
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
      const head = cells(line);
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      out.push({ t: "table", head, rows });
      continue;
    }
    if (ITEM.test(line)) { i = list(lines, i, out); continue; }
    const para = [];
    while (i < lines.length && lines[i].trim() &&
      (!para.length || !startsBlock(lines[i], lines[i + 1]))) para.push(lines[i++].trim());
    out.push({ t: "p", c: inline(para.join(" ")) });
  }
  return out;
}

// One list from lines[i]: its items, each with its own blocks (so a list
// indented under an item is nested in it). Returns the next line's index.
function list(lines, i, out) {
  const first = ITEM.exec(lines[i]);
  const base = indentOf(first[1]);
  const ordered = /\d/.test(first[2]);
  const node = { t: "list", ordered, start: ordered ? parseInt(first[2], 10) : 1, items: [] };
  while (i < lines.length) {
    const m = ITEM.exec(lines[i]);
    if (!m || indentOf(m[1]) !== base || /\d/.test(m[2]) !== ordered) break;
    const inner = m[1].length + m[2].length + 1;
    const body = [m[3]];
    i++;
    while (i < lines.length) {
      const l = lines[i];
      if (!l.trim()) {
        // A blank line ends the item unless the next line is indented under it.
        const next = lines[i + 1];
        if (next !== undefined && next.trim() && indentOf(next) > base) { body.push(""); i++; continue; }
        break;
      }
      const im = ITEM.exec(l);
      if (im && indentOf(im[1]) <= base) break;
      if (!im && indentOf(l) <= base && startsBlock(l, lines[i + 1])) break;
      body.push(indentOf(l) >= inner ? l.slice(Math.min(inner, indentOf(l))) : l.trim());
      i++;
    }
    node.items.push(blocks(body.map((l) => l.replace(/^\t/, "    "))));
    while (i < lines.length && !lines[i].trim()) {
      const next = lines[i + 1];
      const nm = next !== undefined ? ITEM.exec(next) : null;
      if (nm && indentOf(nm[1]) === base) { i++; continue; }
      break;
    }
  }
  out.push(node);
  return i;
}

// Inline pieces: [{t: "text"|"code"|"strong"|"em"|"link", ...}].
export function inline(text) {
  const out = [];
  let buf = "";
  const flush = () => { if (buf) { out.push({ t: "text", v: buf }); buf = ""; } };
  const s = String(text);
  let i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === "\\" && i + 1 < s.length && /[\\`*_[\]()#+\-.!|>~]/.test(s[i + 1])) {
      buf += s[i + 1]; i += 2; continue;
    }
    if (ch === "`") {
      const run = /^`+/.exec(s.slice(i))[0];
      const end = s.indexOf(run, i + run.length);
      if (end !== -1) {
        flush();
        out.push({ t: "code", v: s.slice(i + run.length, end).replace(/^ (.*) $/, "$1") });
        i = end + run.length;
        continue;
      }
      buf += run; i += run.length; continue;
    }
    if (ch === "[") {
      const close = s.indexOf("](", i + 1);
      const end = close === -1 ? -1 : s.indexOf(")", close + 2);
      if (close !== -1 && end !== -1 && !s.slice(i + 1, close).includes("[")) {
        flush();
        out.push({ t: "link", href: s.slice(close + 2, end).trim(), c: inline(s.slice(i + 1, close)) });
        i = end + 1;
        continue;
      }
    }
    if ((ch === "*" || ch === "_") && s[i + 1] === ch) {
      const end = s.indexOf(ch + ch, i + 2);
      if (end > i + 2 && s[i + 2] !== " ") {
        flush();
        out.push({ t: "strong", c: inline(s.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if (ch === "*" || ch === "_") {
      const before = i ? s[i - 1] : " ";
      const okStart = s[i + 1] && s[i + 1] !== " " && s[i + 1] !== ch &&
        (ch === "*" || !/[\p{L}\p{N}]/u.test(before));
      let end = okStart ? s.indexOf(ch, i + 1) : -1;
      while (end !== -1 && s[end + 1] === ch) end = s.indexOf(ch, end + 2);
      if (end !== -1 && s[end - 1] !== " " && (ch === "*" || !/[\p{L}\p{N}]/u.test(s[end + 1] || " "))) {
        flush();
        out.push({ t: "em", c: inline(s.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    buf += ch;
    i++;
  }
  flush();
  return out;
}

// Whether a link may be followed: the web, or the page's own addresses.
export function safeHref(href) {
  return /^https?:\/\//i.test(href) || /^#\//.test(href);
}

// The elements for `text`. `ui`: {h, icon, copy} from the page.
export function render(text, ui) {
  return parse(text).map((b) => block(b, ui));
}

function block(b, ui) {
  const { h } = ui;
  switch (b.t) {
    case "h": return h(`h${Math.min(6, b.level + 3)}`, { class: "chat-h" }, spans(b.c, ui));
    case "hr": return h("hr", {});
    case "quote": return h("blockquote", {}, b.c.map((x) => block(x, ui)));
    case "code": return codeBlock(b, ui);
    case "table": return h("div", { class: "chat-table" }, h("table", {},
      h("thead", {}, h("tr", {}, b.head.map((c) => h("th", {}, spans(c, ui))))),
      h("tbody", {}, b.rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, spans(c, ui))))))));
    case "list": return h(b.ordered ? "ol" : "ul", b.ordered && b.start !== 1 ? { start: b.start } : {},
      b.items.map((item) => h("li", {}, item.length === 1 && item[0].t === "p"
        ? spans(item[0].c, ui) : item.map((x) => block(x, ui)))));
    default: return h("p", {}, spans(b.c, ui));
  }
}

function codeBlock(b, ui) {
  const { h, icon, copy } = ui;
  const btn = h("button", { type: "button", class: "chat-copy", title: "Copy", "aria-label": "Copy the code",
    onclick: async () => {
      await copy(b.text);
      btn.replaceChildren(icon("checkmark", 16));
      setTimeout(() => btn.replaceChildren(icon("copy", 16)), 1500);
    } }, icon("copy", 16));
  return h("div", { class: "chat-code" }, btn,
    h("pre", {}, h("code", b.lang ? { "data-lang": b.lang } : {}, b.text)));
}

function spans(list, ui) {
  const { h } = ui;
  return list.map((x) => {
    if (x.t === "text") return x.v;
    if (x.t === "code") return h("code", {}, x.v);
    if (x.t === "strong") return h("strong", {}, spans(x.c, ui));
    if (x.t === "em") return h("em", {}, spans(x.c, ui));
    if (x.t === "link") {
      if (!safeHref(x.href)) return spans(x.c, ui);
      const web = /^https?:/i.test(x.href);
      return h("a", { href: x.href, ...(web ? { target: "_blank", rel: "noopener noreferrer" } : {}) },
        spans(x.c, ui));
    }
    return "";
  });
}
