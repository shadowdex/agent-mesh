// Settings: the budget, and how much of this machine agents may use.

import { el } from "./dom.js";
import { choose, field, number, settingsForm } from "./settings-form.js";

const BUDGET = {
  job_timeout_seconds: "Job timeout (seconds)",
  max_task_cost_usd: "Cost per task (USD)",
  max_daily_cost_usd: "Cost per day (USD)",
  max_daily_model_calls: "Model calls per day",
};
const LIMITS = {
  max_workers: "Maximum agents",
  idle_retire_seconds: "Retire idle agents after (s)",
  soft_cpu_percent: "Soft CPU %",
  resume_below_cpu_percent: "Resume below CPU %",
  hard_cpu_percent: "Hard CPU %",
  soft_memory_percent: "Soft memory %",
  resume_below_memory_percent: "Resume below memory %",
  hard_memory_percent: "Hard memory %",
  hard_samples: "Samples before hard action",
};
const CHOICES = {
  retire_order: ["Retire first", ["newest", "oldest"]],
  on_hard_limit: ["At the hard limit", ["requeue_newest", "drain"]],
};

const numbers = (labels, values) =>
  Object.entries(labels).map(([name, label]) =>
    field(label, number(name, values[name])),
  );

function valuesOf(fieldset) {
  const controls = [...fieldset.querySelectorAll("[name]")];
  const valueOf = ({ type, value }) =>
    type === "number" ? Number(value) : value;
  return Object.fromEntries(controls.map((c) => [c.name, valueOf(c)]));
}

export function limitsPage(context) {
  const { budget, limits } = context.config;
  const choices = Object.entries(CHOICES).map(([name, [label, values]]) =>
    field(label, choose(name, values, limits[name])),
  );
  const spending = el(
    "fieldset",
    {},
    el("legend", {}, "Budget"),
    ...numbers(BUDGET, budget),
  );
  const machine = el(
    "fieldset",
    {},
    el("legend", {}, "Limits (percent of this machine)"),
    ...numbers(LIMITS, limits),
    ...choices,
  );
  return settingsForm(context, [spending, machine], {
    changes: () => ({ budget: valuesOf(spending), limits: valuesOf(machine) }),
    done: "Saved.",
  });
}
