// The 2D view: three columns of nodes joined by curves.

import { classes, el, leave, svg } from "./dom.js";
import { gestures, keyAt } from "./gestures.js";
import { glyph, icon } from "./icons.js";
import { Wires, pulse } from "./wires.js";

const COLUMNS = {
  queues: { x: 30, w: 290, h: 62 },
  agents: { x: 470, w: 340, h: 80 },
  resources: { x: 960, w: 290, h: 68 },
};
const WIDTH = 1280;
const TOP = 46;
const SPACE = 16;
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const heightOf = (layer) =>
  layer.regions.length * (COLUMNS[layer.id].h + SPACE);

export class Flat {
  constructor(container, on) {
    this.container = container;
    this.on = on;
    this.nodes = new Map();
    this.boxes = new Map();
    this.zoom = 1;
    this.scale = 1;
    this.pan = { x: 0, y: 0 };
    this.canvas = svg("svg", { class: "wires", "aria-hidden": "true" });
    this.wires = new Wires(this.canvas, 4.5);
    this.world = el("div", { class: "world" }, this.canvas, ...headings());
    container.append(this.world);
    this.#controls();
    new ResizeObserver(() => this.#place()).observe(container);
  }

  update(view) {
    const tallest = Math.max(...view.layers.map(heightOf));
    this.height = TOP + tallest + 20;
    this.#layout(view.layers, tallest);
    for (const layer of view.layers)
      for (const region of layer.regions) this.#drawNode(layer.id, region);
    for (const [key, node] of this.nodes) {
      if (this.boxes.has(key)) continue;
      this.nodes.delete(key);
      leave(node, 450);
    }
    this.canvas.setAttribute("width", WIDTH);
    this.canvas.setAttribute("height", this.height);
    this.wires.sync(view.links, (from, to) => this.#curve(from, to));
    this.#place();
  }

  // Stacks each layer in its column, centred on the tallest one.
  #layout(layers, tallest) {
    this.boxes = new Map();
    for (const layer of layers) {
      const { x, w, h } = COLUMNS[layer.id];
      let y = TOP + (tallest - heightOf(layer)) / 2;
      for (const region of layer.regions) {
        this.boxes.set(region.key, { x, y, w, h });
        y += h + SPACE;
      }
    }
  }

  #drawNode(layer, region) {
    const node = this.nodes.get(region.key) ?? this.#createNode(region.key);
    const { x, y, w, h } = this.boxes.get(region.key);
    node.className = classes(
      "node",
      layer,
      region.tone && "tone-" + region.tone,
      region.role && "role-" + region.role,
      (region.active || region.lit) && "lit",
      region.selected && "selected",
      region.dim && "dim",
    );
    node.style.cssText = `left:${x}px;top:${y}px;width:${w}px;height:${h}px`;
    const { title, sub, extra, badge } = region;
    const signature = [title, sub, extra, badge].join("\n");
    if (node.dataset.signature === signature) return;
    node.dataset.signature = signature;
    node.replaceChildren(...nodeContent(region));
  }

  #createNode(key) {
    const node = el("button", { type: "button", "data-key": key });
    this.world.append(node);
    this.nodes.set(key, node);
    return node;
  }

  #curve(from, to) {
    const a = this.boxes.get(from);
    const b = this.boxes.get(to);
    if (!a || !b) return null;
    const [left, right] = a.x < b.x ? [a.x + a.w, b.x] : [a.x, b.x + b.w];
    const [y1, y2] = [a.y + a.h / 2, b.y + b.h / 2];
    const middle = (left + right) / 2;
    return {
      d: `M${left},${y1} C${middle},${y1} ${middle},${y2} ${right},${y2}`,
      ends: [
        [left, y1],
        [right, y2],
      ],
    };
  }

  pulse(from, to, color) {
    pulse(this.canvas, this.#curve(from, to), color);
  }

  // Shrinks to fit but stays readable: drag to scroll a long column.
  #place() {
    const { clientWidth: width, clientHeight: height } = this.container;
    if (!width || !this.height) return;
    const fits = Math.min(width / WIDTH, height / this.height);
    this.scale = clamp(fits, 0.5, 1.15) * this.zoom;
    const spare = (height - this.height * this.scale) / 2;
    const x = (width - WIDTH * this.scale) / 2 + this.pan.x;
    const y = Math.max(0, spare) + this.pan.y;
    const transform = `translate(${x}px, ${y}px) scale(${this.scale})`;
    this.world.style.transform = transform;
    this.on.zoomed(this.zoom);
  }

  move({ zoom = this.zoom, pan = this.pan }) {
    this.zoom = clamp(zoom, 0.4, 3);
    this.pan = pan;
    this.#place();
  }
  zoomBy(factor) {
    this.move({ zoom: this.zoom * factor });
  }
  fit() {
    this.move({ zoom: 1, pan: { x: 0, y: 0 } });
  }
  reset() {
    this.fit();
  }
  focus(key) {
    const box = this.boxes.get(key);
    if (!box) return;
    this.move({ zoom: 1.5, pan: { x: 0, y: 0 } });
    const { clientHeight: height } = this.container;
    const top = Math.max(0, (height - this.height * this.scale) / 2);
    const x = (WIDTH / 2 - box.x - box.w / 2) * this.scale;
    const y = height / 2 - top - (box.y + box.h / 2) * this.scale;
    this.move({ pan: { x, y } });
  }

  #controls() {
    gestures(this.container, {
      select: this.on.select,
      hover: this.on.hover,
      focus: (key) => this.focus(key),
      begin: () => this.pan,
      drag: (pan, dx, dy) =>
        this.move({ pan: { x: pan.x + dx, y: pan.y + dy } }),
      zoom: (factor) => this.zoomBy(factor),
    });
    // Pressing a node from the keyboard is a click without a pointer.
    this.container.addEventListener("click", (event) => {
      if (event.detail === 0 && keyAt(event)) this.on.select(keyAt(event));
    });
  }
}

function headings() {
  return Object.entries(COLUMNS).map(([id, { x, w }]) =>
    el("div", { class: "column-name", style: `left:${x}px;width:${w}px` }, id),
  );
}

function nodeContent({ role, icon: name = "cube", title, sub, extra, badge }) {
  const text = el(
    "span",
    { class: "text" },
    el("strong", {}, title),
    el("small", {}, sub),
    extra && el("small", { class: "mono" }, extra),
  );
  const mark = role ? glyph(role, 34) : icon(name, 22);
  return badge
    ? [mark, text, el("span", { class: "badge" }, badge)]
    : [mark, text];
}
