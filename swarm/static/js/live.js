// The live connection. A hidden tab costs nothing: no stream, no animation.

import { fixture } from "./fixtures.js";

const STALE_MS = 6000;
const RETRY_MS = 5000;

// `on` has state(snapshot), problem(message) and hidden().
export function follow(on, fixtureSize) {
  const open = fixtureSize
    ? () => playFixture(on, fixtureSize)
    : () => openStream(on);
  let close = document.hidden ? () => {} : open();
  document.addEventListener("visibilitychange", () => {
    close();
    if (document.hidden) on.hidden();
    else close = open();
  });
}

function playFixture(on, size) {
  let tick = 0;
  const show = () => on.state(fixture(size, tick++));
  show();
  const timer = setInterval(show, 1500);
  return () => clearInterval(timer);
}

// Returns a function that closes the stream.
function openStream(on) {
  let heard = 0;
  let source = null;
  let retry = null;
  const connect = () => {
    source = new EventSource("/api/stream");
    source.addEventListener("state", (event) => {
      heard = Date.now();
      on.state(JSON.parse(event.data));
    });
    source.addEventListener("unavailable", (event) => {
      heard = Date.now();
      on.problem(event.data + ".");
    });
    source.onerror = () => {
      heard = 0;
      on.problem("Lost the dashboard server; reconnecting.");
      // The browser retries by itself, except after an HTTP error.
      if (source.readyState === EventSource.CLOSED)
        retry = setTimeout(connect, RETRY_MS);
    };
  };
  connect();
  const watch = setInterval(() => {
    if (heard && Date.now() - heard > STALE_MS) on.problem("No fresh data.");
  }, 2000);
  return () => {
    clearInterval(watch);
    clearTimeout(retry);
    source.close();
  };
}
