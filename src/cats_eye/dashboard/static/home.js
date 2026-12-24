// The home screen: the header, the notices, the day's timeline, and the job list or the job pane,
// all drawn from the day document and the pane's document. They are asked for when the page
// opens, every 3 seconds, and at once after a request was sent; a new document changes only the
// parts of the page that differ from what was drawn. The day shown is the page's
// ?day=YYYY-MM-DD (today without it); the range chosen is kept in localStorage. Every word and
// time comes from the documents.
//
// The page keeps its own now: the document's now plus the time passed since the answer that
// brought it, and once a second moves the now line and every mark that says "now" to it. When
// the answers come from a later start of the dashboard (a new `boot`), which may be a new
// version, the page reloads itself.
//
// While a run is dragged to a new time and while its question is open (drag.js), only the
// timeline is held (`pause`): the page asks for its documents as ever and draws all the rest, and
// the timeline shows the day as the dashboard says the drag would leave it (`drawPreview`) until
// `resume` draws the latest document on it again. Once the drag's change is done, the preview,
// which shows it, stays until the day asked for after it comes (`resumeWithNext`).
import { get } from "./api.js";
import { reloadWhenFree, SENT } from "./dialog.js";
import { askPane, choose, chosenJob, sync } from "./pane.js";
import { make, part as drawPart } from "./dom.js";
import { draw, moveNowLine, tick, update as redraw } from "./timeline.js";

const EVERY_MS = 3000;
const TICK_MS = 1000;
const RANGE_KEY = "cats-eye-range";
const asked = new URLSearchParams(window.location.search).get("day");
const source = asked === null ? "/api/day" : `/api/day?day=${encodeURIComponent(asked)}`;

let shown = null; // the document drawn last
let shownText = ""; // the same as text: a document that has not changed is not drawn again
const drawnParts = {}; // each part of the page as the text of what it was drawn from
// The start of the dashboard that served this page: every answer is compared with it.
const bootMeta = document.querySelector('meta[name="cats-eye-boot"]');
const pageBoot = bootMeta === null ? "" : bootMeta.content;
let clock = null; // { now: the document's now, at: it in ms, since: performance.now() it came }
let rangeChoice = savedRange();
let dayFieldFilled = false;
let paused = false; // a drag or its question is under way: the timeline is held (`pause`)
let places = null; // while paused, each row's place in the timeline when the drag began
let resumeAfter = null; // a drag's change is done: the day asked for after this ask ends the pause
let asksMade = 0; // the asks for the day so far, each numbered in turn

function byId(id) {
  return document.getElementById(id);
}

// How long between asks. A test may make it longer with <html data-every-ms>.
function everyMs() {
  const set = Number(document.documentElement.dataset.everyMs);
  return set > 0 ? set : EVERY_MS;
}

function dayLink(day) {
  return `/?day=${encodeURIComponent(day)}`;
}

function savedRange() {
  try {
    return window.localStorage.getItem(RANGE_KEY);
  } catch {
    return null; // storage is off: the first range
  }
}

function chooseRange(id) {
  rangeChoice = id;
  try {
    window.localStorage.setItem(RANGE_KEY, id);
  } catch {
    // storage is off: the choice lasts while the page is open
  }
  if (shown !== null) {
    drawRanges(shown);
    if (!paused) drawTimeline(shown); // the preview stays; `resume` draws the choice
  }
}

// The range whose button is pressed: the one chosen, else the document's first (as `draw` does).
function rangeOf(doc) {
  return doc.ranges.some((range) => range.id === rangeChoice) ? rangeChoice : doc.ranges[0].id;
}

// ---------------------------------------------------------------- the parts of the page

// The tab's icon and title: the icon's file for the eye's state (the addresses are the link's own
// data attributes), and `words` after the name when there are any. The icon is written only when
// it changes: some browsers fetch it again, or blink it, at each write.
function drawTab(state, words) {
  const icon = byId("tab-icon");
  const look = icon.dataset[state ?? "none"];
  if (icon.getAttribute("href") !== look) icon.setAttribute("href", look);
  document.title = words === "" ? "cats-eye" : `cats-eye · ${words}`;
}

// The eye in its state's colour and shape (none: grey, with no pupil), with its words as its
// title, its label and the text after the brand name.
function drawEye(state, words) {
  const eye = byId("eye");
  eye.className = state === null ? "ce-eye" : `ce-eye ${state}`;
  eye.title = words;
  eye.setAttribute("aria-label", words);
  byId("eye-words").textContent = words;
}

function drawHeader(doc) {
  drawTab(doc.eye, doc.eye_words);
  drawEye(doc.eye, doc.eye_words);
  byId("summary").textContent = doc.summary;
  byId("top-title").textContent = doc.title;
}

// No day came: the header no longer says what it last knew. The eye has no state and its words are
// the sentence the failure gave; the only notice is that sentence, or, when the dashboard did not
// answer, the page's own line saying it will catch up. The tab says "not answering" only then: a
// reason, such as a day no longer kept, is an answer. The next day that comes puts all back.
function drawUnanswered(error) {
  drawTab(null, error.answered ? "" : "not answering");
  drawEye(null, error.message);
  byId("summary").textContent = "";
  const notices = byId("notices");
  drawNotices([error.answered ? error.message : notices.dataset.notAnswering]);
  delete drawnParts.header;
  delete drawnParts.notices;
}

function drawNotices(lines) {
  const notices = byId("notices");
  notices.replaceChildren(...lines.map((line) => make("li", "", line)));
  notices.hidden = lines.length === 0;
}

function drawDays(doc) {
  byId("day-title").textContent = doc.title;
  linkTo(byId("day-before"), doc.day_before, (day) => `◀ ${day.title}`);
  linkTo(byId("day-after"), doc.day_after, (day) => `${day.title} ▶`);

  const earlier = byId("earlier");
  const days = doc.earlier.map((day) => day.day).join(" ");
  if (earlier.dataset.days !== days) {
    const options = doc.earlier.map((day) => {
      const option = make("option", "", day.title);
      option.value = day.day;
      return option;
    });
    earlier.replaceChildren(earlier.options[0], ...options);
    earlier.dataset.days = days;
  }
  earlier.hidden = doc.earlier.length === 0;
  const free = document.activeElement !== earlier;
  if (free) earlier.value = doc.earlier.some((day) => day.day === doc.day) ? doc.day : "";

  const field = byId("pick-day");
  field.min = doc.oldest;
  field.max = doc.today;
  if (!dayFieldFilled) {
    field.value = doc.day;
    dayFieldFilled = true;
  }
  return free; // false: the choice was left as it is while it had the focus
}

function linkTo(link, day, words) {
  link.hidden = day === null;
  if (day !== null) {
    link.href = dayLink(day.day);
    link.textContent = words(day);
  }
}

function drawRanges(doc) {
  const box = byId("ranges");
  const buttons = [...box.children];
  const same =
    buttons.length === doc.ranges.length &&
    doc.ranges.every(
      (range, index) =>
        buttons[index].dataset.range === range.id && buttons[index].textContent === range.label,
    );
  if (!same) {
    box.replaceChildren(
      ...doc.ranges.map((range) => {
        const button = make("button", "ce-chip", range.label);
        button.type = "button";
        button.dataset.range = range.id;
        return button;
      }),
    );
  }
  const chosen = rangeOf(doc);
  for (const button of box.children) {
    button.setAttribute("aria-pressed", String(button.dataset.range === chosen));
  }
}

// The page's own now, in ms.
function pageNow() {
  return clock.at + (performance.now() - clock.since);
}

// All of the timeline, for a new range or a new width.
function drawTimeline(doc) {
  draw(byId("timeline"), doc, rangeChoice, pageNow());
  markChosen();
}

function updateTimeline(doc) {
  redraw(byId("timeline"), doc, rangeChoice, pageNow());
  markChosen();
}

// The chosen job's row is marked.
function markChosen() {
  const key = chosenJob();
  for (const row of byId("timeline").querySelectorAll(".ce-row[data-job]")) {
    row.classList.toggle("sel", row.dataset.job === key);
  }
}

function drawJobs(jobs) {
  byId("jobs").tBodies[0].replaceChildren(...jobs.map(jobLine));
}

function jobLine(job) {
  const line = make("tr");
  line.dataset.job = job.key;
  const name = make("th", "ce-job");
  name.scope = "row";
  const opens = make("button", "", job.name); // opens the job's pane, from the keyboard too
  opens.type = "button";
  name.append(opens);
  const days = make("td", "ce-days");
  for (const day of job.days) {
    const link = make("a", "", day.symbol);
    link.href = dayLink(day.day);
    link.title = `${day.title}: ${day.words}`;
    link.setAttribute("aria-label", link.title);
    days.append(link);
  }
  line.append(
    name,
    make("td", "", job.starts),
    make("td", "", job.shares),
    make("td", "", job.usual),
    days,
    make("td", "", job.on_words),
    make("td", "", job.last),
  );
  return line;
}

// ---------------------------------------------------------------- asking, every 3 seconds

function part(name, value, drawer) {
  drawPart(drawnParts, name, value, drawer);
}

// The day's document is drawn first; the pane's document, which is asked for at the same time,
// is drawn after it, and whatever happens to it never stops the day or the next ask.
async function update() {
  const number = ++asksMade;
  const paneAsked = askPane().catch(() => {}); // asked for with each ask, while the pane is open
  let doc;
  try {
    doc = await get(source);
  } catch (error) {
    shownText = "";
    drawUnanswered(error);
    await paneAsked;
    return;
  }
  const ends = resumeAfter !== null && number > resumeAfter;
  if (ends) unhold(); // the day after the drag's change: drawn on the timeline, all of it
  drawDay(doc, performance.now(), ends);
  await paneAsked;
}

// `whole`: all of the timeline is drawn again, even from a document drawn already.
function drawDay(doc, came, whole = false) {
  if (doc.boot !== pageBoot) {
    reloadWhenFree(); // the dashboard has started again since it served this page
    return;
  }
  if (clock === null || clock.now !== doc.now) {
    clock = { now: doc.now, at: Date.parse(doc.now), since: came };
  }
  const text = JSON.stringify(doc);
  if (text === shownText && !whole) return;
  shownText = text;
  shown = doc;
  part("header", [doc.eye, doc.eye_words, doc.summary, doc.title], () => drawHeader(doc));
  part("notices", doc.notices, () => drawNotices(doc.notices));
  const days = [doc.title, doc.day, doc.day_before, doc.day_after, doc.earlier, doc.oldest];
  part("days", [...days, doc.today], () => {
    const done = drawDays(doc);
    if (done === false) shownText = ""; // drawn again with the next answer, as it is
    return done;
  });
  if (!paused) drawTimelinePart(doc, whole); // held: `resume` draws the latest
  // A list left as it is never loses a click on one of its links.
  part("jobs", doc.jobs, () => drawJobs(doc.jobs));
}

// The range buttons and the timeline. `whole`: all of the timeline is drawn again, as its rows
// may be a preview's.
function drawTimelinePart(doc, whole) {
  part("ranges", doc.ranges.map((range) => [range.id, range.label]), () => drawRanges(doc));
  if (whole) drawTimeline(doc);
  else updateTimeline(doc);
}

// One ask at a time, every EVERY_MS (`everyMs`); `refresh` asks at once, or as soon as the ask
// under way has its answer.
let timer = null;
let asking = false;
let again = false;

async function keepUpdating() {
  window.clearTimeout(timer);
  timer = null;
  if (asking) {
    again = true;
    return;
  }
  asking = true;
  const began = performance.now();
  try {
    await update();
  } finally {
    asking = false;
    const wait = again ? 0 : Math.max(0, everyMs() - (performance.now() - began));
    again = false;
    timer = window.setTimeout(keepUpdating, wait);
  }
}

// Asks for the documents at once.
export function refresh() {
  keepUpdating();
}

function holdRanges(held) {
  for (const button of byId("ranges").children) button.disabled = held;
}

// The timeline is held until `resume`: the documents are still asked for and drawn, all but the
// timeline; a new width does not draw the day over the preview, and the once-a-second tick only
// moves the now line. The range buttons wait too (a click on a disabled button does nothing), so
// the one pressed always matches what is drawn. The rows keep the places they have now.
export function pause() {
  resumeAfter = null; // a drag begun before the day after the last one came
  if (paused) return;
  paused = true;
  places = new Map((shown?.rows ?? []).map((row, index) => [row.key, index]));
  holdRanges(true);
}

// The preview ends: the latest document is drawn on the timeline again, all of it (the rows the
// timeline keeps are the preview's), and the documents are asked for at once.
export function resume() {
  unhold();
  if (shown !== null) drawTimelinePart(shown, true);
  keepUpdating();
}

// The drag's change is done: the preview, which shows it, stays on the timeline until the day
// asked for from now on comes, and that day is drawn in its place, so the run does not go back to
// where it was meanwhile. A request sent asks for the day at once (`SENT`).
export function resumeWithNext() {
  resumeAfter = asksMade;
}

function unhold() {
  paused = false;
  places = null;
  resumeAfter = null;
  holdRanges(false);
}

// `day` with its rows in the places they had when the drag began (the document orders them by
// their first entry, so a run dragged past another job's would move its row under the pointer); a
// row that was not there goes after the others, in the day's order. Only `range` is offered.
function inPlaces(day, range) {
  const placeOf = (row) => places.get(row.key) ?? places.size;
  const rows = day.rows.map((row, index) => ({ row, index }));
  rows.sort((a, b) => placeOf(a.row) - placeOf(b.row) || a.index - b.index);
  return { ...day, rows: rows.map((found) => found.row), ranges: [range] };
}

// Draws `day`, a day as a change would leave it, in place of the day, in `range`: the hours that
// were shown when the drag began, so the run dragged stays under the pointer. The rows keep their
// places (`inPlaces`).
export function drawPreview(day, range) {
  draw(byId("timeline"), inPlaces(day, range), range.id, pageNow());
  markChosen();
}

// Draws the latest day as it is, in `range`, in place of a preview: a time the drag is refused for
// shows no day. The rows keep their places, and the timeline stays held.
export function drawActual(range) {
  draw(byId("timeline"), inPlaces(shown, range), range.id, pageNow());
  markChosen();
}

// Once a second. A row whose mark that says "now" came into the hours shown, or left them, is
// made again, so the chosen row is marked again.
function moveNow() {
  if (shown === null) return;
  if (paused) {
    moveNowLine(byId("timeline"), pageNow());
    return;
  }
  tick(byId("timeline"), pageNow());
  markChosen();
}

byId("ranges").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-range]");
  if (button !== null) chooseRange(button.dataset.range);
});
// A new width lays the labels out again, from the document already here.
let resizing = false;
window.addEventListener("resize", () => {
  if (resizing || shown === null || paused) return;
  resizing = true;
  window.requestAnimationFrame(() => {
    resizing = false;
    drawTimeline(shown);
  });
});
byId("earlier").addEventListener("change", (event) => {
  if (event.target.value) window.location.assign(dayLink(event.target.value));
});
// A job's row, or its line in the job list (but for a day's link), opens its pane. The job's name
// in each is a button, so Tab and Enter open it too.
byId("timeline").addEventListener("click", (event) => {
  const row = event.target.closest(".ce-row[data-job]");
  if (row !== null) choose(row.dataset.job);
});
byId("jobs").addEventListener("click", (event) => {
  const line = event.target.closest("tr[data-job]");
  if (line !== null && event.target.closest("a") === null) choose(line.dataset.job);
});
window.addEventListener("hashchange", () => {
  sync();
  markChosen();
  refresh();
});
document.addEventListener(SENT, refresh);
sync();
keepUpdating();
window.setInterval(moveNow, TICK_MS);
