// What the backend's events mean: their order, wording and animation. No DOM.

import { stageLabel, statusOf, titleOf } from "./roles.js";

// Ids are Redis stream ids: "<milliseconds>-<sequence>".
const idParts = (id) => id.split("-").map(Number);
export const eventAt = (event) => idParts(event.id)[0] / 1000;

export function newer(a, b) {
  const [aTime, aSequence] = idParts(a);
  const [bTime, bSequence] = idParts(b);
  return aTime > bTime || (aTime === bTime && aSequence > bSequence);
}

function finishedAnimation(event, agent) {
  if (!event.to) {
    const color = event.status === "approved" ? "success" : "warning";
    return { flash: [agent], pulses: [[agent, "resource:git", color]] };
  }
  const next = "queue:" + event.to;
  const color = event.status === "revision_requested" ? "warning" : "active";
  return { flash: [agent, next], pulses: [[agent, next, color]] };
}

// What one event lights up, and which way the message travels.
export function animationFor(event) {
  const agent = event.agent && "agent:" + event.agent;
  const queue = event.stage && "queue:" + event.stage;
  switch (event.kind) {
    case "created":
      return { flash: ["queue:" + event.to], pulses: [] };
    case "claimed":
      return { flash: [queue, agent], pulses: [[queue, agent, "active"]] };
    case "finished":
      return finishedAnimation(event, agent);
    case "rate_limited":
    case "budget_paused":
    case "failed":
      return { flash: [agent], pulses: [[agent, queue, "warning"]] };
    case "requeued":
      return { flash: [queue], pulses: [[agent, queue, "warning"]] };
    default:
      return { flash: [], pulses: [] };
  }
}

const SENTENCES = {
  created: "Task created",
  rate_limited: "Hit a rate limit",
  budget_paused: "Paused: the budget is used up",
  requeued: "Stopped; job requeued",
  failed: "Attempt failed",
};
export function sentence(event) {
  const stage = stageLabel(event.stage).toLowerCase();
  if (event.kind === "claimed") return `Started ${stage}`;
  if (event.kind === "finished") return `Finished ${stage}`;
  return SENTENCES[event.kind] ?? titleOf(event.kind);
}

export function eventStatus(event) {
  if (event.kind === "finished") return statusOf(event.status);
  if (event.kind === "claimed") return ["In progress", "active"];
  if (event.kind === "created") return statusOf("queued");
  return statusOf(event.kind);
}

// When the work behind each event started and finished. Newest event first.
export function spans(events) {
  const open = new Map();
  const found = new Map();
  for (const event of [...events].reverse()) {
    const key = [event.task, event.stage, event.agent].join("|");
    const at = eventAt(event);
    if (event.kind === "claimed") {
      open.set(key, { started: at, finished: null });
      found.set(event.id, open.get(key));
    } else if (event.kind === "created") {
      found.set(event.id, { started: at, finished: null });
    } else {
      const span = open.get(key) ?? { started: null };
      span.finished = at;
      open.delete(key);
      found.set(event.id, span);
    }
  }
  return found;
}
