// Settings: the repositories a task can work on.

import { el } from "./dom.js";
import {
  button,
  choose,
  results,
  settingsForm,
  testButton,
} from "./settings-form.js";

const LOCAL = "local folder";
const TRUST =
  "A task installs the repository's dependencies and runs its tests on this " +
  "machine. Add only code you trust.";
const COPIED =
  "“sample” is built in. Only committed code is copied; your folder is never " +
  "changed.";

// One line of the form. `row.entry()` returns its name and settings.
function repositoryRow(name = "", entry = {}) {
  const list = results();
  const kinds = [LOCAL, "github", "gitlab"];
  const kind = choose("kind", kinds, entry.forge ?? LOCAL);
  const target = el("input", {
    name: "target",
    required: true,
    value: entry.path ?? entry.project ?? "",
    placeholder: "~/code/my-app  or  owner/repository",
    "aria-label": "Folder or project",
  });
  const title = el("input", {
    name: "name",
    required: true,
    value: name,
    pattern: "[A-Za-z0-9_\\-]{1,40}",
    placeholder: "name",
    "aria-label": "Name",
  });
  const value = () => {
    const where = target.value.trim();
    if (kind.value === LOCAL) return { path: where };
    return { forge: kind.value, project: where };
  };
  const test = testButton(list, () => ({ repository: value() }), "Test");
  const remove = button("Remove", () => row.remove());
  const parts = [title, kind, target, test, remove, list];
  const row = el("fieldset", { class: "repository" }, ...parts);
  row.entry = () => [title.value.trim(), value()];
  return row;
}

function readRows(rows) {
  const entries = [...rows.children].map((row) => row.entry());
  const repositories = Object.fromEntries(entries);
  if (Object.keys(repositories).length < entries.length)
    throw new Error("Two repositories have the same name.");
  return { repositories };
}

export function repositoriesPage(context) {
  const saved = Object.entries(context.config.repositories);
  const existing = saved.map(([name, entry]) => repositoryRow(name, entry));
  const rows = el("div", {}, ...existing);
  const add = button("＋ Add repository", () => rows.append(repositoryRow()));
  const body = [
    el("p", { class: "attention" }, TRUST),
    el("p", { class: "muted" }, COPIED),
    rows,
    add,
  ];
  return settingsForm(context, body, {
    changes: () => readRows(rows),
    done: "Saved.",
  });
}
