// The dialog before a change. It says what a request would do, as the rules and the plan say it
// (POST /api/preview), with the preview's warning on a line of its own when it has one, sends it
// only when "Do it" is pressed (POST /api/requests), and then says what was done. Its words are in
// the page (base.html); its lines come from the dashboard.
//
// A move of today's run can also be made from now on: its dialog asks "Just today" or "From now
// on" in place of "Do it", and "From now on" says what that request would do in the same dialog
// before "Do it" sends it. Refused, or with no answer, it says why above "Just today" and
// "Cancel".
//
// A request refused with 403 carries a token an earlier start of the dashboard gave the page:
// when the day's document says the dashboard has started again since, the dialog says so and the
// page reloads when the dialog closes. A page's requests that do not go through the dialog (the
// settings page's mail and checks) say it with `failureWords`.
import { get, post } from "./api.js";
import { make } from "./dom.js";

// Sent on `document` once a request has gone to the dashboard, whatever came of it.
export const SENT = "cats-eye-sent";
// How long a page that is not in the dialog shows that the dashboard has restarted before it
// reloads: the home page's pace.
const RELOAD_AFTER_MS = 3000;

// The parts of the dialog that are shown or hidden, by id.
const PARTS = [
  "ask-lines",
  "ask-warning",
  "ask-refusal",
  "ask-restarted",
  "ask-failed",
  "ask-unsure",
  "ask-outcome",
  "ask-today",
  "ask-always",
  "ask-do",
  "ask-cancel",
  "ask-close",
];

// Where the dialog asks what a request would do and then sends it, unless the caller gives its own.
const DIALOG_ROUTES = { preview: "/api/preview", send: "/api/requests" };

let reloadOnClose = false;
let inUse = false; // an ask is under way: from its dialog's opening to its end

function byId(id) {
  return document.getElementById(id);
}

// Only these parts are shown.
function showOnly(...ids) {
  for (const id of PARTS) byId(id).hidden = !ids.includes(id);
}

function listed(id, lines) {
  byId(id).replaceChildren(...lines.map((line) => make("li", "", line)));
}

// The start of the dashboard that gave the page its token.
function pageBoot() {
  const meta = document.querySelector('meta[name="cats-eye-boot"]');
  return meta === null ? "" : meta.content;
}

async function restartedSince() {
  try {
    return (await get("/api/day")).boot !== pageBoot();
  } catch {
    return false; // no answer: nothing is known of a restart
  }
}

// True when the request failed because the dashboard has restarted since it gave the page its
// token: it was refused (403), and the day's document comes from a later start.
async function restartedBy(error) {
  return error.status === 403 && (await restartedSince());
}

// For a request a page sends without the dialog: when it failed because the dashboard has
// restarted, the dialog's sentence for that, and the page reloads a moment later; otherwise the
// failure's own sentence.
export async function failureWords(error) {
  if (!(await restartedBy(error))) return error.message;
  window.setTimeout(reloadWhenFree, RELOAD_AFTER_MS);
  return byId("ask-restarted").textContent;
}

// Whether a failed request got no answer at all, not even a refusal: when it was the request that
// makes the change, the change may still be made.
function noAnswer(error) {
  return !error.answered && error.status === 0;
}

// The same for the request that makes the change itself, as lines: with no answer to it
// (`noAnswer`), the dialog's sentence that the change may still be made comes first.
export async function sentFailureWords(error) {
  const words = await failureWords(error);
  if (!noAnswer(error)) return [words];
  return [byId("ask-unsure").textContent, words];
}

// Says why a request failed: the dashboard has restarted, the change may have been made, or the
// failure's own sentence, which `buttons` follow (Close unless given). Nothing, when the dialog
// was closed meanwhile. `sent`: the failed ask was the request itself; with no answer to it
// (`noAnswer`), the change may be made.
async function sayFailed(error, isClosed, { sent = false, buttons = ["ask-close"] } = {}) {
  const restarted = await restartedBy(error);
  if (isClosed()) return;
  if (restarted) {
    reloadOnClose = true;
    showOnly("ask-restarted", "ask-close");
  } else if (sent && noAnswer(error)) {
    showOnly("ask-unsure", "ask-close");
  } else {
    byId("ask-failed").textContent = error.message;
    showOnly("ask-failed", ...buttons);
  }
}

// Reload the page: at once when no ask is under way, else when it ends.
export function reloadWhenFree() {
  if (inUse) reloadOnClose = true;
  else window.location.reload();
}

// Shows the dialog titled `title` with what the request `body` would do, and sends it on "Do it".
// Resolves when the dialog is closed after the outcome is shown: true when the request was done,
// as the answer to it says. However the dialog is closed while the request is on its way (Escape
// cannot be held off for good), the answer opens it again with the outcome. Closed before "Do it",
// it resolves to false.
//
// With `always`, the same change from now on: the dialog offers "Just today", which sends `body`,
// and "From now on", which says what `always` would do and then sends it on "Do it". When that is
// refused or gets no answer, "Just today" is offered again, with "Cancel".
//
// `routes` is where the preview and the request go; `previewBody`, when given, is what the preview
// is sent in place of `body` (a request that holds a value the preview must never carry).
export function ask(
  title,
  body,
  { always = null, routes = DIALOG_ROUTES, previewBody = null } = {},
) {
  const dialog = byId("ask");
  if (inUse) return Promise.resolve(false);
  inUse = true;
  byId("ask-title").textContent = title;
  listed("ask-lines", []);
  listed("ask-outcome", []);
  showOnly("ask-lines", "ask-cancel");
  dialog.showModal();

  return new Promise((resolve) => {
    let closed = false; // the ask has ended
    let sending = false;
    let done = false;
    let toSend = body; // what "Do it" sends
    const listening = new AbortController();
    const { signal } = listening;
    const close = () => dialog.close();
    byId("ask-cancel").addEventListener("click", close, { signal });
    byId("ask-close").addEventListener("click", close, { signal });
    // Escape cancels, but not while the request is on its way: its outcome is still to say.
    dialog.addEventListener("cancel", (event) => sending && event.preventDefault(), { signal });
    dialog.addEventListener(
      "close",
      () => {
        if (sending) return; // the answer opens it again
        closed = true;
        inUse = false;
        listening.abort();
        resolve(done);
        if (reloadOnClose) window.location.reload();
      },
      { signal },
    );
    const send = async (sent) => {
      sending = true;
      showOnly("ask-lines");
      try {
        const answer = await post(routes.send, sent);
        done = answer.outcome === "done";
        listed("ask-outcome", answer.lines);
        showOnly("ask-outcome", "ask-close");
      } catch (error) {
        await sayFailed(error, () => false, { sent: true });
      } finally {
        sending = false;
        if (!dialog.open) dialog.showModal(); // closed while it was on its way
        // "Do it" hid itself with the focus on it: the focus goes to Close, once it is shown.
        if (!byId("ask-close").hidden) byId("ask-close").focus();
        document.dispatchEvent(new CustomEvent(SENT));
      }
    };
    byId("ask-do").addEventListener("click", () => send(toSend), { signal });
    byId("ask-today").addEventListener("click", () => send(body), { signal });

    // What `asked` would do, with `buttons` and Cancel; refused, or with no answer, why, with
    // `otherwise`.
    const preview = (asked, buttons, otherwise) =>
      post(routes.preview, asked).then(
        (answer) => {
          if (closed) return;
          if (answer.refusal !== null) {
            byId("ask-reason").textContent = answer.refusal;
            showOnly("ask-refusal", ...otherwise);
          } else {
            const warning = typeof answer.warning === "string" ? answer.warning : null;
            listed("ask-lines", answer.lines);
            byId("ask-warning").textContent = warning ?? "";
            showOnly("ask-lines", ...buttons, "ask-cancel", ...(warning === null ? [] : ["ask-warning"]));
          }
        },
        (error) => sayFailed(error, () => closed, { buttons: otherwise }),
      );
    byId("ask-always").addEventListener(
      "click",
      () => {
        toSend = always;
        listed("ask-lines", []);
        showOnly("ask-lines");
        // "From now on" hid itself with the focus on it: the focus goes to Cancel, or Close.
        preview(always, ["ask-do"], ["ask-today", "ask-cancel"]).then(() => {
          if (!closed) (byId("ask-cancel").hidden ? byId("ask-close") : byId("ask-cancel")).focus();
        });
      },
      { signal },
    );

    preview(previewBody ?? body, always === null ? ["ask-do"] : ["ask-today", "ask-always"], ["ask-close"]);
  });
}
