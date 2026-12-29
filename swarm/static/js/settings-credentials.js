// Settings: secrets. They are written to .env and never shown again.

import { call } from "./api.js";
import { el } from "./dom.js";
import { button, results, show, testButton } from "./settings-form.js";

const ABOUT =
  "Stored in .env on this machine. Values are written, never shown again. A " +
  "subscription login (claude, codex, grok) is done in a terminal instead.";

function describe({ set, shell }) {
  if (shell) return "from your shell; change it there";
  return set ? "set" : "not set";
}
const hint = ({ set }) => (set ? "set — type to replace" : "not set");

// Saves a value and returns the variable's new state.
async function write(context, name, value) {
  const body = { name, value };
  context.config = await call("/api/config/secret", body);
  context.onSaved();
  return context.config.secrets.find((secret) => secret.name === name);
}

function secretRow(context, secret) {
  const { name } = secret;
  const disabled = secret.shell || !context.config.editable;
  const list = results();
  const state = el("span", { class: "muted" }, describe(secret));
  const input = el("input", {
    type: "password",
    autocomplete: "new-password",
    spellcheck: "false",
    "aria-label": name,
    placeholder: hint(secret),
    disabled,
  });
  const change = async (value) => {
    try {
      const saved = await write(context, name, value);
      input.value = "";
      input.placeholder = hint(saved);
      state.textContent = describe(saved);
      const detail = saved.set ? "saved" : "removed";
      show(list, [{ status: "ok", service: name, detail }]);
    } catch (error) {
      show(list, [{ status: "fail", service: name, detail: error.message }]);
    }
  };
  const save = () => input.value && change(input.value);
  return el(
    "fieldset",
    { class: "secret" },
    el("legend", { class: "mono" }, name),
    input,
    button("Save", save, { disabled }),
    button("Clear", () => change(""), { disabled }),
    testButton(list, () => ({ secret: name }), "Test"),
    state,
    list,
  );
}

export function credentialsPage(context) {
  const { secrets } = context.config;
  const rows = secrets.map((secret) => secretRow(context, secret));
  return el("div", {}, el("p", { class: "muted" }, ABOUT), ...rows);
}
