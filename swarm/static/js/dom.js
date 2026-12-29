// Element helpers. Text always goes through textContent: task data is
// untrusted.

const SVG = "http://www.w3.org/2000/svg";

export const $ = (id) => document.getElementById(id);

export function el(tag, attributes = {}, ...children) {
  return fill(document.createElement(tag), attributes, children);
}
export function svg(tag, attributes = {}, ...children) {
  return fill(document.createElementNS(SVG, tag), attributes, children);
}

function fill(element, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value !== false && value != null)
      element.setAttribute(name, value === true ? "" : value);
  }
  const shown = children.filter((child) => child != null && child !== false);
  element.append(...shown);
  return element;
}

export function setAttributes(element, attributes) {
  for (const [name, value] of Object.entries(attributes))
    element.setAttribute(name, value);
}

export const classes = (...names) => names.filter(Boolean).join(" ");

// Fades an element out before removing it.
export function leave(element, milliseconds) {
  element.classList.add("leaving");
  setTimeout(() => element.remove(), milliseconds);
}

export function motionReduced() {
  return (
    document.documentElement.dataset.motion === "reduced" ||
    matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}
