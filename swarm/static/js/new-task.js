// The "New task" dialog.

import { createTask } from "./api.js";
import { $, el } from "./dom.js";
import { roleLabel } from "./roles.js";

const WAITING = "Checking connections…";
let sending = false;

export function openNewTask(roles, repository) {
  if (document.querySelector("dialog[open]")) return;
  $("outcome").textContent = sending ? WAITING : "";
  $("checks").replaceChildren();
  const starters = roles.filter((role) => role.kind === "edit");
  const option = (value, text) => el("option", { value }, text);
  $("create-role").replaceChildren(
    option("", "Automatic (triage decides)"),
    ...starters.map(({ name }) => option(name, roleLabel(name))),
  );
  $("create-repo").value = repository || "sample";
  $("create").showModal();
  $("description").focus();
}

function showChecks(checks) {
  const items = checks.map(({ service, status, detail }) =>
    el("li", { class: status }, `${service}: ${detail}`),
  );
  $("checks").replaceChildren(...items);
}

function outcomeOf(checks, checkOnly) {
  const failed = checks.some((check) => check.status === "fail");
  if (!failed) return "All required checks passed.";
  if (checkOnly) return "Some checks failed.";
  return "Not created: fix the failures below.";
}

async function submit(checkOnly) {
  const { task_id: id, checks } = await createTask({
    description: $("description").value,
    repository: $("create-repo").value,
    role: $("create-role").value,
    check_only: checkOnly,
  });
  showChecks(checks);
  $("outcome").textContent = outcomeOf(checks, checkOnly);
  return id;
}

function finish(id, sent, onCreated) {
  if ($("description").value !== sent) {
    $("outcome").textContent = `Created ${id}.`; // the next one is being typed
    return;
  }
  $("description").value = "";
  $("create").close();
  onCreated(id);
}

async function send(checkOnly, onCreated) {
  if (sending) return; // the keyboard shortcut ignores disabled buttons
  sending = true;
  const buttons = [$("submit"), $("test")];
  for (const button of buttons) button.disabled = true;
  $("outcome").textContent = WAITING;
  $("checks").replaceChildren();
  try {
    const sent = $("description").value;
    const id = await submit(checkOnly);
    if (id) finish(id, sent, onCreated);
  } catch (error) {
    $("outcome").textContent = "Not created: " + error.message;
  }
  for (const button of buttons) button.disabled = false;
  sending = false;
}

export function setUpNewTask(onCreated) {
  $("create-form").addEventListener("submit", (event) => {
    event.preventDefault();
    send(false, onCreated);
  });
  $("test").addEventListener("click", () => send(true, onCreated));
  $("description").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey))
      send(false, onCreated);
  });
}
