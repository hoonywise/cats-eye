// The day's timeline, drawn from the day document: the hours, one row for each job, the now line
// and the foot. Every word and every moment comes from the document; this module only turns
// moments into places and creates the elements that show them.

// Marks drawn as bars, from their start to their end; a small pill when they have no end.
const BARS = new Map([
  ["ok", "ce-ok"],
  ["bad", "ce-bad"],
  ["stopped", "ce-stop"],
  ["run", "ce-run"],
  ["expected", "ce-exp"],
  ["planned", "ce-plan"],
]);
// Marks drawn as a shape at their start.
const POINTS = new Map([
  ["not_yet", "ce-dia"],
  ["not_yet_planned", "ce-dia plan"],
  ["none", "ce-none"],
]);
// How far, in pixels, a point's shape reaches before its moment: a label stops short of it.
const REACH = new Map([
  ["not_yet", 9],
  ["not_yet_planned", 9],
  ["none", 10],
]);
const SPAN_GAP = 6; // pixels between the end of a piece's last mark and its label
const POINT_GAP = 12; // the same after a point or a pill, which reach past their moment
const NO_MARKS_GAP = 8; // a piece with no marks has its label this far into the track
const CUT_GAP = 2; // pixels left between a label cut short and the mark it stops at
const MOST_HOURS_LABELLED = 16; // with more hours than this, every other hour is labelled

// A new element, with its class and its text (set as text, never read as HTML).
export function make(tag, className = "", text = null) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== null) made.textContent = text;
  return made;
}

function percent(place) {
  return `${place}%`;
}

function moment(text, nowMs) {
  return text === "now" ? nowMs : Date.parse(text);
}

// A moment's place in the range, from 0 (its start) to 100 (its end); a moment outside the
// range is at the nearer end.
export function position(range, ms) {
  const start = Date.parse(range.start);
  const span = Date.parse(range.end) - start;
  if (!(span > 0)) return 0;
  return Math.min(100, Math.max(0, ((ms - start) / span) * 100));
}

// Redraw the hours, the rows, the now line and the foot of `doc` in the range `rangeId` (the
// document's first range when it has no such range). Marks that say "now" are at `nowMs`.
export function draw(root, doc, rangeId, nowMs) {
  const range = doc.ranges.find((found) => found.id === rangeId) ?? doc.ranges[0];
  root.style.setProperty("--hour", percent(100 / Math.max(range.ticks.length - 1, 1)));
  const now = doc.is_today ? position(range, nowMs) : null;
  const lastLabels = [];
  root.replaceChildren(
    hours(range),
    ...doc.rows.map((row) => jobRow(row, range, nowMs, now, lastLabels)),
    foot(doc.now_label, now),
  );
  moveBeforeWhenCut(lastLabels);
}

function line(name, track) {
  const made = make("div", "ce-row");
  made.append(name, track);
  return made;
}

function hours(range) {
  const track = make("div", "ce-track ce-hours");
  const last = range.ticks.length - 1;
  const step = last > MOST_HOURS_LABELLED ? 2 : 1;
  range.ticks.forEach((tick, index) => {
    if (index % step !== 0) return;
    const hour = make("span", "", tick.label);
    hour.style.left = percent(position(range, Date.parse(tick.at)));
    if (index === 0) hour.classList.add("first");
    else if (index === last) hour.classList.add("last");
    track.append(hour);
  });
  return line(make("div"), track);
}

// A row; each label that only the end of the track limits goes into `lastLabels`, with what
// `moveBeforeWhenCut` needs to know of it.
function jobRow(row, range, nowMs, now, lastLabels) {
  const name = make("div", "ce-name");
  const called = make("span", "ce-job", row.name);
  called.title = row.name;
  const rule = make("small", "", row.rule);
  rule.title = row.rule;
  name.append(called, rule);
  const track = make("div", "ce-track");
  let previous = null;
  row.pieces.forEach((piece, index) => {
    for (const shape of marks(piece, range, nowMs)) track.append(shape);
    const later = row.pieces.slice(index + 1);
    const said = label(piece, later, range, nowMs);
    track.append(said);
    const first = piece.marks[0];
    if (first !== undefined && !later.some((found) => found.marks.length > 0)) {
      const place = position(range, moment(first.start, nowMs));
      lastLabels.push({ said, track, previous, place, reach: REACH.get(first.look) ?? 0 });
    }
    previous = said;
  });
  if (now !== null) {
    const nowLine = make("div", "ce-now");
    nowLine.style.left = percent(now);
    track.append(nowLine);
  }
  const drawn = line(name, track);
  drawn.dataset.job = row.key;
  return drawn;
}

function marks(piece, range, nowMs) {
  const first = Date.parse(range.start);
  const last = Date.parse(range.end);
  const drawn = [];
  piece.marks.forEach((mark, index) => {
    const start = moment(mark.start, nowMs);
    const end = mark.end === null ? start : moment(mark.end, nowMs);
    if (end < first || start > last) return; // outside the hours shown
    const shape = shapeOf(mark, piece.marks[index + 1], range, nowMs);
    if (shape === null) return;
    shape.title = piece.tip;
    drawn.push(shape);
  });
  return drawn;
}

function shapeOf(mark, next, range, nowMs) {
  const left = position(range, moment(mark.start, nowMs));
  let shape;
  if (BARS.has(mark.look)) {
    shape = make("div", `ce-bar ${BARS.get(mark.look)}`);
    if (mark.end !== null) {
      shape.style.width = percent(position(range, moment(mark.end, nowMs)) - left);
    }
    if (mark.look === "run" && next?.look !== "expected") shape.classList.add("solo");
  } else if (mark.look === "wait") {
    shape = make("div", "ce-wait");
    const end = mark.end === null ? left : position(range, moment(mark.end, nowMs));
    shape.style.width = percent(end - left);
  } else if (POINTS.has(mark.look)) {
    shape = make("div", POINTS.get(mark.look));
  } else {
    return null; // a look this page does not know
  }
  shape.style.left = percent(left);
  return shape;
}

// A piece's symbol and words after its last mark, or at the left of the track when it has no
// marks; cut short where the next piece's first mark begins (or at the track's end, unless
// `moveBeforeWhenCut` finds it room before its piece). Its title holds the full tip.
function label(piece, later, range, nowMs) {
  const said = make("span", "ce-lab", `${piece.symbol} ${piece.words}`);
  said.title = piece.tip;
  const last = piece.marks.at(-1);
  let from = 0;
  let gap = NO_MARKS_GAP;
  if (piece.label_at === null || last === undefined) {
    said.classList.add("dim");
  } else {
    from = position(range, moment(piece.label_at, nowMs));
    gap = last.end === null ? POINT_GAP : SPAN_GAP;
  }
  const next = later.find((found) => found.marks.length > 0)?.marks[0];
  const until = next === undefined ? 100 : position(range, moment(next.start, nowMs));
  const reach = next === undefined ? 0 : (REACH.get(next.look) ?? 0);
  said.style.left = `calc(${percent(from)} + ${gap}px)`;
  said.style.maxWidth = `calc(${percent(until - from)} - ${gap + reach + CUT_GAP}px)`;
  return said;
}

// A label that the end of the track cuts short moves before its piece's first mark, ending just
// short of it, when it fits there in full after the label before it (or from the start of the
// track). Otherwise it stays, cut short. The browser's own layout says what fits: everything is
// measured first, then moved, so the page is laid out once.
function moveBeforeWhenCut(lastLabels) {
  const moving = lastLabels.filter(({ said, track, previous, place, reach }) => {
    if (said.scrollWidth <= said.clientWidth) return false; // shown in full where it is
    const end = (place / 100) * track.clientWidth - reach - CUT_GAP;
    const begin = previous === null ? 0 : previous.offsetLeft + previous.offsetWidth + CUT_GAP;
    return end - said.scrollWidth >= begin;
  });
  for (const { said, place, reach } of moving) {
    said.classList.add("before");
    said.style.left = `calc(${percent(place)} - ${reach + CUT_GAP}px)`;
    said.style.maxWidth = "none";
  }
}

function foot(nowLabel, now) {
  const track = make("div", "ce-track ce-foot");
  if (now !== null && nowLabel !== null) {
    const said = make("span", "", `▲ ${nowLabel}`);
    said.style.left = percent(now);
    if (now < 5) said.classList.add("first");
    else if (now > 95) said.classList.add("last");
    track.append(said);
  }
  return line(make("div"), track);
}
