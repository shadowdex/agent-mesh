// Settings: which roles exist and how each one works.

import { el } from "./dom.js";
import { KINDS, readCard, roleCard } from "./settings-role.js";
import { button, option, settingsForm } from "./settings-form.js";

const ABOUT =
  "Real models use your quota or are billed. Changed agents restart after " +
  "their current job. Nothing is approved unless the checks pass.";
const DONE = "Saved. Changed agents restart after their current job.";
const BAD_NAME =
  "Use a new name: 2-30 letters, digits or _, starting with a letter.";
const MODELS = ["fable", "opus", "sonnet", "haiku"];

const newRole = (kind) => ({
  kind,
  instructions: "",
  provider: "mock",
  auth: "subscription",
  model: "",
  min: 0,
  max: 1,
  fallback_to_api_key: false,
  grants: [],
  next: kind === "edit" ? ["reviewer"] : [],
});

// The roles being edited. The cards show them; `collect` reads them back.
class Draft {
  constructor(config) {
    this.config = config;
    this.roles = structuredClone(config.roles);
    this.removed = [];
    this.cards = el("div");
    this.draw();
  }

  isCustom(name) {
    return !this.config.builtin.includes(name);
  }

  draw() {
    const cards = Object.keys(this.roles).map((name) =>
      roleCard(this, name, () => this.remove(name)),
    );
    this.cards.replaceChildren(...cards);
  }

  // Copy what is on screen into `roles`, so redrawing loses nothing.
  collect() {
    const routed = [];
    const sets = [...this.cards.children];
    for (const set of sets) {
      const { role: name } = set.dataset;
      readCard(set, name, this.roles[name]);
      if (set.querySelector('[name="routed"]:checked')) routed.push(name);
    }
    if (this.cards.querySelector('[name="routed"]'))
      this.roles.triage.next = routed;
  }

  add(name, kind) {
    this.collect();
    this.roles[name] = newRole(kind);
    this.draw();
    this.cards.querySelector(`[data-role="${name}"] textarea`).focus();
  }

  remove(name) {
    this.collect();
    delete this.roles[name];
    if (this.config.roles[name]) this.removed.push(name);
    this.draw();
  }

  // A name must be new, even compared with roles removed since the last save.
  accepts(name) {
    const taken = name in this.roles || this.removed.includes(name);
    return /^[a-z][a-z0-9_]{1,29}$/.test(name) && !taken;
  }

  changes() {
    this.collect();
    return { roles: this.roles, remove: this.removed };
  }
}

function newRoleBar(draft) {
  const name = el("input", {
    placeholder: "name, e.g. docs_writer",
    "aria-label": "New role name",
    spellcheck: "false",
  });
  const kinds = Object.entries(KINDS).map(([kind, text]) =>
    option(kind, "edit", text),
  );
  const about = { "aria-label": "What the new role does" };
  const kind = el("select", about, ...kinds);
  const problem = el("span", { class: "muted", role: "alert" });
  const add = button("＋ New role", () => {
    const wanted = name.value.trim().toLowerCase();
    const accepted = draft.accepts(wanted);
    problem.textContent = accepted ? "" : BAD_NAME;
    if (!accepted) return;
    name.value = "";
    draft.add(wanted, kind.value);
  });
  name.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault(); // it would save the whole form
    add.click();
  });
  return el("div", { class: "repository" }, name, kind, add, problem);
}

export function agentsPage(context) {
  const draft = new Draft(context.config);
  const models = MODELS.map((value) => el("option", { value }));
  const body = [
    el("p", { class: "muted" }, ABOUT),
    el("datalist", { id: "claude-models" }, ...models),
    newRoleBar(draft),
    draft.cards,
  ];
  return settingsForm(context, body, {
    changes: () => draft.changes(),
    done: DONE,
    rebuild: () => agentsPage(context),
  });
}
