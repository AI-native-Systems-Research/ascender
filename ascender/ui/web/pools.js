// The Pools view: each pool's goals and rules, judged on the newest stored
// day. Read only. It reads the same JSON as the Configuration view (GET
// /api/config, its "rules" part). A rule is changed in Configuration, Rule
// fits; the goals are in objective.yaml, edited by hand.
import { h, clear, svgHTML, getJSON, toast } from "/web/dom.js";

let view = null;
let root = null;

export async function show(el) {
  root = el;
  if (!view) await load();
  draw();
}

export async function changed(force = false) {
  const was = view;
  await load();
  if (force || JSON.stringify(was) !== JSON.stringify(view)) draw();
}

async function load() {
  try {
    view = (await getJSON("/api/config")).rules;
  } catch (err) {
    toast("error", "The pools' goals and rules could not be read", err.message);
  }
}

function draw() {
  clear(root);
  if (!view) return;
  root.append(h("div", { class: "cfg-head" }, h("h1", {}, "Pools: goals and rules"),
    h("p", { class: "muted" }, "How each pool did against its goals, and what each rule found. " +
      "To turn a rule on or off, or change its alert levels: Configuration, ",
    h("a", { href: "#/config/fits" }, "Rule fits"), ". The goals are in ", h("code", {},
      "objective.yaml"), ", which you edit by hand (Configuration, ",
    h("a", { href: "#/config/files" }, "Hand-edited files"), ").")),
  h("div", { class: "cfg-body" },
    view.problem ? h("cds-inline-notification", { kind: "warning", "low-contrast": true,
      "hide-close-button": true, title: "The goals and rules can't be shown",
      subtitle: view.problem }) : "",
    ...goals()));
}

// -- the goals and rules -------------------------------------------------- //

function goals() {
  const r = view;
  const out = [h("p", { class: "muted" }, `Read only. Newest stored day: ${r.newest_day || "none"}. ` +
    `Goals: ${r.goals_status || "not set"}.`)];
  for (const pool of Object.keys(r.goals || {})) {
    const g = r.goals[pool];
    const c = (r.counts || {})[pool] || {};
    const o = (r.outcomes || {})[pool] || {};
    out.push(h("section", { class: "cfg-sec" }, h("h2", {}, `Pool ${pool}`),
      h("p", { class: "small muted" }, `Rules: ${c.on || 0} on, ${c.off || 0} off, ` +
        `${c.blind || 0} blind, ${c["not set up"] || 0} not set up. On ${g.day || "no day"}: ` +
        ["crit", "warn", "ok", "no data"].map((k) => `${o[k] || 0} ${k}`).join(", ") + "."),
      g.busy ? h("div", { class: "busy-line small" }, h("strong", {}, g.busy.day || ""), " ",
        g.busy.strip_svg ? svgHTML(g.busy.strip_svg) : "", " ",
        h("span", { class: "muted" }, g.busy.strip_text || "")) : "",
      h("table", { class: "grid goals" }, h("thead", {}, h("tr", {},
        ["Goal", "Target", "Value", "Result", "Busy periods", "Window by window"].map((x) => h("th", {}, x)))),
      h("tbody", {}, (g.rows || []).map((row) => h("tr", { class: row.result || "" },
        h("td", {}, h("strong", {}, row.id), h("div", { class: "small muted" }, row.what || "")),
        h("td", {}, row.target || ""),
        h("td", {}, h("div", {}, row.value_text || ""), row.bar_svg ? svgHTML(row.bar_svg) : ""),
        h("td", {}, h("cds-tag", { size: "sm", type: row.result === "missed" ? "red"
          : row.result === "met" ? "green" : "gray" }, row.result || "not checked")),
        h("td", { class: "small" }, (row.busy_words || []).length
          ? row.busy_words.map((x) => h("div", {}, x))
          : h("span", { class: "muted" }, "not checked on busy periods")),
        h("td", { class: "ev-cell" }, Object.values(row.evidence || {}).map((ev) =>
          ev && ev.svg ? svgHTML(ev.svg) : ""))))))));
  }
  const wc = r.watch_cards || {};
  if (Object.keys(wc).length) {
    out.push(h("section", { class: "cfg-sec" }, h("h2", {}, "Also watched every day"),
      h("p", { class: "small muted" }, codeWords(r.watch_help || "")),
      ...Object.entries(wc).map(([pool, cards]) => h("div", {},
        Object.keys(wc).length > 1 ? h("h3", { class: "wpool" }, `Pool ${pool}`) : "",
        h("div", { class: "wgrid" }, cards.map(watchCard))))));
  }
  for (const grp of r.groups || []) {
    out.push(h("section", { class: "cfg-sec" }, h("h2", {}, grp.words),
      h("p", { class: "small muted" }, grp.hint || ""),
      h("table", { class: "grid" }, h("thead", {}, h("tr", {}, h("th", {}, "Rule"),
        ...(r.pools || []).map((p) => h("th", {}, p)))),
      h("tbody", {}, (grp.rules || []).map((rule) => h("tr", {},
        h("td", {}, h("div", {}, rule.title), h("div", { class: "small muted" }, rule.id)),
        ...(r.pools || []).map((p) => {
          const f = (rule.fits || {})[p] || {};
          return h("td", { class: "small" }, f.state || "", f.outcome && f.outcome !== "not judged"
            ? h("div", { class: `o-${f.outcome.replace(" ", "-")}` },
              f.value_text && f.value_text !== f.outcome ? `${f.value_text} · ${f.outcome}` : f.outcome)
            : "", f.bar_svg ? svgHTML(f.bar_svg) : "");
        })))))));
  }
  return out;
}

// Text with `code` spans, as code.
function codeWords(text) {
  return String(text).split("`").map((x, i) => (i % 2 ? h("code", {}, x) : x));
}

const WKIND = { ok: ["green", "checkmark"], warn: ["warm-gray", "warning"],
  crit: ["red", "error"], none: ["gray", "subtract"] };

// One watched check: its status (icon and words, never colour alone), its
// figures, chips, lines and charts, its findings, and whether it opens them.
function watchCard(c) {
  const [tag] = WKIND[c.kind] || WKIND.none;
  const sign = { ok: "✓", warn: "!", crit: "✕", none: "–" }[c.kind] || "";
  return h("article", { class: `wcard w-${c.kind}` },
    h("div", { class: "wcard-head" }, h("h4", {}, c.title),
      h("cds-tag", { type: tag, size: "sm" }, `${sign} ${c.status}`)),
    c.figures.length ? h("div", { class: "figs" }, c.figures.map((f) =>
      h("div", { class: `fig ${f.kind || ""}` }, h("strong", {}, String(f.n)),
        h("span", { class: "small muted" }, f.words)))) : "",
    c.words ? h("p", { class: "small muted" }, c.words) : "",
    c.chips.length ? h("div", { class: "chips" }, c.chips.map((x) =>
      h("cds-tag", { type: x.hit ? "warm-gray" : "outline", size: "sm",
        title: x.hit ? "changed" : "tracked, no change" }, (x.hit ? "! " : "") + x.words))) : "",
    c.charts.filter((x) => !x.more).map((x) => h("div", { class: "evitem" },
      x.label ? h("div", { class: "small" }, h("strong", {}, x.label)) : "", svgHTML(x.svg))),
    c.charts.some((x) => x.more) ? h("cds-accordion", {}, h("cds-accordion-item",
      { title: `All numbers (${c.charts.filter((x) => x.more).length})` },
      c.charts.filter((x) => x.more).map((x) => h("div", { class: "evitem" },
        h("div", { class: "small" }, h("strong", {}, x.label)), svgHTML(x.svg))))) : "",
    c.lines.length ? h("ul", { class: "wlist small" }, c.lines.map((x) =>
      h("li", { class: x.kind ? `l-${x.kind}` : "" }, x.text, x.svg ? svgHTML(x.svg) : ""))) : "",
    c.findings.length ? h("ul", { class: "wfind small" }, h("li", { class: "muted" },
      c.findings.length > 1 ? "Findings" : "Finding"), c.findings.map((f) => h("li", {},
      h("a", { href: `#/all/finding/${encodeURIComponent(f.id)}` }, f.title),
      f.short_id ? h("span", { class: "muted" }, ` · ${f.short_id}`) : "",
      f.open ? "" : h("cds-tag", { size: "sm", type: "gray" }, "done")))) : "",
    h("div", { class: "wfoot small muted" }, c.foot || "",
      h("div", {}, c.on ? h("cds-tag", { size: "sm", type: "green" }, "opens findings")
        : [h("cds-tag", { size: "sm", type: "gray" }, "watch only"),
          " turn on with ", h("code", {}, `turned_on: [${c.key}]`), " in ",
          h("code", {}, "rules/watch-only.yaml")])));
}
