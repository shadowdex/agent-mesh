// Pure functions: the backend's snapshot -> the state every view reads. No DOM.

import { BUILTIN, stageLabel, stageOf, titleOf } from "./roles.js";

const QUEUES = [
  { id: "triage", icon: "layers" },
  { id: "develop", icon: "code" },
  { id: "review", icon: "search" },
  { id: "security", icon: "shield" },
].map((queue) => ({ ...queue, label: stageLabel(queue.id) }));
const ASIDE = { id: "aside", label: "Set aside", icon: "box" };
export const MAX_SINGLE_AGENTS = 16;

export const keyOf = (entity) => entity && `${entity.type}:${entity.id}`;
export function entityOf(key) {
  if (!key || key.startsWith("empty:")) return null;
  const colon = key.indexOf(":");
  return { type: key.slice(0, colon), id: key.slice(colon + 1) };
}

export function agentState(agent, snapshot) {
  if (agent.status === "lost") return "failed";
  if (agent.task) return agent.role === "reviewer" ? "reviewing" : "working";
  const draining = snapshot.limits?.[0]?.state === "draining";
  return draining ? "waiting" : "idle";
}

function normalizeAgent(agent, snapshot) {
  const running = agent.task && agent.started;
  const seconds = Math.max(0, snapshot.now - Number(agent.started));
  return {
    ...agent,
    state: agentState(agent, snapshot),
    seconds: running ? seconds : null,
  };
}

// The queues of roles you defined.
function ownQueues(roles) {
  return roles
    .filter((role) => !BUILTIN.includes(role.name))
    .map((role) => ({
      id: role.stage,
      label: titleOf(role.name),
      icon: role.kind === "verdict" ? "search" : "cube",
    }));
}

function normalizeQueue(queue, data = {}, agents) {
  return {
    ...queue,
    waiting: data.waiting ?? 0,
    running: data.in_progress ?? 0,
    oldest: data.oldest_waiting_s ?? null,
    waitingTasks: data.waiting_tasks ?? [],
    holders: data.held_by ?? "",
    workers: agents.filter((agent) => stageOf(agent.role) === queue.id),
  };
}

function normalizeQueues(snapshot, agents) {
  const raw = new Map((snapshot.queues ?? []).map((q) => [q.queue, q]));
  const delayed = raw.get("scheduled")?.waiting ?? 0;
  const dead = raw.get("dead")?.waiting ?? 0;
  const aside = { ...normalizeQueue(ASIDE, {}, []), delayed, dead };
  const real = [...QUEUES, ...ownQueues(snapshot.roles ?? [])];
  const known = real.map((q) => normalizeQueue(q, raw.get(q.id), agents));
  return [...known, { ...aside, waiting: delayed }];
}

export function normalize(snapshot) {
  const agents = (snapshot.agents ?? []).map((agent) =>
    normalizeAgent(agent, snapshot),
  );
  const resources = snapshot.resources ?? [];
  return {
    roles: snapshot.roles ?? [],
    agents,
    queues: normalizeQueues(snapshot, agents),
    tasks: snapshot.tasks ?? [],
    resources,
    connections: agents.flatMap((agent) => connectionsOf(agent, resources)),
    events: snapshot.activity ?? [],
    metrics: {
      limits: snapshot.limits?.[0] ?? null,
      redis: snapshot.redis?.[0] ?? null,
      capacity: snapshot.capacity ?? 0,
      counts: snapshot.counts ?? {},
      usage: snapshot.usage ?? [],
      memory: snapshot.memory ?? [],
    },
  };
}

// The queue and resources an agent's work goes through. Redis carries
// everything, so it is quiet: shown on request only.
function connectionsOf(agent, resources) {
  const me = "agent:" + agent.id;
  const active = Boolean(agent.task);
  const used = resources.filter(
    ({ id, kind, roles }) =>
      roles.includes(agent.role) &&
      (kind !== "model" || id === "model:" + agent.model),
  );
  const toResource = ({ id, kind }) => {
    const quiet = kind === "redis";
    return { from: me, to: "resource:" + id, active: active && !quiet, quiet };
  };
  const queue = "queue:" + stageOf(agent.role);
  return [{ from: queue, to: me, active }, ...used.map(toResource)];
}

// Large populations: busy agents stay individual, the rest are grouped by role.
export function groupAgents(agents, max = MAX_SINGLE_AGENTS) {
  const present = agents.map((agent) => agent.role).sort();
  const roles = [...new Set([...BUILTIN, ...present])];
  const rank = new Map(roles.map((role, i) => [role, i]));
  const sorted = [...agents].sort(
    (a, b) => rank.get(a.role) - rank.get(b.role) || a.id.localeCompare(b.id),
  );
  if (sorted.length <= max) return { single: sorted, groups: [] };
  const single = sorted.filter((a) => a.state !== "idle").slice(0, max);
  const rest = sorted.filter((agent) => !single.includes(agent));
  const groups = roles
    .map((role) => ({ role, members: rest.filter((a) => a.role === role) }))
    .filter((group) => group.members.length);
  return { single, groups };
}

// The agent holding a task, otherwise the last one still running that did.
function agentOnTask(state, task) {
  const find = (id) => state.agents.find((agent) => agent.id === id);
  const earlier = [...(task.agent_ids ?? [])].reverse().map(find);
  const atStage = (agent) =>
    agent && (!task.stage || stageOf(agent.role) === task.stage);
  return [find(task.agent_id), ...earlier].find(atStage);
}

// Where a task is now: its queue, its agent and what that agent uses.
export function taskPath(state, task) {
  const agent = agentOnTask(state, task);
  const stage = task.stage || (agent ? stageOf(agent.role) : "review");
  if (!agent) return ["queue:" + stage];
  const tool = agent.role === "reviewer" ? "checks" : "model:" + agent.model;
  return [
    "queue:" + stage,
    "agent:" + agent.id,
    "resource:" + tool,
    "resource:git",
  ];
}

function withNeighbours(connections, keys) {
  const found = new Set(keys);
  for (const { from, to } of connections)
    if (keys.has(from) || keys.has(to)) found.add(from).add(to);
  return found;
}

function exists(state, { type, id }) {
  const all = { agent: state.agents, queue: state.queues };
  if (type === "group") return state.agents.some(({ role }) => role === id);
  return (all[type] ?? state.resources).some((item) => item.id === id);
}

// Keys related to the selected or hovered entity; null: nothing to emphasize.
export function related(state, entity) {
  if (!entity) return null;
  if (entity.type === "task") {
    const task = state.tasks.find((t) => t.id === entity.id);
    return task ? new Set(taskPath(state, task)) : null;
  }
  const start = new Set([keyOf(entity)]);
  if (entity.type === "group")
    for (const { id, role } of state.agents)
      if (role === entity.id) start.add("agent:" + id);
  if (!exists(state, entity)) return null;
  const near = withNeighbours(state.connections, start);
  if (entity.type === "agent" || entity.type === "group") return near;
  // From a queue or resource, go on through its agents to the other side.
  const agents = [...near].filter((key) => key.startsWith("agent:"));
  const far = withNeighbours(state.connections, new Set(agents));
  return new Set([...near, ...far]);
}
