// Choices remembered in this browser.

export function load(name, fallback) {
  try {
    return localStorage.getItem("mesh." + name) ?? fallback;
  } catch {
    return fallback;
  }
}

export function save(name, value) {
  try {
    localStorage.setItem("mesh." + name, value);
  } catch {
    // A private window: the choice lasts until it is closed.
  }
}
