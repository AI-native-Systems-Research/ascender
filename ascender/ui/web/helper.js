// The helper bot: one read-only chat with the owner's own agent, with two
// ways in: the floating bot (bottom right) and the "Ask about this finding"
// thread in the reading pane. Each finding has one conversation, kept in
// the server's memory; both ways in show the same one. "New chat" forgets
// it. The helper's words are Markdown (md.js), drawn as text, never as HTML.
import { h, clear, icon, getJSON, postJSON, toast } from "/web/dom.js";
import { go, copy, modalOpen } from "/web/app.js";
import { render } from "/web/md.js";

const MD = { h, icon, copy };

let app = null;
let current = null;              // the card open in the pane: {type, id} | null
const labels = new Map();        // "type:id" -> its short ID and title, once the pane has it
const talks = new Map();         // key -> {turns: [{who, text}], live, views: Set, loaded}
const GENERAL = "general";
let big = false;                 // the floating panel is expanded (for this page load)
// Where each thread was scrolled to, so going back to a card goes back to
// the same place: "panel:KEY" or "pane:KEY" -> a scrollTop, END (the
// newest reply, which a thread also starts at), or ASKED (the newest
// question at the top, with its reply coming in below it).
const scrolls = new Map();
const END = "end";
const ASKED = "asked";
const GLIDE_MS = 400;
const FADE_MS = 240;             // app.css .msg.fresh
const glides = new Map();        // "panel:KEY" -> {from, to, start}: a glide under way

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
  document.addEventListener("keydown", escape);
}

// Esc closes the panel, and puts the focus back on the round button. Not
// while a Confirm or form is open (Esc closes that), and not while the owner
// types in another box on the page (Esc there is that box's own, such as
// clearing the search).
function escape(e) {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const panel = document.getElementById("bot-panel");
  const bot = document.getElementById("bot");
  if (panel.hidden || modalOpen()) return;
  const at = document.activeElement;
  if (at && at !== document.body && at !== bot && !panel.contains(at)) return;
  e.preventDefault();
  toggle(false);
  bot.focus();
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

// The router says which card is open (null on the Pools and Configuration
// views): the floating panel follows it, thread and heading both.
export function context_(open) {
  current = open;
  drawPanel();
}
export { context_ as context };

// The pane says what the open card is called, once it has loaded it.
export function about(open, label) {
  if (!open) return;
  labels.set(`${open.type}:${open.id}`, label || "");
  if (current && current.type === open.type && current.id === open.id) drawPanel();
}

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
  clear(panel);
  drawPanel();
  const ta = panel.querySelector("textarea");
  if (ta) ta.focus();
}

// What the panel is about: the card its questions are sent with.
function aboutWords() {
  if (!current) return "your workspace";
  return labels.get(`${current.type}:${current.id}`) ||
    (current.type === "finding" ? "this finding" : "this card");
}

// The open panel's heading and thread, for the card open now. Moving to
// another finding moves to its thread, with what was typed kept.
function drawPanel() {
  const panel = document.getElementById("bot-panel");
  if (!panel || panel.hidden) return;
  const key = panelKey();
  const about = aboutWords();
  let head = panel.querySelector(".bp-head");
  if (!head) {
    // One row: the title, what it is about, the thread's tools (New chat),
    // then the window's own: Expand and Close.
    head = h("div", { class: "bp-head" }, h("strong", {}, "Helper"),
      h("span", { class: "bp-about muted small" }), h("span", { class: "thread-tools" }),
      expandTool(), tool("close", "Close the helper", () => toggle(false)));
    panel.appendChild(head);
  }
  const words = head.querySelector(".bp-about");
  words.textContent = about;
  words.title = `Your questions are sent with ${about}`;
  const old = panel.querySelector(".thread");
  if (old && old.dataset.key === key) return;
  const typed = old && old.querySelector("textarea") ? old.querySelector("textarea").value : "";
  const el = thread(key, key === GENERAL ? ["What is the standing rule?", "What waits on me first?",
    "What does a go cost?"] : ["What is this card asking me?", "What happens if I say no?"]);
  if (old) old.replaceWith(el); else panel.appendChild(el);
  head.querySelector(".thread-tools").replaceWith(tools(el));
  const ta = el.querySelector("textarea");
  if (ta && typed) { ta.value = typed; ta.dispatchEvent(new Event("input")); }
}

// One thread's element, for the pane or the panel. `key`: a case ID, or
// "general". Its tools (New chat) are a separate element, tools(el), for
// the caller to put in its heading.
export function thread(key, prompts = []) {
  const t = talk(key);
  const el = h("div", { class: "thread", dataset: { key } });
  el._prompts = prompts;
  el._tools = h("span", { class: "thread-tools", role: "toolbar", "aria-label": "Helper tools" });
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

export function tools(el) { return el._tools; }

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
  const old = el.querySelector("textarea");
  const typed = old ? old.value : "";
  const focused = old && document.activeElement === old;
  const bar = el._tools;
  const barFocused = bar.contains(document.activeElement);
  const before = el.querySelector(".msgs");
  const was = before ? before.scrollTop : null;    // where the thread being redrawn was
  clear(el);
  clear(bar);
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
  const busy = !!(t.live && t.live.state === "running");
  // The tools: icon buttons, each with its name as its tooltip and label.
  const nothing = !t.turns.length;
  const fresh = tool("chat--launch", busy ? "New chat (wait for the reply, or stop it)"
    : nothing ? "New chat (nothing to clear yet)" : "New chat",
  () => newChat(key), busy || nothing);
  bar.appendChild(fresh);
  if (barFocused && !fresh.disabled) fresh.focus();
  // The welcome comes first, always: what the helper is for and what it can do.
  const msgs = h("div", { class: "msgs", role: "log", "aria-live": "polite" },
    bubble("helper", s.welcome || s.only_buttons || ""));
  for (const m of t.turns) msgs.appendChild(fadeIn(bubble(m.who, m.text), m.since));
  if (t.live) {
    msgs.appendChild(fadeIn(bubble("helper", t.live.text || "", t.live.state), t.live.since));
  }
  el.appendChild(msgs);
  if (!t.turns.length && !busy && el._prompts.length) {
    el.appendChild(h("div", { class: "prompts" }, el._prompts.map((p) =>
      h("button", { type: "button", class: "prompt", onclick: () => send(key, p) }, p))));
  }
  const ta = h("textarea", { rows: 1, "aria-label": "Your question",
    placeholder: "Ask Ascender Helper", prop: { value: typed } });
  const go_ = busy
    ? h("button", { type: "button", class: "ask-go stop", title: "Stop the reply",
      "aria-label": "Stop the reply", onclick: () => stop(key) }, icon("stop--filled", 16))
    : h("button", { type: "button", class: "ask-go", title: "Send", "aria-label": "Send",
      disabled: !typed.trim() || null, onclick: () => send(key, ta.value) }, icon("arrow--up", 16));
  // The box grows with what is typed, up to a limit (not while it is hidden).
  const fit = () => {
    if (!busy) go_.disabled = !ta.value.trim();
    if (!ta.offsetParent) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`;
  };
  ta.addEventListener("input", fit);
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (!busy) send(key, ta.value); }
  });
  el.appendChild(h("div", { class: "ask-box" }, ta, go_));
  requestAnimationFrame(fit);
  if (focused) ta.focus();
  keepScroll(key, el, msgs, was);
}

// Put the thread where it was last left, and remember each scroll the
// owner makes. At the end, it stays at the end as a reply comes in. Just
// after a question, the question stays at the top while its reply comes
// in, so a long reply is read from its start. A new thread is drawn before
// it is on the page, so that waits a frame. `was`: where the thread being
// redrawn was scrolled to; the move to a new question glides from there.
function keepScroll(key, el, msgs, was) {
  const where = () => `${el.closest("#bot-panel") ? "panel" : "pane"}:${key}`;
  const ours = { at: null };     // the scrollTop the page set, whose scroll event is not the owner's
  const put = () => {
    if (!msgs.isConnected) return;
    const at = scrolls.get(where());
    if (at === ASKED) {
      const q = [...msgs.querySelectorAll(".msg.owner")].pop();
      const to = q ? Math.min(msgs.scrollHeight - msgs.clientHeight, msgs.scrollTop
        + q.getBoundingClientRect().top - msgs.getBoundingClientRect().top - 8) : msgs.scrollHeight;
      const now = performance.now();
      let g = glides.get(where());
      if (!(g && now - g.start < GLIDE_MS && Math.abs(g.to - to) <= 2)) {
        g = was !== null && Math.abs(to - was) > 2 && !calm() ? { from: was, to, start: now } : null;
        glides.set(where(), g);
      }
      if (g) { glide(msgs, g, ours); return; }
      msgs.scrollTop = to;
    } else {
      msgs.scrollTop = at === undefined || at === END ? msgs.scrollHeight : at;
    }
    ours.at = msgs.scrollTop;
  };
  msgs.addEventListener("scroll", () => {
    if (!msgs.isConnected || msgs.scrollTop === ours.at) return;
    ours.at = null;
    const end = msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 8;
    scrolls.set(where(), end ? END : msgs.scrollTop);
  });
  if (msgs.isConnected) put(); else requestAnimationFrame(put);
}

function calm() { return matchMedia("(prefers-reduced-motion: reduce)").matches; }

// Scroll along glide g ({from, to, start}), speeding up then slowing down.
// A thread drawn again mid-glide carries on along the same g. It stops if
// the owner scrolls meanwhile (scrollTop is not the one it set).
function glide(msgs, g, ours) {
  const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - (-2 * x + 2) ** 3 / 2);
  const at = (now) => g.from + (g.to - g.from) * ease(Math.min(1, (now - g.start) / GLIDE_MS));
  msgs.scrollTop = at(performance.now());
  ours.at = msgs.scrollTop;
  const step = (now) => {
    if (!msgs.isConnected || Math.abs(msgs.scrollTop - ours.at) > 1) return;
    msgs.scrollTop = at(now);
    ours.at = msgs.scrollTop;
    if (now - g.start < GLIDE_MS) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// A reply's words fade in once, from `since` (when they first showed). A
// bubble drawn again mid-fade carries on from where the fade was.
function fadeIn(b, since) {
  const gone = since ? performance.now() - since : FADE_MS;
  if (gone < FADE_MS) {
    b.classList.add("fresh");
    b.style.animationDelay = `-${Math.round(gone)}ms`;
  }
  return b;
}

// Where both places go next: END (a new chat) or ASKED (a new question).
function scrollNext(key, at) {
  scrolls.set(`panel:${key}`, at);
  scrolls.set(`pane:${key}`, at);
}

function tool(name, label, onclick, off, cls = "") {
  return h("button", { type: "button", class: `tool ${cls}`.trim(), title: label, "aria-label": label,
    disabled: off || null, onclick }, icon(name, 16));
}

// Expand / Collapse: the floating panel switches between its own size and
// a big one (app.css .bot-panel.big). The button keeps the focus.
function expandTool() {
  return tool(big ? "minimize" : "maximize", big ? "Collapse" : "Expand", expand, false, "expand");
}

function expand() {
  big = !big;
  const panel = document.getElementById("bot-panel");
  panel.classList.toggle("big", big);
  const b = expandTool();
  panel.querySelector(".bp-head .expand").replaceWith(b);
  b.focus();
}

// One turn. The owner's words are plain text, in a bubble at the right; the
// helper's are Markdown, on the panel's own background.
function bubble(who, text, state) {
  const running = state === "running";
  const body = who === "owner"
    ? h("div", { class: "text" }, text)
    : running && !text
      ? h("div", { class: "thinking", role: "status" },
        h("span", { "aria-hidden": "true" }, "Thinking"), dots(), h("span", { class: "skip" }, "Thinking…"))
      : h("div", { class: "chat-md" }, render(text, MD));
  return h("div", { class: `msg ${who}` + (running ? " running" : "") },
    h("span", { class: "skip" }, who === "owner" ? "You:" : "Helper:"),
    body,
    running && text ? h("div", { class: "still" }, dots()) : "",
    state && !running && state !== "done"
      ? h("span", { class: "small muted" }, `(${state})`) : "");
}

// Three dots that rise and fade in turn while the helper answers. The
// thread is drawn again for each piece of the reply, so the animation's
// start is set from the clock: it runs on smoothly, not from the start.
const DOTS_MS = 1200;
function dots() {
  const el = h("span", { class: "dots", "aria-hidden": "true" }, h("span", {}), h("span", {}), h("span", {}));
  el.style.setProperty("--phase", `-${Math.round(performance.now() % DOTS_MS)}ms`);
  return el;
}

async function newChat(key) {
  const t = talk(key);
  if (t.live && t.live.state === "running") { toast("warning", "The helper is still answering."); return; }
  try {
    await postJSON("/api/talk/clear", { case_id: key === GENERAL ? null : key });
  } catch (err) {
    toast(err.kind === "busy" ? "warning" : "error", "The conversation was not cleared", err.message);
    return;
  }
  t.turns = [];
  t.live = null;
  scrollNext(key, END);
  redraw(key);
  for (const el of t.views) { const ta = el.querySelector("textarea"); if (ta) { ta.focus(); break; } }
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
  scrollNext(key, ASKED);
  redraw(key);
  const es = new EventSource(`/api/helper/${encodeURIComponent(res.turn)}`);
  t.live.es = es;
  es.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch (_) { return; }
    if (ev.text) {
      if (!t.live.text) t.live.since = performance.now();   // the first words fade in
      t.live.text += ev.text;
      redraw(key);
    }
    if (ev.end) {
      es.close();
      const reply = t.live.text.trim() || (ev.error ? `(${ev.error})` : "");
      if (reply) t.turns.push({ who: "helper", text: reply, since: t.live.since || performance.now() });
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
