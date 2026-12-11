// Asking the dashboard: JSON both ways, and the page's token on every request that changes
// something. A failure rejects with an Error whose message is a sentence to show: the answer's
// own `error`, or NOT_ANSWERING. A request whose answer has not fully come within
// ANSWER_WITHIN_MS is given up, as not answering.

const NOT_ANSWERING = "The dashboard is not answering.";
const ANSWER_WITHIN_MS = 10_000;

function token() {
  const meta = document.querySelector('meta[name="cats-eye-token"]');
  return meta === null ? "" : meta.content;
}

// How long an answer may take. A test may make it shorter with <html data-answer-within-ms>.
function answerWithin() {
  const set = Number(document.documentElement.dataset.answerWithinMs);
  return set > 0 ? set : ANSWER_WITHIN_MS;
}

async function ask(path, options) {
  const giveUp = new AbortController();
  const timer = window.setTimeout(() => giveUp.abort(), answerWithin());
  try {
    let answer;
    try {
      answer = await fetch(path, { cache: "no-store", ...options, signal: giveUp.signal });
    } catch {
      throw new Error(NOT_ANSWERING);
    }
    let body = null;
    try {
      body = await answer.json();
    } catch {
      body = null; // not JSON, or given up while it came: not an answer from the dashboard
    }
    if (!answer.ok || body === null) {
      const said = body !== null && typeof body.error === "string" ? body.error : NOT_ANSWERING;
      throw new Error(said);
    }
    return body;
  } finally {
    window.clearTimeout(timer);
  }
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
