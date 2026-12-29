// The curves joining regions, and the dots that travel along them. A curve is
// { d, ends }: an SVG path and the two points it joins.

import { classes, leave, motionReduced, setAttributes, svg } from "./dom.js";

const MAX_DOTS = 24;
const TRAVEL_MS = 900;

export class Wires {
  constructor(layer, portRadius) {
    this.layer = layer;
    this.portRadius = portRadius;
    this.links = new Map();
  }

  // Draws exactly these links. `curveOf` returns null for one with no place.
  sync(links, curveOf) {
    const seen = new Set();
    for (const link of links) {
      const curve = curveOf(link.from, link.to);
      if (!curve) continue;
      const id = link.from + "|" + link.to;
      seen.add(id);
      this.#draw(this.links.get(id) ?? this.#create(id), link, curve);
    }
    for (const [id, node] of this.links) {
      if (seen.has(id)) continue;
      this.links.delete(id);
      leave(node.group, 700);
    }
  }

  #create(id) {
    const port = () => svg("circle", { r: this.portRadius, class: "port" });
    const base = svg("path", { class: "wire" });
    const flow = svg("path", { class: "flow" });
    const ends = [port(), port()];
    const node = { base, flow, ends, group: svg("g", {}, base, flow, ...ends) };
    this.layer.append(node.group);
    this.links.set(id, node);
    return node;
  }

  #draw(node, link, curve) {
    const name = classes(
      "link",
      link.active && "active",
      link.emphasized && "emphasized",
      link.dim && "dim",
    );
    node.group.setAttribute("class", name);
    node.base.setAttribute("d", curve.d);
    node.flow.setAttribute("d", curve.d);
    curve.ends.forEach(([cx, cy], i) =>
      setAttributes(node.ends[i], { cx, cy }),
    );
  }
}

// Sends one message along a curve.
export function pulse(layer, curve, color) {
  if (!curve) return;
  const path = svg("path", { d: curve.d, class: "trail " + color });
  layer.append(path);
  travel(layer, path, color);
  setTimeout(() => path.remove(), 1800);
}

function travel(layer, path, color) {
  const crowded = layer.querySelectorAll(".particle").length > MAX_DOTS;
  if (motionReduced() || document.hidden || crowded) return;
  const dot = svg("circle", { r: 5, class: "particle " + color });
  layer.append(dot);
  const start = performance.now();
  const length = path.getTotalLength();
  requestAnimationFrame(function step(now) {
    const t = Math.min(1, Math.max(0, (now - start) / TRAVEL_MS));
    const { x, y } = path.getPointAtLength(length * t);
    setAttributes(dot, { cx: x, cy: y });
    if (t < 1 && dot.isConnected) requestAnimationFrame(step);
    else dot.remove();
  });
}
