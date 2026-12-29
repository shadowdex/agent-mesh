// The layered 3D view. Regions are real 3D slabs, projected into SVG so labels
// stay sharp.

import { DEFAULT_CAMERA, constrain, fit, project } from "./camera.js";
import { setAttributes, svg } from "./dom.js";
import { gestures, keyAt } from "./gestures.js";
import {
  DEPTH,
  GAP,
  LEVEL,
  Regions,
  THICK,
  WIDTH,
  layout,
} from "./regions3d.js";
import { Wires, pulse } from "./wires.js";

const NARROW = { left: 90, right: 12, top: 30, bottom: 40 };
const HELP =
  "Swarm in three layers. Arrow keys rotate, plus and minus zoom, " +
  "Tab moves between regions.";
const TURNS = {
  ArrowLeft: ["yaw", -5],
  ArrowRight: ["yaw", 5],
  ArrowUp: ["pitch", -4],
  ArrowDown: ["pitch", 4],
};
const ZOOMS = { "+": 1.15, "=": 1.15, "-": 1 / 1.15 };
const WISPS = [
  "M-20 220C90 120 170 260 260 140S420 40 480 90",
  "M0 60C110 10 150 150 250 110S400 190 470 150",
  "M30 300C60 210 200 210 230 120S330 30 350 -20",
];
// Beyond this many lit regions, effects repainted every frame are dropped.
const MANY_LIT = 6;
const CORNERS = [-GAP - THICK, 0, GAP].flatMap((y) =>
  [-WIDTH / 2, WIDTH / 2].flatMap((x) =>
    [-DEPTH / 2, DEPTH / 2].map((z) => [x, y, z]),
  ),
);

export class Scene3D {
  constructor(container, on) {
    this.container = container;
    this.on = on;
    this.camera = { ...DEFAULT_CAMERA };
    this.names = new Map();
    const groups = [svg("g"), svg("g"), svg("g"), svg("g")];
    const [planes, wires, particles, labels] = groups;
    const about = { tabindex: 0, role: "application", "aria-label": HELP };
    this.root = svg("svg", { class: "scene", ...about }, defs(), ...groups);
    this.particles = particles;
    this.labels = labels;
    this.regions = new Regions(planes, labels);
    this.wires = new Wires(wires, 6);
    container.append(this.root);
    this.#controls();
    new ResizeObserver(() => this.draw()).observe(container);
  }

  update(view) {
    this.view = view;
    const regions = view.layers.flatMap((layer) => layer.regions);
    const lit = regions.filter((region) => region.active || region.lit);
    this.root.classList.toggle("lite", lit.length > MANY_LIT);
    this.draw();
  }

  draw() {
    const { clientWidth: width, clientHeight: height } = this.container;
    if (!this.view || !width || !height) return;
    this.root.setAttribute("viewBox", `0 0 ${width} ${height}`);
    const margin = width < 700 ? NARROW : undefined;
    // Refitted at every angle, so rotating never pushes a layer off screen.
    this.screen = fit(CORNERS, width, height, margin, this.camera);
    this.placed = layout(this.view.layers);
    this.regions.draw(this.placed, this.camera, (p) => this.#at(p));
    this.view.layers.forEach((layer) => this.#drawName(layer));
    // At rest, only live or selected relationships are drawn.
    const links = this.view.links.filter((l) => l.active || l.emphasized);
    this.wires.sync(links, (from, to) => this.#curve(from, to));
  }

  #at(point) {
    return project(point, this.camera, this.screen);
  }

  #drawName({ id, number, label }) {
    const [left, y] = this.#at([-WIDTH / 2, LEVEL[id], 0]);
    const { text, rule } = this.names.get(id) ?? this.#createName(id);
    const x = Math.max(12, left - 150);
    text.textContent = `${number} ${label}`;
    setAttributes(text, { x, y: y + 5 });
    const end = Math.max(12, left - 28);
    setAttributes(rule, { x1: x + 112, x2: end, y1: y, y2: y });
  }

  #createName(id) {
    const text = svg("text", { class: "layer-name" });
    const rule = svg("line", { class: "layer-rule" });
    this.names.set(id, { text, rule });
    this.labels.append(rule, text);
    return { text, rule };
  }

  // Where a link meets a region: its surface, near the front, below the label.
  #anchor(key) {
    const item = this.placed?.get(key);
    if (!item) return null;
    const { x0, x1, y, z0, z1, layer } = item;
    const depth = layer === "resources" ? 0.25 : 0.78;
    return [(x0 + x1) / 2, y, z0 + (z1 - z0) * depth];
  }

  #curve(from, to) {
    const a = this.#anchor(from);
    const b = this.#anchor(to);
    if (!a || !b) return null;
    const middle = (a[1] + b[1]) / 2;
    const bends = [a, [a[0], middle, a[2]], [b[0], middle, b[2]], b];
    const points = bends.map((point) =>
      this.#at(point)
        .slice(0, 2)
        .map((v) => v.toFixed(1)),
    );
    const [p0, p1, p2, p3] = points.map((point) => point.join(","));
    return { d: `M${p0} C${p1} ${p2} ${p3}`, ends: [points[0], points[3]] };
  }

  pulse(from, to, color) {
    pulse(this.particles, this.#curve(from, to), color);
  }

  move(change) {
    this.camera = constrain({ ...this.camera, ...change });
    this.draw();
    this.on.zoomed(this.camera.zoom);
  }

  // Keeps the point under the cursor, or else the middle, where it is.
  zoomBy(factor, x, y) {
    if (!this.screen) return;
    const { zoom: before, panX, panY } = this.camera;
    const { zoom } = constrain({ ...this.camera, zoom: before * factor });
    const ratio = zoom / before;
    const fromX = (x ?? this.screen.x + panX) - this.screen.x;
    const fromY = (y ?? this.screen.y + panY) - this.screen.y;
    this.move({
      zoom,
      panX: fromX - (fromX - panX) * ratio,
      panY: fromY - (fromY - panY) * ratio,
    });
  }
  reset() {
    this.move(DEFAULT_CAMERA);
  }
  fit() {
    this.move({ zoom: 1, panX: 0, panY: 0 });
  }
  focus(key) {
    const anchor = this.#anchor(key);
    if (!anchor) return;
    const near = { ...this.camera, zoom: 1.7, panX: 0, panY: 0 };
    const [x, y] = project(anchor, near, this.screen);
    const { clientWidth: width, clientHeight: height } = this.container;
    this.move({ zoom: 1.7, panX: width / 2 - x, panY: height / 2 - y });
  }

  #controls() {
    gestures(this.root, {
      select: this.on.select,
      hover: this.on.hover,
      focus: (key) => this.focus(key),
      begin: (event) => ({
        camera: this.camera,
        pan: event.button !== 0 || event.shiftKey,
      }),
      drag: (start, dx, dy) => this.#drag(start, dx, dy),
      zoom: (...args) => this.zoomBy(...args),
    });
    this.root.addEventListener("keydown", (event) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (this.#press(event)) event.preventDefault();
    });
  }

  #drag({ camera, pan }, dx, dy) {
    if (pan) this.move({ panX: camera.panX + dx, panY: camera.panY + dy });
    else
      this.move({
        yaw: camera.yaw + dx * 0.25,
        pitch: camera.pitch + dy * 0.2,
      });
  }

  // Whether the key did something.
  #press(event) {
    const [angle, step] = TURNS[event.key] ?? [];
    const pressed = event.key === "Enter" || event.key === " ";
    if (angle) this.move({ [angle]: this.camera[angle] + step });
    else if (ZOOMS[event.key]) this.zoomBy(ZOOMS[event.key]);
    else if (pressed && keyAt(event)) this.on.select(keyAt(event));
    else return false;
    return true;
  }
}

function defs() {
  const stop = (offset, name) => svg("stop", { offset, class: name });
  const gradient = (id, from, to) => {
    const direction = { x1: 0, y1: 0, x2: 0.4, y2: 1 };
    const stops = [stop(0, from), stop(1, to)];
    return svg("linearGradient", { id, ...direction }, ...stops);
  };
  // Soft wisps, shown on lit regions only.
  const size = { width: 460, height: 300, patternUnits: "userSpaceOnUse" };
  const wisps = WISPS.map((d) => svg("path", { d, class: "wisp" }));
  return svg(
    "defs",
    {},
    gradient("g-idle", "idle-a", "idle-b"),
    gradient("g-lit", "lit-a", "lit-b"),
    svg("pattern", { id: "smoke", ...size }, ...wisps),
  );
}
