// Asking the dashboard: JSON both ways, and the page's token on every request that changes
// something. A failure rejects with an Error whose message is a sentence to show: the answer's
// own `error`, or NOT_ANSWERING. Its `status` is the answer's HTTP status, or 0 when no answer
// came. Its `answered` is true only when the dashboard's JSON carried that `error`: false for no
// answer, a timeout, or an answer that is not the dashboard's JSON. A request whose answer has
// not fully come within ANSWER_WITHIN_MS is given up, as not answering; a POST that is known to
// take longer (sending a test email, doctor's checks) may be given a longer wait of its own.

export const NOT_ANSWERING = "The dashboard is not answering.";
const ANSWER_WITHIN_MS = 10_000;

function failure(message, status, answered) {
  const failed = new Error(message);
  failed.status = status;
  failed.answered = answered;
  return failed;
}

function token() {
  const meta = document.querySelector('meta[name="cats-eye-token"]');
  return meta === null ? "" : meta.content;
}

// How long an answer may take. A test may make it shorter with <html data-answer-within-ms>.
function answerWithin() {
  const set = Number(document.documentElement.dataset.answerWithinMs);
  return set > 0 ? set : ANSWER_WITHIN_MS;
}

async function ask(path, options, within = answerWithin()) {
  const giveUp = new AbortController();
  const timer = window.setTimeout(() => giveUp.abort(), within);
  try {
    let answer;
    try {
      answer = await fetch(path, { cache: "no-store", ...options, signal: giveUp.signal });
    } catch {
      throw failure(NOT_ANSWERING, 0, false);
    }
    let body = null;
    try {
      body = await answer.json();
    } catch {
      body = null; // not JSON, or given up while it came: not an answer from the dashboard
    }
    if (!answer.ok || body === null) {
      const said = body !== null && typeof body.error === "string";
      throw failure(said ? body.error : NOT_ANSWERING, answer.status, said);
    }
    return body;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function get(path) {
  return ask(path, { headers: { Accept: "application/json" } });
}

// `within`: how many milliseconds the answer may take, when it is not the usual 10 seconds.
export async function post(path, body, { within } = {}) {
  return ask(
    path,
    {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-Cats-Eye-Token": token(),
      },
      body: JSON.stringify(body),
    },
    within ?? answerWithin(),
  );
}
