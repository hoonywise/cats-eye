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
// The states of pieces running or still to come: their labels are given room first.
const COMING = new Set(["running", "waiting_check", "waiting_turn", "retrying", "planned"]);
const SPAN_GAP = 6; // pixels between the end of a piece's last mark and its label
const POINT_GAP = 12; // the same after a point or a pill, which reach past their moment
const NO_MARKS_GAP = 8; // a piece with no marks has its label this far after all else in its row
const CUT_GAP = 2; // pixels left between a label and the thing that limits it
const LEAST_ROOM = 24; // a label with less room is not shown: its marks' titles hold its words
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
  const rows = doc.rows.map((row) => jobRow(row, range, nowMs, now));
  root.replaceChildren(hours(range), ...rows.map((row) => row.drawn), foot(doc.now_label, now));
  // The browser's own layout says what fits: every row is measured first, then its labels are
  // placed, so the page is laid out once.
  rows.map(measure).forEach(placeLabels);
}

function line(name, track) {
  const made = make("div", "ce-row");
  made.append(name, track);
  return made;
}

// With few hours each is labelled. With more, every other one, and always the last; the one
// before the last is then left out when it would be its neighbour.
function hourLabelled(index, last) {
  if (last <= MOST_HOURS_LABELLED || index === last) return true;
  return index % 2 === 0 && index !== last - 1;
}

function hours(range) {
  const track = make("div", "ce-track ce-hours");
  const last = range.ticks.length - 1;
  range.ticks.forEach((tick, index) => {
    if (!hourLabelled(index, last)) return;
    const hour = make("span", "", tick.label);
    hour.style.left = percent(position(range, Date.parse(tick.at)));
    if (index === 0) hour.classList.add("first");
    else if (index === last) hour.classList.add("last");
    track.append(hour);
  });
  return line(make("div"), track);
}

// A row's elements, and for each piece its marks, its label and where the label begins: `gap`
// pixels after the place `at` (0 to 100) where its last mark ends, or nowhere yet (`at` null)
// for a piece with no marks. `placeLabels` places the labels once the row is laid out.
function jobRow(row, range, nowMs, now) {
  const name = make("div", "ce-name");
  const called = make("span", "ce-job", row.name);
  called.title = row.name;
  const rule = make("small", "", row.rule);
  rule.title = row.rule;
  name.append(called, rule);
  const track = make("div", "ce-track");
  const pieces = row.pieces.map((piece) => {
    const shapes = marks(piece, range, nowMs);
    const said = make("span", "ce-lab", `${piece.symbol} ${piece.words}`);
    said.title = piece.tip;
    track.append(...shapes, said);
    const last = piece.marks.at(-1);
    if (piece.label_at === null || last === undefined) {
      said.classList.add("dim");
      return { piece, shapes, said, at: null, gap: null };
    }
    const at = position(range, moment(piece.label_at, nowMs));
    return { piece, shapes, said, at, gap: last.end === null ? POINT_GAP : SPAN_GAP };
  });
  if (now !== null) {
    const nowLine = make("div", "ce-now");
    nowLine.style.left = percent(now);
    track.append(nowLine);
  }
  const drawn = line(name, track);
  drawn.dataset.job = row.key;
  return { drawn, track, pieces };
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

// ---------------------------------------------------------------- labels
//
// A label begins at its anchor: just after its piece's last mark, or, for a piece with no marks,
// just after everything else its row shows (at the left of the track when the row shows
// nothing else). Its room runs to the nearest thing on its right: the start of another piece's
// mark, a label already placed, or the end of the track; things on its left do not limit it.
// Labels of pieces running or still to come are placed first, then the others, each from left
// to right, and those with no marks last, as their anchors depend on all the rest. A label is
// shown in full when it fits; cut short when it has LEAST_ROOM or more; else not shown at all,
// and its piece's marks still hold its words in their title. A label the end of the track would
// cut moves before its piece's first mark when it fits there in full. A label over another
// piece's mark has no background, so the mark shows through it.

// A row as `placeLabels` needs it, read from the layout in pixels from the track's left edge:
// its width, each drawn mark's edges, each label's full width and its anchor.
function measure({ track, pieces }) {
  const origin = track.getBoundingClientRect().left + track.clientLeft;
  const width = track.clientWidth;
  return {
    width,
    pieces: pieces.map(({ piece, shapes, said, at, gap }) => ({
      said,
      at,
      gap,
      coming: COMING.has(piece.state),
      anchor: at === null ? null : (at / 100) * width + gap,
      full: said.getBoundingClientRect().width,
      marks: shapes.map((shape) => {
        const edges = shape.getBoundingClientRect();
        return { left: edges.left - origin, right: edges.right - origin };
      }),
    })),
  };
}

function byAnchor(one, other) {
  return one.anchor - other.anchor;
}

function placeLabels({ width, pieces }) {
  const marksBesides = (label) =>
    pieces.filter((other) => other !== label).flatMap((other) => other.marks);
  const anchored = pieces.filter((label) => label.at !== null);
  const order = [
    ...anchored.filter((label) => label.coming).sort(byAnchor),
    ...anchored.filter((label) => !label.coming).sort(byAnchor),
  ];
  const placed = []; // the boxes of the labels shown so far: { left, right }
  order.forEach((label, index) => {
    const waiting = order.slice(index + 1).map((later) => later.anchor);
    const box = placeAnchored(label, marksBesides(label), placed, waiting, width);
    if (box !== null) placed.push({ label, ...box });
  });
  for (const label of pieces.filter((found) => found.at === null)) {
    const ends = [
      ...pieces.flatMap((other) => other.marks.map((mark) => mark.right)),
      ...placed.map((box) => box.right),
    ];
    label.anchor = ends.length === 0 ? NO_MARKS_GAP : Math.max(...ends) + NO_MARKS_GAP;
    label.said.style.left = `${label.anchor}px`;
    const box = shownFrom(label, width - label.anchor - CUT_GAP);
    if (box !== null) placed.push({ label, ...box });
  }
  for (const { label, left, right } of placed) {
    if (marksBesides(label).some((mark) => mark.left < right && mark.right > left)) {
      label.said.classList.add("clear");
    }
  }
}

// Places a label that has an anchor, and gives its box, or null when it is not shown. `others`
// are the other pieces' marks, `placed` the labels shown so far, `waiting` the anchors of the
// labels still to place.
function placeAnchored(label, others, placed, waiting, width) {
  let limit = width;
  let byEnd = true; // only the end of the track limits it
  for (const mark of others) {
    if (mark.left >= label.anchor && mark.left < limit) {
      limit = mark.left;
      byEnd = false;
    }
  }
  for (const box of placed) {
    if (box.right > label.anchor && box.left < limit) {
      limit = Math.max(box.left, label.anchor); // a box over the anchor leaves no room
      byEnd = false;
    }
  }
  const room = limit - label.anchor - CUT_GAP;
  label.said.style.left = `calc(${percent(label.at)} + ${label.gap}px)`;
  if (byEnd && room < label.full) {
    const before = placedBefore(label, others, placed, waiting);
    if (before !== null) return before;
  }
  return shownFrom(label, room);
}

// The label at its anchor with `room` pixels: in full, cut short, or not shown (null).
function shownFrom(label, room) {
  if (room >= label.full) {
    return { left: label.anchor, right: label.anchor + label.full };
  }
  if (room < LEAST_ROOM) {
    label.said.hidden = true;
    return null;
  }
  label.said.style.maxWidth = `${room}px`;
  return { left: label.anchor, right: label.anchor + room };
}

// The label moved before its piece's first mark, ending just short of it, when it fits there in
// full: inside the track, clear of other pieces' marks and of the labels placed, and over no
// anchor of a label still to place. Else null, and the label stays where it was.
function placedBefore(label, others, placed, waiting) {
  if (label.marks.length === 0) return null; // its marks are outside the hours shown
  const right = Math.min(...label.marks.map((mark) => mark.left)) - CUT_GAP;
  const left = right - label.full;
  const inTheWay = (box) => box.left < right && box.right + CUT_GAP > left;
  if (left < 0 || others.some(inTheWay) || placed.some(inTheWay)) return null;
  if (waiting.some((anchor) => anchor > left - CUT_GAP && anchor < right)) return null;
  label.said.classList.add("before");
  label.said.style.left = `${right}px`;
  return { left, right };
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
