// The job form: a new job, or one to change or remove. It is filled from the form's document
// (GET /api/jobs/<key>/entry, or /api/new-job for a new job, which also makes a new job's key
// from its name), and stays switched off until then.
//
// Save builds the job's entry exactly as a jobs file holds it: lengths as written (30m), times as
// HH:MM, days as mon, and a setting left at its default (the value the page gave its field) left
// out. The script works out nothing else. Whether the job can be saved is the rules' answer (POST
// /api/preview): a refusal is shown at the top of the form, one of its mistakes a line (the
// answer's `mistakes`; its text cannot be split into them), and nothing is sent. Otherwise the
// dialog says what saving would do and sends it on "Do it". "Remove this job" goes the same way.
// Save of a job that exists also sends the entry the form was filled from (`was`): the rules
// refuse it when the job has changed since, so a form left open does not put back what it had.
// A job runs a command or saves a query's rows (`sql`), and waits for no check, a command or a
// query; a connection the entry names that is not set up here stays in its list as it was named,
// and the page refuses to save it, naming it, before the rules run (`unknown_connections`).
import { get, post } from "./api.js";
import { ask } from "./dialog.js";
import { make } from "./dom.js";

const form = byId("job-form");
const isNew = form.dataset.new === "true";

let doc = null; // the form's document, once it has come
let keyTyped = false; // the person has typed in the key field: it is no longer made from the name
let keyAsked = Promise.resolve(); // the key being made from the name as typed last
let busy = false; // a Save or a Remove is under way
let secretsFilled = ""; // the secrets box as the form filled it
let envFilled = ""; // the values box as the form filled it
let todayAsked = 0; // the file name pattern's answer being waited for is the latest one asked

function byId(id) {
  return document.getElementById(id);
}

// ---------------------------------------------------------------- the fields

function inputs(name) {
  return [...form.querySelectorAll(`input[name="${name}"]`)];
}

function checkedValue(name) {
  return inputs(name).find((input) => input.checked)?.value ?? null;
}

function setChecked(name, value) {
  for (const input of inputs(name)) input.checked = input.value === value;
}

function ticked(name) {
  return inputs(name)
    .filter((input) => input.checked)
    .map((input) => input.value);
}

function tickOnly(name, values) {
  for (const input of inputs(name)) input.checked = values.includes(input.value);
}

// Every input of the group is as the page first gave it.
function atDefault(name) {
  return inputs(name).every((input) => input.checked === input.defaultChecked);
}

// The text of a field, without spaces at its ends; null when it is empty or the page's own value.
function given(id) {
  const field = byId(id);
  const text = field.value.trim();
  return text === "" || text === field.defaultValue ? null : text;
}

function setGiven(entry, setting, id) {
  const text = given(id);
  if (text !== null) entry[setting] = text;
}

// "08:45, 13:00" as ["08:45", "13:00"].
function listOf(text) {
  return text.split(/[\s,]+/).filter((item) => item !== "");
}

// ---------------------------------------------------------------- filling the form

function fill(entry) {
  for (const [setting, id] of [
    ["name", "f-name"],
    ["command", "f-command"],
    ["folder", "f-folder"],
    ["not_yet", "f-not-yet"],
    ["too_long", "f-too-long"],
    ["if_missed", "f-if-missed"],
    ["late_start", "f-late-start"],
    ["usual_length", "f-usual-length"],
  ]) {
    const value = entry[setting];
    if (value !== undefined) byId(id).value = Array.isArray(value) ? value.join(", ") : value;
  }
  if (entry.env !== undefined) {
    byId("f-env").value = Object.entries(entry.env)
      .map(([name, text]) => `${name}=${text}`)
      .join("\n");
  }
  envFilled = byId("f-env").value;
  if (entry.secrets !== undefined) {
    byId("f-secrets").value = Object.entries(entry.secrets)
      .map(([name, secret]) => `${name}=${secret}`)
      .join("\n");
  }
  secretsFilled = byId("f-secrets").value;
  byId("f-secrets-known").textContent =
    doc.secrets.length === 0
      ? "There are no stored secrets yet. Add them on the settings page."
      : `Stored secrets here: ${doc.secrets.join(", ")}.`;
  fillConnections(byId("f-sql-connection"), entry.sql?.connection);
  fillConnections(byId("f-check-connection"), entry.waits_for?.connection);
  const noConnections =
    doc.connections.length === 0
      ? "There are no database connections yet. Add them on the settings page."
      : "";
  byId("f-connections-known").textContent = noConnections;
  byId("f-check-connections-known").textContent = noConnections;
  if (entry.sql !== undefined) fillSql(entry.sql);
  if (entry.start !== undefined) fillStart(entry.start);
  fillShares(entry.shares ?? []);
  if (entry.waits_for !== undefined) fillCheck(entry.waits_for);
  if (entry.if_fails !== undefined) {
    byId("f-tries").value = String(entry.if_fails.tries);
    byId("f-retry-wait").value = entry.if_fails.wait ?? "";
  }
  if (entry.if_interrupted !== undefined) setChecked("if-interrupted", entry.if_interrupted);
  if (entry.email !== undefined) tickOnly("email", entry.email);
}

function fillStart(start) {
  if (start.at !== undefined) {
    setChecked("start", "at");
    byId("f-at").value = start.at.join(", ");
    if (start.days !== undefined) tickOnly("at-days", start.days);
  } else if (start.every !== undefined) {
    setChecked("start", "every");
    byId("f-every").value = start.every;
    byId("f-from").value = start.from ?? "";
    if (start.days !== undefined) tickOnly("every-days", start.days);
    byId("f-until-success").checked = start.until_success === true;
  } else if (start.after !== undefined) {
    setChecked("start", "after");
    byId("f-after").value = start.after;
    if (start.only_if !== undefined) setChecked("only-if", start.only_if);
  }
}

// A tick for each shared thing: the job's own first, in its order, then the others. With none to
// tick, the sentence is the template's own wording for that case.
function fillShares(shares) {
  const keys = [...shares, ...doc.shared.filter((key) => !shares.includes(key))];
  byId("shares-some").hidden = keys.length === 0;
  byId("shares-and-new").hidden = keys.length === 0;
  byId("shares-only-new").hidden = keys.length > 0;
  byId("f-shares").replaceChildren(
    ...keys.map((key) => {
      const tick = make("input");
      tick.type = "checkbox";
      tick.name = "shares";
      tick.value = key;
      tick.checked = shares.includes(key);
      const label = make("label", "ce-tick");
      label.append(tick, ` ${key}`);
      return label;
    }),
  );
}

// The connections set up here, and the one a job names when it is not among them: it keeps its
// own option, so the name goes back as it came; saving it is refused by the page, naming it.
function fillConnections(select, named) {
  const names = named === undefined || doc.connections.includes(named) ? [] : [named];
  select.replaceChildren(
    ...doc.connections.map((name) => option(name, name)),
    ...names.map((name) => option(name, `${name} (not set up here)`)),
  );
  if (named !== undefined) select.value = named;
}

function option(value, text) {
  const made = make("option", "", text);
  made.value = value;
  return made;
}

function fillSql(sql) {
  setChecked("runs", "sql");
  byId("f-sql-query").value = sql.query;
  byId("f-sql-folder").value = sql.folder;
  byId("f-sql-file").value = sql.file;
  askToday();
}

// What the file name pattern makes today, or why it makes none, from the dashboard. An answer for
// a pattern no longer in the box is let go.
async function askToday() {
  const pattern = byId("f-sql-file").value.trim();
  const asked = ++todayAsked;
  const today = byId("f-sql-today");
  if (pattern === "") {
    today.textContent = "";
    return;
  }
  try {
    const found = await get(`/api/file-name?pattern=${encodeURIComponent(pattern)}`);
    if (asked !== todayAsked) return;
    today.textContent =
      found.name !== null
        ? `Today that is ${found.name}.`
        : `That name cannot be used: ${found.problem}.`;
  } catch {
    if (asked === todayAsked) today.textContent = ""; // not answering: nothing is said
  }
}

// A command check or a query check; the one asked every, for up to, and then, is the same.
function fillCheck(check) {
  if (check.query !== undefined) {
    setChecked("check", "query");
    byId("f-check-query").value = check.query;
  } else {
    setChecked("check", "command");
    byId("f-check-command").value = check.command ?? "";
  }
  if (check.every !== undefined) byId("f-check-every").value = check.every;
  if (check.up_to !== undefined) byId("f-check-up-to").value = check.up_to;
  if (check.then !== undefined) setChecked("check-then", check.then);
}

// The timing line (asked every, for up to, and then) belongs to a command check or a query check:
// with no check chosen its controls are off, and keep what they hold.
function syncCheckTiming() {
  const off = checkedValue("check") === "none";
  for (const id of ["f-check-every", "f-check-up-to"]) byId(id).disabled = off;
  for (const input of inputs("check-then")) input.disabled = off;
}

// The jobs this one can start after.
function fillAfter(names) {
  byId("f-after").replaceChildren(...Object.entries(names).map(([key, name]) => option(key, name)));
}

// ---------------------------------------------------------------- the entry a jobs file holds

function entryOf() {
  const entry = { name: byId("f-name").value };
  const sql = checkedValue("runs") === "sql";
  if (sql) {
    // The query exactly as the box holds it; the folder and the file name without the spaces
    // around them. A SQL export has no command, folder or stored secrets.
    entry.sql = {
      connection: byId("f-sql-connection").value,
      query: byId("f-sql-query").value,
      folder: unquoted(byId("f-sql-folder").value.trim()),
      file: byId("f-sql-file").value.trim(),
    };
  } else {
    entry.command = byId("f-command").value;
    entry.folder = byId("f-folder").value;
  }
  // The box cannot show a value that holds a line break as it is: the values go as they came,
  // unless the box was changed.
  const box = byId("f-env").value;
  const env = box === envFilled ? (doc.entry.env ?? null) : envOf(box);
  if (env !== null) entry.env = env;
  if (!sql) {
    const secretsBox = byId("f-secrets").value;
    const secrets =
      secretsBox === secretsFilled ? (doc.entry.secrets ?? null) : secretsOf(secretsBox);
    if (secrets !== null) entry.secrets = secrets;
  }
  const start = startOf();
  if (start !== null) entry.start = start;
  // Each once: the ticked ones, then the one typed when it is not among them.
  const shares = ticked("shares");
  const named = byId("f-new-share").value.trim();
  if (named !== "" && !shares.includes(named)) shares.push(named);
  if (shares.length > 0) entry.shares = shares;
  const check = checkOf();
  if (check !== null) entry.waits_for = check;
  // A code that is not a whole number goes as it was typed, for the jobs file's reading to name.
  const codes = listOf(byId("f-not-yet").value).map((code) =>
    /^-?\d+$/.test(code) ? Number(code) : code,
  );
  if (codes.length > 0) entry.not_yet = codes;
  const fails = failsOf();
  if (fails !== null) entry.if_fails = fails;
  setGiven(entry, "too_long", "f-too-long");
  setGiven(entry, "if_missed", "f-if-missed");
  setGiven(entry, "late_start", "f-late-start");
  setGiven(entry, "usual_length", "f-usual-length");
  if (!atDefault("if-interrupted")) entry.if_interrupted = checkedValue("if-interrupted");
  if (!atDefault("email")) entry.email = ticked("email");
  return entry;
}

// One NAME=value a line. A line with no "=" is given no value, for the jobs file's reading to name.
function envOf(text) {
  const lines = text.split("\n").filter((line) => line.trim() !== "");
  if (lines.length === 0) return null;
  const env = {};
  for (const line of lines) {
    const at = line.indexOf("=");
    if (at < 0) env[line.trim()] = null;
    else env[line.slice(0, at).trim()] = line.slice(at + 1);
  }
  return env;
}

// One pair of double quotes around the whole value is taken off, as Windows Explorer's "Copy as
// path" puts them.
function unquoted(text) {
  return text.length >= 2 && text.startsWith('"') && text.endsWith('"') ? text.slice(1, -1) : text;
}

// One NAME=secret a line, read as the values box is, but each secret's name without the spaces
// around it and without one pair of double quotes around it, as a jobs file writes it: a secret's
// name never holds either, and a value may.
function secretsOf(text) {
  const env = envOf(text);
  if (env === null) return null;
  const secrets = {};
  for (const [name, secret] of Object.entries(env)) {
    if (secret === null) {
      secrets[name] = null;
      continue;
    }
    secrets[name] = unquoted(secret.trim());
  }
  return secrets;
}

function startOf() {
  switch (checkedValue("start")) {
    case "at":
      return withDays({ at: listOf(byId("f-at").value) }, "at-days");
    case "every": {
      const start = { every: byId("f-every").value.trim() };
      setGiven(start, "from", "f-from");
      withDays(start, "every-days");
      if (byId("f-until-success").checked) start.until_success = true;
      return start;
    }
    case "after": {
      const start = { after: byId("f-after").value };
      if (!atDefault("only-if")) start.only_if = checkedValue("only-if");
      return start;
    }
    default:
      return null; // only by hand
  }
}

function withDays(start, name) {
  if (!atDefault(name)) start.days = ticked(name);
  return start;
}

function checkOf() {
  const kind = checkedValue("check");
  if (kind !== "command" && kind !== "query") return null;
  const check =
    kind === "query"
      ? { connection: byId("f-check-connection").value, query: byId("f-check-query").value }
      : { command: byId("f-check-command").value };
  setGiven(check, "every", "f-check-every");
  setGiven(check, "up_to", "f-check-up-to");
  if (!atDefault("check-then")) check.then = checkedValue("check-then");
  return check;
}

// Tries at the page's own value and no wait: no retries, as a jobs file leaves it out.
function failsOf() {
  const tries = byId("f-tries");
  const wait = given("f-retry-wait");
  const typed = tries.value.trim();
  if ((typed === "" || typed === tries.defaultValue) && wait === null) return null;
  // A whole number is sent as one; anything else as typed, for the jobs file to refuse in its
  // own words.
  const fails = { tries: /^[0-9]+$/.test(typed) ? Number(typed) : typed === "" ? 0 : typed };
  if (wait !== null) fails.wait = wait;
  return fails;
}

// ---------------------------------------------------------------- Save and Remove

function showMistakes(lines) {
  byId("form-mistakes").replaceChildren(...lines.map((line) => make("li", "", line)));
  byId("form-refusal").hidden = lines.length === 0;
  if (lines.length > 0) byId("form-refusal").scrollIntoView({ block: "nearest" });
}

// Asks the rules first, and shows a refusal's mistakes at the top of the form, one a line.
// Otherwise the dialog says what the request would do (asking again) and sends it on "Do it"; a
// failure to ask is left to the dialog too, which says it in its own way. True when it was done.
async function act(title, body) {
  if (busy) return false;
  busy = true;
  try {
    let answer = null;
    try {
      answer = await post("/api/preview", body);
    } catch {
      answer = null;
    }
    if (answer !== null && answer.refusal !== null) {
      showMistakes(answer.mistakes);
      return false;
    }
    showMistakes([]);
    return await ask(title, body);
  } finally {
    busy = false;
  }
}

async function save() {
  if (doc === null) return;
  await keyAsked; // the key made from the name as it is now
  const key = byId("f-key").value;
  const entry = entryOf();
  const args = { job: entry, new: isNew };
  if (!isNew) args.was = doc.entry; // the rules refuse it when the job has changed since
  const body = { kind: "save_job", job: key, args };
  if (await act(`${byId("save").textContent} · ${entry.name}`, body)) {
    window.location.assign(`/#job=${encodeURIComponent(key)}`);
  }
}

async function remove() {
  if (doc === null) return;
  const body = { kind: "remove_job", job: doc.key, args: {} };
  if (await act(`${byId("remove").textContent} · ${doc.entry.name}`, body)) {
    window.location.assign("/");
  }
}

// A new job's key, made from its name by the dashboard, unless the person has typed one. An
// answer for a name that has changed since is let go.
async function makeKey() {
  const name = byId("f-name").value;
  try {
    const found = await get(`/api/new-job?name=${encodeURIComponent(name)}`);
    if (!keyTyped && byId("f-name").value === name) byId("f-key").value = found.key;
  } catch {
    // not answering: the key stays as it is, and can be typed
  }
}

// ---------------------------------------------------------------- opening

async function openForm() {
  const key = encodeURIComponent(form.dataset.key);
  try {
    doc = await get(isNew ? "/api/new-job" : `/api/jobs/${key}/entry`);
  } catch (error) {
    byId("form-error").textContent = error.message;
    byId("form-error").hidden = false;
    return;
  }
  fillAfter(doc.names);
  fill(doc.entry);
  syncCheckTiming();
  byId("form-parts").disabled = false;
}

// Typing in a choice's field, or ticking one, chooses it.
function chooseByTyping(event) {
  const choice = event.target.closest(".ce-choice");
  if (choice === null) return;
  const own = choice.querySelector('input[type="radio"]');
  if (own !== event.target) own.checked = true;
  syncCheckTiming();
}

form.addEventListener("input", chooseByTyping);
form.addEventListener("change", chooseByTyping);
byId("f-sql-file").addEventListener("input", askToday);
form.addEventListener("submit", (event) => {
  event.preventDefault();
  save();
});
byId("remove")?.addEventListener("click", remove);
if (isNew) {
  byId("f-name").addEventListener("input", () => {
    if (!keyTyped) keyAsked = makeKey();
  });
  byId("f-key").addEventListener("input", () => {
    keyTyped = true;
  });
}
openForm();
