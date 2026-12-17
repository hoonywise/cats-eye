// The day's timeline, drawn from the day document: the hours, one row for each job, the now line
// and the foot. Every word and every moment comes from the document; this module only turns
// moments into places and creates the elements that show them.
//
// `draw` draws all of it. `update` draws again only the rows whose part of a new document
// differs from what was drawn, and `tick` moves the now line and every mark that says "now" to
// the page's own now, so a row is not made again while it only moves.
//
// The marks of a piece that can be dragged to a new time (its `drag`) say so by their look; any
// drawn mark gives its piece back (`pieceOf`), so a press on it can be dragged or told why not.

import { make } from "./dom.js";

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

// How long `pixels` of a track `width` pixels wide last in the range, in ms: `position` the other
// way round, for a distance.
export function lengthOf(range, pixels, width) {
  return width > 0 ? (pixels / width) * (Date.parse(range.end) - Date.parse(range.start)) : 0;
}

// What was drawn on each root: the range and day it was drawn for (`frame`), the hours, the rows
// by job and in order, and the foot.
const drawnOn = new WeakMap();
// Each drawn mark, with the piece of the document it belongs to.
const pieceOfMark = new WeakMap();
// The place in the range where each drawn mark's moment is, from 0 to 100, as `placeMark` last put
// it: its drawn edge is not its moment, as a short run's pill and a cross reach past their moment.
const startOfMark = new WeakMap();

// The piece a drawn mark belongs to, or null for any other element.
export function pieceOf(element) {
  return pieceOfMark.get(element) ?? null;
}

// The range of the hours drawn on `root`, or null before anything is drawn.
export function rangeOn(root) {
  return drawnOn.get(root)?.range ?? null;
}

function rangeIn(doc, rangeId) {
  return doc.ranges.find((found) => found.id === rangeId) ?? doc.ranges[0];
}

function frameOf(doc, range) {
  return JSON.stringify([range, doc.is_today]);
}

// Redraw the hours, the rows, the now line and the foot of `doc` in the range `rangeId` (the
// document's first range when it has no such range). Marks that say "now" are at `nowMs`.
export function draw(root, doc, rangeId, nowMs) {
  const range = rangeIn(doc, rangeId);
  root.style.setProperty("--hour", percent(100 / Math.max(range.ticks.length - 1, 1)));
  const now = doc.is_today ? position(range, nowMs) : null;
  const rows = doc.rows.map((row) => jobRow(row, range, nowMs, now));
  const shown = {
    frame: frameOf(doc, range),
    range,
    isToday: doc.is_today,
    hours: hours(range),
    rows,
    foot: foot(doc.now_label, now),
  };
  root.replaceChildren(shown.hours, ...rows.map((row) => row.drawn), shown.foot.drawn);
  drawnOn.set(root, shown);
  // The browser's own layout says what fits: every row is measured first, then its labels are
  // placed, so the page is laid out once.
  rows.map(measure).forEach(placeLabels);
}

// Bring what `draw` drew on `root` to `doc`: a row whose part of the document is the same as when
// it was drawn is kept as it is, and only moved to `nowMs`; the others are made again. A new
// range or another day draws everything again.
export function update(root, doc, rangeId, nowMs) {
  const before = drawnOn.get(root);
  const range = rangeIn(doc, rangeId);
  if (before === undefined || before.frame !== frameOf(doc, range)) {
    draw(root, doc, rangeId, nowMs);
    return;
  }
  const now = doc.is_today ? position(range, nowMs) : null;
  const kept = new Map(before.rows.map((row) => [row.key, row]));
  const made = [];
  const rows = doc.rows.map((row) => {
    const same = kept.get(row.key);
    const text = JSON.stringify(row); // each row of a document is turned into text once
    if (same !== undefined && same.text === text) return same;
    const fresh = jobRow(row, range, nowMs, now, text);
    made.push(fresh);
    return fresh;
  });
  if (before.foot.label !== doc.now_label) before.foot = foot(doc.now_label, now);
  before.rows = rows;
  const focused = document.activeElement;
  putInOrder(root, [before.hours, ...rows.map((row) => row.drawn), before.foot.drawn]);
  for (const fresh of made) {
    const old = kept.get(fresh.key);
    if (old !== undefined) keepFocus(old, fresh, focused);
  }
  made.map(measure).forEach(placeLabels);
  follow(root, before, nowMs, rows.filter((row) => !made.includes(row)));
}

// Move the now line, the now label and every mark that says "now" to `nowMs`, and lay out again
// the labels of the rows whose marks moved.
export function tick(root, nowMs) {
  const shown = drawnOn.get(root);
  if (shown !== undefined) follow(root, shown, nowMs, shown.rows);
}

// Move only the now line and the now label to `nowMs`: the rows stay as they are.
export function moveNowLine(root, nowMs) {
  const shown = drawnOn.get(root);
  if (shown !== undefined && shown.isToday) placeNow(shown, position(shown.range, nowMs));
}

function placeNow(shown, now) {
  for (const row of shown.rows) row.nowLine.style.left = percent(now);
  if (shown.foot.said !== null) placeFootLabel(shown.foot.said, now);
}

function follow(root, shown, nowMs, rows) {
  if (!shown.isToday) return;
  const now = position(shown.range, nowMs);
  placeNow(shown, now);
  const moved = [];
  for (const row of rows.filter((found) => found.moves)) {
    if (moveMarks(row, shown.range, nowMs)) {
      moved.push(row);
    } else {
      // A mark came into the hours shown or left them: the row is made again.
      const fresh = jobRow(row.doc, shown.range, nowMs, now, row.text);
      shown.rows[shown.rows.indexOf(row)] = fresh;
      const focused = document.activeElement;
      root.replaceChild(fresh.drawn, row.drawn);
      keepFocus(row, fresh, focused);
      moved.push(fresh);
    }
  }
  moved.map(measure).forEach(placeLabels);
}

// A row made again takes the keyboard focus when its name button, in the old row, had it.
function keepFocus(old, fresh, focused) {
  if (focused === null || !old.drawn.contains(focused) || !focused.classList.contains("ce-job")) return;
  fresh.drawn.querySelector(".ce-job")?.focus();
}

// Each element of `wanted` at its place among the children of `root`, in order; an element
// already in its place is not touched, and children not wanted are taken away.
function putInOrder(root, wanted) {
  wanted.forEach((element, index) => {
    const there = root.children[index] ?? null;
    if (there !== element) root.insertBefore(element, there);
  });
  while (root.children.length > wanted.length) root.lastElementChild.remove();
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

// A row's elements, and for each piece its drawn marks (each with the mark it draws), its label
// and where the label begins: `gap` pixels after the place `at` (0 to 100) where its last mark
// ends, or nowhere yet (`at` null) for a piece with no marks. `placeLabels` places the labels once
// the row is laid out. `doc` is the row's part of the document as it was drawn, and `moves`
// says something in it is placed at "now". `text` is the row's part as text, which a new document's
// is compared with.
function jobRow(row, range, nowMs, now, text = JSON.stringify(row)) {
  const name = make("div", "ce-name");
  const called = make("button", "ce-job", row.name); // opens the job's pane, from the keyboard too
  called.type = "button";
  called.title = row.name;
  const rule = make("small", "", row.rule);
  rule.title = row.rule;
  name.append(called, rule);
  const track = make("div", "ce-track");
  const pieces = row.pieces.map((piece) => {
    const drawn = drawnMarks(piece, range, nowMs);
    const said = make("span", "ce-lab", `${piece.symbol} ${piece.words}`);
    said.title = piece.tip;
    track.append(...drawn.map((found) => found.shape), said);
    const last = piece.marks.at(-1);
    if (piece.label_at === null || last === undefined) {
      said.classList.add("dim");
      return { piece, drawn, said, at: null, gap: null };
    }
    const at = position(range, moment(piece.label_at, nowMs));
    return { piece, drawn, said, at, gap: last.end === null ? POINT_GAP : SPAN_GAP };
  });
  let nowLine = null;
  if (now !== null) {
    nowLine = make("div", "ce-now");
    nowLine.style.left = percent(now);
    track.append(nowLine);
  }
  const drawn = line(name, track);
  drawn.dataset.job = row.key;
  const moves = row.pieces.some(
    (piece) =>
      piece.label_at === "now" ||
      piece.marks.some((mark) => mark.start === "now" || mark.end === "now"),
  );
  return { key: row.key, doc: row, text, drawn, track, nowLine, pieces, moves };
}

// The marks of a piece that are drawn, each with the mark after it in the piece: those inside the
// hours shown, of a look this page knows.
function shownMarks(piece, range, nowMs) {
  const first = Date.parse(range.start);
  const last = Date.parse(range.end);
  const shown = [];
  piece.marks.forEach((mark, i) => {
    const start = moment(mark.start, nowMs);
    const end = mark.end === null ? start : moment(mark.end, nowMs);
    const known = BARS.has(mark.look) || POINTS.has(mark.look) || mark.look === "wait";
    if (known && end >= first && start <= last) shown.push({ mark, next: piece.marks[i + 1] });
  });
  return shown;
}

function drawnMarks(piece, range, nowMs) {
  return shownMarks(piece, range, nowMs).map(({ mark, next }) => {
    const shape = shapeOf(mark, next);
    shape.title = piece.tip;
    pieceOfMark.set(shape, piece);
    if (piece.drag !== undefined) shape.classList.add("ce-drag");
    placeMark(shape, mark, range, nowMs);
    return { mark, shape };
  });
}

function shapeOf(mark, next) {
  if (BARS.has(mark.look)) {
    const shape = make("div", `ce-bar ${BARS.get(mark.look)}`);
    if (mark.look === "run" && next?.look !== "expected") shape.classList.add("solo");
    return shape;
  }
  if (mark.look === "wait") return make("div", "ce-wait");
  return make("div", POINTS.get(mark.look));
}

function placeMark(shape, mark, range, nowMs) {
  const left = position(range, moment(mark.start, nowMs));
  if (mark.look === "wait") {
    const end = mark.end === null ? left : position(range, moment(mark.end, nowMs));
    shape.style.width = percent(end - left);
  } else if (BARS.has(mark.look) && mark.end !== null) {
    shape.style.width = percent(position(range, moment(mark.end, nowMs)) - left);
  }
  shape.style.left = percent(left);
  startOfMark.set(shape, left);
}

// Moves a row's marks and label anchors to `nowMs`, and takes back the places of its labels so
// they can be laid out again. False, with nothing changed, when the marks to draw are no longer
// the ones drawn: one came into the hours shown or left them.
function moveMarks(row, range, nowMs) {
  const same = row.pieces.every(({ piece, drawn }) => {
    const shown = shownMarks(piece, range, nowMs);
    return shown.length === drawn.length && shown.every((found, i) => found.mark === drawn[i].mark);
  });
  if (!same) return false;
  for (const label of row.pieces) {
    for (const { mark, shape } of label.drawn) placeMark(shape, mark, range, nowMs);
    if (label.at !== null) label.at = position(range, moment(label.piece.label_at, nowMs));
    const said = label.said;
    said.hidden = false;
    said.style.maxWidth = "";
    said.classList.remove("before", "clear");
  }
  return true;
}

// ---------------------------------------------------------------- labels
//
// A label begins at its anchor: just after its piece's last mark, or, for a piece with no marks,
// just after everything else its row shows (at the left of the track when the row shows
// nothing else). Its room runs to the nearest thing on its right: the start of another piece's
// mark whose moment comes after its own piece ends, even when that mark begins inside its gap (a
// run a minute after a short one: else the older label would be drawn past the newer mark), a
// label already placed, or the end of the track; things whose moment is not after its piece's end
// do not limit it.
// Labels of pieces running or still to come are placed first, then the others, each from left
// to right, and those with no marks last, as their anchors depend on all the rest. A label is
// shown in full when it fits; cut short when it has LEAST_ROOM or more; else not shown at all,
// and its piece's marks still hold its words in their title. A label the end of the track would
// cut, or one left no room by a mark inside its gap, moves before its piece's first mark when it
// fits there in full. A label over another piece's mark has no background, so the mark shows
// through it.

// A row as `placeLabels` needs it, read from the layout in pixels from the track's left edge:
// its width, each drawn mark's edges, each label's full width and its anchor.
function measure({ track, pieces }) {
  const origin = track.getBoundingClientRect().left + track.clientLeft;
  const width = track.clientWidth;
  return {
    width,
    pieces: pieces.map(({ piece, drawn, said, at, gap }) => ({
      said,
      at,
      gap,
      coming: COMING.has(piece.state),
      anchor: at === null ? null : (at / 100) * width + gap,
      full: said.getBoundingClientRect().width,
      marks: drawn.map(({ shape }) => {
        const edges = shape.getBoundingClientRect();
        const at = startOfMark.get(shape);
        return { left: edges.left - origin, right: edges.right - origin, at };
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
  let byEnd = true; // only the end of the track, or a mark inside its gap, limits it
  for (const mark of others) {
    if (mark.at > label.at && mark.left < limit) {
      limit = mark.left;
      if (mark.left >= label.anchor) byEnd = false;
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

// The foot row, with the now label at the now line on today; `label` is the words it was drawn
// with.
function foot(nowLabel, now) {
  const track = make("div", "ce-track ce-foot");
  let said = null;
  if (now !== null && nowLabel !== null) {
    said = make("span", "", `▲ ${nowLabel}`);
    placeFootLabel(said, now);
    track.append(said);
  }
  return { drawn: line(make("div"), track), said, label: nowLabel };
}

function placeFootLabel(said, now) {
  said.style.left = percent(now);
  said.classList.toggle("first", now < 5);
  said.classList.toggle("last", now > 95);
}
