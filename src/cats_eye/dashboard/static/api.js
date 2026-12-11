// Asking the dashboard: JSON both ways, and the page's token on every request that changes
// something. A failure rejects with an Error whose message is a sentence to show: the answer's
// own `error`, or NOT_ANSWERING.

const NOT_ANSWERING = "The dashboard is not answering.";

function token() {
  const meta = document.querySelector('meta[name="cats-eye-token"]');
  return meta === null ? "" : meta.content;
}

async function ask(path, options) {
  let answer;
  try {
    answer = await fetch(path, { cache: "no-store", ...options });
  } catch {
    throw new Error(NOT_ANSWERING);
  }
  let body = null;
  try {
    body = await answer.json();
  } catch {
    body = null; // not JSON: not an answer from the dashboard's own routes
  }
  if (!answer.ok || body === null) {
    const said = body !== null && typeof body.error === "string" ? body.error : NOT_ANSWERING;
    throw new Error(said);
  }
  return body;
}

export async function get(path) {
  return ask(path, { headers: { Accept: "application/json" } });
}

export async function post(path, body) {
  return ask(path, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "X-Cats-Eye-Token": token(),
    },
    body: JSON.stringify(body),
  });
}
