// Holds the state, keeps it live, and hands it to whichever views are visible.

import { call } from "./api.js";
import { $, el } from "./dom.js";
import { newer } from "./events.js";
import { inspector, system } from "./inspector.js";
import { follow } from "./live.js";
import { entityOf, keyOf, normalize } from "./model.js";
import { openNewTask, setUpNewTask } from "./new-task.js";
import { renderPanel, setUpPanel } from "./panel.js";
import { dot } from "./parts.js";
import { load, save } from "./preferences.js";
import { replace } from "./replace.js";
import { setUpSettings } from "./settings.js";
import { Stage } from "./stage.js";
import { infrastructure, taskTable } from "./tables.js";

const TABS = ["overview", "tasks", "infrastructure"];
const asked = new URLSearchParams(location.search).get("fixture");
const fixtureSize = Math.min(500, Number(asked) || 0);
const narrow = matchMedia("(max-width: 800px)").matches;

const ui = {
  mode: load("mode", narrow ? "flat" : "3d") === "flat" ? "flat" : "3d",
  tab: "overview",
  selected: null, // { type, id }
  hovered: null,
  state: null,
  detail: null, // of the selected task, once loaded
  detailKey: "",
  lastEvent: null,
  receivedAt: 0,
  repositories: [{ name: "sample", branch: "" }],
};
const stage = new Stage(ui, {
  select: (key) => select(entityOf(key)),
  hover: (key) => {
    const entity = entityOf(key);
    if (keyOf(entity) === keyOf(ui.hovered)) return;
    ui.hovered = entity;
    stage.draw();
  },
});

// ---- selecting

function select(entity) {
  ui.selected = entity;
  if (entity?.type !== "task" || entity.id !== ui.detail?.id) {
    ui.detail = null;
    ui.detailKey = "";
  }
  render();
  loadDetail();
}

// Details are fetched again only when the task has visibly moved on.
async function loadDetail() {
  if (ui.selected?.type !== "task" || fixtureSize) return;
  const { id } = ui.selected;
  const row = ui.state?.tasks.find((task) => task.id === id);
  const event = ui.state?.events.find((e) => e.task === id);
  const key = [id, row?.status, row?.commit, event?.id].join("|");
  if (key === ui.detailKey) return;
  ui.detailKey = key;
  try {
    const detail = await call("/api/tasks/" + encodeURIComponent(id));
    if (ui.detailKey !== key) return; // selected or changed since
    ui.detail = detail;
    renderDetails();
  } catch {
    if (ui.detailKey === key) ui.detailKey = ""; // try again on the next update
  }
}

// ---- drawing

function renderControls() {
  const { tab, mode, selected, repositories } = ui;
  document.body.dataset.view = tab === "overview" ? mode : "other";
  for (const name of TABS) $(name).hidden = name !== tab;
  for (const button of document.querySelectorAll("[data-tab]")) {
    if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const button of document.querySelectorAll("[data-mode]"))
    button.setAttribute("aria-pressed", button.dataset.mode === mode);
  const chosen = repositories.find((r) => r.name === $("repo").value);
  $("branch").textContent = chosen?.branch ? "› " + chosen.branch : "";
  // The flat view is a full-width editor until something is selected.
  const overview = tab === "overview" && mode === "3d";
  $("app").classList.toggle("no-inspector", !selected && !overview);
}

function renderHeader({ agents, metrics: { counts } }) {
  const online = agents.filter((agent) => agent.status === "alive").length;
  const noun = online === 1 ? "agent" : "agents";
  const approved = counts.approved ?? 0;
  $("subtitle").textContent = `${online} ${noun} online · ${approved} approved`;
  const waiting = counts.needs_human ?? 0;
  const verb = waiting === 1 ? "needs" : "need";
  $("attention").hidden = !waiting;
  $("attention").textContent = `ⓘ ${waiting} ${verb} review`;
}

function renderDetails() {
  if (!ui.state) return;
  const content = inspector(ui.state, ui.selected, ui.detail, select);
  replace($("details"), content);
  replace($("system"), system(ui.state));
  renderPanel(ui.state, ui.detail, select);
}

function renderTasks() {
  const filters = {
    text: $("task-search").value.trim().toLowerCase(),
    status: $("task-status").value,
    repository: $("repo").value,
  };
  replace($("task-table"), taskTable(ui.state, filters, select));
}

function render() {
  renderControls();
  if (!ui.state) return;
  renderHeader(ui.state);
  stage.draw();
  renderDetails();
  if (ui.tab === "tasks") renderTasks();
  if (ui.tab === "infrastructure")
    replace($("infra"), infrastructure(ui.state));
}

// ---- live updates

function healthOf({ queues, metrics }) {
  if (!metrics.limits) return ["No supervisor", "warning"];
  const { dead } = queues.find((queue) => queue.id === "aside");
  return dead ? ["Dead letters", "warning"] : ["Healthy", "success"];
}

function freshEvents(newestFirst) {
  const { lastEvent } = ui;
  ui.lastEvent = newestFirst[0]?.id ?? lastEvent ?? "0-0";
  if (lastEvent === null) return []; // the first state is not news
  return newestFirst.filter((e) => newer(e.id, lastEvent)).reverse();
}

function receive(snapshot) {
  ui.state = normalize(snapshot);
  ui.receivedAt = Date.now();
  $("app").classList.remove("stale");
  if (!fixtureSize) $("banner").hidden = true;
  $("health").replaceChildren(dot(healthOf(ui.state)));
  const fresh = freshEvents(ui.state.events);
  render();
  loadDetail();
  if (ui.tab === "overview") stage.replay(fresh);
}

function showBanner(text, name = "") {
  $("banner").hidden = false;
  $("banner").className = name;
  $("banner").textContent = text;
}

function disconnected(message) {
  $("health").replaceChildren(dot(["Disconnected", "error"]));
  $("app").classList.add("stale");
  const since = new Date(ui.receivedAt).toLocaleTimeString();
  const age = ui.receivedAt ? ` Showing data from ${since}.` : "";
  showBanner(message + age);
}

// ---- repositories

function fillRepositories(box, first, fallback) {
  const chosen = box.value || fallback;
  const names = ui.repositories.map(({ name }) => name);
  const options = names.map((name) => el("option", { value: name }, name));
  box.replaceChildren(...first, ...options);
  box.value = names.includes(chosen) ? chosen : fallback;
}

async function loadRepositories() {
  if (fixtureSize) ui.repositories = [{ name: "sample", branch: "main" }];
  else
    ui.repositories = await call("/api/repositories").catch(
      () => ui.repositories,
    );
  const all = el("option", { value: "" }, "All repositories");
  fillRepositories($("repo"), [all], "");
  fillRepositories($("create-repo"), [], "sample");
  render();
}

// ---- controls

function setTab(tab) {
  ui.tab = tab;
  render();
}

function setMode(mode) {
  ui.mode = mode;
  ui.hovered = null;
  save("mode", mode);
  render();
  stage.view.fit();
}

async function newTask() {
  ui.hovered = null;
  openNewTask(ui.state?.roles ?? [], $("repo").value);
  await loadRepositories();
}

function showHealth() {
  if (ui.mode === "flat") return setTab("infrastructure");
  setTab("overview");
  select(null);
}

function onClick(selector, action) {
  for (const button of document.querySelectorAll(selector))
    button.addEventListener("click", () => action(button.dataset));
}

function setUpControls() {
  onClick("[data-tab]", ({ tab }) => setTab(tab));
  onClick("[data-mode]", ({ mode }) => setMode(mode));
  onClick("#new-task", newTask);
  onClick("#health", showHealth);
  onClick("#attention", () => {
    $("task-status").value = "needs_human";
    setTab("tasks");
  });
  for (const button of document.querySelectorAll("[data-close]"))
    button.addEventListener("click", () => button.closest("dialog").close());
  for (const id of ["repo", "task-search", "task-status", "event-search"])
    $(id).addEventListener("input", render);
}

const SHORTCUTS = {
  Escape: () => select(null),
  f: () => stage.view.fit(),
  0: () => stage.view.reset(),
  "/": () => {
    setTab("tasks");
    $("task-search").focus();
  },
};

function shortcut(event) {
  const command = event.metaKey || event.ctrlKey;
  if (command && event.key.toLowerCase() === "k") {
    event.preventDefault();
    newTask();
    return;
  }
  const typing = event.target.matches?.("input, textarea, select");
  const busy = typing || document.querySelector("dialog[open]");
  if (command || event.altKey || busy || !SHORTCUTS[event.key]) return;
  event.preventDefault();
  SHORTCUTS[event.key]();
}

// ---- start

setUpControls();
setUpPanel(renderDetails);
setUpSettings(loadRepositories);
setUpNewTask((id) => {
  // Follow the new task through the swarm.
  ui.tab = "overview";
  select({ type: "task", id });
});
document.addEventListener("keydown", shortcut);
render();
loadRepositories();
if (fixtureSize)
  showBanner(
    `Development fixture with ${fixtureSize} made-up agents. ` +
      "None of this is real data.",
    "fixture",
  );
follow(
  {
    state: receive,
    problem: disconnected,
    hidden: () => {
      stage.stop();
      ui.lastEvent = null;
    },
  },
  fixtureSize,
);
