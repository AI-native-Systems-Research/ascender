// The inbox: the folders on the left, then the cards of the folder open.
// Read and unread, and the pinned cards, are kept in this browser only
// (localStorage), never in the workspace. ↑ and ↓ move between cards; Enter
// opens one. Hovering a card shows its buttons: mark it read or unread, and
// pin it to the top or unpin it.
import { h, clear, icon, getJSON, toast, ago, field, CLUSTER, poolWords } from "/web/dom.js";
import { open, act, form, link } from "/web/app.js";

export const FOLDERS = ["needs", "progress", "handoffs", "done", "all"];
const FOLDER_ICONS = { needs: "email", progress: "renew", handoffs: "launch",
  done: "checkmark", all: "folder" };
// Each card kind's Carbon tag colour.
const TAG = { go: "blue", question: "purple", setup: "warm-gray", handoff: "teal",
  config: "cyan", routine: "green", chat: "magenta", progress: "cool-gray", done: "gray",
  handled: "gray" };
const SEEN = "ascender.seen";
const PINS = "ascender.pinned";
//: The most pins kept (the server takes as many: api.MAX_PINS).
const MAX_PINS = 100;
const NO_CARDS = {
  needs: "Nothing needs you now.", progress: "Nothing is moving on by itself.",
  handoffs: "No hand-off waits to ship.", done: "Nothing has ended yet.",
  all: "No finding yet.",
};

let app = null;
let view = null;
let seen = new Set();
let pins = new Set();

export function init(a) {
  app = a;
  try { seen = new Set(JSON.parse(localStorage.getItem(SEEN) || "[]")); } catch (_) { seen = new Set(); }
  try { pins = new Set(JSON.parse(localStorage.getItem(PINS) || "[]")); } catch (_) { pins = new Set(); }
  const search = document.getElementById("search");
  let timer = null;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => { app.state.q = search.value; app.state.page = 1; refresh(); }, 250);
  });
  document.getElementById("pool").addEventListener("change", (e) => {
    app.state.pool = e.target.value; app.state.page = 1; refresh();
  });
  document.getElementById("new-question").addEventListener("click", newQuestion);
  document.getElementById("cards").addEventListener("keydown", keys);
}

export function loaded() { return view !== null; }

function seenKey(c) { return `${c.type}:${c.id}`; }

function markSeen(c) {
  if (seen.has(seenKey(c))) return;
  seen.add(seenKey(c));
  saveSeen();
}

function markUnseen(c) {
  if (!seen.delete(seenKey(c))) return;
  saveSeen();
}

function saveSeen() {
  const list = [...seen].slice(-2000);
  try { localStorage.setItem(SEEN, JSON.stringify(list)); } catch (_) { /* fine */ }
}

// A pin moves the card to the "Pinned" group at the top (the server puts it
// there, before the paging, so it stays on the first page).
function togglePin(c) {
  const k = seenKey(c);
  if (!pins.delete(k)) pins.add(k);
  const list = [...pins].slice(-MAX_PINS);
  pins = new Set(list);
  try { localStorage.setItem(PINS, JSON.stringify(list)); } catch (_) { /* fine */ }
  refresh({ keep: true });
}

function toggleRead(c, el) {
  if (seen.has(seenKey(c))) markUnseen(c); else markSeen(c);
  el.replaceWith(cardEl(c, el._group));
}

// One hover button: it acts on the card, and never opens it.
function actButton(name, words, onclick) {
  return h("button", { type: "button", class: "c-act", title: words, "aria-label": words,
    onclick: (e) => { e.stopPropagation(); onclick(); },
    onkeydown: (e) => e.stopPropagation() }, icon(name, 16));
}

// -- loading ------------------------------------------------------------- //

export async function refresh({ keep = false } = {}) {
  const s = app.state;
  const q = new URLSearchParams({ folder: s.folder, pool: s.pool, q: s.q, page: String(s.page) });
  if (pins.size) q.set("pinned", [...pins].join(","));
  const list = document.getElementById("cards");
  const top = keep ? list.scrollTop : 0;
  try {
    view = await getJSON(`/api/inbox?${q}`);
  } catch (err) {
    toast("error", "The inbox could not be read", err.message);
    return;
  }
  app.latest = view.latest_data;
  folders();
  pools();
  cards();
  list.scrollTop = top;
}

function folders() {
  const rail = clear(document.getElementById("folders"));
  for (const f of view.folders) {
    const on = f.key === app.state.folder;
    rail.appendChild(h("a", { class: "folder" + (on ? " on" : ""), href: link(f.key),
      "aria-current": on ? "page" : null },
      icon(FOLDER_ICONS[f.key], 16), h("span", { class: "name" }, f.name),
      f.count ? h("span", { class: "count" + (f.key === "needs" ? " hot" : "") }, f.count) : ""));
  }
}

function pools() {
  const sel = document.getElementById("pool");
  // "Whole cluster" picks out what is about no one pool (CLUSTER).
  const want = ["", ...view.pools, CLUSTER];
  const have = [...sel.options].map((o) => o.value);
  if (want.join("\n") === have.join("\n")) return;
  clear(sel).appendChild(h("option", { value: "" }, "All pools"));
  for (const p of [...view.pools, CLUSTER]) sel.appendChild(h("option", { value: p }, poolWords(p)));
  sel.value = app.state.pool;
}

function sevTag(s) {
  if (!s || s.words === "No goal") return "";
  const type = s.red ? "red" : s.missed ? "warm-gray" : "gray";
  return h("cds-tag", { type, size: "sm", class: "sev" }, s.words);
}

// A card opens its finding (whose pane holds the item's go or answer);
// an item with no finding opens on its own.
function target(c) {
  if (c.type === "finding") return { type: "finding", id: c.id };
  if (c.case_id) return { type: "finding", id: c.case_id };
  return { type: "item", id: c.id };
}

function isHere(c) {
  const o = app.state.open, t = target(c);
  return !!o && o.type === t.type && o.id === t.id;
}

// A done finding's note is its ended line; say it once.
const same = (a, b) => String(a || "").toLowerCase() === String(b || "").toLowerCase();

// What a card's days count from: a finding, the first day of data the
// problem showed in (not the day Ascender opened it); an item, the day of
// data it came from; a handled item, the day it was handled. Days are UTC.
function when(c) {
  const n = ago(c.age);
  if (!n) return "";
  return `${c.type === "finding" ? "first seen" : c.kind === "handled" ? "handled" : "seen"} ${n}`;
}

function whenTitle(c) {
  if (!c.day) return "";
  if (c.kind === "handled") return `Handled on ${c.day} (UTC)`;
  return `${c.type === "finding" ? "First seen" : "Seen"} in the data for ${c.day} (UTC days)`;
}

function cardEl(c, group) {
  const isOpen = isHere(c);
  const unread = !seen.has(seenKey(c));
  const pinned = !!c.pinned;
  group = c.group || group;            // a pinned card keeps its own group's ticks
  const seenDays = c.seen && c.kind === "handoff"
    ? (c.seen.days === 1 ? `seen 1 day, on ${c.seen.last}` : `seen ${c.seen.days} days, last on ${c.seen.last}`)
    : "";
  const meta = [c.short_id, poolWords(c.pool), seenDays || when(c)].filter(Boolean).join(" · ");
  // A pinned routine card starts unticked: pinning says "I'll answer this one".
  const tick = (group === "routine" || app.state.folder === "handoffs") && c.digest
    ? h("cds-checkbox", { class: "tick", checked: (group === "routine" && !pinned) || null,
      "aria-label": `Tick ${c.title}`, dataset: { id: c.id }, onclick: (e) => e.stopPropagation() })
    : "";
  const el = h("div", {
    class: "card" + (unread ? " unread" : "") + (isOpen ? " here" : "") + (pinned ? " pinned" : "") +
      (c.severity && c.severity.red ? " red" : ""),
    role: "option", tabindex: "-1", "aria-selected": isOpen ? "true" : "false",
    dataset: { type: c.type, id: c.id },
    onclick: () => openCard(c),
  },
  tick,
  h("div", { class: "c-main" },
    h("div", { class: "c-top" },
      pinned ? h("span", { class: "c-pin", title: "Pinned to the top" }, icon("pin--filled", 16, "Pinned")) : "",
      h("cds-tag", { type: TAG[c.kind] || "gray", size: "sm" }, c.kind_words),
      sevTag(c.severity),
      c.passed_on && c.kind === "handoff"
        ? h("cds-tag", { type: "outline", size: "sm", title: "You passed it on; it has not shipped yet" },
          "Passed on") : "",
      h("span", { class: "c-age" }, c.note || "")),
    h("div", { class: "c-title" }, c.title),
    c.ask && !same(c.ask, c.note) ? h("div", { class: "c-ask" }, c.ask) : "",
    h("div", { class: "c-meta", title: seenDays ? "" : whenTitle(c) }, meta)),
  h("div", { class: "c-acts" },
    actButton(unread ? "email" : "email--new", unread ? "Mark as read" : "Mark as unread",
      () => toggleRead(c, el)),
    actButton(pinned ? "pin--filled" : "pin", pinned ? "Unpin" : "Pin to the top",
      () => togglePin(c))));
  el._card = c;
  el._group = group;
  return el;
}

function cards() {
  const list = clear(document.getElementById("cards"));
  const head = clear(document.getElementById("list-title"));
  const name = view.folders.find((f) => f.key === app.state.folder).name;
  // The folder's count is on its pill at the left; the head counts only
  // while a pool or a search narrows the list.
  head.append(h("h2", {}, name), app.state.q || app.state.pool
    ? h("span", { class: "muted" }, view.total === 1 ? "1 card matches" : `${view.total} cards match`)
    : "");
  if (view.pickup && ["needs", "done"].includes(app.state.folder)) {
    list.appendChild(h("p", { class: "pickup small muted" }, view.pickup.words,
      app.state.folder === "done" ? "." : h("span", {}, " (", h("a", { href: "#/done" }, "see Done"), ").")));
  }
  const shown = view.groups.filter((g) => g.cards.length);
  if (!shown.length) list.appendChild(h("p", { class: "none" },
    app.state.q || app.state.pool ? "No card matches." : NO_CARDS[app.state.folder]));
  for (const g of shown) {
    const sec = h("section", { class: "group", "aria-label": g.name },
      shown.length > 1 || g.key === "routine" || g.key === "pinned" ? h("h3", { class: "g-head" }, g.name,
        h("span", { class: "muted" }, ` ${g.cards.length}`)) : "");
    if (g.key === "routine") sec.appendChild(routineBar());
    for (const c of g.cards) sec.appendChild(cardEl(c, g.key));
    list.appendChild(sec);
  }
  if (view.pages > 1) {
    list.appendChild(h("div", { class: "pager" },
      h("cds-button", { kind: "ghost", size: "sm", disabled: view.page <= 1 || null,
        onclick: () => { app.state.page -= 1; refresh(); } }, "Newer"),
      h("span", { class: "muted" }, `Page ${view.page} of ${view.pages}`),
      h("cds-button", { kind: "ghost", size: "sm", disabled: view.page >= view.pages || null,
        onclick: () => { app.state.page += 1; refresh(); } }, "Older")));
  }
  shipBar();
}

export function mark() {
  for (const el of document.querySelectorAll("#cards .card")) {
    const c = el._card;
    const here = isHere(c);
    el.classList.toggle("here", here);
    el.setAttribute("aria-selected", here ? "true" : "false");
    // A card read or unread since it was drawn is drawn again, so its
    // button says the right thing.
    if (el.classList.contains("unread") !== !seen.has(seenKey(c))) el.replaceWith(cardEl(c, el._group));
  }
}

function openCard(c) {
  markSeen(c);
  open(target(c));
}

function keys(e) {
  const all = [...document.querySelectorAll("#cards .card")];
  if (!all.length) return;
  let i = all.indexOf(document.activeElement);
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    if (i < 0) i = Math.max(0, all.findIndex((el) => el.classList.contains("here")));
    else i = Math.min(all.length - 1, Math.max(0, i + (e.key === "ArrowDown" ? 1 : -1)));
    all[i].focus();
  } else if (e.key === "Enter" && i >= 0) {
    e.preventDefault();
    openCard(all[i]._card);
  }
}

// -- ticked lists: hand-offs and routine approvals ------------------------ //

function ticked(group) {
  return [...document.querySelectorAll("#cards .card")]
    .filter((el) => el._card.list === group)
    .filter((el) => { const t = el.querySelector("cds-checkbox"); return t && t.checked; })
    .map((el) => el._card);
}

function shipBar() {
  const bar = document.getElementById("ship-bar");
  if (app.state.folder !== "handoffs" || !view.total) { bar.hidden = true; return; }
  bar.hidden = false;
  const passed = [...document.querySelectorAll("#cards .card")]
    .filter((el) => el._card && el._card.passed_on).length;
  clear(bar).append(h("span", { class: "muted" }, (passed ? `${passed} passed on. ` : "") +
    "Tick the hand-offs that shipped, then "),
    h("cds-button", { kind: "primary", size: "sm", onclick: ship }, "Mark as shipped"));
}

function ship() {
  const picked = ticked("handoffs");
  if (!picked.length) { toast("warning", "Tick at least one hand-off first."); return; }
  const today = new Date().toISOString().slice(0, 10);
  form(`Mark ${picked.length} hand-off${picked.length === 1 ? "" : "s"} as shipped`, (body) => {
    body.append(h("ul", { class: "small" }, picked.map((c) => h("li", {}, c.title))),
      field("text", "day", "The day they shipped (YYYY-MM-DD)", { value: today, required: true }));
  }, (v) => act("handoffs-shipped", null, {
    item: picked.map((c) => `${c.id}:${c.digest}`), day: v.day, who: v.who }));
}

function routineBar() {
  return h("div", { class: "routine-bar" },
    h("p", { class: "small muted" }, "Every item is ticked (a pinned one is not). Untick any " +
      "you want to answer on its own, then Approve all. Each is recorded on its own, as your own answer."),
    h("cds-button", { kind: "primary", size: "sm", onclick: approveAll }, "Approve all"));
}

function approveAll() {
  const picked = ticked("routine");
  if (!picked.length) { toast("warning", "Tick at least one item first."); return; }
  form(`Approve ${picked.length} routine item${picked.length === 1 ? "" : "s"}`, (body) => {
    body.append(h("ul", { class: "small" }, picked.map((c) =>
      h("li", {}, `${c.title}: ${c.choice || "the suggested choice"}`))));
  }, (v) => act("routine-approve", null, {
    item: picked.map((c) => `${c.id}:${c.digest}:${c.choice}`), who: v.who }));
}

// -- New question ---------------------------------------------------------- //

function newQuestion() {
  const pools = (view && view.pools) || [];
  form("New question", (body) => {
    body.append(
      h("p", { class: "small muted" }, "Ascender opens a finding from your question, or adds " +
        "it to one in progress with the same pool and cause label."),
      field("textarea", "question", "Your question", { required: true, rows: 3 }),
      field("select", "pool", "Pool", { options: [["", "the whole cluster"],
        ...pools.map((p) => [p, p])], value: app.state.pool || "" }),
      field("text", "goal", "Goal (optional)", { placeholder: "a goal's ID, such as errors" }),
      field("text", "cause_label", "Cause label (optional)", { placeholder: "kv-cache-misses" }));
  }, (v) => act("ask", null, { question: v.question || "", pool: v.pool || "",
    goal: v.goal || "", cause_label: v.cause_label || "", who: v.who }));
}

