// A small perspective camera: rotate (yaw, pitch), then project. No DOM.

export const DEFAULT_CAMERA = { yaw: 12, pitch: 26, zoom: 1, panX: 0, panY: 0 };
// Pitch never goes level or below, so layers cannot swap order or hide each
// other.
const LIMITS = { yaw: [-28, 28], pitch: [16, 36], zoom: [0.4, 3] };
const MARGIN = { left: 170, right: 40, top: 50, bottom: 60 };
const FOCAL = 3200;
const clamp = (value, [low, high]) => Math.min(high, Math.max(low, value));
const radians = (degrees) => (degrees * Math.PI) / 180;

export function constrain(camera) {
  const limited = Object.entries(LIMITS).map(([name, range]) => [
    name,
    clamp(camera[name], range),
  ]);
  return { ...camera, ...Object.fromEntries(limited) };
}

export function rotate([x, y, z], camera) {
  const yaw = radians(camera.yaw);
  const pitch = radians(camera.pitch);
  const across = x * Math.cos(yaw) + z * Math.sin(yaw);
  const towards = z * Math.cos(yaw) - x * Math.sin(yaw);
  return [
    across,
    y * Math.cos(pitch) - towards * Math.sin(pitch),
    y * Math.sin(pitch) + towards * Math.cos(pitch),
  ];
}

export function project(point, camera, view) {
  const [x, up, depth] = rotate(point, camera);
  const scale = (FOCAL / (FOCAL - depth)) * view.scale * camera.zoom;
  return [
    view.x + x * scale + camera.panX,
    view.y - up * scale + camera.panY,
    depth,
  ];
}

// The scale and centre that make the points fill a screen, seen at the
// camera's angles.
export function fit(
  points,
  width,
  height,
  margin = MARGIN,
  camera = DEFAULT_CAMERA,
) {
  const angles = { ...camera, zoom: 1, panX: 0, panY: 0 };
  const flat = points.map((p) => project(p, angles, { scale: 1, x: 0, y: 0 }));
  const span = (axis) => {
    const values = flat.map((point) => point[axis]);
    const low = Math.min(...values);
    const size = Math.max(...values) - low;
    return { size, middle: low + size / 2 };
  };
  const [x, y] = [span(0), span(1)];
  const roomX = width - margin.left - margin.right;
  const roomY = height - margin.top - margin.bottom;
  const scale = Math.max(0.1, Math.min(roomX / x.size, roomY / y.size));
  return {
    scale,
    x: margin.left + roomX / 2 - x.middle * scale,
    y: margin.top + roomY / 2 - y.middle * scale,
  };
}
