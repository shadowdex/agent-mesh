// Settings: the card of one role. `draft` holds the roles being edited.

import { el } from "./dom.js";
import { roleLabel } from "./roles.js";
import {
  button,
  choose,
  field,
  number,
  option,
  results,
  testButton,
  tick,
} from "./settings-form.js";

export const KINDS = { edit: "edits files", verdict: "approves or rejects" };
const LOGINS = ["subscription", "api_key"];
const MODEL_NAME = "[A-Za-z0-9][A-Za-z0-9._:\\/\\[\\]\\-]{0,80}";
const FALLBACK = "Bill the API key after a subscription rate limit";
// Suggestions exist for Claude only.
const suggestionsFor = (provider) =>
  provider === "claude" ? "claude-models" : "";

const canEdit = (draft, name) =>
  name === "developer" ||
  (draft.isCustom(name) && draft.roles[name].kind === "edit");

// Where finished work can go, as [value, label] pairs. None: that is fixed.
function targets(draft, name) {
  const others = Object.keys(draft.roles).filter(
    (other) => other !== name && draft.isCustom(other),
  );
  const verdicts = others.filter((o) => draft.roles[o].kind === "verdict");
  const named = (roles) => roles.map((role) => [role, roleLabel(role)]);
  const checks = ["reviewer", "Checks"];
  if (canEdit(draft, name)) return [checks, ...named(others), ["", "A person"]];
  if (name === "reviewer") return [["", "Approved"], ...named(verdicts)];
  if (!draft.isCustom(name)) return [];
  const end = ["", "Approved if checks passed, else a person"];
  return [checks, ...named(verdicts), end];
}

function targetField(draft, name) {
  const choices = targets(draft, name);
  if (!choices.length) return null;
  const { next, then } = draft.roles[name];
  const after = name === "reviewer";
  const chosen = (after ? then : next?.[0]) ?? "";
  // Written by hand in swarm.toml: keep it, or saving would change it.
  const listed = choices.some(([value]) => value === chosen);
  if (!listed && draft.roles[chosen]) choices.push([chosen, roleLabel(chosen)]);
  const options = choices.map(([value, text]) => option(value, chosen, text));
  const label = after ? "After checks pass" : "Hands work to";
  return field(label, el("select", { name: "target" }, ...options));
}

function instructionsField(role) {
  const limits = { rows: 3, maxlength: 4000, required: true };
  const text = role.instructions ?? "";
  return el(
    "label",
    { class: "stack" },
    el("span", {}, "Instructions"),
    el("textarea", { name: "instructions", ...limits }, text),
  );
}

function modelFields(draft, role, list) {
  const provider = choose("provider", draft.config.providers, role.provider);
  const auth = choose("auth", LOGINS, role.auth);
  const model = el("input", {
    name: "model",
    value: role.model,
    placeholder: "tool's default",
    spellcheck: "false",
    list: suggestionsFor(role.provider),
    pattern: MODEL_NAME,
  });
  provider.addEventListener("change", () => {
    // A name kept from another tool would fail every job.
    model.value = "";
    model.setAttribute("list", suggestionsFor(provider.value));
  });
  const probe = () => ({
    role: { provider: provider.value, auth: auth.value },
  });
  const checked = role.fallback_to_api_key;
  return [
    field("Provider", provider),
    field("Model name", model),
    field("Login", auth),
    tick(FALLBACK, { name: "fallback_to_api_key", checked }),
    testButton(list, probe),
  ];
}

function grantTicks({ grants }, chosen) {
  return Object.entries(grants).map(([value, variables]) => {
    const checked = chosen.includes(value);
    const label = `Grant ${value} (${variables.join(", ")})`;
    return tick(label, { name: "grant", value, checked });
  });
}

function routedTick(draft, name) {
  const { triage } = draft.roles;
  if (!triage || !canEdit(draft, name)) return null;
  const checked = triage.next?.includes(name);
  return tick("Triage may choose this role", { name: "routed", checked });
}

export function roleCard(draft, name, onDelete) {
  const role = draft.roles[name];
  const custom = draft.isCustom(name);
  const title = roleLabel(name) + (custom ? ` · ${KINDS[role.kind]}` : "");
  const list = results();
  const model =
    name === "reviewer"
      ? [el("p", { class: "muted" }, "Runs the checks; it calls no model.")]
      : modelFields(draft, role, list);
  return el(
    "fieldset",
    { "data-role": name },
    el("legend", {}, title),
    custom && instructionsField(role),
    ...model,
    field("Minimum agents", number("min", role.min, { step: 1 })),
    field("Maximum agents", number("max", role.max, { step: 1, min: 1 })),
    targetField(draft, name),
    routedTick(draft, name),
    ...grantTicks(draft.config, role.grants),
    custom && button("Delete role", onDelete),
    list,
  );
}

// Copies a card's controls into its role. Not every role has every control.
export function readCard(card, name, role) {
  const control = (key) => card.querySelector(`[name="${key}"]`);
  for (const key of ["provider", "auth", "model", "instructions"])
    if (control(key)) role[key] = control(key).value.trim();
  for (const key of ["min", "max"]) role[key] = Number(control(key).value);
  const fallback = control("fallback_to_api_key");
  if (fallback) role.fallback_to_api_key = fallback.checked;
  const grants = card.querySelectorAll('[name="grant"]:checked');
  role.grants = [...grants].map((box) => box.value);
  const target = control("target")?.value;
  if (target === undefined) return;
  if (name === "reviewer") role.then = target;
  else role.next = target ? [target] : [];
}
