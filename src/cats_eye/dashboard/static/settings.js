// The settings page, filled from the settings document (GET /api/settings) and switched off until
// then.
//
// Mail: Save sends the fields as they are typed (POST /api/settings/mail), and the dashboard reads
// them as `mail set` does; its sentence is shown under the buttons. The password field is always
// empty: the word beside it says whether one is stored. Send a test sends with the saved settings.
// Shared things: Rename, Add and Remove each send the whole table with that one change, through
// the dialog (set_shared); whether it can be done is the rules' answer. Checks: doctor's, each
// line with its level's word from the page. Sending a test and running the checks can take a
// while, so they wait longer than other requests, with the page's sentence shown meanwhile. When
// Save, Send a test or Run the checks fails because the dashboard has restarted (a 403 for the
// page's old token), the page says so as the dialog does and reloads (`failureWords`). Every word
// is the page's or the dashboard's.
import { get, post } from "./api.js";
import { ask, failureWords } from "./dialog.js";
import { make } from "./dom.js";

// They sign in to the mail server and run doctor's commands, each allowed half a minute.
const LONG_WAIT_MS = 120_000;
// How long to wait before asking again after a failure: the home page's pace.
const RETRY_MS = 3000;
// Each mail setting of the document, and its field.
const MAIL_FIELDS = [
  ["server", "m-server"],
  ["port", "m-port"],
  ["user", "m-user"],
  ["from", "m-from"],
  ["to", "m-to"],
];

let doc = null; // the settings document, once it has come
let mailBusy = false; // a Save or a Send a test is under way

function byId(id) {
  return document.getElementById(id);
}

// Shows `lines` in the list `id`, hidden when there are none.
function sayLines(id, lines) {
  byId(id).replaceChildren(...lines.map((line) => make("li", "", line)));
  byId(id).hidden = lines.length === 0;
}

// Shows `message` in the paragraph `id`, hidden when there is none.
function sayError(id, message) {
  byId(id).textContent = message ?? "";
  byId(id).hidden = message === null;
}

// ---------------------------------------------------------------- mail

function fillMail(mail) {
  byId("mail-not-set-up").hidden = mail !== null;
  for (const [setting, id] of MAIL_FIELDS) {
    byId(id).value = mail === null ? "" : String(mail[setting]);
  }
  byId("m-password").value = "";
  byId("m-password-state").textContent = mail === null ? "" : mail.password;
}

// The fields as typed. A port that is not a whole number goes as it was typed, for the dashboard
// to name.
function mailBody() {
  const port = byId("m-port").value.trim();
  return {
    server: byId("m-server").value,
    port: /^\d+$/.test(port) ? Number(port) : port,
    user: byId("m-user").value,
    from: byId("m-from").value,
    to: byId("m-to").value,
    password: byId("m-password").value,
  };
}

// Runs `act` with the mail buttons switched off, saying nothing until it has said its own.
async function mailAct(act) {
  if (mailBusy) return;
  mailBusy = true;
  byId("mail-parts").disabled = true;
  sayLines("mail-said", []);
  sayError("mail-error", null);
  try {
    await act();
  } catch (error) {
    sayError("mail-error", await failureWords(error));
  } finally {
    mailBusy = false;
    byId("mail-parts").disabled = false;
  }
}

async function saveMail(event) {
  event.preventDefault();
  await mailAct(async () => {
    const answer = await post("/api/settings/mail", mailBody());
    byId("m-password").value = "";
    sayLines("mail-said", answer.lines);
    doc = await get("/api/settings");
    fillMail(doc.mail);
  });
}

async function testMail() {
  await mailAct(async () => {
    byId("mail-waiting").hidden = false;
    try {
      const answer = await post("/api/settings/mail/test", {}, { within: LONG_WAIT_MS });
      if (answer.ok === false) sayError("mail-error", answer.lines.join(" "));
      else sayLines("mail-said", answer.lines);
    } finally {
      byId("mail-waiting").hidden = true;
    }
  });
}

// ---------------------------------------------------------------- shared things

// The shared things as the document has them, key to name (null for none).
function sharedTable() {
  return Object.fromEntries(doc.shared.map((thing) => [thing.key, thing.name]));
}

// A name as typed: null when it is empty, as a thing with no name has none.
function nameOf(field) {
  const name = field.value.trim();
  return name === "" ? null : name;
}

function drawShared(things) {
  const table = byId("shared-list");
  const buttons = byId("shared-row-buttons");
  table.tBodies[0].replaceChildren(
    ...things.map((thing) => {
      const row = make("tr");
      row.dataset.key = thing.key;
      const name = make("input", "ce-field");
      name.value = thing.name ?? "";
      name.autocomplete = "off";
      name.setAttribute("aria-label", `${table.dataset.nameOf} ${thing.key}`);
      const users = make("ul", "ce-used-by");
      const names = thing.used_by.length > 0 ? thing.used_by : [table.dataset.unused];
      users.replaceChildren(...names.map((job) => make("li", "", job)));
      users.classList.toggle("ce-unused", thing.used_by.length === 0);
      const acts = make("td", "ce-shared-acts");
      acts.append(buttons.content.cloneNode(true));
      acts.querySelector('[data-act="rename"]').addEventListener("click", (event) => {
        const things = { ...sharedTable(), [thing.key]: nameOf(name) };
        changeShared(event.currentTarget, thing.key, things);
      });
      acts.querySelector('[data-act="remove"]').addEventListener("click", (event) => {
        const things = sharedTable();
        delete things[thing.key];
        changeShared(event.currentTarget, thing.key, things);
      });
      const nameCell = make("td");
      nameCell.append(name);
      const usersCell = make("td");
      usersCell.append(users);
      row.append(make("th", "ce-shared-key", thing.key), nameCell, usersCell, acts);
      return row;
    }),
  );
  table.hidden = things.length === 0;
  byId("shared-none").hidden = things.length > 0;
}

// Asks the dialog to send the table `things`, titled by the button pressed and the thing's key;
// once it is done the shared things are drawn again from a new document. True when done.
async function changeShared(button, key, things) {
  const body = { kind: "set_shared", job: "", args: { things } };
  const done = await ask(`${button.textContent} · ${key}`, body);
  if (done) await reload();
  return done;
}

async function addShared(event) {
  event.preventDefault();
  const key = byId("s-key").value.trim();
  if (key === "") {
    byId("s-key").focus();
    return;
  }
  const things = { ...sharedTable(), [key]: nameOf(byId("s-name")) };
  if (await changeShared(byId("shared-add-button"), key, things)) {
    byId("s-key").value = "";
    byId("s-name").value = "";
  }
}

// ---------------------------------------------------------------- checks

async function runChecks() {
  const button = byId("checks-run");
  const list = byId("checks-list");
  button.disabled = true;
  byId("checks-waiting").hidden = false;
  sayError("checks-error", null);
  list.replaceChildren();
  try {
    const answer = await post("/api/settings/checks", {}, { within: LONG_WAIT_MS });
    list.replaceChildren(
      ...answer.checks.map((check) => {
        const line = make("li", `ce-check ${check.level}`);
        const word = list.getAttribute(`data-word-${check.level}`) ?? check.level;
        line.append(make("span", "ce-level", word), " ", make("span", "", check.text));
        return line;
      }),
    );
  } catch (error) {
    sayError("checks-error", await failureWords(error));
  } finally {
    byId("checks-waiting").hidden = true;
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- opening

// A new document: the shared things are drawn again; the mail fields are left as typed.
async function reload() {
  try {
    doc = await get("/api/settings");
  } catch (error) {
    sayError("settings-error", error.message);
    return;
  }
  sayError("settings-error", null);
  drawShared(doc.shared);
}

async function openPage() {
  try {
    doc = await get("/api/settings");
  } catch (error) {
    sayError("settings-error", error.message); // and ask again, as the home page does
    window.setTimeout(openPage, RETRY_MS);
    return;
  }
  sayError("settings-error", null);
  fillMail(doc.mail);
  drawShared(doc.shared);
  byId("mail-parts").disabled = false;
  byId("shared-parts").disabled = false;
}

byId("mail-form").addEventListener("submit", saveMail);
byId("mail-test").addEventListener("click", testMail);
byId("shared-add").addEventListener("submit", addShared);
byId("checks-run").addEventListener("click", runChecks);
openPage();
