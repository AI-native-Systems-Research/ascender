// The helper bot: one read-only chat with the owner's own agent, with two
// ways in: the floating bot (bottom right) and the "Ask about this finding"
// thread in the reading pane. Each finding has one conversation, kept in
// the server's memory; both ways in show the same one.
import { h, clear, icon, getJSON, postJSON, toast } from "/web/dom.js";
import { go } from "/web/app.js";

let app = null;
let current = null;              // the card open in the pane: {type, id} | null
const talks = new Map();         // key -> {turns: [{who, text}], live, views: Set, loaded}
const GENERAL = "general";

function settings() { return (app.session && app.session.helper) || {}; }

function talk(key) {
  if (!talks.has(key)) talks.set(key, { turns: [], live: null, views: new Set(), loaded: false });
  return talks.get(key);
}

export function init(a) {
  app = a;
  const bot = document.getElementById("bot");
  bot.appendChild(icon("bot", 24));
  bot.addEventListener("click", () => toggle());
}

// Read the helper's settings again (after a change to cluster.yaml, from
// this page or a terminal) and redraw every thread: no reload needed.
export async function refresh() {
  try {
    const s = await getJSON("/api/session");
    app.session.helper = s.helper;
  } catch (_) { return; /* the poll says so */ }
  for (const key of talks.keys()) redraw(key);
}

// The pane says which card is open: the floating panel follows it.
export function context_(open) { current = open; }
export { context_ as context };

function panelKey() {
  return current && current.type === "finding" ? current.id : GENERAL;
}

function toggle(force) {
  const panel = document.getElementById("bot-panel");
  const bot = document.getElementById("bot");
  const show = force === undefined ? panel.hidden : force;
  panel.hidden = !show;
  bot.setAttribute("aria-expanded", String(show));
  if (!show) return;
  const key = panelKey();
  const where = key === GENERAL
    ? (current ? `the open card (${current.id})` : "your workspace")
    : `finding ${key}`;
  clear(panel).append(
    h("div", { class: "bp-head" }, h("strong", {}, "Helper"),
      h("span", { class: "muted small" }, ` · about ${where}`),
      h("button", { type: "button", class: "bp-close", "aria-label": "Close the helper",
        onclick: () => toggle(false) }, icon("close", 16))),
    thread(key, key === GENERAL ? ["What is the standing rule?", "What waits on me first?",
      "What does a go cost?"] : ["What is this card asking me?", "What happens if I say no?"]),
  );
  const ta = panel.querySelector("textarea");
  if (ta) ta.focus();
}

// One thread's element, for the pane or the panel. `key`: a case ID, or
// "general".
export function thread(key, prompts = []) {
  const t = talk(key);
  const el = h("div", { class: "thread", dataset: { key } });
  el._prompts = prompts;
  t.views.add(el);
  draw(key, el);
  if (!t.loaded) {
    t.loaded = true;
    getJSON(`/api/talk?case_id=${key === GENERAL ? "" : encodeURIComponent(key)}`)
      .then((r) => { if (!t.turns.length) { t.turns = r.turns; redraw(key); } })
      .catch(() => { /* an empty thread */ });
  }
  return el;
}

function redraw(key) {
  const t = talk(key);
  for (const el of [...t.views]) {
    if (!el.isConnected) { t.views.delete(el); continue; }
    draw(key, el);
  }
}

function draw(key, el) {
  const t = talk(key);
  const s = settings();
  const typed = el.querySelector("textarea") ? el.querySelector("textarea").value : "";
  clear(el);
  el.appendChild(h("p", { class: "only small muted" },
    s.only_buttons || "The helper can explain; only the buttons in the pane act."));
  if (!s.command || s.problem) {
    el.appendChild(h("cds-inline-notification", { kind: "info", "low-contrast": true,
      "hide-close-button": true,
      title: s.problem ? "The helper command is refused"
        : s.source === "off" ? "The helper bot is off" : "No helper is set up",
      subtitle: s.problem || s.not_set || "" },
    h("cds-button", { slot: "actions", kind: "ghost", size: "sm",
      onclick: () => go("#/config/helper") }, "Open Configuration")));
    return;
  }
  const msgs = h("div", { class: "msgs", role: "log", "aria-live": "polite" });
  for (const m of t.turns) msgs.appendChild(bubble(m.who, m.text));
  if (t.live) {
    msgs.appendChild(bubble("helper", t.live.text || "", t.live.state));
  }
  el.appendChild(msgs);
  const busy = t.live && t.live.state === "running";
  if (!t.turns.length && !busy && el._prompts.length) {
    el.appendChild(h("div", { class: "prompts" }, el._prompts.map((p) =>
      h("button", { type: "button", class: "prompt", onclick: () => send(key, p) }, p))));
  }
  const ta = h("textarea", { class: "ask-box", rows: 2, "aria-label": "Your question",
    placeholder: "Ask about this…", prop: { value: typed } });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(key, ta.value); }
  });
  el.appendChild(h("div", { class: "ask-row" }, ta,
    busy
      ? h("cds-button", { kind: "secondary", size: "sm", onclick: () => stop(key) },
        icon("stop--filled", 16), "Stop")
      : h("cds-button", { kind: "primary", size: "sm", onclick: () => send(key, ta.value) },
        icon("send", 16), "Ask")));
  msgs.scrollTop = msgs.scrollHeight;
}

function bubble(who, text, state) {
  const words = state === "running" && !text ? "Thinking…" : text;
  return h("div", { class: `msg ${who}` + (state === "running" ? " running" : "") },
    h("span", { class: "who small" }, who === "owner" ? "You" : "Helper"),
    h("div", { class: "text" }, words),
    state && state !== "running" && state !== "done"
      ? h("span", { class: "small muted" }, `(${state})`) : "");
}

async function send(key, text) {
  text = String(text || "").trim();
  if (!text) return;
  const t = talk(key);
  if (t.live && t.live.state === "running") { toast("warning", "The helper is still answering."); return; }
  const card = current ? { type: current.type, id: current.id } : null;
  let res;
  try {
    res = await postJSON("/api/helper", { text, case_id: key === GENERAL ? null : key, card });
  } catch (err) {
    toast(err.kind === "busy" ? "warning" : "error", "The helper did not start", err.message);
    return;
  }
  t.turns.push({ who: "owner", text });
  for (const el of t.views) { const ta = el.querySelector("textarea"); if (ta) ta.value = ""; }
  t.live = { turn: res.turn, text: "", state: "running" };
  redraw(key);
  const es = new EventSource(`/api/helper/${encodeURIComponent(res.turn)}`);
  t.live.es = es;
  es.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch (_) { return; }
    if (ev.text) { t.live.text += ev.text; redraw(key); }
    if (ev.end) {
      es.close();
      const reply = t.live.text.trim() || (ev.error ? `(${ev.error})` : "");
      if (reply) t.turns.push({ who: "helper", text: reply });
      t.live = ev.state === "done" ? null : { text: "", state: ev.state };
      if (t.live && !t.live.text) t.live = null;
      if (ev.state !== "done") toast("warning", `The helper ${ev.state === "timeout" ? "took too long" : ev.state}`, ev.error || "");
      redraw(key);
    }
  };
  es.onerror = () => {
    es.close();
    if (t.live && t.live.state === "running") {
      if (t.live.text.trim()) t.turns.push({ who: "helper", text: t.live.text.trim() });
      t.live = null;
      redraw(key);
    }
  };
}

async function stop(key) {
  const t = talk(key);
  if (!t.live || !t.live.turn) return;
  try { await postJSON(`/api/helper/${encodeURIComponent(t.live.turn)}/stop`, {}); }
  catch (err) { toast("error", "Could not stop the helper", err.message); }
}
