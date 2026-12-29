// The overview's stage: the 3D and flat views, and the replay of events.

import { $, motionReduced } from "./dom.js";
import { animationFor } from "./events.js";
import { Flat } from "./flat.js";
import { Scene3D } from "./scene3d.js";
import { toView } from "./view.js";

const LIT_MS = 1600;
const BEAT_MS = 450;
const MAX_REPLAYED = 20;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

export class Stage {
  // `ui` is read for the state, the mode and what is selected or hovered.
  constructor(ui, { select, hover }) {
    this.ui = ui;
    this.lit = new Set();
    this.timers = new Map(); // key -> when its light goes out
    this.waiting = [];
    this.playing = false;
    const zoomed = (mode) => (zoom) => {
      if (ui.mode === mode) $("level").value = Math.round(zoom * 100) + "%";
    };
    const on = (mode) => ({ select, hover, zoomed: zoomed(mode) });
    this.views = {
      "3d": new Scene3D($("scene"), on("3d")),
      flat: new Flat($("flat"), on("flat")),
    };
    this.#buttons();
  }

  get view() {
    return this.views[this.ui.mode];
  }

  #buttons() {
    const actions = {
      in: () => this.view.zoomBy(1.2),
      out: () => this.view.zoomBy(1 / 1.2),
      fit: () => this.view.fit(),
      reset: () => this.view.reset(),
    };
    for (const button of document.querySelectorAll("[data-zoom]"))
      button.addEventListener("click", actions[button.dataset.zoom]);
  }

  draw() {
    const { state, tab, selected, hovered } = this.ui;
    if (!state || tab !== "overview") return;
    this.view.update(toView(state, selected, hovered, this.lit));
  }

  // One after another, so a task that took milliseconds can be followed.
  async replay(events) {
    this.waiting.push(...events.slice(-MAX_REPLAYED));
    if (this.playing) return;
    this.playing = true;
    while (this.waiting.length) {
      this.#show(animationFor(this.waiting.shift()));
      await wait(motionReduced() ? 0 : BEAT_MS);
    }
    this.playing = false;
  }

  stop() {
    this.waiting.length = 0;
  }

  #show({ flash, pulses }) {
    for (const key of flash.filter(Boolean)) this.#light(key);
    this.draw();
    for (const [from, to, color] of pulses)
      if (from && to) this.view.pulse(from, to, color);
  }

  #light(key) {
    this.lit.add(key);
    clearTimeout(this.timers.get(key));
    const out = () => {
      this.lit.delete(key);
      this.timers.delete(key);
      this.draw();
    };
    this.timers.set(key, setTimeout(out, LIT_MS));
  }
}
