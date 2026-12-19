// The inbox's column borders, dragged to resize: the left one sets the
// folder rail's width, the right one the card list's; the reading pane
// takes the rest. The widths are kept in this browser only (localStorage).
// A double-click puts a border back; ← and → move a focused one. Narrow
// windows stack the columns, and the borders are hidden there (app.css).
import { h } from "/web/dom.js";

const KEY = "ascender.columns";
const STEP = 16;
const RAIL = { min: 160, max: 400 };
const LIST_MIN = 320;
const PANE_MIN = 360;

let grid = null;
let widths = {};          // {rail, list}: px, only those the owner set

export function init() {
  grid = document.getElementById("inbox-view");
  const list = document.getElementById("list");
  try { widths = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (_) { widths = {}; }
  list.append(handle("rail", "Resize the folders", "left"),
    handle("list", "Resize the card list", "right"));
  apply();
  window.addEventListener("resize", () => apply());
}

// The inbox is shown again: put the kept widths on it.
export function fit() { if (grid) apply(); }

function handle(which, words, side) {
  const el = h("div", { class: `split split-${side}`, role: "separator", tabindex: "0",
    "aria-orientation": "vertical", "aria-label": words, title: `${words} (double-click to reset)` });
  el.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    el.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing");
    const move = (ev) => { set(which, which === "rail" ? ev.clientX - left() : ev.clientX - edge()); };
    const up = () => {
      el.removeEventListener("pointermove", move);
      el.removeEventListener("pointerup", up);
      el.removeEventListener("pointercancel", up);
      document.body.classList.remove("resizing");
      save();
    };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", up);
  });
  el.addEventListener("dblclick", () => { delete widths[which]; apply(); save(); });
  el.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    e.stopPropagation();
    set(which, now(which) + (e.key === "ArrowLeft" ? -STEP : STEP));
    save();
  });
  return el;
}

// The grid's left edge, and the list's left edge (the rail's right one).
function left() { return grid.getBoundingClientRect().left; }
function edge() { return document.getElementById("list").getBoundingClientRect().left; }

function now(which) {
  const el = document.getElementById(which === "rail" ? "folders" : "list");
  return el.getBoundingClientRect().width;
}

function set(which, px) {
  widths[which] = Math.round(px);
  apply();
}

// Keep each width inside its limits, the pane's room included, and write
// them on the grid (app.css reads --rail and --list-col).
function apply() {
  const room = grid.getBoundingClientRect().width;
  if (!room) return;          // hidden (the Configuration view): nothing to measure
  if (widths.rail !== undefined) {
    widths.rail = clamp(widths.rail, RAIL.min, Math.min(RAIL.max, room - LIST_MIN - PANE_MIN));
    grid.style.setProperty("--rail", `${widths.rail}px`);
  } else grid.style.removeProperty("--rail");
  if (widths.list !== undefined) {
    const rail = widths.rail !== undefined ? widths.rail : now("rail");
    widths.list = clamp(widths.list, LIST_MIN, room - rail - PANE_MIN);
    grid.style.setProperty("--list-col", `${widths.list}px`);
  } else grid.style.removeProperty("--list-col");
}

function clamp(v, lo, hi) { return Math.max(lo, Math.min(Math.max(lo, hi), v)); }

function save() {
  try { localStorage.setItem(KEY, JSON.stringify(widths)); } catch (_) { /* fine */ }
}
