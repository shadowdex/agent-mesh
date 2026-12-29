// The line icons and the role marks.

import { svg } from "./dom.js";
import { roleClass } from "./roles.js";

const DOT = "a1.5 1.5 0 1 0 .01 0";
const ICONS = {
  layers: "M12 3 3 8l9 5 9-5zM3 13l9 5 9-5",
  code: "M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-5-5",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6zM9 12l2 2 4-4",
  box: "M12 3l9 4.5v9L12 21l-9-4.5v-9zM3 7.5l9 4.5 9-4.5M12 12v9",
  cube: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9",
  branch: `M7 4v16M7 14c6 0 10-2 10-7M7 4${DOT}M17 7${DOT}M7 20${DOT}`,
  check: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM8 12l3 3 5-6",
  database:
    "M4 6c0-4 16-4 16 0s-16 4-16 0v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0",
  tool: "M14 6a4 4 0 0 0 5 5l-9 9a2.1 2.1 0 0 1-3-3l9-9",
};
const CELLS = [
  [0, 0],
  [2, 0],
  [1, 1],
  [0, 2],
  [2, 2],
];

const picture = (kind, viewBox, size, ...shapes) =>
  svg(
    "svg",
    { viewBox, width: size, height: size, class: kind, "aria-hidden": "true" },
    ...shapes,
  );

export function icon(name, size = 18) {
  const path = svg("path", { d: ICONS[name] ?? ICONS.cube });
  return picture("icon", "0 0 24 24", size, path);
}

// A small checker mark in the role's colour.
export function glyph(role, size = 18) {
  const cells = CELLS.map(([x, y]) =>
    svg("rect", { x: x * 3, y: y * 3, width: 3, height: 3 }),
  );
  return picture("glyph role-" + roleClass(role), "0 0 9 9", size, ...cells);
}
