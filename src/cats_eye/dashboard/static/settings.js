// The settings page, filled from the settings document (GET /api/settings) and switched off until
// then.
//
// Mail: Save sends the fields as they are typed (POST /api/settings/mail), and the dashboard
// reads them as `mail set` does; its sentence is shown under the buttons. The password field is
// always empty: the word beside it says whether one is stored. Send a test sends with the saved
// settings. Shared things: Rename, Add and Remove each send the whole table with that one change,
// through the dialog (set_shared); whether it can be done is the rules' answer. Stored secrets:
// each one's kept copy, file and users are drawn as the dashboard reads them when the page loads
// and again on Run the checks; a change goes through the dialog to the secrets' own routes. The
// value is typed in the one editor, goes only with the request "Do it" sends (never with the
// preview), and its box is emptied afterwards whatever came of it; no value is ever drawn.
// Database connections: each one's description, the name of its password's stored secret and its
// users; Add, Change and Remove go through the dialog to the connections' own routes. The editor
// shows the fields of the connection's shape (its kind, Oracle by TNS name or by server) and
// sends only those, each null when blank. Test connects and signs in, runs nothing of the
// owner's and shows no data. Checks: doctor's, each line with its level's word from the page.
// Sending a test, testing a connection and running the checks can take a while, so they wait
// longer than other requests, with the page's sentence shown meanwhile. When Save, Send a test,
// Test or Run the checks fails because the dashboard has restarted (a 403 for the page's old
// token), the page says so as the dialog does and reloads (`failureWords`). Every word is the
// page's or the dashboard's.
import { get, post } from "./api.js";
import { ask, failureWords } from "./dialog.js";
import { make } from "./dom.js";

// The mail test and a connection's Test are each allowed this long. The checks wait this long, 30 s
// more for the second signature that doctor asks PowerShell for, and 40 s more for each database
// connection, which doctor tests in turn (10 s for its secret, 30 s to answer); they sign in to the
// mail server too, and run doctor's other commands.
const LONG_WAIT_MS = 120_000;
const SECOND_SIGNATURE_MS = 30_000;
const CONNECTION_CHECK_MS = 40_000;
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
let editing = null; // the secret whose row opened the editor, as it was drawn; null for a new one
let editingConnection = null; // the same for the connection editor: the name of the row, or null
let testing = false; // a connection's Test is under way
let testedConnection = null; // the connection the Test line shown is about, or null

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

// ---------------------------------------------------------------- stored secrets

const SECRET_ROUTES = {
  preview: "/api/settings/secrets/preview",
  send: "/api/settings/secrets",
};

// What a row says of the secret's file: where its value is read from, and whether that can be.
function fileWords(secret) {
  if (secret.file === null) return "";
  const lead = secret.kept === null ? "read from:" : "if that is missing, read:";
  return `${lead} ${secret.file} \u2192 ${secret.key} (${secret.found})`;
}

function drawSecrets(secrets) {
  const table = byId("secrets-list");
  table.tBodies[0].replaceChildren(
    ...secrets.map((secret) => {
      const row = make("tr");
      row.dataset.name = secret.name;
      const users = make("ul", "ce-used-by");
      const names = secret.used_by.length > 0 ? secret.used_by : [table.dataset.unused];
      users.replaceChildren(...names.map((job) => make("li", "", job)));
      users.classList.toggle("ce-unused", secret.used_by.length === 0);
      const source = make("td");
      source.append(
        make("div", "ce-kept", `kept copy: ${secret.kept ?? "none"}`),
        make("div", "ce-file", fileWords(secret)),
      );
      source.querySelector(".ce-file").hidden = secret.file === null;
      const usersCell = make("td");
      usersCell.append(users);
      const acts = make("td", "ce-shared-acts");
      const buttons = [
        ["keep", secret.kept === null ? "Keep a copy" : "Replace copy", true],
        ["forget", "Forget copy", secret.kept !== null],
        ["file", secret.file === null ? "Set file" : "Change file", true],
        ["unfile", "Remove file", secret.file !== null],
        ["remove", "Remove", true],
      ];
      for (const [act, label, shown] of buttons) {
        if (!shown) continue;
        const button = make("button", "ce-btn", label);
        button.type = "button";
        button.dataset.act = act;
        button.addEventListener("click", () => secretAct(button, secret, act));
        acts.append(button, " ");
      }
      row.append(make("th", "ce-shared-key", secret.name), source, usersCell, acts);
      return row;
    }),
  );
  table.hidden = secrets.length === 0;
  byId("secrets-none").hidden = secrets.length > 0;
}

// The editor as it is for a new secret.
function resetEditor() {
  editing = null;
  byId("se-name").value = "";
  byId("se-name").readOnly = false;
  byId("se-value").value = "";
  byId("se-file").value = "";
  byId("se-key").replaceChildren();
  sayError("se-keys-error", null);
  byId("se-save").textContent = "Add";
}

// The editor opened on `secret` (a new one when null), with the focus on `focus`.
function openEditor(secret, focus) {
  resetEditor();
  editing = secret;
  if (secret !== null) {
    byId("se-name").value = secret.name;
    byId("se-name").readOnly = true;
    byId("se-save").textContent = "Save";
    if (secret.file !== null) {
      byId("se-file").value = secret.file;
      fillKeys([secret.key], secret.key);
    }
  }
  byId(focus).focus();
}

function fillKeys(keys, chosen = null) {
  byId("se-key").replaceChildren(
    ...keys.map((key) => {
      const option = make("option", "", key);
      option.value = key;
      option.selected = key === chosen;
      return option;
    }),
  );
}

// The keys of the file in the box, asked once at a time. An answer for a path that is no longer
// the one in the box is let go: its keys are another file's.
async function readKeys() {
  sayError("se-keys-error", null);
  const path = byId("se-file").value.trim();
  if (path === "") {
    byId("se-file").focus();
    return;
  }
  const button = byId("se-read-keys");
  const asked = () => byId("se-file").value.trim() === path;
  button.disabled = true;
  try {
    const answer = await post("/api/settings/secrets/keys", { path });
    if (asked()) fillKeys(answer.keys, byId("se-key").value);
  } catch (error) {
    const words = await failureWords(error);
    if (asked()) {
      fillKeys([]);
      sayError("se-keys-error", words);
    }
  } finally {
    button.disabled = false;
  }
}

// Asks the dialog to send `body`, titled by the button pressed and the secret's name; once it is
// done the secrets are drawn again from a new document. `previewBody`: what the preview is sent.
async function changeSecret(label, name, body, previewBody = body) {
  const done = await ask(`${label} \u00b7 ${name}`, body, { routes: SECRET_ROUTES, previewBody });
  if (done) await reload();
  return done;
}

// A row's button: Keep a copy and Set file open the editor on the secret; the others change it
// through the dialog, and once done the editor, if it is open on the secret, is closed: it holds
// the secret as it was, and a Save would put back what was just taken away.
async function secretAct(button, secret, act) {
  if (act === "keep") openEditor(secret, "se-value");
  else if (act === "file") openEditor(secret, "se-file");
  else {
    const done = await changeSecret(button.textContent, secret.name, { act, name: secret.name });
    if (done && editing !== null && editing.name === secret.name) resetEditor();
  }
}

// The editor's fields as the request to send, without the value, and whether a value will go with
// it. Nothing empty is sent, nor the file and key of the row the editor was opened from when they
// are as it has them: Replace copy changes only the copy. A value of only spaces is empty, as the
// dashboard reads it: the preview is not told one will be kept that "Do it" would refuse.
function editedSecret() {
  const body = { act: "set", name: byId("se-name").value.trim() };
  const file = byId("se-file").value.trim();
  const key = byId("se-key").value;
  const unchanged = editing !== null && file === editing.file && key === editing.key;
  if (file !== "" && !unchanged) {
    body.file = file;
    if (key !== "") body.key = key;
  }
  const withValue = byId("se-value").value.trim() !== "";
  return { body, withValue };
}

async function saveSecret(event) {
  event.preventDefault();
  const { body, withValue } = editedSecret();
  if (body.name === "") {
    byId("se-name").focus();
    return;
  }
  const preview = withValue ? { ...body, has_value: true } : body;
  const sent = withValue ? { ...body, value: byId("se-value").value } : body;
  try {
    const done = await changeSecret(byId("se-save").textContent, body.name, sent, preview);
    if (done) resetEditor();
  } finally {
    byId("se-value").value = ""; // whatever came of it
  }
}

// ---------------------------------------------------------------- database connections

const CONNECTION_ROUTES = {
  preview: "/api/settings/connections/preview",
  send: "/api/settings/connections",
};

// The fields each shape sends, as [the request's field, the editor's box]: a shape is the kind,
// with Oracle split by how it is reached. `database` is a different box for each.
const SHAPES = {
  "oracle-tns": [
    ["tns", "c-tns"],
    ["tns_folder", "c-tns-folder"],
    ["user", "c-user"],
    ["password", "c-password"],
    ["thick", "c-thick"],
    ["client_folder", "c-client-folder"],
  ],
  "oracle-server": [
    ["server", "c-server"],
    ["port", "c-port"],
    ["database", "c-service"],
    ["user", "c-user"],
    ["password", "c-password"],
    ["thick", "c-thick"],
    ["client_folder", "c-client-folder"],
  ],
  postgresql: [
    ["server", "c-server"],
    ["port", "c-port"],
    ["database", "c-database"],
    ["user", "c-user"],
    ["password", "c-password"],
  ],
  sqlite: [["database", "c-file"]],
  other: [
    ["url", "c-url"],
    ["password", "c-password"],
  ],
};
SHAPES.mysql = SHAPES.postgresql;
const DEFAULT_PORTS = { oracle: "1521", postgresql: "5432", mysql: "3306" };

// The shape the editor is in now.
function connectionShape() {
  const kind = byId("c-kind").value;
  if (kind !== "oracle") return kind;
  return `oracle-${document.querySelector('input[name="c-oracle-by"]:checked').value}`;
}

// Shows the fields of the current shape and hides the others; the port's hint is the kind's.
function showShape() {
  const shape = connectionShape();
  for (const wrapper of byId("connection-edit").querySelectorAll("[data-shapes]")) {
    wrapper.hidden = !wrapper.dataset.shapes.split(" ").includes(shape);
  }
  byId("c-port").placeholder = DEFAULT_PORTS[byId("c-kind").value] ?? "";
}

// The editor's request: only the current shape's fields, each null when blank. Text goes as it was
// typed; the dashboard reads the port, as typed, and cleans the rest.
function editedConnection(act) {
  const body = { act, name: byId("c-name").value.trim(), kind: byId("c-kind").value };
  for (const [field, id] of SHAPES[connectionShape()]) {
    const box = byId(id);
    if (field === "thick") body.thick = box.checked ? true : null;
    else body[field] = box.value.trim() === "" ? null : box.value;
  }
  return body;
}

// The password list: none, then each stored secret; `chosen` is kept when it can be (a connection
// may name a secret that is not set up here).
function fillPasswords(secrets, chosen = byId("c-password").value) {
  const names = secrets.map((secret) => secret.name);
  if (chosen !== "" && !names.includes(chosen)) names.push(chosen);
  byId("c-password").replaceChildren(
    ...[["", "none"], ...names.map((name) => [name, name])].map(([value, label]) => {
      const option = make("option", "", label);
      option.value = value;
      return option;
    }),
  );
  byId("c-password").value = chosen;
}

function drawConnections(connections) {
  const table = byId("connections-list");
  table.tBodies[0].replaceChildren(
    ...connections.map((connection) => {
      const row = make("tr");
      row.dataset.name = connection.name;
      const where = make("td", "ce-conn-where");
      where.append(make("div", "ce-conn-description", connection.description));
      if (connection.kind !== "sqlite") {
        const password =
          connection.password === null
            ? "none"
            : `the stored secret ${connection.password}`;
        where.append(make("div", "ce-conn-password", `password: ${password}`));
      }
      const users = make("ul", "ce-used-by");
      const names = connection.used_by.length > 0 ? connection.used_by : [table.dataset.unused];
      users.replaceChildren(...names.map((job) => make("li", "", job)));
      users.classList.toggle("ce-unused", connection.used_by.length === 0);
      const usersCell = make("td");
      usersCell.append(users);
      const acts = make("td", "ce-shared-acts");
      for (const [act, label] of [
        ["test", "Test"],
        ["change", "Change"],
        ["remove", "Remove"],
      ]) {
        const button = make("button", "ce-btn", label);
        button.type = "button";
        button.dataset.act = act;
        button.disabled = testing && act === "test";
        button.addEventListener("click", () => connectionAct(button, connection, act));
        acts.append(button, " ");
      }
      row.append(make("th", "ce-shared-key", connection.name), where, usersCell, acts);
      return row;
    }),
  );
  table.hidden = connections.length === 0;
  byId("connections-none").hidden = connections.length > 0;
}

// The editor as it is for a new connection.
function resetConnectionEditor() {
  editingConnection = null;
  byId("c-name").value = "";
  byId("c-name").readOnly = false;
  byId("c-kind").value = "oracle";
  document.querySelector('input[name="c-oracle-by"][value="tns"]').checked = true;
  for (const id of [
    "c-tns",
    "c-tns-folder",
    "c-server",
    "c-port",
    "c-service",
    "c-database",
    "c-file",
    "c-url",
    "c-user",
    "c-client-folder",
  ]) {
    byId(id).value = "";
  }
  byId("c-thick").checked = false;
  fillPasswords(doc.secrets, ""); // only stored secrets: a not-set-up name is let go
  byId("c-save").textContent = "Add";
  showShape();
}

// The editor opened on `connection`, filled from its fields as they are kept.
function openConnectionEditor(connection) {
  resetConnectionEditor();
  editingConnection = connection.name;
  const fields = connection.fields;
  byId("c-name").value = connection.name;
  byId("c-name").readOnly = true;
  byId("c-kind").value = connection.kind;
  const by = fields.tns === undefined ? "server" : "tns";
  document.querySelector(`input[name="c-oracle-by"][value="${by}"]`).checked = true;
  const database = { oracle: "c-service", sqlite: "c-file" }[connection.kind] ?? "c-database";
  const boxes = {
    tns: "c-tns",
    tns_folder: "c-tns-folder",
    server: "c-server",
    user: "c-user",
    url: "c-url",
    client_folder: "c-client-folder",
  };
  for (const [field, id] of Object.entries(boxes)) byId(id).value = fields[field] ?? "";
  byId(database).value = fields.database ?? "";
  byId("c-port").value = fields.port === undefined ? "" : String(fields.port);
  byId("c-thick").checked = fields.thick === true;
  fillPasswords(doc.secrets, connection.password ?? "");
  byId("c-save").textContent = "Save";
  showShape();
  // The first field the shape shows.
  byId({ sqlite: "c-file", other: "c-url" }[connection.kind] ?? "c-user").focus();
}

// Asks the dialog to send `body`, titled by the button pressed and the connection's name; once it
// is done the secrets and connections are drawn again. True when done.
async function changeConnection(label, name, body) {
  const done = await ask(`${label} \u00b7 ${name}`, body, { routes: CONNECTION_ROUTES });
  if (done) await reload();
  return done;
}

// A row's button: Change opens the editor on the connection; Test asks the dashboard to connect;
// Remove goes through the dialog, and once done the editor, if it is open on the connection, is
// closed.
async function connectionAct(button, connection, act) {
  if (act === "change") openConnectionEditor(connection);
  else if (act === "test") await testConnection(connection.name);
  else {
    const body = { act, name: connection.name };
    const done = await changeConnection(button.textContent, connection.name, body);
    if (done) forgetTest(connection.name);
    if (done && editingConnection === connection.name) resetConnectionEditor();
  }
}

// The Test line shown goes when the connection it is about is changed or removed.
function forgetTest(name) {
  if (testedConnection !== name) return;
  testedConnection = null;
  sayLines("connections-said", []);
  sayError("connections-error", null);
}

async function saveConnection(event) {
  event.preventDefault();
  const act = editingConnection === null ? "add" : "change";
  const body = editedConnection(act);
  if (body.name === "") {
    byId("c-name").focus();
    return;
  }
  if (await changeConnection(byId("c-save").textContent, body.name, body)) {
    forgetTest(body.name);
    resetConnectionEditor();
  }
}

// Every Test is switched off and the page's sentence shown until the dashboard has answered.
async function testConnection(name) {
  if (testing) return;
  testing = true;
  testedConnection = null;
  sayLines("connections-said", []);
  sayError("connections-error", null);
  byId("connections-waiting").hidden = false;
  const buttons = () => byId("connections-list").querySelectorAll('[data-act="test"]');
  for (const button of buttons()) button.disabled = true;
  try {
    const answer = await post("/api/settings/connections/test", { name }, { within: LONG_WAIT_MS });
    testedConnection = name;
    if (answer.ok) sayLines("connections-said", answer.lines);
    else sayError("connections-error", answer.lines.join(" "));
  } catch (error) {
    testedConnection = name;
    sayError("connections-error", await failureWords(error));
  } finally {
    testing = false;
    byId("connections-waiting").hidden = true;
    for (const button of buttons()) button.disabled = false;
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
    const connections = CONNECTION_CHECK_MS * doc.connections.length;
    const within = LONG_WAIT_MS + SECOND_SIGNATURE_MS + connections;
    const answer = await post("/api/settings/checks", {}, { within });
    list.replaceChildren(
      ...answer.checks.map((check) => {
        const line = make("li", `ce-check ${check.level}`);
        const word = list.getAttribute(`data-word-${check.level}`) ?? check.level;
        line.append(make("span", "ce-level", word), " ", make("span", "", check.text));
        return line;
      }),
    );
    try {
      await refreshSecrets();
    } catch (error) {
      // The checks ran: only the secrets were not drawn again, said as a failed reload is.
      sayError("settings-error", error.message);
    }
  } catch (error) {
    sayError("checks-error", await failureWords(error));
  } finally {
    byId("checks-waiting").hidden = true;
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- opening

// The secrets drawn again from a new document, as the checks have just looked at the files; the
// rest of the page is left as it is. Before the page has opened there is nothing to draw again.
async function refreshSecrets() {
  if (doc === null) return;
  doc.secrets = (await get("/api/settings")).secrets;
  sayError("settings-error", null);
  drawSecrets(doc.secrets);
  fillPasswords(doc.secrets);
}

// A new document: the shared things and the secrets are drawn again; the mail fields are left as
// typed.
async function reload() {
  try {
    doc = await get("/api/settings");
  } catch (error) {
    sayError("settings-error", error.message);
    return;
  }
  sayError("settings-error", null);
  drawShared(doc.shared);
  drawSecrets(doc.secrets);
  fillPasswords(doc.secrets);
  drawConnections(doc.connections);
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
  drawSecrets(doc.secrets);
  fillPasswords(doc.secrets);
  drawConnections(doc.connections);
  showShape();
  byId("mail-parts").disabled = false;
  byId("shared-parts").disabled = false;
  byId("secret-parts").disabled = false;
  byId("connection-parts").disabled = false;
}

byId("mail-form").addEventListener("submit", saveMail);
byId("mail-test").addEventListener("click", testMail);
byId("shared-add").addEventListener("submit", addShared);
byId("secret-edit").addEventListener("submit", saveSecret);
byId("se-read-keys").addEventListener("click", readKeys);
// A path changed is another file: the keys read from the one before are no longer its own. Put
// back as the row the editor was opened from has it, it has that row's key again.
byId("se-file").addEventListener("input", () => {
  const file = byId("se-file").value.trim();
  if (editing !== null && editing.file !== null && file === editing.file) {
    fillKeys([editing.key], editing.key);
  } else {
    byId("se-key").replaceChildren();
  }
  sayError("se-keys-error", null);
});
byId("se-cancel").addEventListener("click", resetEditor);
byId("connection-edit").addEventListener("submit", saveConnection);
byId("c-kind").addEventListener("change", showShape);
for (const radio of document.querySelectorAll('input[name="c-oracle-by"]')) {
  radio.addEventListener("change", showShape);
}
byId("c-cancel").addEventListener("click", resetConnectionEditor);
byId("checks-run").addEventListener("click", runChecks);
openPage();
