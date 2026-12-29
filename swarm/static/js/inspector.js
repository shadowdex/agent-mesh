// The right-hand column: details of whatever is selected.

import { el } from "./dom.js";
import { eventAt, sentence } from "./events.js";
import { glyph } from "./icons.js";
import { groupAgents } from "./model.js";
import {
  agentList,
  block,
  dot,
  heading,
  list,
  note,
  rows,
  section,
  taskLink,
} from "./parts.js";
import { roleLabel, stageLabel, statusOf, titleOf } from "./roles.js";
import { duration, stamp, time } from "./time.js";

const AGENT_TONES = {
  idle: "muted",
  working: "active",
  reviewing: "active",
  waiting: "warning",
  failed: "error",
};
const isAlive = (agent) => agent.status === "alive";
const clock = (event) =>
  el("span", { class: "mono muted" }, time(eventAt(event)));

export function system(state) {
  const { limits, capacity } = state.metrics;
  const first = (text) => (text ? text.split(" ")[0] : "");
  const online = state.agents.filter(isAlive).length;
  return section(
    "System",
    rows([
      ["Agents", `${online} / ${capacity || "–"}`],
      ["CPU", first(limits?.cpu)],
      ["Memory", first(limits?.memory)],
    ]),
  );
}

// ---- nothing selected

function supervisorState(limits) {
  if (!limits) return ["No supervisor", "warning"];
  if (limits.state === "draining") return ["Draining", "warning"];
  return ["Running", "success"];
}

function recentActivity(events, select) {
  if (!events.length) return note("Nothing yet.");
  const text = (event) => {
    const what = sentence(event).toLowerCase();
    return event.name ? `${event.name}: ${what}` : what;
  };
  return list(
    events.map((e) => [clock(e), " ", taskLink(e.task, select, text(e))]),
  );
}

function overview(state, select) {
  const { counts, redis, limits } = state.metrics;
  const { dead } = state.queues.find((queue) => queue.id === "aside");
  const cpu = redis?.cpu_percent;
  const server = rows([
    ["Memory", redis?.memory],
    ["CPU", cpu == null ? "" : cpu + "%"],
    ["Clients", redis?.clients],
    ["Ops / s", redis?.ops_per_sec],
  ]);
  return [
    ...heading("Overview", "Swarm"),
    dot(supervisorState(limits)),
    rows([
      ["Queued tasks", counts.queued],
      ["Running tasks", counts.running],
      ["Approved", counts.approved],
      ["Needs review", counts.needs_human],
      ["Dead letters", dead],
    ]),
    section("Redis", server),
    section(
      "Recent activity",
      recentActivity(state.events.slice(0, 5), select),
    ),
  ];
}

// ---- a task

function taskSummary(state, row, branch) {
  const holder = state.agents.find((agent) => agent.id === row.agent_id);
  const commit = row.commit && el("span", { class: "mono" }, row.commit);
  return [
    ...heading("Selected task", row.title || row.id),
    el("p", { class: "mono muted" }, row.id),
    dot(statusOf(row.status)),
    rows([
      ["Agent", holder?.name ?? (row.developer || row.reviewer)],
      ["Stage", stageLabel(row.stage) || "Finished"],
      ["Repository", row.repository],
      ["Branch", branch],
      ["Attempts", row.attempts],
      ["Developer", row.developer],
      ["Reviewer", row.reviewer],
      ["Commit", commit],
      ["Cost", row.cost],
    ]),
  ];
}

function timeline(history) {
  if (!history.length) return note("No history: this task predates it.");
  const line = (event) => {
    const parts = [sentence(event), event.name];
    if (event.status) parts.push(statusOf(event.status)[0]);
    return parts.filter(Boolean).join(" · ");
  };
  const items = [...history]
    .reverse()
    .map((event) =>
      el(
        "li",
        {},
        el("time", {}, stamp(event.at)),
        el("span", {}, line(event)),
      ),
    );
  return el("ol", { class: "timeline" }, ...items);
}

function description({ description: text, acceptance }) {
  const criteria = "Acceptance: " + acceptance;
  return section(
    "Description",
    el("p", { class: "text-block" }, text),
    acceptance && el("p", { class: "text-block muted" }, criteria),
  );
}

function approval({ status, feedback }) {
  const verdicts = {
    approved: ["Approved", "success"],
    needs_human: ["Needs a person", "warning"],
  };
  return section(
    "Approval",
    dot(verdicts[status] ?? ["Not decided", "muted"]),
    feedback && block(feedback, "Feedback sent back"),
  );
}

function testResults({ passed, result, artifacts }) {
  const verdict = passed
    ? ["Last step passed", "success"]
    : ["Last step failed", "error"];
  return section(
    "Test results",
    passed == null ? note("No result yet.") : dot(verdict),
    result && block(result, "Last output"),
    ...artifacts.map((file) => block(file.text || "(empty)", file.name)),
  );
}

function changes({ diff, commit_full: commit }) {
  const label = `Patch up to ${commit.slice(0, 8)}`;
  return section("Changes", diff ? block(diff, label) : note("No commit yet."));
}

function taskActions({ id, status, source, forge }) {
  const where = forge === "gitlab" ? "--forge gitlab " : "";
  const onclick = () => navigator.clipboard?.writeText(id);
  const publish =
    "Publishing is done in a terminal: " +
    `swarm publish ${where}${source} ${id}`;
  return section(
    "Actions",
    el("button", { type: "button", class: "button", onclick }, "Copy task id"),
    status === "approved" && source && note(publish),
  );
}

function task(state, id, select, detail) {
  const row = state.tasks.find((t) => t.id === id) ?? detail;
  if (!row) return [heading("Selected task")[0], note("Loading…")];
  const summary = taskSummary(state, row, detail?.branch);
  if (!detail) return [...summary, note("Loading details…")];
  return [
    ...summary,
    section("Timeline", timeline(detail.history)),
    description(detail),
    approval(detail),
    testResults(detail),
    changes(detail),
    taskActions(detail),
  ];
}

// ---- an agent

function agentFacts(agent, select) {
  return rows([
    ["Role", roleLabel(agent.role)],
    ["Provider", agent.model],
    ["Model name", agent.model_name || "default"],
    ["Auth", agent.auth?.replace("_", " ")],
    ["Task", agent.task && taskLink(agent.task, select)],
    ["Running for", duration(agent.seconds)],
  ]);
}

function agentHistory(state, id, select) {
  const handled = state.tasks.filter((t) => t.agent_ids?.includes(id));
  if (!handled.length) return note("No tasks yet.");
  return list(
    handled
      .slice(0, 10)
      .map((t) => [
        taskLink(t.id, select, t.title),
        " ",
        dot(statusOf(t.status)),
      ]),
  );
}

function agentLog(state, id, select) {
  const recent = state.events.filter((e) => e.agent === id).slice(0, 8);
  if (!recent.length) return note("No events.");
  const text = (event) => ` ${sentence(event).toLowerCase()} · `;
  return list(recent.map((e) => [clock(e), text(e), taskLink(e.task, select)]));
}

function agent(state, id, select) {
  const found = state.agents.find((a) => a.id === id);
  if (!found)
    return [
      ...heading("Selected agent", "Gone"),
      note("This agent has stopped."),
    ];
  const used = state.connections
    .filter((c) => c.from === "agent:" + id)
    .map((c) => c.to.replace("resource:", ""));
  const control =
    "The backend has no controls for a single agent. " +
    "The supervisor starts and stops them.";
  return [
    ...heading("Selected agent", glyph(found.role, 18), " ", found.name),
    el("p", { class: "mono muted" }, found.id),
    dot([titleOf(found.state), AGENT_TONES[found.state]]),
    agentFacts(found, select),
    section("History", agentHistory(state, id, select)),
    section("Resources", el("p", {}, used.join(", "))),
    section("Recent log", agentLog(state, id, select)),
    section("Actions", note(control)),
  ];
}

// ---- a queue, a resource or a group of agents

function aside(queue) {
  const about =
    "Delayed jobs wait out a rate limit or budget. " +
    "Dead letters are jobs that could not be read.";
  return [
    ...heading("Selected queue", queue.label),
    rows([
      ["Delayed", queue.delayed],
      ["Dead letters", queue.dead],
    ]),
    note(about),
  ];
}

function taskList(state, ids, select) {
  if (!ids.length) return note("None.");
  const title = (id) => state.tasks.find((t) => t.id === id)?.title;
  return list(ids.map((id) => [taskLink(id, select, title(id))]));
}

function queue(state, id, select) {
  const found = state.queues.find((q) => q.id === id);
  if (!found)
    return [
      ...heading("Selected queue", "Gone"),
      note("Its role was deleted."),
    ];
  if (id === "aside") return aside(found);
  const held = state.tasks.filter((t) => t.stage === id && t.agent_id);
  const { workers } = found;
  return [
    ...heading("Selected queue", found.label),
    rows([
      ["Waiting", found.waiting],
      ["In progress", found.running],
      ["Oldest waiting", duration(found.oldest)],
      ["Held by", found.holders],
    ]),
    section("Waiting", taskList(state, found.waitingTasks, select)),
    section(
      "In progress",
      taskList(
        state,
        held.map((t) => t.id),
        select,
      ),
    ),
    section(
      "Workers",
      workers.length
        ? agentList(workers, select)
        : note("No agent serves this queue now."),
    ),
  ];
}

function resource(state, id, select) {
  const found = state.resources.find((r) => r.id === id);
  if (!found)
    return [...heading("Selected resource", id), note("No longer configured.")];
  const links = state.connections.filter((c) => c.to === "resource:" + id);
  const users = state.agents.filter((a) =>
    links.some((c) => c.from === "agent:" + a.id),
  );
  return [
    ...heading("Selected resource", found.label),
    note(found.detail),
    rows(Object.entries(found.metrics)),
    section(
      "Used by roles",
      el("p", {}, found.roles.map(roleLabel).join(", ")),
    ),
    section(
      "Connected agents",
      users.length ? agentList(users, select) : note("None running."),
    ),
  ];
}

function group(state, role, select) {
  const { groups } = groupAgents(state.agents);
  const members = groups.find((g) => g.role === role)?.members ?? [];
  return [
    ...heading("Selected group", roleLabel(role)),
    agentList(members, select),
  ];
}

const SECTIONS = { task, agent, queue, resource, group };

export function inspector(state, selected, detail, select) {
  if (!selected) return overview(state, select);
  return SECTIONS[selected.type](state, selected.id, select, detail);
}
