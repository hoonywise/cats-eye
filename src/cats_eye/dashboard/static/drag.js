// Dragging a run on the timeline to a new time (the main design, section 9). A piece the day's
// document says can be dragged (its `drag`) is pressed and moved: its new moment is where its run
// is drawn (`drag.at`) plus how far the pointer has moved, turned into time by the hours shown,
// rounded to the document's step (`drag.step_s`), never before `drag.min_at` and never after the
// last step of those hours. Each new moment is asked of the dashboard (POST /api/preview), and the
// day its answer carries is drawn as a preview, with a bubble that says the time and the run's
// words; one ask is on its way at a time, and the next is for the latest moment. Let go, the page
// asks the answer's question, "just today or from now on", and sends what is chosen. A piece that
// cannot be dragged says why (`no_drag`) when pressed. Every word and time comes from the
// documents or the page (home.html).
//
// While a run is dragged and while its question is open, the home page holds its timeline
// (`pause`) and draws the rest of the page as ever; putting everything back draws the latest day
// on the timeline again (`resume`).
import { post } from "./api.js";
import { failureWords, sentFailureWords, SENT } from "./dialog.js";
import { make } from "./dom.js";
import { drawActual, drawPreview, pause, resume, resumeWithNext } from "./home.js";
import { lengthOf, pieceOf, rangeOn } from "./timeline.js";

const STARTS_AFTER_PX = 4; // a press becomes a drag once the pointer has moved this far across
const HINT_MS = 3000; // how long the reason a piece cannot be dragged is shown
const ABOVE_PX = 6; // the bubble's bottom, above the piece
const BESIDE_PX = 8; // the question, below the piece
const EDGE_PX = 8; // the bubble and the question keep this far inside the window

// The parts of the question that are shown or hidden, by id.
const POP_PARTS = [
  "pop-question",
  "pop-lines",
  "pop-refusal",
  "pop-failed",
  "pop-outcome",
  "pop-today",
  "pop-always",
  "pop-do",
  "pop-cancel",
  "pop-close",
];

function byId(id) {
  return document.getElementById(id);
}

const timeline = byId("timeline");
const app = document.querySelector(".ce-app");
const bubble = byId("bubble");
const pop = byId("pop");

let dragged = null; // the press, or the drag, under way: see `press`
let asked = null; // the question open after a drop: { drag, retime, busy }
let hintTimer = null;
let swallowClick = false; // a drag has just ended: the click its release makes opens no pane
let onItsWay = 0; // the asks on their way, of any drag (see `saysAsking`)

// ---------------------------------------------------------------- the bubble

function bubbleSays(text, refusal = null) {
  byId("bubble-text").textContent = text;
  byId("bubble-text").hidden = refusal !== null;
  byId("bubble-reason").textContent = refusal ?? "";
  byId("bubble-refusal").hidden = refusal === null;
  bubble.hidden = false;
}

// The bubble's middle at `x`, its bottom at `bottom`, inside the window.
function placeBubble(x, bottom) {
  const half = bubble.offsetWidth / 2;
  const left = Math.max(half + EDGE_PX, Math.min(window.innerWidth - half - EDGE_PX, x));
  bubble.style.left = `${left}px`;
  bubble.style.top = `${bottom}px`;
}

function hideBubble() {
  window.clearTimeout(hintTimer);
  bubble.hidden = true;
}

// The reason a piece cannot be dragged, above the place pressed, for a moment.
function hint(event, reason) {
  bubble.removeAttribute("aria-live"); // a status: the reason is read out
  bubbleSays(reason);
  placeBubble(event.clientX, event.target.getBoundingClientRect().top - ABOVE_PX);
  window.clearTimeout(hintTimer);
  hintTimer = window.setTimeout(hideBubble, HINT_MS);
}

// ---------------------------------------------------------------- the drag

function rowOf(key) {
  return timeline.querySelector(`.ce-row[data-job="${CSS.escape(key)}"]`);
}

// The drawn marks of the run dragged: in its row, the piece that is dragged from the same slot.
function marksOf(drag) {
  const row = rowOf(drag.key);
  if (row === null) return [];
  return [...row.querySelectorAll(".ce-track > *")].filter(
    (shape) => pieceOf(shape)?.drag?.from_at === drag.drag.from_at,
  );
}

function asText(ms) {
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z"); // as clock.to_text writes it
}

function moveOf(drag) {
  const args = { from_at: drag.drag.from_at, to_at: asText(drag.moment) };
  return { kind: "move", job: drag.key, args };
}

// The moment the pointer, `dx` pixels from where it pressed, puts the run at. Within half a step of
// where it pressed, the run's own `at` (which need not be a whole step: it can be put back). Never
// on the other side of `at` from the pointer: when the hours allowed on its side (`earliest` to
// `latest`) leave no step there, the run stays at `at`.
function momentAt(drag, dx) {
  const length = lengthOf(drag.range, dx, drag.width);
  if (Math.abs(length) < drag.step / 2) return drag.at;
  const moment = Math.round((drag.at + length) / drag.step) * drag.step;
  const allowed = Math.max(drag.earliest, Math.min(drag.latest, moment));
  return length > 0 ? Math.max(drag.at, allowed) : Math.min(drag.at, allowed);
}

// A press on a piece: one that can be dragged waits to see whether the pointer moves; one that
// cannot says why. Nothing is pressed while a drag or its question is under way. Only the pointer
// that pressed drives the drag (`pointer`): another finger's moves and lifts are not its own.
function press(event) {
  if (event.button !== 0 || dragged !== null || asked !== null) return;
  const piece = pieceOf(event.target);
  if (piece === null) return;
  if (piece.drag === undefined) {
    hint(event, piece.no_drag);
    return;
  }
  const track = event.target.closest(".ce-track");
  const row = event.target.closest(".ce-row[data-job]");
  const range = rangeOn(timeline);
  if (track === null || row === null || range === null) return;
  event.preventDefault(); // no text is picked while dragging
  const at = Date.parse(piece.drag.at);
  const end = Date.parse(range.end);
  const step = piece.drag.step_s * 1000; // a dragged run goes to a whole step
  dragged = {
    key: row.dataset.job,
    drag: piece.drag,
    pointer: event.pointerId,
    x0: event.clientX,
    range, // the hours shown when it was pressed: the preview is drawn in them too
    width: track.clientWidth,
    at,
    step,
    earliest: Date.parse(piece.drag.min_at),
    latest: (Math.ceil(end / step) - 1) * step, // the last step before the end
    moved: false,
    moment: at,
    asking: false, // an ask is on its way: no other is sent until it is answered
    answer: null, // the latest: { moment, answer } or { moment, error }, for the moment asked
    dropped: false,
  };
}

// Whether `event` is from the pointer that pressed the drag under way, while it is held.
function ofTheDrag(event) {
  return dragged !== null && !dragged.dropped && event.pointerId === dragged.pointer;
}

function follow(event) {
  if (!ofTheDrag(event)) return;
  const drag = dragged;
  const dx = event.clientX - drag.x0;
  if (!drag.moved) {
    if (Math.abs(dx) < STARTS_AFTER_PX) return;
    drag.moved = true;
    pause();
    hideBubble();
    bubble.setAttribute("aria-live", "off"); // not read out at every step: the question is
    document.body.classList.add("dragging");
  }
  drag.x = event.clientX;
  if (!bubble.hidden) placeBubbleOver(drag);
  const moment = momentAt(drag, dx);
  if (moment === drag.moment) return;
  drag.moment = moment;
  askAbout(drag);
}

function placeBubbleOver(drag) {
  const track = rowOf(drag.key)?.querySelector(".ce-track");
  if (track) placeBubble(drag.x, track.getBoundingClientRect().top - ABOVE_PX);
}

// What the move to the drag's moment would do. One ask is on its way at a time: a moment reached
// meanwhile is only remembered (`drag.moment`), and the answer to the ask on its way asks about
// the latest moment when it is not the one answered.
function askAbout(drag) {
  if (drag.asking) return;
  drag.asking = true;
  const moment = drag.moment;
  saysAsking(1);
  post("/api/preview", moveOf(drag))
    .then(
      (answer) => heard(drag, { moment, answer }),
      (error) => heard(drag, { moment, error }),
    )
    .finally(() => saysAsking(-1));
}

// While an ask is on its way, `.ce-app` has `data-asking`: once it has none, the answer for the
// latest moment is drawn (an answer for an earlier one asks again before its ask is counted done).
// The browser tests wait on it.
function saysAsking(change) {
  onItsWay += change;
  app.toggleAttribute("data-asking", onItsWay > 0);
}

function heard(drag, got) {
  if (drag !== dragged) return; // the drag has ended
  drag.asking = false;
  drag.answer = got;
  const stale = got.moment !== drag.moment;
  if (stale) askAbout(drag);
  // Let go, the question must name the time it was let go at: that answer is waited for.
  if (stale && drag.dropped) return;
  if (got.error !== undefined || got.answer.refusal !== null) {
    drawActual(drag.range); // no day is shown for a time the pointer is not on
    app.classList.remove("previewing");
    if (got.error !== undefined) bubbleSays(got.error.message);
    else bubbleSays("", got.answer.refusal);
  } else {
    drawPreview(got.answer.day, drag.range);
    app.classList.add("previewing");
    const row = got.answer.day.rows.find((found) => found.key === drag.key);
    const piece = row?.pieces.find((found) => found.drag?.from_at === drag.drag.from_at);
    bubbleSays(piece === undefined ? got.answer.to_label : `${got.answer.to_label} · ${piece.words}`);
  }
  placeBubbleOver(drag);
  if (drag.dropped) settle(drag);
}

function letGo(event) {
  if (!ofTheDrag(event)) return;
  const drag = dragged;
  if (!drag.moved) {
    dragged = null; // a click: it opens the job's pane, as ever
    return;
  }
  swallowClick = true;
  document.body.classList.remove("dragging");
  drag.dropped = true;
  drag.x = event.clientX;
  settle(drag);
}

// Let go where it started, or with a refusal: everything is put back. With no answer yet for the
// moment it was let go at, that answer settles it, however many came before (the ask on its way,
// or the one sent once it is answered, is for that moment); with no ask on its way, everything is
// put back. Otherwise the question is asked.
function settle(drag) {
  if (drag.moment === drag.at) {
    putBack();
    return;
  }
  const got = drag.answer;
  if (got === null || got.moment !== drag.moment) {
    if (!drag.asking) putBack(); // nothing will answer for it
    return;
  }
  if (got.error !== undefined || got.answer.refusal !== null) {
    putBack();
    return;
  }
  openQuestion(drag, got.answer);
}

function putBack() {
  dragged = null;
  asked = null;
  hideBubble();
  pop.hidden = true;
  document.body.classList.remove("dragging");
  endPreview();
}

function endPreview() {
  app.classList.remove("previewing");
  resume();
}

// ---------------------------------------------------------------- the question

function showOnly(...ids) {
  for (const id of POP_PARTS) byId(id).hidden = !ids.includes(id);
}

function listed(id, lines) {
  byId(id).replaceChildren(...lines.map((line) => make("li", "", line)));
}

function openQuestion(drag, answer) {
  dragged = null;
  asked = { drag, retime: null, busy: false };
  hideBubble();
  byId("pop-question").textContent = answer.question;
  listed("pop-lines", answer.lines);
  showOnly("pop-question", "pop-lines", "pop-today", "pop-always", "pop-cancel");
  pop.hidden = false;
  placePop(drag);
  byId("pop-today").focus();
}

// Below the run's piece in the preview, or above it when there is no room below; inside the
// window. Where it was let go when the piece is not drawn.
function placePop(drag) {
  const edges = marksOf(drag).map((shape) => shape.getBoundingClientRect());
  const middle = window.innerHeight / 2;
  const fallback = { left: drag.x, top: middle, bottom: middle };
  const piece = edges.length === 0 ? fallback : {
    left: Math.min(...edges.map((edge) => edge.left)),
    top: Math.min(...edges.map((edge) => edge.top)),
    bottom: Math.max(...edges.map((edge) => edge.bottom)),
  };
  const width = pop.offsetWidth;
  const height = pop.offsetHeight;
  let top = piece.bottom + BESIDE_PX;
  if (top + height > window.innerHeight - EDGE_PX) top = piece.top - BESIDE_PX - height;
  top = Math.max(EDGE_PX, Math.min(window.innerHeight - height - EDGE_PX, top));
  const left = Math.max(EDGE_PX, Math.min(window.innerWidth - width - EDGE_PX, piece.left));
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

function closeQuestion() {
  asked = null;
  pop.hidden = true;
}

// Sends `body`. Done, the question closes, and the preview, which shows the change, stays until the
// day is drawn as it now is; otherwise the question says why with only Close, and the timeline is
// put back.
async function send(body) {
  const question = asked;
  if (question === null || question.busy) return;
  question.busy = true;
  showOnly("pop-question", "pop-lines");
  let said;
  try {
    const answer = await post("/api/requests", body);
    if (answer.outcome === "done") {
      closeQuestion();
      app.classList.remove("previewing");
      resumeWithNext();
      document.dispatchEvent(new CustomEvent(SENT));
      return;
    }
    said = answer.lines;
  } catch (error) {
    said = await sentFailureWords(error);
  }
  listed("pop-outcome", said);
  showOnly("pop-outcome", "pop-close");
  question.busy = false;
  endPreview();
  byId("pop-close").focus();
  document.dispatchEvent(new CustomEvent(SENT));
}

// What the same new time from now on would do: its day drawn as the preview, its lines with
// "Do it". Refused, or with no answer, it says why, and "Just today" is offered again, with the
// move's preview still drawn.
async function fromNowOn() {
  const question = asked;
  if (question === null || question.busy) return;
  question.busy = true;
  const retime = { ...moveOf(question.drag), kind: "retime" };
  listed("pop-lines", []);
  showOnly("pop-question", "pop-lines");
  let answer;
  try {
    answer = await post("/api/preview", retime);
  } catch (error) {
    byId("pop-failed").textContent = await failureWords(error);
    showOnly("pop-question", "pop-failed", "pop-today", "pop-cancel");
    question.busy = false;
    byId("pop-cancel").focus();
    return;
  }
  question.busy = false;
  if (answer.refusal !== null) {
    byId("pop-reason").textContent = answer.refusal;
    showOnly("pop-question", "pop-refusal", "pop-today", "pop-cancel");
    byId("pop-cancel").focus();
    return;
  }
  question.retime = retime;
  drawPreview(answer.day, question.drag.range);
  listed("pop-lines", answer.lines);
  showOnly("pop-question", "pop-lines", "pop-do", "pop-cancel");
  byId("pop-do").focus();
}

// ---------------------------------------------------------------- listening

timeline.addEventListener("pointerdown", press);
// On the window: the timeline is drawn again while dragging, so the piece pressed may be gone.
window.addEventListener("pointermove", follow);
window.addEventListener("pointerup", letGo);
window.addEventListener("pointercancel", (event) => {
  if (!ofTheDrag(event)) return;
  if (dragged.moved) putBack();
  dragged = null;
});
// The click a drag's release makes, if the browser makes one, comes before any other press: a
// press, or a click from the keyboard (whose detail is 0), is never taken for it.
window.addEventListener(
  "pointerdown",
  () => {
    swallowClick = false;
  },
  true,
);
window.addEventListener(
  "click",
  (event) => {
    if (!swallowClick || event.detail === 0) return;
    swallowClick = false;
    event.stopPropagation();
    event.preventDefault();
  },
  true,
);
byId("pop-today").addEventListener("click", () => {
  if (asked !== null) send(moveOf(asked.drag));
});
byId("pop-always").addEventListener("click", fromNowOn);
byId("pop-do").addEventListener("click", () => {
  if (asked?.retime) send(asked.retime);
});
byId("pop-cancel").addEventListener("click", () => {
  if (asked !== null && !asked.busy) putBack();
});
byId("pop-close").addEventListener("click", closeQuestion);
// Escape while dragging, or while a drop waits for its answer, puts everything back; the release
// still to come opens no pane. With the question open, Escape is Cancel, or Close once only Close
// is offered; nothing while a request is on its way.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (dragged?.moved) {
    event.preventDefault();
    if (!dragged.dropped) swallowClick = true;
    putBack();
    return;
  }
  if (asked === null || asked.busy) return;
  event.preventDefault();
  if (!byId("pop-cancel").hidden) putBack();
  else closeQuestion();
});
