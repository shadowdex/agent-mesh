// Dates and durations as text.

export function duration(seconds) {
  if (seconds == null) return "";
  const s = Math.round(seconds);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

const dateOf = (seconds) => new Date(seconds * 1000);

export const time = (seconds) =>
  seconds ? dateOf(seconds).toLocaleTimeString([], { hour12: false }) : "";
export const stamp = (seconds) =>
  seconds ? dateOf(seconds).toLocaleString("sv-SE") : "";

// The time today, with the date for anything older.
export function when(seconds) {
  if (!seconds) return "";
  const today = new Date().toDateString();
  if (dateOf(seconds).toDateString() === today) return time(seconds);
  return stamp(seconds).slice(0, 16);
}
