// State -> three layers of regions plus links. The input of both views. No DOM.

import { groupAgents, keyOf, related } from "./model.js";
import { roleClass, roleLabel } from "./roles.js";
import { duration } from "./time.js";

const RESOURCE_ICONS = {
  git: "branch",
  checks: "check",
  redis: "database",
  tool: "tool",
};
const BADGES = {
  failed: "Lost",
  waiting: "Waiting",
  working: "Working",
  reviewing: "Working",
  idle: "Idle",
};
const NO_AGENTS = {
  key: "empty:agents",
  title: "No agents running",
  sub: "start them with `swarm up`",
  tone: "idle",
  weight: 1,
  empty: true,
};

function queueRegion(q) {
  const load = Math.min(q.waiting + q.running, 6);
  const aside = q.id === "aside";
  return {
    title: q.label,
    icon: q.icon,
    active: q.running > 0,
    weight: 1 + load * 0.2,
    sub: aside
      ? `${q.delayed} delayed · ${q.dead} dead`
      : `${q.waiting} waiting · ${q.running} in progress`,
    tone: aside && q.dead ? "failed" : "",
    extra: q.oldest != null ? `oldest ${duration(q.oldest)}` : "",
  };
}

function agentRegion(agent) {
  const model = [agent.model, agent.model_name].filter(Boolean).join(" ");
  return {
    title: agent.name,
    role: roleClass(agent.role),
    tone: agent.state,
    active: Boolean(agent.task),
    badge: BADGES[agent.state],
    sub: `${roleLabel(agent.role)} · ${model}`,
    extra: agent.task ? `${agent.task} · ${duration(agent.seconds)}` : "",
    weight: 1,
  };
}

function groupRegion({ role, members }) {
  return {
    title: `${members.length} × ${roleLabel(role)}`,
    role: roleClass(role),
    tone: "idle",
    badge: "Group",
    sub: "grouped",
    extra: "",
    weight: 1.3,
  };
}

function resourceRegion(resource, state) {
  const me = "resource:" + resource.id;
  return {
    title: resource.label,
    sub: resource.detail,
    icon: RESOURCE_ICONS[resource.kind] ?? "cube",
    active: state.connections.some((c) => c.active && c.to === me),
    weight: 1,
  };
}

// Adds what selecting, hovering and recent events do to a region. `members`
// are the keys it stands for: its own, or those of a group's agents.
function highlighter(selected, focus, lit) {
  const onPath = selected?.type === "task" ? focus : null;
  return (key, region, members = [key]) => ({
    ...region,
    key,
    selected: key === keyOf(selected),
    dim: Boolean(focus) && ![key, ...members].some((k) => focus.has(k)),
    lit: members.some((k) => lit.has(k) || onPath?.has(k)),
  });
}

// Links between what is drawn: those of grouped agents become one. "active"
// means work is flowing now; selecting only emphasizes, it never animates.
function mergeLinks(connections, groups, focus) {
  const grouped = new Map(
    groups.flatMap(({ role, members }) =>
      members.map((agent) => ["agent:" + agent.id, "group:" + role]),
    ),
  );
  const merged = new Map();
  for (const c of connections) {
    const from = grouped.get(c.from) ?? c.from;
    const to = grouped.get(c.to) ?? c.to;
    const inFocus = Boolean(focus?.has(c.from) && focus.has(c.to));
    if (c.quiet && !inFocus) continue;
    const before = merged.get(from + "|" + to);
    const emphasized = inFocus || Boolean(before?.emphasized);
    const active = c.active || Boolean(before?.active);
    const dim = Boolean(focus) && !emphasized;
    merged.set(from + "|" + to, { from, to, active, emphasized, dim });
  }
  return [...merged.values()];
}

// With many agents busy, resource links are kept for the hovered or selected
// entity only.
function uncrowd(links, limit = 16) {
  if (links.filter((link) => link.active).length <= limit) return links;
  return links.filter((l) => l.emphasized || l.from.startsWith("queue:"));
}

export function toView(state, selected, hovered, lit = new Set()) {
  const focus = related(state, hovered ?? selected);
  const { single, groups } = groupAgents(state.agents);
  const region = highlighter(selected, focus, lit);
  const queues = state.queues.map((q) =>
    region("queue:" + q.id, queueRegion(q)),
  );
  const agents = [
    ...single.map((a) => region("agent:" + a.id, agentRegion(a))),
    ...groups.map((group) => {
      const members = group.members.map((agent) => "agent:" + agent.id);
      return region("group:" + group.role, groupRegion(group), members);
    }),
  ];
  const resources = state.resources.map((r) =>
    region("resource:" + r.id, resourceRegion(r, state)),
  );
  const layer = (id, label, number, regions) => ({
    id,
    label,
    number,
    regions,
  });
  return {
    layers: [
      layer("queues", "Queues", "03", queues),
      layer("agents", "Agents", "02", agents.length ? agents : [NO_AGENTS]),
      layer("resources", "Resources", "01", resources),
    ],
    links: uncrowd(mergeLinks(state.connections, groups, focus)),
  };
}
