// Development only, behind ?fixture=N: a made-up swarm, to test layout and
// speed. Never mixed with real data.

import { BUILTIN, stageOf } from "./roles.js";

function agentAt(i, tick, now) {
  const role = BUILTIN[(i + 1) % BUILTIN.length];
  const busy = (i + Math.floor(tick / 3)) % 3 === 0;
  return {
    id: `${role}-fixture-${i}`,
    name: `Fixture ${i + 1}`,
    role,
    model: "mock",
    auth: "subscription",
    status: "alive",
    task: busy ? `task-fixture-${i}` : "",
    started: busy ? String(now - 5 - i) : "",
  };
}

const taskOf = (agent) => ({
  id: agent.task,
  title: "Fixture task " + agent.task,
  repository: "sample",
  status: agent.role === "reviewer" ? "reviewing" : "developing",
  stage: stageOf(agent.role),
  agent_id: agent.id,
  agent_ids: [agent.id],
});

const eventOf = (agent, i, tick) => ({
  id: `${Math.floor(tick / 3) * 4500 + 1}-${i}`,
  kind: "claimed",
  agent: agent.id,
  name: agent.name,
  stage: stageOf(agent.role),
  task: agent.task,
});

function resources() {
  const make = (id, kind, label, detail, roles) => ({
    id,
    kind,
    label,
    detail,
    roles,
    metrics: {},
  });
  const thinkers = BUILTIN.filter((role) => role !== "reviewer");
  return [
    make("model:mock", "model", "Model: mock", "LLM provider", thinkers),
    make("git", "git", "Git repository", "Worktrees and commits", BUILTIN),
    make("checks", "checks", "Checks", "pytest and ruff", ["reviewer"]),
    make("redis", "redis", "Redis", "Queues and shared memory", BUILTIN),
  ];
}

export function fixture(count, tick) {
  const now = Date.now() / 1000;
  const numbers = [...Array(count).keys()];
  const agents = numbers.map((i) => agentAt(i, tick, now));
  const busy = agents.filter((agent) => agent.task);
  const tasks = busy.map(taskOf);
  const events = busy.slice(0, 20).map((a, i) => eventOf(a, i, tick));
  const queues = BUILTIN.map(stageOf).map((queue, i) => ({
    queue,
    waiting: (tick + i) % 4,
    in_progress: tasks.filter((task) => task.stage === queue).length,
    waiting_tasks: [],
  }));
  return {
    now,
    agents,
    tasks,
    queues,
    capacity: count,
    activity: events.reverse(),
    resources: resources(),
    counts: { running: tasks.length, queued: 0 },
    limits: [{ cpu: "0%", memory: "0%", state: "normal" }],
    redis: [{ memory: "fixture" }],
  };
}
