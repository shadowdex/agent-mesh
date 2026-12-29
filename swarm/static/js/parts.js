// Small pieces the inspector and the tables are made of.

import { el } from "./dom.js";
import { glyph } from "./icons.js";

const orDash = (value) => (value === "" || value == null ? "–" : value);

export const dot = ([label, tone]) =>
  el("span", { class: "status " + tone }, el("i"), label);
export const note = (text) => el("p", { class: "muted" }, text);
export const section = (title, ...children) =>
  el("section", {}, el("h3", {}, title), ...children);
export const heading = (kicker, ...title) => [
  el("p", { class: "kicker" }, kicker),
  el("h2", {}, ...title),
];
export const pre = (text) => el("pre", { tabindex: 0 }, text);
export const block = (text, label) =>
  el("details", {}, el("summary", {}, label), pre(text));
export const list = (items) =>
  el("ul", { class: "plain" }, ...items.map((item) => el("li", {}, ...item)));

export function rows(pairs) {
  const cells = pairs.flatMap(([name, value]) => [
    el("dt", {}, name),
    el("dd", {}, orDash(value)),
  ]);
  return el("dl", {}, ...cells);
}

export const cells = (values, attributes = {}) =>
  el("tr", attributes, ...values.map((v) => el("td", {}, orDash(v))));

export function table(headings, body) {
  const head = headings.map((text) => el("th", { scope: "col" }, text));
  return el(
    "table",
    {},
    el("thead", {}, el("tr", {}, ...head)),
    el("tbody", {}, ...body),
  );
}

// A button that selects something. `data-id` keeps the focus on updates.
export function selector(name, entity, select, ...content) {
  const onclick = () => select(entity);
  const attributes = { type: "button", class: name, "data-id": entity.id };
  return el("button", { ...attributes, onclick }, ...content);
}

export function taskLink(id, select, title) {
  const text = title || el("span", { class: "mono" }, id);
  return selector("link-button", { type: "task", id }, select, text);
}
export const taskChip = (id, select) =>
  selector("chip mono", { type: "task", id }, select, id);

export function agentList(agents, select) {
  return list(
    agents.map(({ id, role, name, state }) => [
      glyph(role, 12),
      " ",
      selector("link-button", { type: "agent", id }, select, name),
      el("span", { class: "muted" }, " " + state),
    ]),
  );
}
