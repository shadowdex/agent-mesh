// The settings dialog. Each page is rebuilt from the current files when opened.

import { call } from "./api.js";
import { $, el } from "./dom.js";
import { load, save } from "./preferences.js";
import { agentsPage } from "./settings-agents.js";
import { credentialsPage } from "./settings-credentials.js";
import { limitsPage } from "./settings-limits.js";
import { repositoriesPage } from "./settings-repositories.js";

// "appearance" is static markup.
const PAGES = {
  agents: agentsPage,
  limits: limitsPage,
  repositories: repositoriesPage,
  credentials: credentialsPage,
};
const READ_ONLY =
  "Read only: set a dashboard password with `swarm init` to edit settings.";
// The page asked for last: an earlier one may finish loading after it.
let wanted = "";

async function build(page, onSaved) {
  try {
    const context = { config: await call("/api/config"), onSaved };
    const content = [PAGES[page](context)];
    if (!context.config.editable)
      content.unshift(el("p", { class: "attention" }, READ_ONLY));
    return content;
  } catch (error) {
    return [el("p", {}, "Could not load settings: " + error.message)];
  }
}

async function open(page, onSaved) {
  wanted = page;
  for (const button of document.querySelectorAll("[data-page]"))
    button.setAttribute("aria-pressed", button.dataset.page === page);
  $("appearance").hidden = page !== "appearance";
  $("page").replaceChildren();
  if (!PAGES[page]) return;
  $("page").append(el("p", { class: "muted" }, "Loading…"));
  const content = await build(page, onSaved);
  if (wanted === page) $("page").replaceChildren(...content);
}

function setUpAppearance() {
  for (const [name, fallback] of [
    ["floor", "blue"],
    ["motion", "auto"],
  ]) {
    const box = $(name);
    const apply = () => (document.documentElement.dataset[name] = box.value);
    box.value = load(name, fallback);
    if (!box.value) box.value = fallback; // an option that no longer exists
    apply();
    box.addEventListener("change", () => {
      apply();
      save(name, box.value);
    });
  }
}

export function setUpSettings(onSaved) {
  setUpAppearance();
  for (const button of document.querySelectorAll("[data-page]"))
    button.addEventListener("click", () => open(button.dataset.page, onSaved));
  $("open-settings").addEventListener("click", () => {
    $("settings").showModal();
    open("agents", onSaved);
  });
}
