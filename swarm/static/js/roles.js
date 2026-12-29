// Names and colours of roles, queues and statuses. A role you defined has a
// queue of the same name, so every lookup falls back to the name itself.

export const BUILTIN = ["triage", "developer", "reviewer", "security_reviewer"];
const STAGES = {
  triage: "triage",
  developer: "develop",
  reviewer: "review",
  security_reviewer: "security",
};
const STAGE_LABELS = {
  triage: "Triage",
  develop: "Development",
  review: "Review",
  security: "Audit",
};

export function titleOf(name) {
  if (!name) return "";
  return name[0].toUpperCase() + name.slice(1).replaceAll("_", " ");
}
export const stageOf = (role) => STAGES[role] ?? role;
export const roleOf = (stage) =>
  BUILTIN.find((role) => STAGES[role] === stage) ?? stage;
export const stageLabel = (stage) => STAGE_LABELS[stage] ?? titleOf(stage);
export const roleLabel = titleOf;
export const roleClass = (role) => (BUILTIN.includes(role) ? role : "custom");

// Each status with its label and tone.
const STATUS = {
  queued: ["Queued", "muted"],
  triaging: ["In triage", "active"],
  developing: ["In progress", "active"],
  reviewing: ["In review", "active"],
  auditing: ["In audit", "active"],
  awaiting_review: ["Awaiting review", "muted"],
  awaiting_security: ["Awaiting audit", "muted"],
  revision_requested: ["Revision requested", "warning"],
  approved: ["Approved", "success"],
  needs_human: ["Needs review", "warning"],
  rate_limited: ["Rate limited", "warning"],
  budget_paused: ["Budget paused", "warning"],
  // How a step can end without a result.
  requeued: ["Requeued", "warning"],
  interrupted: ["Interrupted", "warning"],
  failed: ["Failed", "error"],
};

export function statusOf(status) {
  if (STATUS[status]) return STATUS[status];
  // Statuses of your own roles.
  if (status?.endsWith("_working"))
    return [titleOf(status.slice(0, -8)) + " working", "active"];
  if (status?.startsWith("awaiting_"))
    return ["Awaiting " + titleOf(status.slice(9)).toLowerCase(), "muted"];
  return [status || "Unknown", "muted"];
}
