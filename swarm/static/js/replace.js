// Replaces content only when it changed, so scrolling, focus and open sections
// survive the updates that arrive every second.

import { el } from "./dom.js";

const shown = new WeakMap(); // container -> the HTML it was last given

const identity = (node) => node.dataset.id ?? node.textContent;
const controls = (container) => [
  ...container.querySelectorAll("button, summary"),
];

// Which control has the focus: its identity, and its rank among namesakes.
function focusedIn(container) {
  const node = document.activeElement;
  if (!container.contains(node) || node === container) return null;
  const id = identity(node);
  const same = controls(container).filter((c) => identity(c) === id);
  return { id, rank: same.indexOf(node) };
}

function restoreFocus(container, focused) {
  if (!focused) return;
  const { id, rank } = focused;
  const same = controls(container).filter((c) => identity(c) === id);
  (same[rank] ?? same[0])?.focus({ preventScroll: true });
}

function keepOpen(container, next) {
  const summaries = container.querySelectorAll("details[open] > summary");
  const open = new Set([...summaries].map((node) => node.textContent));
  for (const summary of next.querySelectorAll("details > summary"))
    if (open.has(summary.textContent)) summary.parentElement.open = true;
}

export function replace(container, content) {
  const next = el("div", {}, ...[content].flat());
  const html = next.innerHTML;
  if (shown.get(container) === html) return;
  shown.set(container, html);
  keepOpen(container, next);
  const focused = focusedIn(container);
  const top = container.scrollTop;
  container.replaceChildren(...next.childNodes);
  container.scrollTop = top;
  restoreFocus(container, focused);
}
