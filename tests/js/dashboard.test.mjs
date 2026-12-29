import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULT_CAMERA,
  constrain,
  fit,
  project,
} from "../../swarm/static/js/camera.js";
import {
  animationFor,
  eventStatus,
  sentence,
  spans,
} from "../../swarm/static/js/events.js";
import { fixture } from "../../swarm/static/js/fixtures.js";
import {
  groupAgents,
  normalize,
  taskPath,
} from "../../swarm/static/js/model.js";
import { duration } from "../../swarm/static/js/time.js";
import { toView } from "../../swarm/static/js/view.js";

const state = (n) => normalize(fixture(n, 0));

test("every agent is shown or grouped, at any size", () => {
  for (const n of [2, 10, 50, 100]) {
    const { single, groups } = groupAgents(state(n).agents);
    assert.equal(
      single.length + groups.reduce((sum, g) => sum + g.members.length, 0),
      n,
    );
    assert.ok(single.length <= 16);
  }
});

test("five queues keep a fixed order, even with no data", () => {
  const empty = normalize({});
  assert.deepEqual(
    empty.queues.map((q) => q.id),
    ["triage", "develop", "review", "security", "aside"],
  );
  assert.equal(toView(empty, null, null).layers[1].regions[0].empty, true);
});

test("only busy agents animate, and selection never does", () => {
  const s = state(10),
    busy = s.agents.find((a) => a.task),
    idle = s.agents.find((a) => !a.task);
  const links = toView(s, { type: "agent", id: idle.id }, null).links;
  assert.ok(
    links
      .filter(
        (l) => l.from === "agent:" + idle.id || l.to === "agent:" + idle.id,
      )
      .every((l) => !l.active && l.emphasized),
  );
  assert.ok(links.some((l) => l.to === "agent:" + busy.id && l.active));
});

test("a crowded swarm does not draw every resource link", () => {
  assert.ok(
    toView(state(100), null, null).links.every((l) =>
      l.from.startsWith("queue:"),
    ),
  );
});

test("a finished task points at the agent that finished it", () => {
  const s = state(4);
  const [developer, reviewer] = ["developer", "reviewer"].map((role) =>
    s.agents.find((a) => a.role === role),
  );
  const path = taskPath(s, {
    status: "approved",
    stage: "",
    agent_id: "",
    agent_ids: [developer.id, reviewer.id],
  });
  assert.deepEqual(path.slice(0, 3), [
    "queue:review",
    "agent:" + reviewer.id,
    "resource:checks",
  ]);
});

test("each event carries when its work started and finished", () => {
  const work = { task: "t", stage: "develop", agent: "a" };
  const found = spans([
    { id: "5000-0", kind: "finished", ...work },
    { id: "2000-0", kind: "claimed", ...work },
  ]);
  assert.deepEqual(found.get("5000-0"), { started: 2, finished: 5 });
  assert.deepEqual(found.get("2000-0"), { started: 2, finished: 5 });
});

test("events map to the direction the message travels", () => {
  const handoff = animationFor({
    kind: "finished",
    agent: "a",
    stage: "develop",
    to: "review",
  });
  assert.deepEqual(handoff.pulses, [["agent:a", "queue:review", "active"]]);
  assert.deepEqual(animationFor({ kind: "unknown" }), {
    flash: [],
    pulses: [],
  });
});

test("the camera stays above the floor, and fit keeps points visible", () => {
  assert.equal(constrain({ ...DEFAULT_CAMERA, pitch: -40 }).pitch, 16);
  const points = [-600, 600].flatMap((x) =>
    [-280, 280].flatMap((y) => [-170, 170].map((z) => [x, y, z])),
  );
  for (const [yaw, pitch] of [
    [12, 26],
    [-28, 36],
    [28, 16],
  ]) {
    const camera = { ...DEFAULT_CAMERA, yaw, pitch };
    const view = fit(points, 1200, 700, undefined, camera);
    for (const point of points) {
      const [x, y] = project(point, camera, view);
      assert.ok(x >= 0 && x <= 1200 && y >= 0 && y <= 700);
    }
  }
});

test("durations never show sixty seconds", () => {
  const texts = [59.7, 119.8, 3599.9, null].map(duration);
  assert.deepEqual(texts, ["1m 0s", "2m 0s", "1h 0m", ""]);
});

test("agents of a role that was deleted are still shown", () => {
  const agent = { id: "old-1", name: "Ada", role: "old_role", task: "" };
  const s = normalize({ agents: [agent] });
  const [region] = toView(s, null, null).layers[1].regions;
  assert.equal(region.title, "Ada");
  assert.match(region.sub, /^Old role/);
  const many = Array.from({ length: 20 }, (_, i) => ({
    ...agent,
    id: "o" + i,
  }));
  const { groups } = groupAgents(normalize({ agents: many }).agents);
  assert.equal(groups[0].members.length, 20);
});

test("a group stays bright when the queue of its members is selected", () => {
  const s = state(100);
  const view = toView(s, { type: "queue", id: "develop" }, null);
  const groups = view.layers[1].regions.filter((r) => r.badge === "Group");
  const bright = groups.filter((r) => !r.dim).map((r) => r.key);
  assert.deepEqual(bright, ["group:developer"]);
});

test("only a failed review travels as a warning", () => {
  const event = { kind: "finished", agent: "a", stage: "x", to: "develop" };
  const color = (status) => animationFor({ ...event, status }).pulses[0][2];
  assert.equal(color("queued"), "active");
  assert.equal(color("revision_requested"), "warning");
});

test("every kind of event has its own words", () => {
  for (const kind of ["failed", "budget_paused", "rate_limited", "requeued"]) {
    assert.notEqual(sentence({ kind }).toLowerCase(), kind);
    assert.notEqual(eventStatus({ kind })[0], kind);
    assert.equal(
      animationFor({ kind, agent: "a", stage: "b" }).pulses.length,
      1,
    );
  }
});

test("nothing is dimmed when what was selected has gone", () => {
  for (const type of ["agent", "queue", "resource", "group"]) {
    const { layers } = toView(state(4), { type, id: "gone" }, null);
    assert.ok(layers.every((l) => l.regions.every((r) => !r.dim)));
  }
});
