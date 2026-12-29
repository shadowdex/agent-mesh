// The slabs of the 3D view: where each one goes, and how it is drawn.

import { rotate } from "./camera.js";
import { classes, leave, setAttributes, svg } from "./dom.js";

export const WIDTH = 1200;
export const DEPTH = 340;
export const GAP = 270;
export const THICK = 16;
export const LEVEL = { queues: GAP, agents: 0, resources: -GAP };
const SPACE = 8;
const PER_ROW = 9;

// Left to right along one row. `z0` and `z1` are its far and near edges.
function layoutRow(regions, layer, z0, z1) {
  const total = regions.reduce((sum, region) => sum + region.weight, 0);
  let x = -WIDTH / 2;
  return regions.map((region) => {
    const width = (WIDTH * region.weight) / total;
    const [x0, x1] = [x + SPACE / 2, x + width - SPACE / 2];
    x += width;
    return { region, layer, y: LEVEL[layer], x0, x1, z0, z1 };
  });
}

// Lays out each layer's regions, wrapping into rows in depth.
export function layout(layers) {
  const placed = new Map();
  for (const { id, regions } of layers) {
    const rows = Math.max(1, Math.ceil(regions.length / PER_ROW));
    const perRow = Math.ceil(regions.length / rows);
    for (let row = 0; row < rows; row++) {
      const items = regions.slice(row * perRow, (row + 1) * perRow);
      const far = -DEPTH / 2 + (row * DEPTH) / rows;
      const z0 = far + (row ? SPACE / 2 : 0);
      const z1 = far + DEPTH / rows - (row < rows - 1 ? SPACE / 2 : 0);
      for (const item of layoutRow(items, id, z0, z1))
        placed.set(item.region.key, item);
    }
  }
  return placed;
}

// Looking down, the lower layer is painted first; within one, far before near.
function paintOrder(placed, camera) {
  const nearness = ({ x0, x1, z0, z1 }) =>
    rotate([(x0 + x1) / 2, 0, (z0 + z1) / 2], camera)[2];
  return [...placed.values()].sort(
    (a, b) => a.y - b.y || nearness(a) - nearness(b),
  );
}

// The corners of each face. Only one side is visible, depending on the yaw.
function faces({ x0, x1, y, z0, z1 }, yaw) {
  const low = y - THICK;
  const x = yaw >= 0 ? x0 : x1;
  const top = [
    [x0, y, z0],
    [x1, y, z0],
    [x1, y, z1],
    [x0, y, z1],
  ];
  return {
    top,
    smoke: top,
    front: [
      [x0, y, z1],
      [x1, y, z1],
      [x1, low, z1],
      [x0, low, z1],
    ],
    side: [
      [x, y, z0],
      [x, y, z1],
      [x, low, z1],
      [x, low, z0],
    ],
    shine: top.slice(0, 2),
  };
}

function shorten(text, room, size) {
  const fits = Math.max(3, Math.floor((room - 16) / (size * 0.56)));
  return text.length > fits ? text.slice(0, fits - 1) + "…" : text;
}

export class Regions {
  constructor(planes, labels) {
    this.planes = planes;
    this.labels = labels;
    this.nodes = new Map();
  }

  // `at` projects a 3D point onto the screen.
  draw(placed, camera, at) {
    let previous = null;
    for (const item of paintOrder(placed, camera)) {
      const { key } = item.region;
      const node = this.nodes.get(key) ?? this.#create(key);
      drawFaces(node, faces(item, camera.yaw), at);
      drawState(node, item.region);
      drawLabel(node, item, at);
      this.#putAfter(previous, node.shape);
      previous = node.shape;
    }
    for (const [key, node] of this.nodes) {
      if (placed.has(key)) continue;
      this.nodes.delete(key);
      leave(node.shape, 450);
      leave(node.label, 450);
    }
  }

  // Moving a node drops its hover and focus: only when the order changed.
  #putAfter(previous, shape) {
    let expected = previous ? previous.nextSibling : this.planes.firstChild;
    while (expected?.classList.contains("leaving"))
      expected = expected.nextSibling;
    if (expected !== shape) this.planes.insertBefore(shape, expected);
  }

  #create(key) {
    const face = (name) => svg("polygon", { class: name });
    const node = {
      side: face("side"),
      front: face("front"),
      top: face("top"),
      smoke: face("smoke"),
      shine: svg("polyline", { class: "shine" }),
      plate: svg("rect", { class: "plate", rx: 3 }),
      title: svg("text", { class: "title" }),
      sub: svg("text", { class: "sub" }),
    };
    const { side, front, top, smoke, shine, plate, title, sub } = node;
    const button = { tabindex: 0, role: "button", "data-key": key };
    node.shape = svg("g", button, side, front, top, smoke, shine);
    node.label = svg("g", { "data-key": key }, plate, title, sub);
    this.labels.append(node.label);
    this.nodes.set(key, node);
    return node;
  }
}

function drawFaces(node, corners, at) {
  const onScreen = (point) => at(point).slice(0, 2);
  const text = (point) =>
    onScreen(point)
      .map((v) => v.toFixed(1))
      .join(",");
  for (const [name, points] of Object.entries(corners))
    node[name].setAttribute("points", points.map(text).join(" "));
}

function drawState(node, region) {
  const name = classes(
    "region",
    region.tone && "tone-" + region.tone,
    region.role && "role-" + region.role,
    (region.active || region.lit) && "lit",
    region.active && "busy",
    region.selected && "selected",
    region.dim && "dim",
    region.empty && "empty",
  );
  node.shape.setAttribute("class", name);
  node.label.setAttribute("class", name);
  node.shape.setAttribute("aria-label", `${region.title}, ${region.sub}`);
}

function drawLabel(node, { region, x0, x1, y, z0, z1 }, at) {
  const [cx, cy] = at([(x0 + x1) / 2, y, z0 + (z1 - z0) * 0.42]);
  const [left, right] = [at([x0, y, 0]), at([x1, y, 0])];
  const room = Math.hypot(right[0] - left[0], right[1] - left[1]);
  const tall = Math.abs(at([0, y, z1])[1] - at([0, y, z0])[1]);
  const detail = region.active && region.extra ? region.extra : region.sub;
  const title = shorten(region.title, room, 14);
  const sub = room > 80 && tall > 40 ? shorten(detail, room, 11) : "";
  node.title.textContent = title;
  node.sub.textContent = sub;
  const text = Math.max(title.length * 8.2, sub.length * 6.2) + 20;
  const width = Math.max(0, Math.min(room - 4, text));
  const height = sub ? 40 : 24;
  const [x, top] = [cx - width / 2, cy - height / 2];
  setAttributes(node.plate, { x, y: top, width, height });
  setAttributes(node.title, { x: cx, y: cy - (sub ? 4 : -5) });
  setAttributes(node.sub, { x: cx, y: cy + 13 });
}
