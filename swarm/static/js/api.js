// Requests to the dashboard's server.

const HEADERS = { "content-type": "application/json", "x-swarm": "1" };

// A refusal as one sentence. Invalid fields come as a list.
function problem(detail) {
  if (typeof detail === "string") return detail;
  const [first] = Array.isArray(detail) ? detail : [];
  if (!first) return "The server refused the request.";
  const where = first.loc.filter((part) => part !== "body").join(" › ");
  return `${where}: ${first.msg}`;
}

async function request(path, body) {
  const post = { method: "POST", headers: HEADERS, body: JSON.stringify(body) };
  const response = await fetch(path, body ? post : {});
  const text = await response.text();
  let data = null;
  try {
    data = JSON.parse(text);
  } catch {
    // An error page, or a sign-in prompt that was dismissed.
  }
  return { ok: response.ok && data !== null, status: response.status, data };
}

export async function call(path, body) {
  const { ok, status, data } = await request(path, body);
  if (ok) return data;
  throw new Error(data ? problem(data.detail) : `HTTP error ${status}`);
}

// Failed checks are an answer too: { checks }, without a task id.
export async function createTask(body) {
  const { ok, status, data } = await request("/api/tasks", body);
  if (ok || data?.checks) return data;
  throw new Error(data ? problem(data.detail) : `HTTP error ${status}`);
}
