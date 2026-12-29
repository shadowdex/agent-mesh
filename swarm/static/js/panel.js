// The bottom panel: activity or a task's log. It can be hidden and resized.

import { $ } from "./dom.js";
import { note, pre } from "./parts.js";
import { load, save } from "./preferences.js";
import { replace } from "./replace.js";
import { activity } from "./tables.js";

let shown = "events";

function log(detail) {
  if (!detail) return note("Select a task to read its log.");
  const title = note(`Check output of ${detail.id}`);
  const { artifacts, result } = detail;
  if (!artifacts.length) return [title, pre(result || "No output yet.")];
  return [title, ...artifacts.map((a) => pre(`# ${a.name}\n${a.text}`))];
}

export function renderPanel(state, detail, select) {
  const filter = $("event-search").value.trim().toLowerCase();
  const content =
    shown === "events" ? activity(state, filter, select) : log(detail);
  replace($("panel-body"), content);
}

function setUpTabs(onChange) {
  const buttons = document.querySelectorAll("[data-panel]");
  for (const button of buttons)
    button.addEventListener("click", () => {
      shown = button.dataset.panel;
      for (const other of buttons)
        other.setAttribute("aria-pressed", other === button);
      onChange();
    });
}

function setUpCollapse() {
  $("collapse").addEventListener("click", () => {
    const collapsed = $("panel").classList.toggle("collapsed");
    $("collapse").textContent = collapsed ? "Show" : "Hide";
    $("collapse").setAttribute("aria-expanded", !collapsed);
  });
}

function resize(height) {
  if ($("panel").classList.contains("collapsed")) return;
  const size = Math.round(Math.min(innerHeight * 0.6, Math.max(100, height)));
  $("panel").style.setProperty("--panel", size + "px");
  save("panel", size);
}

function setUpResize() {
  const handle = $("resize");
  resize(Number(load("panel", Math.min(230, innerHeight * 0.25))));
  let start = null; // where the drag began, and how tall the panel was
  handle.addEventListener("pointerdown", (event) => {
    start = { y: event.clientY, height: $("panel").offsetHeight };
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener("pointermove", (event) => {
    if (start) resize(start.height + start.y - event.clientY);
  });
  // Follows every way a drag can end.
  handle.addEventListener("lostpointercapture", () => (start = null));
  handle.addEventListener("keydown", (event) => {
    const step = { ArrowUp: 30, ArrowDown: -30 }[event.key];
    if (!step) return;
    event.preventDefault();
    resize($("panel").offsetHeight + step);
  });
}

export function setUpPanel(onChange) {
  setUpTabs(onChange);
  setUpCollapse();
  setUpResize();
}
