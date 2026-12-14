// The job pane: one job, chosen in the address as #job=<key>, shown in place of the job list and
// drawn from its pane document (GET /api/jobs/<key>). Each control opens the dialog that says
// what its request would do before it is sent, and each rule line of a job that can be changed
// links to its part of the job form. Every word and time comes from the document or
// the page; a part of the pane is drawn again only when its part of the document changed, and
// the fields are never made again, so what is being typed in stays. A removed job's pane says so
// in place of the switch, and shows only what can still be done (Stop, while its run goes on).
import { get } from "./api.js";
import { ask } from "./dialog.js";
import { make, part as drawPart } from "./dom.js";

const CHOSEN = /^#job=(.+)$/;

let paneKey = null; // the job the pane is for
let shown = null; // the last document drawn for it
let drawn = {}; // each part of that document as text, as it was drawn
let focusHeading = false; // the pane was chosen by a click or a key
let focusWhenNamed = false; // the heading takes the focus once it says the name
let typedTime = false; // the person has typed in the time field since the pane opened
let pickedRun = null; // the "from" of the run the person picked in "which run", while it is still offered

function byId(id) {
  return document.getElementById(id);
}

// The job chosen in the address, or null.
export function chosenJob() {
  const found = CHOSEN.exec(window.location.hash);
  if (found === null) return null;
  try {
    return decodeURIComponent(found[1]);
  } catch {
    return null; // not a key this page wrote
  }
}

export function choose(key) {
  focusHeading = true;
  window.location.hash = `job=${encodeURIComponent(key)}`;
}

function leave() {
  window.history.pushState(null, "", window.location.pathname + window.location.search);
  window.dispatchEvent(new HashChangeEvent("hashchange")); // pushState sends none
}

// Shows the pane in place of the job list when a job is chosen, else the list. Another job than
// the one shown keeps nothing of it: its parts wait for its own document.
export function sync() {
  const key = chosenJob();
  byId("pane").hidden = key === null;
  byId("jobs-sec").hidden = key !== null;
  const focusIt = focusHeading && key !== null;
  focusHeading = false;
  if (key === paneKey) return;
  paneKey = key;
  shown = null;
  drawn = {};
  typedTime = false;
  pickedRun = null;
  byId("pane-name").textContent = "";
  byId("pane-state").textContent = "";
  byId("pane-error").hidden = true;
  byId("pane-secrets").hidden = true;
  byId("pane-removed").hidden = true;
  byId("pane-head-act").hidden = true;
  byId("pane-cols").hidden = true;
  byId("pane-followers").checked = false;
  byId("pane-move-to").value = "";
  focusWhenNamed = focusIt;
}

// Asks for the chosen job's document and draws it. A failure leaves the pane as it was, but for
// a job that does not exist, which it says.
export async function askPane() {
  const key = paneKey;
  if (key === null) return;
  let doc;
  try {
    doc = await get(`/api/jobs/${encodeURIComponent(key)}`);
  } catch (error) {
    if (error.status === 404 && key === paneKey) drawMissing(error.message);
    return; // not answering: the page says so
  }
  if (key === paneKey) drawPane(doc);
}

function drawMissing(sentence) {
  shown = null;
  drawn = {};
  byId("pane-error").textContent = sentence;
  byId("pane-error").hidden = false;
  byId("pane-secrets").hidden = true;
  byId("pane-removed").hidden = true;
  byId("pane-head-act").hidden = true;
  byId("pane-cols").hidden = true;
}

// Hides or shows the element; hiding it with the focus inside, the focus goes to the job's name,
// not to the top of the page.
function hideKeepingFocus(element, hidden) {
  if (hidden && element.contains(document.activeElement)) byId("pane-name").focus();
  element.hidden = hidden;
}

function part(name, value, drawer) {
  drawPart(drawn, name, value, drawer);
}

function drawPane(doc) {
  shown = doc;
  byId("pane-error").hidden = true;
  hideKeepingFocus(byId("pane-head-act"), doc.removed !== null);
  byId("pane-cols").hidden = false;
  part("name", doc.name, (name) => {
    byId("pane-name").textContent = name;
    if (focusWhenNamed) byId("pane-name").focus();
    focusWhenNamed = false;
  });
  part("state", doc.state, (state) => {
    byId("pane-state").textContent = state;
  });
  part("removed", doc.removed, drawRemoved);
  part("switch", [doc.on, doc.controls.on, doc.controls.off], () => drawSwitch(doc));
  part("controls", doc.controls, drawControls);
  part("moves", [doc.moves, doc.controls.move.off], () => drawMoves(doc.moves));
  part("today", doc.today, drawToday);
  part("secrets", doc.secrets, drawSecrets);
  part("rules", doc.rules, drawRules);
  part("edit", doc.edit, drawEdit);
  part("runs", [doc.usual, doc.runs], () => drawRuns(doc.usual, doc.runs));
}

// The on or off switch: on, it turns the job off; off, on. Its name in the dialog is the one the
// page gives for what it would do.
function drawSwitch(doc) {
  const kind = doc.on ? "off" : "on";
  const control = doc.controls[kind];
  const button = byId("pane-switch");
  button.dataset.control = kind;
  button.dataset.name = kind === "off" ? button.dataset.nameOff : button.dataset.nameOn;
  button.setAttribute("aria-checked", String(doc.on));
  button.disabled = control.off !== null;
  byId("pane-switch-why").textContent = control.off ?? "";
}

// A removed job says so, and when, in the heading; its rules are what it did.
function drawRemoved(removed) {
  byId("pane-removed").textContent = removed ?? "";
  byId("pane-removed").hidden = removed === null;
  const title = byId("pane-rules-title");
  title.textContent = removed === null ? title.dataset.starts : title.dataset.ran;
}

// Each control of today's run: shown or not, and when it cannot be used now, disabled with the
// rules' reason beside it. The fields that go with it are disabled with it. With none of them
// shown (a removed job whose run has ended), the column is hidden and the other two take its room.
function drawControls(controls) {
  let anyShown = false;
  for (const button of byId("pane-cols").querySelectorAll("button[data-control]")) {
    const control = controls[button.dataset.control];
    const act = button.closest(".ce-act");
    act.hidden = !control.shown;
    anyShown ||= control.shown;
    button.disabled = control.off !== null;
    act.querySelector(".ce-why").textContent = control.off ?? "";
    for (const field of act.querySelectorAll("input, select")) field.disabled = button.disabled;
  }
  hideKeepingFocus(byId("pane-today-col"), !anyShown);
  byId("pane-cols").classList.toggle("ce-two", !anyShown);
}

// The runs Move can take: a choice only when there is more than one. The time field starts at the
// chosen run's own time until the person types in it. A choice being made is left as it is, and
// drawn with the first document after it is left.
function drawMoves(moves) {
  const which = byId("pane-move-from");
  if (document.activeElement === which) return false;
  const was = which.value;
  which.replaceChildren(
    ...moves.map((move) => {
      const option = make("option", "", move.label);
      option.value = move.from;
      return option;
    }),
  );
  if (moves.some((move) => move.from === was)) which.value = was;
  // A run that is no longer offered is forgotten: Move takes the run shown, and says which.
  if (!moves.some((move) => move.from === pickedRun)) pickedRun = null;
  which.hidden = moves.length < 2;
  startTime();
}

function startTime() {
  const to = byId("pane-move-to");
  const run = shown?.moves.find((move) => move.from === byId("pane-move-from").value);
  if (!typedTime && document.activeElement !== to && run !== undefined) to.value = run.from;
}

function drawToday(lines) {
  byId("pane-today").replaceChildren(...lines.map((line) => make("li", "", line)));
  byId("pane-today-box").hidden = lines.length === 0;
}

// What fell back, a sentence each, as text; none, the list is hidden.
function drawSecrets(sentences) {
  byId("pane-secrets").replaceChildren(...sentences.map((sentence) => make("li", "", sentence)));
  byId("pane-secrets").hidden = sentences.length === 0;
}

// "Edit job" opens the job's whole form; a job that cannot be changed (removed) has none.
function drawEdit(edit) {
  const button = byId("pane-edit");
  if (edit === null) {
    button.removeAttribute("href");
  } else {
    button.href = edit;
  }
  button.hidden = edit === null;
}

// Each rule in a line; "Change" (the page's word) opens the form at the rule's part, when the
// job can be changed.
function drawRules(rules) {
  const box = byId("pane-rules");
  box.replaceChildren(
    ...rules.map((rule) => {
      const line = make("div", "ce-rule");
      const said = make("span");
      said.append(make("span", "ce-rule-text", rule.text));
      if (rule.more !== undefined) said.append(make("small", "ce-rule-more", rule.more));
      line.append(make("span", "ce-rule-label", rule.label), said);
      if (rule.edit !== undefined) {
        const change = make("a", "ce-rule-edit", box.dataset.change);
        change.href = rule.edit;
        line.append(change);
      }
      return line;
    }),
  );
}

function drawRuns(usual, runs) {
  byId("pane-usual").textContent = usual;
  byId("pane-runs").replaceChildren(
    ...runs.map((run) => {
      const line = make("li", "ce-runrow");
      const day = make("a", "", run.day);
      day.href = run.output;
      const state = make("span", "", `${run.symbol} ${run.words}`);
      if (run.exit) state.append(make("small", "", run.exit));
      line.append(day, make("span", "", run.span), state);
      return line;
    }),
  );
}

// ---------------------------------------------------------------- the controls

// The request a control sends: Run again is Run now with the jobs after it.
function requestOf(button) {
  const control = button.dataset.control;
  if (control === "rerun") return { kind: "run_now", args: { with_followers: true } };
  if (control === "run_now" && byId("pane-followers").checked) {
    return { kind: "run_now", args: { with_followers: true } };
  }
  if (control === "move") {
    const args = { to: byId("pane-move-to").value };
    // The run the person picked while it is offered; else the run shown.
    args.from = pickedRun ?? byId("pane-move-from").value;
    return { kind: "move", args };
  }
  return { kind: control, args: {} };
}

byId("pane").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-control]");
  if (button === null || button.disabled || shown === null) return;
  const name = button.dataset.name ?? button.textContent.trim();
  const asked = { ...requestOf(button), job: shown.key };
  // A move can also be made from now on, with the same times: the rules say when it cannot.
  const always = asked.kind === "move" ? { ...asked, kind: "retime" } : null;
  ask(`${name} · ${shown.name}`, asked, { always });
});
byId("pane-back").addEventListener("click", leave);
byId("pane-move-from").addEventListener("change", () => {
  pickedRun = byId("pane-move-from").value;
  startTime();
});
byId("pane-move-to").addEventListener("input", () => {
  typedTime = true;
});
