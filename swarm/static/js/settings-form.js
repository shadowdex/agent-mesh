// What the settings pages share: fields, connection tests and saving.
// `context` is { config, onSaved }; config is replaced after each save.

import { call } from "./api.js";
import { el } from "./dom.js";

const spaced = (text) => text.replaceAll("_", " ");

export const option = (value, chosen, label = spaced(value)) =>
  el("option", { value, selected: value === chosen }, label);
export const choose = (name, values, chosen) =>
  el("select", { name }, ...values.map((value) => option(value, chosen)));
export const field = (label, control) =>
  el("label", { class: "field" }, el("span", {}, label), control);
export const button = (label, onclick, attributes = {}) =>
  el(
    "button",
    { type: "button", class: "button", onclick, ...attributes },
    label,
  );

export function number(name, value, attributes = {}) {
  const limits = { step: "any", min: 0, required: true, ...attributes };
  return el("input", { type: "number", name, value, ...limits });
}

export function tick(label, attributes) {
  const box = el("input", { type: "checkbox", ...attributes });
  return el("label", { class: "tick" }, box, label);
}

export const results = () => el("ul", { class: "checks", role: "status" });

export function show(list, checks) {
  const items = checks.map(({ service, status, detail }) =>
    el("li", { class: status }, `${service}: ${detail}`),
  );
  list.replaceChildren(...items);
}

// Tries one connection. `probe` says which, when the button is pressed.
export function testButton(list, probe, label = "Test connection") {
  const say = (status, detail) =>
    show(list, [{ status, service: "Test", detail }]);
  const test = button(label, async () => {
    test.disabled = true;
    say("warn", "running…");
    try {
      show(list, (await call("/api/config/test", probe())).checks);
    } catch (error) {
      say("fail", error.message);
    }
    test.disabled = false;
  });
  return test;
}

// A form with one Save button. `changes` reads what to send; `rebuild`, if
// given, makes the page again from the saved configuration.
export function settingsForm(context, body, { changes, done, rebuild }) {
  const outcome = el("p", { role: "status", class: "outcome" });
  const locked = {
    class: "button primary",
    disabled: !context.config.editable,
  };
  const save = el("button", locked, "Save");
  const actions = { class: "actions" };
  const spacer = el("span", { class: "spacer" });
  const bar = el("div", actions, spacer, save);
  const form = el("form", {}, ...body, outcome, bar);
  let saving = false;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving) return;
    saving = true; // not disabled: that would drop the keyboard focus
    outcome.textContent = "Saving…";
    try {
      const { version } = context.config;
      const asked = { version, ...changes(form) };
      context.config = await call("/api/config", asked);
      context.onSaved();
      finish(form, done, rebuild);
    } catch (error) {
      outcome.textContent = error.message;
    }
    saving = false;
  });
  return form;
}

function finish(form, done, rebuild) {
  const current = rebuild ? rebuild() : form;
  if (rebuild) {
    const focused = form.contains(document.activeElement);
    form.replaceWith(current);
    if (focused) current.querySelector(".primary").focus();
  }
  current.querySelector(".outcome").textContent = done;
}
