// The activity, task and infrastructure tables.

import { el } from "./dom.js";
import { eventStatus, sentence, spans } from "./events.js";
import { glyph } from "./icons.js";
import { cells, dot, note, section, table, taskChip } from "./parts.js";
import { roleLabel, roleOf, stageLabel, statusOf } from "./roles.js";
import { duration, when } from "./time.js";

const OVER = ["approved", "needs_human"];
const EVENT_COLUMNS = [
  "Started at",
  "Finished at",
  "Agent",
  "Action",
  "Task id",
  "Status",
];
const TASK_COLUMNS = [
  "Task id",
  "Description",
  "Repository",
  "Status",
  "Started at",
  "Finished at",
  "Developer",
  "Reviewer",
  "Commit",
  "Cost",
];
const STEP_COLUMNS = [
  "#",
  "Step",
  "Agent",
  "Started at",
  "Finished at",
  "Duration",
  "Outcome",
];
const contains = (values, text) =>
  values.join(" ").toLowerCase().includes(text);

// ---- activity

function eventRow(event, span, select) {
  const mark = glyph(roleOf(event.stage), 13);
  return cells([
    when(span.started),
    when(span.finished),
    event.name && el("span", { class: "agent-cell" }, mark, event.name),
    sentence(event),
    taskChip(event.task, select),
    dot(eventStatus(event)),
  ]);
}

export function activity(state, filter, select) {
  const found = state.events.filter((event) => {
    const [status] = eventStatus(event);
    return contains([event.name, sentence(event), event.task, status], filter);
  });
  if (!state.events.length) return note("No activity yet.");
  if (!found.length) return note("No event matches.");
  const times = spans(state.events);
  const rows = found.map((e) => eventRow(e, times.get(e.id), select));
  return table(EVENT_COLUMNS, rows);
}

// ---- tasks, each with the history of its run

// Which runs are unfolded. Kept here: the table is redrawn on every update.
const unfolded = new Set();

function stepRow(step, index) {
  const { started, finished } = step;
  const seconds = started && finished && Math.max(1, finished - started);
  return cells([
    index + 1,
    stageLabel(step.stage),
    step.name,
    when(started),
    when(finished),
    seconds ? duration(seconds) : "",
    dot(step.status ? statusOf(step.status) : ["Running", "active"]),
  ]);
}

function runHistory(task) {
  if (task.steps?.length) return table(STEP_COLUMNS, task.steps.map(stepRow));
  if (task.status === "queued") return note("No agent has picked this up yet.");
  return note("No history recorded for this run.");
}

function unfoldButton(id, row) {
  const button = el("button", {
    type: "button",
    class: "unfold",
    "data-id": "run:" + id,
    "aria-expanded": String(!row.hidden),
    "aria-label": "Run history of " + id,
    onclick: () => {
      row.hidden = !row.hidden;
      if (row.hidden) unfolded.delete(id);
      else unfolded.add(id);
      button.setAttribute("aria-expanded", String(!row.hidden));
    },
  });
  button.textContent = "▸";
  return button;
}

function taskRows(task, select) {
  const history = el("td", { colspan: TASK_COLUMNS.length }, runHistory(task));
  const run = el("tr", { class: "run" }, history);
  run.hidden = !unfolded.has(task.id);
  const id = el(
    "span",
    { class: "run-id" },
    unfoldButton(task.id, run),
    taskChip(task.id, select),
  );
  const row = cells([
    id,
    task.title,
    task.repository,
    dot(statusOf(task.status)),
    when(task.started_at),
    when(task.finished_at),
    task.developer,
    task.reviewer,
    task.commit,
    task.cost,
  ]);
  return [row, run];
}

export function taskTable(state, { text, status, repository }, select) {
  const hasStatus = (task) =>
    status === "open" ? !OVER.includes(task.status) : task.status === status;
  const found = state.tasks.filter(
    (t) =>
      contains([t.id, t.title, t.developer, t.reviewer], text) &&
      (!status || hasStatus(t)) &&
      (!repository || t.repository === repository),
  );
  if (!state.tasks.length)
    return note("No tasks yet. Create one with New task.");
  if (!found.length) return note("No task matches.");
  return table(
    TASK_COLUMNS,
    found.flatMap((t) => taskRows(t, select)),
  );
}

// ---- infrastructure

function plainTable(title, items) {
  if (!items.length) return section(title, note("Nothing to show."));
  const names = Object.keys(items[0]).map((name) => name.replaceAll("_", " "));
  const rows = items.map((item) => cells(Object.values(item)));
  return section(title, table(names, rows));
}

export function infrastructure(state) {
  const { limits, redis, usage, memory } = state.metrics;
  const agents = state.agents.map((agent) => ({
    name: agent.name,
    role: roleLabel(agent.role),
    model: agent.model,
    state: agent.state,
    task: agent.task,
    id: agent.id,
  }));
  const queues = state.queues.map((queue) => ({
    queue: queue.label,
    waiting: queue.waiting,
    in_progress: queue.running,
    held_by: queue.holders,
  }));
  return [
    plainTable("Redis", redis ? [redis] : []),
    plainTable("Limits", limits ? [limits] : []),
    plainTable("Agents", agents),
    plainTable("Queues", queues),
    plainTable("Usage", usage),
    plainTable("Shared memory", memory),
  ];
}
