// The home screen: the header, the notices, the day's timeline and the job list, all drawn from
// the day document, which is asked for when the page opens and again every 3 seconds. The day
// shown is the page's ?day=YYYY-MM-DD (today without it); the range chosen is kept in
// localStorage. Every word and time comes from the document.
import { get } from "./api.js";
import { draw, make } from "./timeline.js";

const EVERY_MS = 3000;
const RANGE_KEY = "cats-eye-range";
const asked = new URLSearchParams(window.location.search).get("day");
const source = asked === null ? "/api/day" : `/api/day?day=${encodeURIComponent(asked)}`;

let shown = null; // the document drawn last
let shownText = ""; // the same as text: a document that has not changed is not drawn again
let jobsText = "";
let rangeChoice = savedRange();
let dayFieldFilled = false;

function byId(id) {
  return document.getElementById(id);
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
    drawTimeline(shown);
  }
}

// The range whose button is pressed: the one chosen, else the document's first (as `draw` does).
function rangeOf(doc) {
  return doc.ranges.some((range) => range.id === rangeChoice) ? rangeChoice : doc.ranges[0].id;
}

// ---------------------------------------------------------------- the parts of the page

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
  drawEye(doc.eye, doc.eye_words);
  byId("summary").textContent = doc.summary;
  byId("top-title").textContent = doc.title;
}

// No answer: the header no longer says what it last knew. The eye has no state, and its words
// and the only notice are the sentence the failure gave; the next answer puts all back.
function drawUnanswered(sentence) {
  drawEye(null, sentence);
  byId("summary").textContent = "";
  drawNotices([sentence]);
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
  if (document.activeElement !== earlier) {
    earlier.value = doc.earlier.some((day) => day.day === doc.day) ? doc.day : "";
  }

  const field = byId("pick-day");
  field.min = doc.oldest;
  field.max = doc.today;
  if (!dayFieldFilled) {
    field.value = doc.day;
    dayFieldFilled = true;
  }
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

function drawTimeline(doc) {
  draw(byId("timeline"), doc, rangeChoice, Date.parse(doc.now));
}

function drawJobs(jobs) {
  const text = JSON.stringify(jobs);
  if (text === jobsText) return; // left as it is, so a click on one of its links is never lost
  jobsText = text;
  byId("jobs").tBodies[0].replaceChildren(...jobs.map(jobLine));
}

function jobLine(job) {
  const line = make("tr");
  line.dataset.job = job.key;
  const name = make("th", "ce-job", job.name);
  name.scope = "row";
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

async function update() {
  let doc;
  try {
    doc = await get(source);
  } catch (error) {
    shownText = ""; // so the next document is drawn in full, whatever it says
    drawUnanswered(error.message);
    return;
  }
  const text = JSON.stringify(doc);
  if (text === shownText) return;
  shownText = text;
  shown = doc;
  drawHeader(doc);
  drawNotices(doc.notices);
  drawDays(doc);
  drawRanges(doc);
  drawTimeline(doc);
  drawJobs(doc.jobs);
}

async function keepUpdating() {
  const began = performance.now();
  try {
    await update();
  } finally {
    window.setTimeout(keepUpdating, Math.max(0, EVERY_MS - (performance.now() - began)));
  }
}

byId("ranges").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-range]");
  if (button !== null) chooseRange(button.dataset.range);
});
// A new width lays the labels out again, from the document already here.
let resizing = false;
window.addEventListener("resize", () => {
  if (resizing || shown === null) return;
  resizing = true;
  window.requestAnimationFrame(() => {
    resizing = false;
    drawTimeline(shown);
  });
});
byId("earlier").addEventListener("change", (event) => {
  if (event.target.value) window.location.assign(dayLink(event.target.value));
});
keepUpdating();
