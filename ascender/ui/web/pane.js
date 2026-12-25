// The reading pane: one finding, or one inbox item, from top to bottom as
// the owner reads it. Every button previews its action first (app.act):
// nothing is done before Confirm.
import { h, clear, icon, svgHTML, getJSON, toast, cap, field, poolWords } from "/web/dom.js";
import { act, form, closePane, modalOpen, open as openCard, copy } from "/web/app.js";
import * as helper from "/web/helper.js";

let app = null;
let shown = null;      // {type, id, data}
let dirty = false;     // the owner typed into the pane since it was drawn

const STATE_TAG = { "waits-go": "blue", "waits-input": "purple", running: "teal",
  "test-cluster": "cyan", paused: "warm-gray", parked: "gray", "moving-on": "cool-gray",
  "needs-session": "magenta", stuck: "red", "waiting-data": "gray", done: "green" };
const STEP_ICON = { done: "checkmark--filled", now: "incomplete", todo: "circle-dash",
  maybe: "help", skipped: "close" };
const LEAD_ICON = { "ruled-out": "close", "ruled-in": "checkmark--filled", open: "circle-dash",
  blocked: "warning--filled" };
const NOT_WRITTEN = "Not written yet.";

export function init(a) {
  app = a;
  const pane = document.getElementById("pane");
  pane.addEventListener("input", () => { dirty = true; });
  empty();
}

export function empty() {
  shown = null;
  const pane = clear(document.getElementById("pane"));
  pane.appendChild(h("div", { class: "empty" }, icon("email", 32),
    h("h2", {}, "Pick a card"), h("p", { class: "muted" },
      "Its finding opens here: what was found, the evidence, what Ascender checked, and " +
      "what it asks of you. Use ↑ and ↓ in the list, and Enter to open.")));
}

export async function open(target) {
  const pane = document.getElementById("pane");
  if (!shown || shown.id !== target.id) {
    clear(pane).appendChild(h("cds-inline-loading", { status: "active" }, "Loading"));
  }
  let data;
  try {
    data = await getJSON(target.type === "finding"
      ? `/api/finding/${encodeURIComponent(target.id)}`
      : `/api/item/${encodeURIComponent(target.id)}`);
  } catch (err) {
    shown = { ...target, data: null };
    clear(pane).appendChild(h("div", { class: "empty" }, h("h2", {}, "Not found"),
      h("p", {}, err.message), h("cds-button", { kind: "tertiary", onclick: closePane }, "Back")));
    return;
  }
  shown = { ...target, data };
  dirty = false;
  draw();
  const f = data.finding;
  helper.about(target, target.type === "finding"
    ? [f && f.short_id, data.title].filter(Boolean).join(": ") : cap(data.title || ""));
}

export async function reload() {
  if (shown) await open({ type: shown.type, id: shown.id });
}

// The poll saw a change: draw the new version, unless the owner is typing
// in the pane or a modal is open; then say so instead.
export async function changed() {
  if (!shown) return;
  if (!dirty && !modalOpen()) { await reload(); return; }
  const pane = document.getElementById("pane");
  if (pane.querySelector(".changed-note")) return;
  const note = h("cds-inline-notification", { kind: "info", class: "changed-note",
    title: shown.type === "finding" ? "This finding changed" : "This changed",
    subtitle: "What you typed is kept until you choose.", "hide-close-button": true,
    "low-contrast": true },
    h("cds-button", { slot: "actions", kind: "ghost", size: "sm", onclick: reload },
      "Show the new version"));
  pane.prepend(note);
}

function draw() {
  const pane = clear(document.getElementById("pane"));
  pane.scrollTop = 0;
  const d = shown.data;
  if (shown.type === "finding") pane.append(...findingPane(d));
  else pane.append(...itemPane(d));
}

// -- pieces ---------------------------------------------------------------- //

function section(title, ...body) {
  return h("section", { class: "sec" }, h("h3", { class: "sec-head" }, title), ...body);
}

function kv(rows) {
  return h("table", { class: "kv" }, h("tbody", {}, rows.filter(Boolean).map(([k, v]) =>
    h("tr", {}, h("th", {}, k), h("td", {}, v || h("span", { class: "muted" }, NOT_WRITTEN))))));
}

function sevTag(s) {
  if (!s || s.words === "No goal") return "";
  return h("cds-tag", { type: s.red ? "red" : s.missed ? "warm-gray" : "gray" }, s.words);
}

function backButton() {
  return h("cds-button", { kind: "ghost", size: "sm", class: "back", onclick: closePane },
    icon("arrow--left", 16), "Back to the list");
}

function fold(title, body, n) {
  return h("cds-accordion-item", { title: n !== undefined ? `${title} (${n})` : title }, body);
}

// Markdown the server turned into escaped HTML (ascender.ui.md), else the
// plain text.
function mdOr(html, text) {
  return html ? h("div", { class: "md" }, svgHTML(html)) : h("pre", { class: "notes" }, text || "");
}

export function showText(title, text, html) {
  const m = h("cds-modal", { size: "lg" },
    h("cds-modal-header", {}, h("cds-modal-close-button"), h("cds-modal-label", {}, "Read only"),
      h("cds-modal-heading", {}, title)),
    h("cds-modal-body", {}, html
      ? [h("div", { class: "md" }, svgHTML(html)),
        h("cds-accordion", {}, fold("Show the raw text", h("pre", { class: "file" }, text)))]
      : h("pre", { class: "file" }, text)));
  m.addEventListener("cds-modal-closed", () => m.remove());
  document.body.appendChild(m);
  requestAnimationFrame(() => { m.open = true; });
}

async function openFile(cid, path) {
  try {
    const f = await getJSON(`/api/file/${encodeURIComponent(cid)}?p=${encodeURIComponent(path)}`);
    showText(f.path, f.text, f.html);
  } catch (err) { toast("error", "The file cannot be opened", err.message); }
}

function chips(cid, receipts) {
  if (!receipts.length) return h("p", { class: "muted small" },
    "No file is cited yet. The answer, the plan and the study files show here once written.");
  return h("div", { class: "chips" }, receipts.map((r) => h("button", {
    type: "button", class: `chip chip-${r.kind}`, title: r.path,
    onclick: () => openFile(cid, r.path) }, icon("document", 16), r.label)));
}

function checklist(rows, leads) {
  if (!rows.length) return h("p", { class: "muted small" },
    "No leads list yet. Ascender writes one with the first plan.");
  return h("div", {},
    leads && leads.summary ? h("p", { class: "small" }, leads.summary) : "",
    h("ul", { class: "check" }, rows.map((x) => h("li", { class: `lead ${x.state || ""}` },
      icon(LEAD_ICON[x.state] || "circle-dash", 16),
      h("div", {}, h("span", { class: "l-look" }, `${x.id}. ${x.look}`),
        h("span", { class: "l-state" }, ` — ${x.words}`),
        x.mark ? h("cds-tag", { size: "sm", type: x.mark === "pin" ? "blue" : "red" },
          x.mark === "pin" ? "pinned" : "vetoed") : "",
        x.why ? h("div", { class: "small muted" }, x.why) : "")))));
}

function whyAsks(doc) {
  if (!doc || !doc.head) return "";
  return h("div", { class: "why-asks small" }, h("strong", {}, "Why this asks you: "), doc.head,
    (doc.rows || []).length ? h("ol", {}, doc.rows.map((r) =>
      h("li", {}, `${r.label}: `, h("strong", {}, r.result), r.detail ? `: ${r.detail}` : ""))) : "",
    doc.tail ? h("p", {}, doc.tail) : "");
}

function guess(ref) {
  const g = (ref || {}).best_guess;
  if (!g) return "";
  return h("p", { class: "guess small" + (g.text ? "" : " muted") }, g.said);
}

function plainItem(p) {
  if (!p) return "";
  return h("div", { class: "plain" },
    p.ask ? h("p", { class: "ask" }, p.ask) : "",
    p.out_of_date ? h("p", { class: "stop" }, p.out_of_date) : "",
    changesOfItem(p),
    p.affects ? h("p", { class: "small muted" }, `What it affects: ${p.affects}`) : "",
    (p.choices || []).length ? h("ul", { class: "small choices" }, p.choices.map((c) =>
      h("li", {}, h("strong", {}, c.choice), c.plain ? `: ${c.plain}` : ""))) : "",
    leadsOfItem(p.leads),
    whyAsks(p.why_parts));
}

// What changed, for a finding a change paused (issue #184): the same list
// as the inbox item, and how many more came on later days.
function changesOfItem(p) {
  if (!(p.changes || []).length) return "";
  const more = p.changes_more;
  const days = (more && more.days) || [];
  return h("div", { class: "small" },
    h("p", {}, h("strong", {}, p.changes_day ? `What changed on ${p.changes_day}:` : "What changed:")),
    h("ul", {}, p.changes.map((x) => h("li", {}, x))),
    more && more.count ? h("p", { class: "muted" },
      `More changes since: ${more.count}, on ${days.join(", ")}. ` +
      (days.length === 1 ? `See changes/${days[0]}.json.` : "See changes/<day>.json for each day."))
      : "");
}

// What Ascender already checked, and its leads, for a question about a
// finding: the owner can pin or veto a lead in their note.
function leadsOfItem(l) {
  if (!l) return "";
  return h("div", { class: "small" },
    (l.checked || []).length ? [h("p", {}, h("strong", {}, "What Ascender already checked:")),
      h("ul", {}, l.checked.map((x) => h("li", {}, x)))] : "",
    (l.leads || []).length ? [h("p", {}, h("strong", {}, "Ascender's leads"),
      ` (${l.summary || ""}; you can pin a lead to the top or veto one: write `,
      h("code", {}, "pin lead N"), " or ", h("code", {}, "veto lead N"), " in your note):"),
    h("ol", { class: "leads" }, l.leads.map((x) => h("li", {}, x)))] : "");
}

// -- answering --------------------------------------------------------------- //

function answerGo(item, label, back) {
  form(label || "Your go", (body) => {
    body.append(h("p", {}, "One click, then Confirm: no code to type. The next step shows " +
      "the go card and the same command from a terminal."));
  }, (v) => act("answer", item.item_id, { digest: item.digest, choice: "go", who: v.who, back }),
  { nextWords: "Next: check it" });
}

function answerItem(item, label, back) {
  form(label || "Answer", (body) => {
    const group = h("cds-radio-button-group", { name: "choice", orientation: "vertical",
      "legend-text": "Your choice" });
    for (const c of item.choice_words || []) {
      group.appendChild(h("cds-radio-button", { value: c.choice,
        "label-text": `${c.choice}${c.plain ? " — " + c.plain : c.means ? " — " + c.means : ""}` }));
    }
    body.append(plainItem(item.plain), group);
    if (item.wants_value) body.append(field("text", "value", "Value, if your choice needs one",
      { hint: "a value, a pool, a day YYYY-MM-DD, or a results folder" }));
    body.append(field("textarea", "note", "Note (optional)", { rows: 2 }));
  }, (v) => {
    if (!v.choice) { toast("warning", "Pick a choice first."); return; }
    return act("answer", item.item_id, { digest: item.digest, choice: v.choice,
      value: v.value || "", note: v.note || "", who: v.who, back });
  });
}

function itemButtons(item, button, back) {
  if (!item || item.state !== "open") {
    return h("p", { class: "muted small" }, "This item is not open any more.");
  }
  if (item.is_go) {
    return h("cds-button", { kind: "primary", onclick: () => answerGo(item, (button || {}).label, back) },
      (button || {}).label || "Go");
  }
  if (!item.answerable) {
    return h("p", { class: "muted small" }, "This kind is answered with the command the " +
      "question names, in chat. Its full text is below.");
  }
  return h("cds-button", { kind: "primary",
    onclick: () => answerItem(item, (button || {}).label, back) }, (button || {}).label || "Answer");
}

const FINDING_FORMS = {
  "not-worth-it": ["reason", "Why it is not worth it"],
  "reopen-finding": ["reason", "Why reopen it"],
  "reject-fact": ["note", "Why you reject it"],
  "reject-work-item": ["note", "Why you reject it"],
  "change-plan": ["note", "What to change in the plan"],
};

function findingButton(b, cid, digest) {
  if (b.do === "do-now") {
    return h("cds-button", { kind: "tertiary", size: "sm",
      onclick: () => act("do-now", cid, { digest, what: b.step || "" }) }, b.label);
  }
  const spec = FINDING_FORMS[b.do];
  if (!spec) return "";
  return h("cds-button", { kind: b.do === "not-worth-it" || b.do.startsWith("reject")
    ? "danger--tertiary" : "tertiary", size: "sm",
  onclick: () => form(b.label, (body) => {
    body.append(h("p", { class: "small" }, b.why),
      b.command ? h("p", { class: "small muted" }, `In chat: ${b.command}`) : "",
      field("textarea", spec[0], spec[1], { required: true, rows: 3 }));
  }, (v) => act(b.do, cid, { digest, [spec[0]]: v[spec[0]] || "", who: v.who })) }, b.label);
}

// -- one finding ------------------------------------------------------------- //

function waitsOf(f) { return f.steps.flatMap((s) => s.waits); }

function nextStep(d) {
  const f = d.finding;
  const byItem = Object.fromEntries((f.buttons || []).filter((b) => b.item_id)
    .map((b) => [b.item_id, b]));
  const asks = waitsOf(f).sort((a, b) => (a.need === "go" ? 0 : 1) - (b.need === "go" ? 0 : 1))
    .map((w) => {
      const item = d.items[w.item_id];
      const b = byItem[w.item_id];
      return h("div", { class: "wait" + (w.need === "go" ? " go" : "") },
        h("p", { class: "you" }, h("strong", {}, w.need === "go" ? "Your go: " : "Your input: "),
          cap(w.what)),
        plainItem(w.plain), guess(w), whyAsks((w.best_guess || {}).why_parts),
        b ? h("p", { class: "small muted" }, b.why) : "",
        itemButtons(item, b, "finding"));
    });
  const en = f.ended;
  const others = (f.buttons || []).filter((b) => !b.item_id)
    .map((b) => findingButton(b, d.case_id, d.digest));
  return section("Your next step",
    ...asks,
    ...(f.answered || []).map((w) => h("p", { class: "small" },
      `Your answer is in on ${w.what}: Ascender acts on it on the next run.`)),
    en ? h("p", {}, h("strong", {}, "Ended: "), `${en.text}${en.at ? ", " + String(en.at).slice(0, 10) : ""}.`,
      en.left_for_you ? h("span", { class: "you" }, ` Left for you: ${en.left_for_you}.`) : "") : "",
    ...(f.requested || []).map((r) => h("p", { class: "small" },
      `Asked for the next run: ${r.step} (asked ${String(r.asked_at || "").slice(0, 16).replace("T", " ")})`)),
    h("p", {}, h("strong", {}, "Next: "), f.next),
    h("p", { class: "small muted" }, h("strong", {}, "Now: "), f.state_text),
    others.length ? h("div", { class: "buttons" }, others) : "");
}

function summary(d) {
  const p = d.finding.plain || {};
  const w = d.words || {};
  const newer = p.why || p.todo || p.sure;
  const rows = newer
    ? [["What happened", p.short], ["Why", p.why], ["What to do", p.todo], ["How sure", p.sure]]
    : [["In short", p.short || h("span", { class: "muted" }, w.no_short || "")]];
  if (p.affects) rows.push(["What it affects", p.affects]);
  if (!newer) rows.push(["Why, what to do", h("span", { class: "muted" }, w.no_lead_lines || "")]);
  return section("Summary", kv(rows));
}

function resolution(d) {
  const f = d.finding;
  const parts = [];
  for (const w of waitsOf(f)) {
    if (w.card) parts.push(goCardEl(w.card));
  }
  parts.push(answer(d));
  if (f.write_up) parts.push(h("p", { class: "small" }, "The work item: a hand-off write-up " +
    "for the operators (Evidence receipts: Write-up). Ascender never changes the cluster; " +
    "filing an issue stays your step."));
  if (f.ended) parts.push(h("p", {}, cap(f.ended.text || "")));
  if (!parts.filter(Boolean).length) parts.push(h("p", { class: "muted small" },
    "No answer yet. The verdict and the work item show here once Ascender has them."));
  return section("Recommended resolution", ...parts);
}

function goCardEl(card) {
  const cost = card.cost || {};
  return h("div", { class: "go-card" }, h("h4", {}, `Your go: ${card.ask}`),
    kv([["What was found", card.found], ["Worth", card.worth],
      (card.plan_plain || []).length ? ["The plan", h("ul", {}, card.plan_plain.map((x) => h("li", {}, x)))] :
        (card.plan || []).length ? ["The plan", h("ul", {}, card.plan.map((x) => h("li", {}, x)))] : null,
      ["Cost", cost.text || "not known"], card.limit ? ["Cost limit", card.limit] : null,
      card.cost_history ? ["Past runs", card.cost_history] : null,
      ["Why it needs you", card.needs_you],
      ["Ascender recommends", (card.recommendation || {}).said]]),
    whyAsks(card.why_parts));
}

function charts(d) {
  const rows = (d.evidence || []);
  if (!rows.length) return h("p", { class: "muted small" }, "No chart for this finding's flags.");
  return h("div", { class: "charts" }, rows.map((r) => h("figure", {},
    h("figcaption", { class: "small" }, `${r.label}${r.day ? " · " + r.day : ""}`),
    r.record && r.record.svg ? svgHTML(r.record.svg) : h("p", { class: "muted small" }, r.why))));
}

function path(f) {
  return h("table", { class: "path" }, h("tbody", {}, f.steps.map((s) => h("tr", { class: s.state },
    h("td", {}, icon(STEP_ICON[s.state] || "circle-dash", 16, s.state)),
    h("td", { class: "lbl" }, s.label), h("td", {}, s.text), h("td", { class: "muted" }, s.by || "")))));
}

function events(evs) {
  return h("ol", { class: "events small" }, [...evs].reverse().slice(0, 60).map((e) =>
    h("li", {}, h("span", { class: "muted" }, String(e.at || "").slice(0, 16).replace("T", " ")),
      ` ${e.kind} · ${e.who || ""} (${e.source || ""})`)));
}

function quickPrompts(d) {
  const f = d.finding;
  const out = ["What is this card asking me?"];
  const openLead = (d.checklist || []).find((x) => x.state === "open");
  if (openLead) out.push(`Why lead ${openLead.id}: ${openLead.look}?`);
  if (waitsOf(f).length) out.push("What happens if I say no?");
  else out.push("Compare with the day before");
  return out.slice(0, 3);
}

function findingPane(d) {
  const f = d.finding;
  if (!f) return [backButton(), h("h1", {}, d.title), h("p", {}, "This finding is not on the map.")];
  const p = f.plain || {};
  const days = ((f.found || {}).days || []).slice().sort();
  const goButtons = (f.buttons || []).filter((b) => b.do === "go" || b.do === "answer").slice(0, 2)
    .map((b) => itemButtons(d.items[b.item_id], b, "finding"));
  const head = h("header", { class: "p-head" },
    h("div", { class: "p-title" },
      h("h1", {}, d.title),
      p.title && p.title !== f.title ? h("p", { class: "muted small" }, f.title) : "",
      h("div", { class: "p-tags" }, sevTag(d.severity),
        h("cds-tag", { type: STATE_TAG[f.state] || "gray" }, f.state.replace("-", " ")),
        h("span", { class: "muted small" }, [f.short_id, poolWords(f.pool_id),
          days.length ? `first seen ${days[0]}` : ""].filter(Boolean).join(" · ")))),
    h("div", { class: "p-actions" }, goButtons));
  const idLine = h("div", { class: "full-id small" }, h("span", { class: "muted" }, "Full ID "),
    h("code", {}, f.case_id),
    h("cds-button", { kind: "ghost", size: "sm", onclick: () => copy(f.case_id) }, "Copy"));
  const ruled = p.ruled_out || [], unknown = p.not_known || [];
  const notes = d.notes;
  const acc = h("cds-accordion", {},
    fold("Evidence charts", charts(d), (d.evidence || []).length),
    ruled.length ? fold("What was ruled out", h("ul", {}, ruled.map((x) => h("li", {}, x))), ruled.length) : "",
    unknown.length ? fold("What is not known", h("ul", {}, unknown.map((x) => h("li", {}, x))), unknown.length) : "",
    f.answer ? fold("The full answer", h("div", {}, h("p", {}, f.answer.text || ""),
      f.answer.problem ? h("p", { class: "stop" }, f.answer.problem) : "")) : "",
    fold("What was found", h("p", {}, (f.found || {}).text || "nothing recorded")),
    fold("What it means (Ascender's notes)", notes
      ? h("div", {}, h("p", { class: "muted small" }, `notes by Ascender, ${notes.date || ""}`),
        h("pre", { class: "notes" }, notes.details || ""),
        notes.cut ? h("p", { class: "muted small" }, notes.cut) : "")
      : h("p", { class: "muted" }, "Not written yet (Ascender writes it in its scheduled run).")),
    fold("Worth", h("p", {}, f.worth || "not known yet")),
    d.leads && (d.leads.history || []).length ? fold("How the leads changed", h("ol", { class: "small" },
      d.leads.history.map((x) => h("li", {}, `${String(x.at || "").slice(0, 10)}, ${x.who}: ${x.what}`,
        (x.lines || []).length ? h("ul", {}, x.lines.map((l) => h("li", {}, l))) : "")))) : "",
    f.goal ? fold("Goal", h("p", {}, h("strong", {}, f.goal.goal_id || ""),
      f.goal.priority !== null && f.goal.priority !== undefined ? ` (priority ${f.goal.priority})` : "",
      f.goal.target ? `, target ${f.goal.target}` : "")) : "",
    fold("Path to an answer", path(f)),
    fold("Events", events(d.events || []), (d.events || []).length));
  return [
    backButton(), head, idLine,
    summary(d),
    section("Evidence receipts", chips(d.case_id, d.receipts || [])),
    section("Investigation checklist", checklist(d.checklist || [], d.leads)),
    resolution(d),
    nextStep(d),
    acc,
    ask(d),
  ];
}

// The helper's thread for this finding, with its tools (New chat) at the
// right of the heading.
function ask(d) {
  const el = helper.thread(d.case_id, quickPrompts(d));
  return h("section", { class: "sec" }, h("div", { class: "sec-bar" },
    h("h3", { class: "sec-head" }, "Ask about this finding"), helper.tools(el)), el);
}

// The study's answer (the final one, a draft, or a set-aside round's).
function answer(d) {
  const a = d.answer;
  if (!a || !(a.text || a.problem)) return "";
  return h("div", { class: "answer-block" }, h("h3", { class: "small" }, a.label),
    a.head || a.file ? h("p", { class: "muted small" }, a.head || "", a.file ? " " : "",
      a.file ? h("cds-button", { kind: "ghost", size: "sm",
        onclick: () => openFile(d.case_id, a.file) }, "The answer file") : "") : "",
    a.text ? h("p", { class: "answer" }, a.text) : "",
    a.problem ? h("cds-inline-notification", { kind: "warning", "low-contrast": true,
      "hide-close-button": true, title: a.problem }) : "");
}

// -- one item ------------------------------------------------------------- //

function itemPane(d) {
  const it = d.item;
  const ref = d.ref || {};
  const back = (ref.list && ref.state === "open") ? ref.list : "inbox";
  const f = d.finding;
  const head = h("header", { class: "p-head" },
    h("div", { class: "p-title" },
      h("h1", {}, cap(d.title)),
      h("div", { class: "p-tags" },
        h("cds-tag", { type: it.is_go ? "blue" : "purple" }, it.is_go ? "Go" : "Question"),
        sevTag(d.severity),
        h("span", { class: "muted small" }, [it.kind, poolWords(it.pool_id), it.day].filter(Boolean).join(" · ")))),
    h("div", { class: "p-actions" }, itemButtons(it, null, back)));
  const out = [backButton(), head,
    section("What is asked", plainItem(ref.plain || it.plain), guess(ref),
      whyAsks((ref.best_guess || {}).why_parts), ref.card ? goCardEl(ref.card) : "",
      ref.affects ? h("p", { class: "small muted" }, `How it affects findings: ${ref.affects}`) : "")];
  if (d.batch_facts) {
    out.push(section("Waits with others",
      h("p", { class: "small" }, `${d.batch_what}: they wait together; answer each on its own.`),
      h("ul", { class: "small" }, d.batch_facts.map((w) => h("li", {}, w.fact || w.item_id,
        w.item_id === it.item_id ? h("span", { class: "muted" }, " (this one)")
          : h("cds-button", { kind: "ghost", size: "sm",
            onclick: () => openCard({ type: "item", id: w.item_id }) }, "Open it"))))));
  }
  if (f) {
    out.push(section("Its finding",
      h("p", {}, h("strong", {}, d.finding_title), ` · ${f.short_id || f.case_id} · ${poolWords(f.pool_id)}`),
      h("p", { class: "small" }, ((f.plain || {}).short) || (f.found || {}).text || ""),
      h("cds-button", { kind: "tertiary", size: "sm",
        onclick: () => openCard({ type: "finding", id: f.case_id }) }, "Open the finding")));
  }
  if (it.state !== "open" && (it.answer || it.handled)) {
    out.push(section("What came of it",
      it.answer ? h("pre", { class: "notes" }, it.answer) : "",
      it.handled ? h("p", { class: "small" }, `Handled ${String(it.handled.at || "").slice(0, 10)}` +
        `${it.handled.by ? " by " + it.handled.by : ""}: ${it.handled.result || ""}`) : ""));
  }
  out.push(h("cds-accordion", {}, fold("The full text", mdOr(it.words_html, it.words))));
  return out;
}

