// The window: the header, the router, the live check, and the one way every
// button acts (preview, then Confirm, then a toast). The inbox, the reading
// pane, the Pools view, the Configuration view and the helper are their own
// modules.
import "/web/vendor/carbon/ui-shell.min.js";
import "/web/vendor/carbon/button.min.js";
import "/web/vendor/carbon/icon-button.min.js";
import "/web/vendor/carbon/modal.min.js";
import "/web/vendor/carbon/tabs.min.js";
import "/web/vendor/carbon/text-input.min.js";
import "/web/vendor/carbon/textarea.min.js";
import "/web/vendor/carbon/select.min.js";
import "/web/vendor/carbon/checkbox.min.js";
import "/web/vendor/carbon/radio-button.min.js";
import "/web/vendor/carbon/tag.min.js";
import "/web/vendor/carbon/notification.min.js";
import "/web/vendor/carbon/accordion.min.js";
import "/web/vendor/carbon/toggle.min.js";
import "/web/vendor/carbon/inline-loading.min.js";
import { h, clear, icon, getJSON, postJSON, toast, setToken, setWho, who, values, field, poolWords }
  from "/web/dom.js";
import * as inbox from "/web/inbox.js";
import * as pane from "/web/pane.js";
import * as config from "/web/config.js";
import * as pools from "/web/pools.js";
import * as helper from "/web/helper.js";
import * as split from "/web/split.js";

// How often the window asks whether anything changed (the old pages: 15 s).
const POLL_MS = 5000;

export const app = {
  session: null,
  state: { view: "inbox", folder: "needs", pool: "", q: "", page: 1, open: null, tab: "" },
  prints: { fingerprint: "", config: "" },
  latest: null,
};

// -- the router ------------------------------------------------------------- //
// #/<folder>                 a folder
// #/<folder>/finding/<id>    a folder, with a finding open in the pane
// #/<folder>/item/<id>       a folder, with an item open
// #/pools                    the Pools view: each pool's goals and rules
// #/config[/<tab>]           the Configuration view

function parse() {
  const parts = (location.hash || "#/needs").replace(/^#\/?/, "").split("/")
    .map(decodeURIComponent);
  // #/config/goals was the Pools view's tab once: old links still work.
  if (parts[0] === "pools" || (parts[0] === "config" && parts[1] === "goals")) {
    return { view: "pools" };
  }
  if (parts[0] === "config") return { view: "config", tab: parts[1] || "" };
  const folder = inbox.FOLDERS.includes(parts[0]) ? parts[0] : "needs";
  const open = (parts[1] === "finding" || parts[1] === "item") && parts[2]
    ? { type: parts[1], id: parts[2] } : null;
  return { view: "inbox", folder, open };
}

export function link(folder, open) {
  return "#/" + encodeURIComponent(folder) + (open ? `/${open.type}/${encodeURIComponent(open.id)}`
    : "");
}

export function go(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

async function route() {
  const r = parse();
  const inboxView = document.getElementById("inbox-view");
  const poolsView = document.getElementById("pools-view");
  const configView = document.getElementById("config-view");
  for (const v of ["inbox", "pools", "config"]) {
    document.getElementById(`nav-${v}`).classList.toggle("on", r.view === v);
  }
  inboxView.hidden = r.view !== "inbox";
  poolsView.hidden = r.view !== "pools";
  configView.hidden = r.view !== "config";
  if (r.view === "pools") {
    app.state.view = "pools";
    helper.context(null);             // no card shows here
    await pools.show(poolsView);
    return;
  }
  if (r.view === "config") {
    app.state.view = "config";
    app.state.tab = r.tab;
    helper.context(null);
    await config.show(configView, r.tab);
    return;
  }
  split.fit();
  const folderChanged = app.state.view !== "inbox" || app.state.folder !== r.folder;
  app.state.view = "inbox";
  if (folderChanged) app.state.page = 1;
  app.state.folder = r.folder;
  const was = app.state.open;
  app.state.open = r.open;
  if (folderChanged || !inbox.loaded()) await inbox.refresh();
  else inbox.mark();
  if (!r.open) pane.empty();
  else if (!was || was.type !== r.open.type || was.id !== r.open.id) await pane.open(r.open);
  document.body.classList.toggle("pane-open", !!r.open);
  helper.context(r.open);
}

export function open(target) {
  go(link(app.state.folder, target));
}

export function closePane() {
  go(link(app.state.folder, null));
}

// -- live: the fingerprints, polled ---------------------------------------- //

function live(ok) {
  const el = document.getElementById("live");
  el.classList.toggle("off", !ok);
  const day = app.latest ? ` · latest data ${app.latest}` : "";
  document.getElementById("live-words").textContent = ok
    ? `Read-only${day}` : `Not answering${day}: is \`ascender ui\` still running?`;
}

async function poll() {
  let p;
  try { p = await getJSON("/api/changed"); } catch (_) { live(false); return; }
  live(true);
  const cases = p.fingerprint !== app.prints.fingerprint;
  const cfg = p.config !== app.prints.config;
  app.prints = p;
  if (cfg) await helper.refresh();
  if (cases && app.state.view === "inbox") {
    await inbox.refresh({ keep: true });
    await pane.changed();
  }
  if ((cases || cfg) && app.state.view === "pools") await pools.changed();
  if ((cases || cfg) && app.state.view === "config") await config.changed();
}

export async function refreshAll() {
  try { app.prints = await getJSON("/api/changed"); } catch (_) { /* the poll says so */ }
  await helper.refresh();
  if (app.state.view === "inbox") {
    await inbox.refresh({ keep: true });
    await pane.reload();
  } else if (app.state.view === "pools") {
    await pools.changed(true);
  } else {
    await config.changed(true);
  }
}

// -- acting: preview, Confirm, done ---------------------------------------- //

function actionPath(name, id) {
  return `/api/action/${encodeURIComponent(name)}` + (id ? `/${encodeURIComponent(id)}` : "");
}

function goCard(card) {
  if (!card) return null;
  const rows = [];
  const row = (k, v) => v ? rows.push(h("tr", {}, h("th", {}, k), h("td", {}, v))) : null;
  row("Finding", `${card.finding.title}${card.finding.pool_id ? " · " + poolWords(card.finding.pool_id) : ""}`);
  row("What was found", card.found);
  row("Worth", card.worth);
  if ((card.plan_plain || []).length) row("The plan, in plain words",
    h("ul", {}, card.plan_plain.map((x) => h("li", {}, x))));
  if ((card.plan || []).length) row("The plan", h("ul", {}, card.plan.map((x) => h("li", {}, x))));
  row("Cost", (card.cost || {}).text || "not known");
  row("Cost limit", card.limit);
  row("Past runs", card.cost_history);
  row("Why it needs you", card.needs_you);
  row("Ascender recommends", (card.recommendation || {}).said);
  return h("div", { class: "go-card" }, h("h4", {}, `Your go: ${card.ask}`),
    h("table", { class: "kv" }, h("tbody", {}, rows)));
}

function showError(err) {
  if (err.kind === "stale") {
    toast("warning", "This changed since you opened it — reload",
      "Nothing was done. The pane shows the new version now.");
    refreshAll();
  } else if (err.kind === "unattended") {
    toast("error", "Refused: this session runs unattended", err.message);
  } else {
    toast("error", "Not done", err.message);
  }
}

// Preview the action, show what it will do in the Confirm modal, and do it
// on Confirm. `then(done)` runs after it is done (the default opens what
// the action names).
export async function act(name, id, fields, then) {
  if (fields.who) setWho(fields.who);
  let res;
  try {
    res = await postJSON(actionPath(name, id), { ...fields, step: "preview" });
  } catch (err) { showError(err); return false; }
  if (res.done) { finish(res.done, then); return true; }
  const c = res.confirm;
  const modal = document.getElementById("confirm");
  document.getElementById("confirm-title").textContent = c.title;
  const body = clear(document.getElementById("confirm-body"));
  body.append(
    goCard(c.card) || "",
    h("p", { class: "summary" }, c.summary),
    c.details.length ? h("pre", { class: "details" }, c.details.join("\n")) : "",
    h("p", { class: "small muted" }, c.argv_words),
    h("div", { class: "cmd" }, h("pre", {}, c.command),
      h("cds-button", { kind: "ghost", size: "sm", onclick: () => copy(c.command) }, "Copy")),
  );
  modal.open = true;
  const btn = document.getElementById("confirm-do");
  const done = await new Promise((resolve) => {
    const onClose = () => { cleanup(); resolve(null); };
    const onDo = async () => {
      cleanup();
      btn.disabled = true;
      try {
        const out = await postJSON(actionPath(c.action.name, c.action.id), c.fields);
        resolve(out.done || null);
      } catch (err) { showError(err); resolve(null); }
      btn.disabled = false;
    };
    function cleanup() {
      modal.removeEventListener("cds-modal-closed", onClose);
      btn.removeEventListener("click", onDo);
    }
    modal.addEventListener("cds-modal-closed", onClose);
    btn.addEventListener("click", onDo);
  });
  modal.open = false;
  if (done) { finish(done, then); return true; }
  return false;
}

function finish(done, then) {
  toast("success", done.msg || "Done.");
  if (then) { then(done); refreshAll(); return; }
  const o = done.open || {};
  if (o.type === "finding" || o.type === "item") {
    refreshAll().then(() => open({ type: o.type, id: o.id }));
  } else {
    refreshAll();
  }
}

export async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("info", "Copied."); }
  catch (_) { toast("warning", "Could not copy: select it and copy by hand."); }
}

// A form in a modal: `build(body)` adds its fields; Next sends them (with
// the "who" field) to `next(values)`, which previews the action.
export function form(title, build, next, { whoField = true, nextWords = "Next: check it" } = {}) {
  const modal = document.getElementById("form-modal");
  document.getElementById("form-title").textContent = title;
  const body = clear(document.getElementById("form-body"));
  build(body);
  if (whoField) body.appendChild(field("text", "who", "Your name", { value: who(), required: true,
    hint: "The record names you. Kept in this browser only." }));
  const btn = document.getElementById("form-next");
  btn.textContent = nextWords;
  const onNext = async () => {
    const v = values(body);
    if (whoField && !v.who) { toast("warning", "Say who you are first."); return; }
    modal.open = false;
    cleanup();
    await next(v);
  };
  const onClose = () => cleanup();
  function cleanup() {
    btn.removeEventListener("click", onNext);
    modal.removeEventListener("cds-modal-closed", onClose);
  }
  btn.addEventListener("click", onNext);
  modal.addEventListener("cds-modal-closed", onClose);
  modal.open = true;
}

export function modalOpen() {
  return document.getElementById("confirm").open || document.getElementById("form-modal").open;
}

// -- the theme ------------------------------------------------------------- //

const THEME = "ascender.theme";

function theme(dark) {
  document.documentElement.className = dark ? "cds--g100" : "cds--g10";
  const b = document.getElementById("theme");
  b.setAttribute("aria-pressed", String(dark));
  b.title = dark ? "Light theme" : "Dark theme";
  b.setAttribute("aria-label", b.title);
  clear(b).appendChild(icon(dark ? "light" : "asleep", 20));
}

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem(THEME); } catch (_) { /* private mode */ }
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  theme(saved ? saved === "dark" : mq.matches);
  mq.addEventListener("change", (e) => { if (!localStorage.getItem(THEME)) theme(e.matches); });
  document.getElementById("theme").addEventListener("click", () => {
    const dark = document.documentElement.className !== "cds--g100";
    try { localStorage.setItem(THEME, dark ? "dark" : "light"); } catch (_) { /* fine */ }
    theme(dark);
  });
}

// -- start ----------------------------------------------------------------- //

async function boot() {
  initTheme();
  document.getElementById("nav-inbox").appendChild(icon("email", 20));
  document.getElementById("nav-pools").appendChild(icon("dashboard", 20));
  document.getElementById("nav-config").appendChild(icon("settings", 20));
  document.getElementById("nav-inbox").addEventListener("click", () => go(link(app.state.folder)));
  document.getElementById("nav-pools").addEventListener("click", () => go("#/pools"));
  document.getElementById("nav-config").addEventListener("click", () => go("#/config"));
  try {
    app.session = await getJSON("/api/session");
  } catch (err) {
    document.getElementById("pane").append(h("div", { class: "empty" },
      h("h2", {}, "The page cannot reach Ascender"), h("p", {}, err.message)));
    live(false);
    return;
  }
  setToken(app.session.token);
  document.getElementById("cluster").textContent = app.session.cluster_id;
  inbox.init(app);
  pane.init(app);
  config.init(app);
  helper.init(app);
  split.init();
  try { app.prints = await getJSON("/api/changed"); } catch (_) { /* the poll says so */ }
  window.addEventListener("hashchange", route);
  await route();
  live(true);
  setInterval(poll, POLL_MS);
}

boot();
