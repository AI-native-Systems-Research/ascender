// Small helpers shared by the window's modules: building elements (text
// only: every value from the server is set as text, never as HTML), the
// server's JSON, icons, toasts and the "who" name.
import { ICONS } from "/web/vendor/icons.js";

let TOKEN = "";

export function setToken(t) { TOKEN = t; }

// h("div", {class: "x", onclick: fn}, "text", child, [more]) -> element.
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "prop") Object.assign(el, v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  add(el, kids);
  return el;
}

function add(el, kids) {
  for (const k of kids) {
    if (k === null || k === undefined || k === false || k === "") continue;
    if (Array.isArray(k)) add(el, k);
    else if (k instanceof Node) el.appendChild(k);
    else el.appendChild(document.createTextNode(String(k)));
  }
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

// A chart the server drew (ascender/ui/charts.py: every value escaped there).
export function svgHTML(html) {
  const t = document.createElement("template");
  t.innerHTML = String(html || "");
  return t.content;
}

// A Carbon icon from the vendored set, 16 or 20 px, coloured by the text.
export function icon(name, size = 16, label = "") {
  const NS = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 32 32");
  s.setAttribute("width", String(size));
  s.setAttribute("height", String(size));
  s.setAttribute("fill", "currentColor");
  s.setAttribute("class", "icon");
  if (label) { s.setAttribute("role", "img"); s.setAttribute("aria-label", label); }
  else s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name] || "";
  return s;
}

export class ApiError extends Error {
  constructor(status, body) {
    super((body && body.error) || `the server answered ${status}`);
    this.status = status;
    this.kind = (body && body.kind) || "error";
  }
}

export async function getJSON(path) {
  const r = await fetch(path, { credentials: "same-origin", cache: "no-store" });
  let body = null;
  try { body = await r.json(); } catch (_) { body = null; }
  if (!r.ok) throw new ApiError(r.status, body);
  return body;
}

export async function postJSON(path, body) {
  const r = await fetch(path, {
    method: "POST", credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-Ascender-Token": TOKEN },
    body: JSON.stringify(body || {}),
  });
  let out = null;
  try { out = await r.json(); } catch (_) { out = null; }
  if (!r.ok) throw new ApiError(r.status, out);
  return out;
}

// A Carbon toast in the bottom left, gone after a while.
export function toast(kind, title, subtitle = "") {
  const box = document.getElementById("toasts");
  const t = h("cds-toast-notification", {
    kind, title, subtitle, timeout: kind === "error" ? 0 : 8000, "low-contrast": true,
  });
  box.appendChild(t);
  t.addEventListener("cds-notification-closed", () => t.remove());
  return t;
}

// The "who" name, kept in this browser only (as the old pages did).
const WHO = "ascender.who";
export function who() { try { return localStorage.getItem(WHO) || ""; } catch (_) { return ""; } }
export function setWho(v) { try { localStorage.setItem(WHO, v); } catch (_) { /* private mode */ } }

export function cap(s) { s = String(s || ""); return s.slice(0, 1).toUpperCase() + s.slice(1); }

export function ago(days) {
  if (days === null || days === undefined) return "";
  if (days <= 0) return "today";
  if (days === 1) return "1 day ago";
  return `${days} days ago`;
}

// The pool a finding or item is about, in words: Ascender keeps "_cluster"
// (ledger.CLUSTER) for what is about the whole cluster, not one pool.
export const CLUSTER = "_cluster";
export function poolWords(p) { return p === CLUSTER ? "Whole cluster" : p || ""; }

// A labelled field for the forms: Carbon inputs, read through .value.
export function field(kind, name, label, opts = {}) {
  if (kind === "textarea") {
    return h("cds-textarea", { name, label, rows: opts.rows || 3, required: opts.required,
      placeholder: opts.placeholder || "", "helper-text": opts.hint || "",
      value: opts.value || "" });
  }
  if (kind === "select") {
    const s = h("cds-select", { name, "label-text": label, "helper-text": opts.hint || "" });
    for (const [v, words] of opts.options || []) {
      s.appendChild(h("cds-select-item", { value: v, selected: v === opts.value }, words));
    }
    if (opts.value !== undefined) s.value = opts.value;
    return s;
  }
  return h("cds-text-input", { name, label, required: opts.required, value: opts.value || "",
    placeholder: opts.placeholder || "", "helper-text": opts.hint || "",
    type: opts.type || "text" });
}

// The fields' values: {name: value} (text inputs, text areas, selects,
// radio groups and checkboxes with a name).
export function values(root) {
  const out = {};
  for (const el of root.querySelectorAll("[name]")) {
    const n = el.getAttribute("name");
    const tag = el.tagName.toLowerCase();
    if (tag === "cds-checkbox") { if (el.checked) out[n] = el.value || "on"; continue; }
    if (tag === "cds-radio-button") continue;
    if (tag === "cds-radio-button-group") { if (el.value) out[n] = el.value; continue; }
    const v = el.value;
    if (v !== undefined && v !== null && String(v).trim() !== "") out[n] = String(v).trim();
  }
  return out;
}
