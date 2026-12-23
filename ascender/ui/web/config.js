// The Configuration view: what Ascender reads, in plain words, with the
// command that changes each part, and an Edit form for each. A form only
// drafts, through the same actions the CLI uses: a cluster.yaml or rule
// change ends as a go card in Needs you. The page writes no config file.
import { h, clear, svgHTML, getJSON, toast, field, cap } from "/web/dom.js";
import { act, form, go, copy } from "/web/app.js";

let app = null;
let view = null;
let root = null;

const TABS = [
  ["cluster", "Cluster"], ["goals", "Pools: goals and rules"], ["fits", "Rule fits"],
  ["baselines", "Baselines"], ["files", "Hand-edited files"],
  ["standing", "Standing rule and limits"],
  ["helper", "Helper bot"], ["env", "Environment"],
];

export function init(a) { app = a; }

export async function show(el, tab) {
  root = el;
  if (!view) await load();
  draw(TABS.some(([k]) => k === tab) ? tab : "cluster");
}

export async function changed(force = false) {
  const was = view;
  await load();
  if (force || JSON.stringify(was) !== JSON.stringify(view)) draw(app.state.tab || "cluster");
}

async function load() {
  try {
    view = await getJSON("/api/config");
    app.session = await getJSON("/api/session");
  } catch (err) {
    toast("error", "The configuration could not be read", err.message);
  }
}

function draw(tab) {
  clear(root);
  if (!view) return;
  const tabs = h("cds-tabs", { value: tab, type: "contained" },
    TABS.map(([k, words]) => h("cds-tab", { value: k }, words)));
  tabs.addEventListener("cds-tabs-selected", (e) => {
    const k = e.detail.item.value;
    if (k !== app.state.tab) go(`#/config/${k}`);
  });
  const body = h("div", { class: "cfg-body" });
  root.append(h("div", { class: "cfg-head" }, h("h1", {}, "Configuration"),
    h("p", { class: "muted" }, "What Ascender reads, and the command that changes each part. " +
      "Each Edit only drafts: your go on its card in Needs you puts it in.")), tabs, body);
  const problems = view.config.problems || [];
  if (problems.length && tab === "cluster") {
    body.appendChild(h("cds-inline-notification", { kind: "warning", "low-contrast": true,
      "hide-close-button": true, title: "Some files could not be read" },
      h("ul", { class: "problems" }, problems.map((x) => h("li", {}, x)))));
  }
  const fn = { cluster, goals, fits, baselines, files, standing, helper, env }[tab];
  body.append(...fn());
}

// -- shared pieces ---------------------------------------------------------- //

function block(title, words, command, ...more) {
  return h("section", { class: "cfg-sec" }, h("h2", {}, title),
    words ? h("p", {}, words) : "",
    ...more,
    command ? h("div", { class: "cmd small" }, h("span", { class: "muted" }, "Changed by: "),
      h("code", {}, command),
      h("cds-button", { kind: "ghost", size: "sm", onclick: () => copy(command) }, "Copy")) : "");
}

function kv(rows) {
  return h("table", { class: "kv" }, h("tbody", {}, rows.filter(Boolean).map(([k, v]) =>
    h("tr", {}, h("th", {}, k), h("td", {}, v === null || v === undefined || v === ""
      ? h("span", { class: "muted" }, "not set") : v)))));
}

function editButton(words, onclick) {
  return h("cds-button", { kind: "tertiary", size: "sm", onclick }, words);
}

function waiting(kind) {
  const drafts = (view.config.drafts || []).filter((d) => !kind || d.kind === kind);
  if (!drafts.length) return "";
  return h("cds-inline-notification", { kind: "info", "low-contrast": true, "hide-close-button": true,
    title: `${drafts.length} draft${drafts.length === 1 ? "" : "s"} wait for your go`,
    subtitle: drafts.map((d) => d.why || (d.lines || []).join("; ") || d.name).join(" · ") },
  h("cds-button", { slot: "actions", kind: "ghost", size: "sm", onclick: () => go("#/needs") },
    "Open Needs you"));
}

function clusterForm(title, build) {
  form(title, (body) => {
    build(body);
    body.appendChild(field("text", "why", "Why (it goes in the history)", {}));
  }, (v) => act("config-cluster", null, { ...v, base: view.config.cluster_sha }));
}

// -- Cluster ------------------------------------------------------------------ //

function cluster() {
  const c = view.config.cluster;
  if (!c) return [h("p", {}, "cluster.yaml cannot be read.")];
  const pools = c.pools || [];
  return [
    waiting("cluster.yaml"),
    block("Where the numbers come from", null, "ascender cluster change draft --set-prometheus-url URL",
      kv([["Cluster", c.cluster_id], ["Prometheus", c.prometheus_url], ["CA bundle", c.ca_bundle],
        ["Kubernetes context", c.kube_context], ["Kubernetes server", c.kube_server]]),
      editButton("Edit", () => clusterForm("Where the numbers come from", (b) => b.append(
        h("p", { class: "small muted" }, "An empty box keeps what is there."),
        field("text", "prometheus_url", "Prometheus URL", { placeholder: c.prometheus_url || "" }),
        field("text", "ca_bundle", "CA bundle file", { placeholder: c.ca_bundle || "" }),
        field("text", "kube_context", "Kubernetes context", { placeholder: c.kube_context || "" }),
        field("text", "kube_server", "Kubernetes server", { placeholder: c.kube_server || "" }))))),
    block("Pools", `${pools.length} pool${pools.length === 1 ? "" : "s"} watched.`,
      "ascender cluster change draft --add-pool ID=NAMESPACE",
      h("table", { class: "grid" }, h("thead", {}, h("tr", {},
        ["Pool", "Namespace", "Model", "GPU", "Servers", "InferencePools", "EPP mode"].map((x) => h("th", {}, x)))),
      h("tbody", {}, pools.map((p) => h("tr", {}, h("td", {}, p.id), h("td", {}, p.namespace),
        h("td", {}, p.model || ""), h("td", {}, p.gpu_type || ""),
        h("td", {}, String(p.expected_servers ?? "")),
        h("td", {}, (p.inference_pools || []).join(", ")), h("td", {}, p.epp_mode || ""))))),
      h("div", { class: "buttons" },
        editButton("Change a pool", () => clusterForm("Change a pool", (b) => b.append(
          field("select", "pool", "Pool", { options: pools.map((p) => [p.id, p.id]) }),
          field("text", "server_label", "Server label (LABEL=VALUE)", {}),
          field("select", "epp_mode", "EPP mode", { options: [["", "keep it"],
            ...(view.config.epp_modes || []).map((m) => [m, m])] }),
          field("text", "inference_pools", "InferencePools (comma between)", {}),
          h("cds-checkbox", { name: "retire", value: "1" }, "Retire this pool (a change of its own)")))),
        editButton("Add a pool", () => clusterForm("Add a pool", (b) => b.append(
          field("text", "new_pool_id", "Pool ID", { required: true }),
          field("text", "new_pool_namespace", "Namespace", { required: true }),
          field("text", "new_pool_ip", "InferencePool (optional)", {})))))),
    block("EPPs (the routers)", null, "ascender cluster change draft --set-epp NAME=POOL:ROLE",
      h("table", { class: "grid" }, h("thead", {}, h("tr", {}, ["EPP", "Pool", "Role", "Since"].map((x) => h("th", {}, x)))),
        h("tbody", {}, (c.epps || []).map((e) => h("tr", {}, h("td", {}, e.name), h("td", {}, e.pool),
          h("td", {}, e.role), h("td", {}, e.since || ""))))),
      editButton("Set an EPP", () => clusterForm("Set an EPP", (b) => b.append(
        field("text", "epp_name", "EPP name", { required: true }),
        field("select", "epp_pool", "Pool", { options: pools.map((p) => [p.id, p.id]) }),
        field("select", "epp_role", "Role", { options: [["active", "active"], ["spare", "spare"],
          ["retired", "retired"]] }),
        field("text", "epp_since", "Since (YYYY-MM-DD, optional)", {}))))),
    block("Notify command", c.notify_command ? null : "Nothing is run when a decision waits; " +
      "it still shows in Needs you.", "ascender cluster change draft --set-notify-command '[...]'",
    c.notify_command ? h("pre", {}, JSON.stringify(c.notify_command)) : "",
    editButton("Edit", () => clusterForm("Notify command", (b) => b.append(
      field("textarea", "notify_command", "The command, one part per line", { rows: 3 }),
      h("cds-checkbox", { name: "clear_notify", value: "1" }, "Take it out"))))),
  ];
}

// -- Pools: goals and rules ------------------------------------------------- //

function goals() {
  const r = view.rules;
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

// -- Rule fits ---------------------------------------------------------------- //

function fits() {
  const f = view.config.fitted || {};
  const pools = Object.keys(f);
  const rules = [...new Set((view.rules.groups || []).flatMap((g) => (g.rules || []).map((r) => r.id)))];
  return [
    waiting("rules/fitted.yaml"),
    block("rules/fitted.yaml", "Each pool's rules: on or off, and their alert levels. A change " +
      "is tried on every stored day first; your approve on its card puts it in.",
    "ascender rules change draft --pool POOL --rule RULE ...",
    kv(pools.map((p) => [p, f[p].problem || `${(f[p].counts || {}).on || 0} on, ` +
      `${(f[p].counts || {}).off || 0} off, ${(f[p].counts || {}).blind || 0} blind` +
      (f[p].fitted_on ? `; fitted ${f[p].fitted_on} by ${f[p].fitted_by || "?"}` : "")])),
    editButton("Change a rule", () => form("Change a rule's fit", (body) => body.append(
      field("select", "pool", "Pool", { options: pools.map((p) => [p, p]) }),
      field("select", "rule", "Rule", { options: rules.map((r) => [r, r]) }),
      field("select", "how", "What changes", { options: [["on", "turn it on"], ["off", "turn it off"],
        ["levels", "new alert levels"]] }),
      field("text", "levels", "Levels (K=V, comma between)", {
        hint: `keys: ${(view.config.level_keys || []).join(", ")}` }),
      field("text", "why", "Why (it goes in the file and the history)", { required: true }))),
    (v) => act("config-rule", null, { ...v, base: view.config.fitted_sha }))),
  ];
}

// -- Baselines ---------------------------------------------------------------- //

function baselines() {
  const b = view.config.baselines || {};
  return [block("Baselines", "What normal looks like for each pool. A drafted set waits for " +
    "you to put it in use; entries a person wrote are kept.", "ascender rules baselines-adopt --pool POOL",
  h("table", { class: "grid" }, h("thead", {}, h("tr", {},
    ["Pool", "Rules", "Learned", "By hand", "Newest", "Draft"].map((x) => h("th", {}, x)))),
  h("tbody", {}, Object.entries(b).map(([pool, x]) => h("tr", {},
    h("td", {}, pool), h("td", {}, x.problem ? h("span", { class: "muted small" }, x.problem) : String(x.rules)),
    h("td", {}, String(x.learned ?? "")), h("td", {}, String(x.by_hand ?? "")),
    h("td", {}, x.newest ? `${x.newest} (${x.age_days} days)` : ""),
    h("td", {}, x.draft_waits ? editButton("Put in use", () => form(`Put pool ${pool}'s drafted baselines in use`,
      (body) => body.append(h("p", {}, "The next step shows what changes and its short code.")),
      (v) => act("config-baselines", null, { pool, who: v.who }))) : "")))))),
  ];
}

// -- Hand-edited files ------------------------------------------------------- //

// Read only: these files have no command after the first write. Each shows
// what its settings are now and where each value comes from, by the same
// loader the next run uses.
const SET_WORDS = { "this pool": "this pool's entry", "file defaults": "the file's defaults",
  file: "the file", default: "default", empty: "left empty" };

function problemNote(title, words) {
  return h("cds-inline-notification", { kind: "warning", "low-contrast": true,
    "hide-close-button": true, title, subtitle: words });
}

function files() {
  return (view.config.hand_files || []).map((f) => h("section", { class: "cfg-sec" },
    h("h2", {}, h("code", {}, f.file)),
    h("p", {}, cap(f.what), ". ", f.exists ? "" : h("span", { class: "muted" },
      "No file yet: the defaults apply. ")),
    h("p", { class: "small muted" }, f.note, f.watched ? " " + f.watched : ""),
    f.problem ? problemNote(`${f.file} can't be used as it is`, f.problem) : "",
    ...(f.lines || []).map((x) => h("p", { class: "small" }, x)),
    ...(f.groups || []).map((g) => h("div", {}, h("h3", {}, g.name),
      g.problem ? problemNote(`${g.name} can't be read`, g.problem) : "",
      (g.rows || []).length ? h("table", { class: "grid" },
        h("thead", {}, h("tr", {}, ["Setting", "Now", "Set by", ""].map((x) => h("th", {}, x)))),
        h("tbody", {}, g.rows.map((r) => h("tr", {}, h("td", {}, h("code", {}, r.key)),
          h("td", {}, r.value), h("td", {}, SET_WORDS[r.set] || r.set),
          h("td", { class: "small" }, r.note || ""))))) : ""))));
}

// -- Standing rule and limits ------------------------------------------------ //

function standing() {
  const s = view.standing_rule;
  const on = s.on;
  return [
    block("The standing rule", s.why, on ? "ascender standing-rule off" : "ascender standing-rule on",
      h("p", {}, h("cds-tag", { type: on ? "green" : "gray" }, on ? "On" : "Off"),
        on && s.turned_on_by ? ` by ${s.turned_on_by}, ${String(s.turned_on_at || "").slice(0, 10)}` : "",
        // The agent's route (`standing-rule set`): say which agent, on whose yes.
        s.route === "agent" ? `, through the agent (${s.route_by}), on your yes with its short code` : ""),
      h("table", { class: "grid" }, h("thead", {}, h("tr", {}, ["Step", "Covered", "Why"].map((x) => h("th", {}, x)))),
        h("tbody", {}, (s.list || []).map((r) => h("tr", {}, h("td", {}, cap(r.words)),
          h("td", {}, r.mark), h("td", { class: "small" }, r.why || ""))))),
      (s.still_asks || []).length ? h("div", {}, h("p", { class: "small" }, "Always asks you:"),
        h("ul", { class: "small" }, s.still_asks.map((x) => h("li", {}, x)))) : "",
      h("div", { class: "buttons" },
        on ? editButton("Turn it off", () => form("Turn the standing rule off", (body) => body.append(
          h("p", {}, "Every go asks you again.")), (v) => act("rule-off", null, { who: v.who, version: s.version || "" })))
          : editButton("Turn it on", () => form("Turn the standing rule on", (body) => {
            const boxes = (s.steps_all || []).map((st) => h("cds-checkbox", { name: `only_${st}`,
              value: st, checked: true }, cap((s.steps || {})[st] || st)));
            body.append(h("p", { class: "small" }, "Untick any step it should not cover."), ...boxes);
          }, (v) => {
            // Every ticked step: the server turns a full list into "all of them".
            const only = Object.entries(v).filter(([k]) => k.startsWith("only_")).map(([, x]) => x);
            return act("rule-on", null, { who: v.who, version: s.version || "", only });
          })))),
    block("Cost and loop limits", `${cap(s.cost_limit_text)}. ${cap(s.loop_limits_text)}.`,
      "ascender cluster change draft --set-cost-limit hours=H,dollars=D",
      waiting("cluster.yaml"),
      editButton("Edit the limits", () => form("New limits", (body) => body.append(
        h("p", { class: "small muted" }, "A cluster.yaml draft: your go on its card puts it in."),
        field("text", "cost_hours", "Cost limit: hours", {}),
        field("text", "cost_dollars", "Cost limit: dollars", {}),
        h("cds-checkbox", { name: "clear_cost", value: "1" }, "Clear the cost limit"),
        field("text", "loop_steps", "Loop: most cheap steps in a study", {}),
        field("text", "loop_captures", "Loop: most captures for a finding", {}),
        field("text", "why", "Why", {})), (v) => act("rule-limits", null, { ...v, base: s.cluster_sha })))),
  ];
}

// -- Helper bot ---------------------------------------------------------------- //

function helper() {
  const s = (app.session && app.session.helper) || {};
  const ex = (s.examples || []).map((x) => JSON.stringify(x));
  return [block("Helper bot", "A read-only chat with your own agent, in this page. It runs " +
    "your agent's command once per question, with ASCENDER_UNATTENDED=1, so it can explain " +
    "but never record a choice. Only the buttons in the pane act.",
  "ascender cluster change draft --set-helper-command '[...]'",
  kv([["Command", s.command ? h("code", {}, JSON.stringify(s.command)) : null],
    ["Folder", s.folder],
    ["From", { setup: `the agent setup was run with (${s.host}); no command in cluster.yaml`,
      "cluster.yaml": "cluster.yaml", off: "off (cluster.yaml says helper_command: false)" }[s.source]],
    ...(s.problem ? [["Problem", s.problem]] : [])]),
  h("p", { class: "small muted" }, "For example: ", ex.join("  or  "), ". The folder is where " +
    "the agent runs, with its guards: the scheduled run's folder can be used again."),
  editButton(s.source === "off" ? "Turn it on" : "Change", () => clusterForm("Helper bot",
    (b) => b.append(
      field("textarea", "helper_command", "The command, one part per line", { rows: 4,
        placeholder: (s.command || (s.examples || [[]])[0]).join("\n") }),
      field("text", "helper_folder", "The folder it runs in", { placeholder: s.folder || "" }),
      // Only a helper that is on can be turned off.
      ...(s.command ? [
        h("cds-checkbox", { name: "clear_helper", value: "1" }, "Turn the helper bot off"),
        h("p", { class: "small muted" }, "Writes helper_command: false in cluster.yaml. The " +
          "page's chat then asks nothing of your agent, and says the helper is off. Leave " +
          "the two boxes above empty when you tick this. Name a command here to turn it on " +
          "again.")] : [])))))];
}

// -- Environment ------------------------------------------------------------- //

function env() {
  return [block("Environment", "What this server was started with, by name only (the token " +
    "file's path, never what is in it).", null,
  h("table", { class: "grid" }, h("thead", {}, h("tr", {}, ["Name", "Set", "What it does"].map((x) => h("th", {}, x)))),
    h("tbody", {}, (view.config.env || []).map((e) => h("tr", {}, h("td", {}, h("code", {}, e.name)),
      h("td", {}, e.set ? (e.value ? e.value : "yes") : "no"), h("td", { class: "small" }, e.means))))))];
}

