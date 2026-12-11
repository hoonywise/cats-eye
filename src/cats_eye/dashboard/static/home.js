// The home screen: the header, the notices, the day's timeline and the job list, all drawn from
// the day document, which is asked for when the page opens and again every 3 seconds. The day
// shown is the page's ?day=YYYY-MM-DD (today without it); the range chosen is kept in
// localStorage. Every word and time comes from the document.
import { get } from "./api.js";
import { draw } from "./timeline.js";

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

function make(tag, className = "", text = null) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== null) made.textContent = text;
  return made;
}

function dayLink(day) {
  return `/?day=${encodeURIComponent(day)}`;
}

// The calendar day after `day` (YYYY-MM-DD): today, when `day` is the first of the earlier days.
function dayAfter(day) {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, date + 1)).toISOString().slice(0, 10);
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

function rangeOf(doc) {
  return doc.ranges.some((range) => range.id === rangeChoice) ? rangeChoice : doc.ranges[0].id;
}

// ---------------------------------------------------------------- the parts of the page

function drawHeader(doc) {
  const eye = byId("eye");
  eye.className = `ce-eye ${doc.eye}`;
  eye.title = doc.eye_words;
  eye.setAttribute("aria-label", doc.eye_words);
  byId("summary").textContent = doc.summary;
  byId("top-title").textContent = doc.title;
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
  field.max = doc.is_today || doc.earlier.length === 0 ? doc.day : dayAfter(doc.earlier[0].day);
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
  draw(byId("timeline"), doc, rangeOf(doc), Date.parse(doc.now));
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
    make("td", "", job.on ? "on" : "off"),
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
    shownText = ""; // so the document is drawn again, with its own notices, once it comes
    drawNotices([error.message]);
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
byId("earlier").addEventListener("change", (event) => {
  if (event.target.value) window.location.assign(dayLink(event.target.value));
});
keepUpdating();
