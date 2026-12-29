// Mouse and touch on a view: click selects, dragging moves, the wheel zooms.

const THRESHOLD = 4; // pixels before a press becomes a drag
const DOUBLE_MS = 400; // the longest pause inside a double click

export const keyAt = (event) =>
  event.target.closest?.("[data-key]")?.dataset.key ?? null;

// `begin` returns what `drag` gets back with the distance moved so far.
export function gestures(root, { select, hover, focus, begin, drag, zoom }) {
  const twice = doubleClick(focus);
  dragging(root, { select: twice.select(select), begin, drag, twice });
  root.addEventListener("pointerover", (event) => {
    if (!root.classList.contains("dragging")) hover(keyAt(event));
  });
  root.addEventListener("pointerleave", () => hover(null));
  root.addEventListener("wheel", wheel(root, zoom), { passive: false });
}

function wheel(root, zoom) {
  return (event) => {
    event.preventDefault();
    const box = root.getBoundingClientRect();
    const factor = Math.exp(-event.deltaY * 0.0015);
    zoom(factor, event.clientX - box.left, event.clientY - box.top);
  };
}

// The first click may open the inspector and move everything, so the second
// one counts for what the first one hit, wherever it lands.
function doubleClick(focus) {
  let last = null;
  let repeated = false;
  const isRepeat = ({ button, clientX, clientY, timeStamp }) =>
    last?.key &&
    button === 0 &&
    timeStamp - last.at < DOUBLE_MS &&
    Math.hypot(clientX - last.x, clientY - last.y) < THRESHOLD;
  const press = (event) => {
    repeated = Boolean(isRepeat(event));
    if (repeated) focus(last.key);
    if (repeated) last = null;
  };
  // Whatever moved under the pointer must not be pressed by it. A keyboard
  // "click" has no detail.
  const click = (event) => {
    if (!repeated || !event.detail) return;
    event.preventDefault();
    event.stopPropagation();
  };
  document.addEventListener("pointerdown", press, { capture: true });
  document.addEventListener("click", click, { capture: true });
  const select = (then) => (key, event) => {
    last = { key, x: event.clientX, y: event.clientY, at: event.timeStamp };
    then(key);
  };
  return { select, isSecond: () => repeated };
}

function dragging(root, { select, begin, drag, twice }) {
  let press = null;
  const start = (event) => {
    if (twice.isSecond()) return;
    const { clientX: x, clientY: y } = event;
    press = { x, y, key: keyAt(event), from: begin(event), moved: false };
  };
  const move = (event) => {
    if (!press) return;
    const dx = event.clientX - press.x;
    const dy = event.clientY - press.y;
    if (!press.moved && Math.hypot(dx, dy) < THRESHOLD) return;
    if (!press.moved) {
      press.moved = true;
      root.setPointerCapture(event.pointerId);
      root.classList.add("dragging");
    }
    drag(press.from, dx, dy);
  };
  const release = (event) => {
    const clicked = event.type === "pointerup" && event.button === 0;
    if (press && !press.moved && clicked) select(press.key, event);
    press = null;
    root.classList.remove("dragging");
  };
  root.addEventListener("pointerdown", start);
  root.addEventListener("pointermove", move);
  root.addEventListener("pointerup", release);
  root.addEventListener("pointercancel", release);
  // The right button drags too; its menu would swallow the release.
  root.addEventListener("contextmenu", (event) => event.preventDefault());
}
