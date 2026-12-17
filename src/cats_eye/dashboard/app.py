"""The dashboard's web app: its security rules and its pages.

The rules hold for every answer, the files under /static/ and the errors included:
- the Host must be the local address on our port;
- anything but GET and HEAD must carry the page's token and come from our own pages (Origin);
  OPTIONS is always refused, as there is nothing to allow another site;
- no answer lets another site read it or frame it, and none carries an Access-Control- header;
- an error in a view is logged by its class name and where it was raised, and answered without
  its text or a traceback."""

import hmac
import sqlite3
from collections.abc import Mapping
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path, PurePosixPath
from typing import Any

from flask import Flask, Response, abort, render_template, request
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

from cats_eye import (
    ask,
    connections,
    db,
    doctor,
    jobsfile,
    logs,
    mail,
    rules,
    said,
    secret_files,
    secrets,
    sql_launch,
    store,
    stored_secrets,
    today,
    whatif,
)
from cats_eye.clock import Clock, from_text, show, show_time
from cats_eye.connections import Connection
from cats_eye.dashboard import HOST, address, databases, day, forms, pane
from cats_eye.model import WORDS, Job, Request, RunState, State

TOKEN_HEADER = "X-Cats-Eye-Token"
FAILED = "Something went wrong. The dashboard log has details."
NOT_A_DAY = "The day must be a date written as YYYY-MM-DD."
NO_SUCH_JOB = "There is no such job."
OUTPUT_SHOWN_BYTES = 200_000  # a run's page shows this much of the end of each try's output
OUTPUT_CUT = f"Showing the end of the output (the last {OUTPUT_SHOWN_BYTES // 1000} KB)."
OUTPUT_EMPTY = (
    "This try printed nothing. A job that writes to its own log file prints nothing here."
)
OUTPUT_NONE = "No output is kept for this try."
OUTPUT_UNREADABLE = "The output of this try could not be read."
OUTPUT_NOT_YET = "Nothing printed yet."  # the try running now: its file is empty or not made yet
# The page's six controls (Run again is Run now with the jobs after it), the job form's Save and
# Remove, the settings page's shared things, and a drag on the timeline: a move of today's run,
# or a new time from now on (`retime`, sent as the job saved with that time; the Move dialog
# offers it too).
PAGE_KINDS = frozenset(
    {
        "run_now",
        "skip",
        "move",
        "stop",
        "on",
        "off",
        "save_job",
        "remove_job",
        "set_shared",
        "retime",
    }
)
PAGE_WAIT_S = 5.0  # how long a control waits for a running scheduler to answer
NOT_A_REQUEST = 'The request must be an object with "kind", "job" and "args".'
# The arguments each control may send, with the type of each. A `datetime` is text that
# `clock.from_text` reads: a drag sends moments, the Move dialog clock times.
_PAGE_ARGS: dict[str, dict[str, type]] = {
    "run_now": {"with_followers": bool},
    "move": {"to": str, "from": str, "from_at": datetime, "to_at": datetime},
    "save_job": {"job": dict, "new": bool, "was": dict},
    "remove_job": {},
    "set_shared": {"things": dict},
    "retime": {"from_at": datetime, "to_at": datetime, "from": str, "to": str},
}
# How each type of argument is said in the sentence that refuses another type.
_KEPT_AS = {
    bool: "true or false",
    dict: "an object",
    str: "a time written as HH:MM",
    datetime: "a moment written as YYYY-MM-DDTHH:MM:SSZ",
}
_PAGE_BODY = frozenset({"kind", "job", "args"})
_DRAGGED = frozenset({"from_at", "to_at"})  # the arguments of a drag, both always given
_BY_CLOCK = frozenset({"from", "to"})
# How far from now a moment may be, either way: the page never sends one further.
_MOMENT_REACH = timedelta(days=400)
QUESTION = "Move {name} from {old} to {new}?"  # asked when a dragged run is let go
NOT_MAIL_SETTINGS = (
    'The mail settings must be an object with "server", "port", "user", "from", "to" and '
    '"password".'
)
NOT_A_SECRET_CHANGE = "That is not a stored secret change."
# Until the job form knows SQL (stage 4, pull request B), it would lose a job's SQL: refused.
SQL_ON_THE_PAGE = "This job runs SQL; the page cannot change it yet. Change it in a jobs file."
NO_PATH = "The keys cannot be read: no path was given."
# How long the settings document waits, in all, for the states of the stored secrets, and the keys
# route for the keys of a file: a file on a share that does not answer must not hold one of the
# dashboard's few threads for long.
SECRET_STATES_WAIT_S = 5.0
_SECRET_FIELDS = ("value", "file", "key")
_MAIL_BODY = frozenset({"server", "port", "user", "from", "to", "password"})
_EVERY_ANSWER = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}
# The types of the files under /static/, whatever the PC says: Python takes them from the Windows
# registry, where .js can be text/plain, and with nosniff a browser then refuses the file.
_STATIC_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}


def _named(host: str, port: int) -> str:
    """The host and port as a browser sends them in Host and Origin: without port 80, which is
    http's own (Werkzeug drops it from `request.host` too)."""
    return host if port == 80 else f"{host}:{port}"


def _same(given: str, token: str) -> bool:
    # As bytes: compare_digest refuses text that is not ASCII, and a header can hold any.
    return hmac.compare_digest(given.encode(), token.encode())


def _page_request(body: object, now: datetime) -> Request | str:
    """The request one of the page's controls sends, or why the body is not one (a sentence).
    Only its shape is checked: what its values mean, a time included, is for the rules. A moment
    must be text a moment can be read from. A move or a retime gives clock times or moments,
    never a mix; a drag (a `move` by moments) gives both its moments, and a retime both of
    whichever it gives. A moment more than 400 days from `now` is not a moment (`_reads_as`)."""
    if not isinstance(body, dict) or not body.keys() <= _PAGE_BODY:
        return NOT_A_REQUEST
    kind, job, args = body.get("kind"), body.get("job"), body.get("args", {})
    if not isinstance(kind, str) or kind not in PAGE_KINDS:
        return f"The kind must be one of {', '.join(sorted(PAGE_KINDS))}."
    if not isinstance(job, str):
        return "The job must be a text."
    if not isinstance(args, dict):
        return "The args must be an object."
    allowed = _PAGE_ARGS.get(kind, {})
    for name, value in args.items():
        if name not in allowed:
            return f'{kind} takes no argument "{name}".'
        if not _reads_as(allowed[name], value, now):
            return f"{name} must be {_KEPT_AS[allowed[name]]}."
    dragged, by_clock = args.keys() & _DRAGGED, args.keys() & _BY_CLOCK
    if dragged and by_clock:
        return f'A {kind} takes "from" and "to", or "from_at" and "to_at", never a mix.'
    if kind == "retime" and by_clock and by_clock != _BY_CLOCK:
        return 'retime needs both "from" and "to".'
    if (dragged or (kind == "retime" and not by_clock)) and dragged != _DRAGGED:
        return f'{kind} needs both "from_at" and "to_at".'
    return Request(kind, job, dict(args))


def _reads_as(kept_as: type, value: object, now: datetime) -> bool:
    """Whether an argument's value is of its type; a moment is text `clock.from_text` reads, no
    more than 400 days from `now` either way. The page never sends one further, and that keeps
    out every moment near year 1 or 9999, whose day the rules could not work out in local time."""
    if kept_as is not datetime:
        return isinstance(value, kept_as)
    if not isinstance(value, str):
        return False
    try:
        moment = from_text(value)
    except ValueError:
        return False
    return abs(moment - now) <= _MOMENT_REACH


def _is_drag(asked: Request) -> bool:
    """A drag on the timeline: a move or a new time from now on, given by moments. Its preview
    carries the day as it would be."""
    return "from_at" in asked.args


def _made_here(asked: Request) -> bool:
    """A request the rules do not take as it is: a drag, or a new time from now on however it is
    given. It is sent as the request `_turned` makes of it."""
    return asked.kind == "retime" or _is_drag(asked)


def _moments(asked: Request) -> tuple[datetime, datetime]:
    """A drag's two moments: the slot of the run dragged, and where it was dropped."""
    return from_text(asked.args["from_at"]), from_text(asked.args["to_at"])


def _turned(asked: Request, state: State, now: datetime, tz: tzinfo) -> Request:
    """The request a drag or a new time from now on is sent as: a move by moments becomes the
    move the command line sends (`forms.move_request`), a retime the job saved with its new time
    (`forms.retime_request`). A retime's clock times are today's moments (`forms.today_at`,
    "to" first, as `move` reads them), and its "to" is saved as it was typed. A move of no job
    has no clock times to give: it is sent with none, and the rules refuse it for its job, in
    their words. Raises `forms.Refused`."""
    key = asked.job_key or ""
    if asked.kind == "retime":
        if _is_drag(asked):
            from_at, to_at = _moments(asked)
            return forms.retime_request(state, key, from_at, to_at, now, tz)
        to_at = forms.today_at(asked.args["to"], now, tz)
        from_at = forms.today_at(asked.args["from"], now, tz)
        typed = rules.clock_time(asked.args["to"])  # today_at has read it
        return forms.retime_request(state, key, from_at, to_at, now, tz, typed)
    from_at, to_at = _moments(asked)
    job = state.jobs.get(key)
    if job is None:
        return Request("move", key)
    return forms.move_request(job, from_at, to_at, now, tz)


def _refused(refusal: str) -> dict[str, Any]:
    """A preview's answer for a refusal: it, the mistakes it names, and no lines."""
    return {"refusal": refusal, "mistakes": rules.mistakes_of(refusal), "lines": []}


def _dropped(
    asked: Request, state: State, doc: dict[str, Any] | None, now: datetime, tz: tzinfo
) -> dict[str, Any]:
    """What a preview of a drag adds: the day as it would be, the time it was dropped at in
    words, and the question asked when it is let go there (QUESTION, from where its run is drawn
    in `state`). No day and no question for a refusal."""
    from_at, to_at = _moments(asked)
    new = show_time(to_at, tz)
    question = None
    job = state.jobs.get(asked.job_key or "")
    if doc is not None and job is not None:
        at = rules.runs_to_come_today(state, job.key, now, tz).get(from_at, from_at)
        question = QUESTION.format(name=job.name, old=show_time(at, tz), new=new)
    return {"day": doc, "to_label": new, "question": question}


def _mail_form(body: object) -> tuple[mail.Settings, str] | str:
    """The mail settings the settings page sends, read as `mail set` reads them, and the password
    ("" when none was given); or the sentence that refuses them. "user" and "password" may be
    null or left out."""
    if not isinstance(body, dict) or not body.keys() <= _MAIL_BODY:
        return NOT_MAIL_SETTINGS
    server, sender, to = body.get("server"), body.get("from"), body.get("to")
    user, password = body.get("user"), body.get("password")
    if not (isinstance(server, str) and isinstance(sender, str) and isinstance(to, str)):
        return NOT_MAIL_SETTINGS
    if not (isinstance(user, str | None) and isinstance(password, str | None)):
        return NOT_MAIL_SETTINGS
    port = body.get("port")
    if not isinstance(port, int) or isinstance(port, bool):
        return mail.BAD_PORT
    try:
        return mail.read(server, port, user, sender, to), password or ""
    except ValueError as refused:  # its text is a sentence made to be shown
        return str(refused)


def _mail_document(settings: mail.Settings) -> dict[str, Any]:
    """The saved mail settings as the settings page shows them: the password only as whether one
    is stored. The sign-in name is empty when it is the sender's address, so the field keeps
    following "Send from" (`mail.read` fills it in again)."""
    return {
        "server": settings.server,
        "port": settings.port,
        "user": "" if settings.user == settings.sender else settings.user,
        "from": settings.sender,
        "to": ", ".join(settings.to),
        "password": mail.password_words(),
    }


def _shared_document(things: dict[str, str | None], jobs: dict[str, Job]) -> list[dict[str, Any]]:
    """Each shared thing with its name (or null) and the names of the jobs that share it."""
    return [
        {
            "key": key,
            "name": name,
            "used_by": [job.name for job in jobs.values() if key in job.shares],
        }
        for key, name in things.items()
    ]


def _secrets_document(
    defined: dict[str, stored_secrets.Secret],
    states: Mapping[str, tuple[str | None, str | None]],
    jobs: dict[str, Job],
    connected: Mapping[str, Connection],
) -> list[dict[str, Any]]:
    """Each stored secret with the state of its kept copy and of its file (`states`, each read on
    its own: a kept copy never hides the file's state), and who uses it: the jobs that name it,
    then the database connections whose password it is (`stored_secrets.users`). No value."""
    return [
        {
            "name": name,
            "kept": states[name][0],
            "file": secret.file,
            "key": secret.file_key,
            "found": states[name][1],
            "used_by": stored_secrets.users(name, jobs.values(), connected.values()),
        }
        for name, secret in defined.items()
    ]


def _secret_act(body: object, *, preview: bool) -> stored_secrets.Act | None:
    """The act a stored secret's body asks for, or None when it is not one. A preview never
    carries a value: it says `has_value` instead, and is read as if one were given."""
    if not isinstance(body, dict) or not isinstance(body.get("name"), str):
        return None
    kind = body.get("act")
    if kind not in ("set", "forget", "unfile", "remove"):
        return None
    if any(not isinstance(body.get(field), str | None) for field in _SECRET_FIELDS):
        return None
    has_value = body.get("has_value", False)
    if not isinstance(has_value, bool) or (preview and "value" in body):
        return None
    value = "x" if preview and has_value else body.get("value")
    return stored_secrets.Act(kind, body["name"], value, body.get("file"), body.get("key"))


def _name(conn: sqlite3.Connection, key: str) -> str:
    job = store.get_job(conn, key)
    return key if job is None else job.name


def _form_reads(conn: sqlite3.Connection) -> tuple[dict[str, Job], dict[str, list[str]]]:
    """The jobs that are not removed, and the lists the job form offers: the keys of the shared
    things and the names of the stored secrets; all read at one moment."""
    with store.one_reading(conn):
        offered = {"shared": list(store.shared(conn)), "secrets": list(store.stored_secrets(conn))}
        return store.jobs(conn), offered


def _unknown_secrets(conn: sqlite3.Connection, asked: Request) -> list[str]:
    """The mistakes of a job to save that is given a secret not stored here; none for any other
    request. A drag's retime keeps the job's secrets as they are and is not checked."""
    if asked.kind != "save_job":
        return []
    job = asked.args.get("job")
    if not isinstance(job, Mapping):
        return []
    return forms.unknown_secrets(job, store.stored_secrets(conn))


def _runs_sql(conn: sqlite3.Connection, asked: Request) -> bool:
    """Whether the request is a job saved from the page that runs SQL, as it is stored or as it
    is sent: an export (`sql`), or a wait for a query. The form does not know SQL yet, and would
    turn a query check into a command. Only a save as the page sends it: a drag's retime is made
    from the job as it is stored, its SQL kept."""
    if asked.kind != "save_job":
        return False
    entry = asked.args.get("job")
    if isinstance(entry, Mapping):
        waits = entry.get("waits_for")
        if "sql" in entry or (isinstance(waits, Mapping) and "query" in waits):
            return True
    key = asked.job_key or ""
    job = store.get_job(conn, key)
    if job is None or store.removed_at(conn, key) is not None:
        return False
    return job.sql is not None or (job.waits_for is not None and job.waits_for.query is not None)


def _entry_document(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    """What the job form is filled from: the job's entry, the names of the other jobs (for
    "after another job"), the keys of the shared things and the names of the stored secrets. None
    for a key that is no job, or a removed one: it cannot be changed."""
    jobs, offered = _form_reads(conn)
    job = jobs.get(key)
    if job is None:
        return None
    names = {other: found.name for other, found in jobs.items() if other != key}
    return {"key": key, "entry": forms.entry_of(job), "names": names, **offered}


def _new_entry_document(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    """The same for a new job: an empty entry, every job's name, and the key made from `name`
    (none without a name). The key made is none a job has ever had: a removed job's runs are
    kept under its key, and a new job given it would take them over."""
    with store.one_reading(conn):
        jobs, offered = _form_reads(conn)
        taken = store.job_keys(conn)
    made = forms.key_from_name(name, taken) if name.strip() else ""
    names = {key: job.name for key, job in jobs.items()}
    return {"key": made, "entry": {}, "names": names, **offered}


def _saved_output(home: Path, kept: str) -> tuple[str, bool] | None:
    """The end of a try's saved output and whether the start was cut off; None when there is no
    file to show. `kept` is a path from the data folder: it is read only when, with every `..` and
    link resolved, it is inside the output folder. A file inside that cannot be read raises
    OSError."""
    try:
        inside = (home / "output").resolve()
        path = (home / kept).resolve()
        if not path.is_relative_to(inside) or not path.is_file():
            return None
    except OSError:
        return None
    with path.open("rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(0, size - OUTPUT_SHOWN_BYTES))
        data = handle.read(OUTPUT_SHOWN_BYTES)
    return data.decode("utf-8", errors="replace"), size > OUTPUT_SHOWN_BYTES


def _try_words(result: str | None, *, current: bool) -> str:
    """A try's result in words. A try with no result is running only when it is the last try of a
    running run; any other was cut off, and the run was marked interrupted."""
    if result is None:
        return "running" if current else WORDS[RunState.INTERRUPTED]
    try:
        return WORDS[RunState(result)]
    except ValueError:
        return result


def create_app(home: Path, clock: Clock, tz: tzinfo, *, port: int, token: str, boot: str) -> Flask:
    """The app for a dashboard on `port` whose pages carry `token`. `boot` names this start of the
    dashboard."""
    log = logs.setup(home, "dashboard")
    app = Flask(__name__)
    app.debug = False  # never on, whatever FLASK_DEBUG says
    app.config["CHECKS"] = doctor.checks  # a test puts a stand-in here
    app.config["SECRET_STATES_WAIT_S"] = SECRET_STATES_WAIT_S  # a test makes it short
    secret_states = stored_secrets.States()  # reads of secrets' states and files' keys under way
    hosts = {_named(name, port) for name in (HOST, "localhost")}
    origins = {f"http://{host}" for host in hosts}

    @app.before_request
    def guard() -> None:
        if request.host not in hosts:
            abort(403)
        if request.method in ("GET", "HEAD"):
            return
        if (
            request.method == "OPTIONS"
            or not _same(request.headers.get(TOKEN_HEADER, ""), token)
            or request.headers.get("Origin") not in origins
        ):
            abort(403)

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers.update(_EVERY_ANSWER)
        static = request.path.startswith("/static/")
        response.headers["Cache-Control"] = "no-cache" if static else "no-store"
        kind = _STATIC_TYPES.get(PurePosixPath(request.path).suffix) if static else None
        if kind is not None and response.status_code == 200:
            response.mimetype = kind
        return response

    @app.errorhandler(Exception)
    def failed(error: Exception) -> ResponseReturnValue:
        if isinstance(error, HTTPException):  # 403, 404 and the like are answers, not errors
            return error
        log.error(
            "%s %s failed: %s\n%s",
            request.method,
            request.path,
            type(error).__name__,
            logs.where(error),
        )
        if request.path.startswith("/api/"):
            return {"error": FAILED}, 500
        return render_template("error.html", message=FAILED), 500

    @app.context_processor
    def page() -> dict[str, str]:
        return {"token": token, "boot": boot}

    @app.get("/")
    def home_page() -> str:
        """The home screen: a shell its scripts fill from the day document."""
        return render_template("home.html")

    @app.get("/runs/<int:run_id>")
    def run_output(run_id: int) -> ResponseReturnValue:
        """One run: its state and times, then each try with the end of its saved output."""
        conn = db.connect(home)
        try:
            with store.one_reading(conn):
                run = store.get_run(conn, run_id)
                if run is None:
                    abort(404)
                job_name = _name(conn, run.job_key)
                attempts = store.tries(conn, run_id)
        finally:
            conn.close()
        tries = []
        for attempt in attempts:
            current = run.state is RunState.RUNNING and attempt is attempts[-1]
            note = OUTPUT_NONE
            try:
                saved = _saved_output(home, attempt.output)
            except OSError as error:
                saved = None
                note = OUTPUT_UNREADABLE
                log.error("run %s: its output could not be read (%s)", run_id, type(error).__name__)
            else:
                if current and (saved is None or saved[0] == ""):
                    saved, note = None, OUTPUT_NOT_YET
            ended = None if attempt.ended_at is None else show(attempt.ended_at, tz)
            tries.append(
                {
                    "number": attempt.number,
                    "started": show(attempt.started_at, tz),
                    "ended": ended,
                    "result": _try_words(attempt.result, current=current),
                    "exit": today.try_exit_words(attempt),
                    "text": None if saved is None else saved[0],
                    "cut": saved is not None and saved[1],
                    "note": note,
                }
            )
        return render_template(
            "run.html",
            job_key=run.job_key,
            job_name=job_name,
            symbol=day.SYMBOLS[run.state.value],
            words=today.run_words(run),
            due=show(run.due_at, tz),
            started=None if run.started_at is None else show(run.started_at, tz),
            ended=None if run.ended_at is None else show(run.ended_at, tz),
            tries=tries,
            cut=OUTPUT_CUT,
            empty=OUTPUT_EMPTY,
        )

    @app.get("/api/day")
    def day_document() -> ResponseReturnValue:
        """The day document: today's, or with `?day=YYYY-MM-DD` that of a day kept before it."""
        now = clock.now()
        asked = request.args.get("day")
        shown_day = None
        if asked is not None:
            try:
                shown_day = date.fromisoformat(asked)
            except ValueError:
                return {"error": NOT_A_DAY}, 400
            if shown_day.isoformat() != asked:  # another ISO form, such as 2026-W50-1
                return {"error": NOT_A_DAY}, 400
        conn = db.connect(home)
        try:
            return day.document(conn, now, tz, shown_day, boot=boot)
        except day.NoSuchDay as refused:  # its text is a sentence made to be shown
            return {"error": str(refused)}, 400
        finally:
            conn.close()

    @app.get("/api/jobs/<key>")
    def job_pane(key: str) -> ResponseReturnValue:
        """The job pane's document; 404 for a key that is no job."""
        now = clock.now()
        conn = db.connect(home)
        try:
            found = pane.document(conn, key, now, tz, live=ask.scheduler_is_live(conn, now))
        finally:
            conn.close()
        if found is None:
            return {"error": NO_SUCH_JOB}, 404
        return found

    def job_form(key: str | None, name: str | None) -> str:
        return render_template(
            "job_form.html",
            new=key is None,
            key=key or "",
            name=name,
            defaults=forms.defaults(),
            days=jobsfile.DAY_NAMES,
            events=forms.EMAIL_EVENTS,
        )

    @app.get("/jobs/new")
    def new_job_form() -> str:
        """The job form for a new job: a shell `form.js` fills."""
        return job_form(None, None)

    @app.get("/jobs/<key>/edit")
    def job_edit_form(key: str) -> ResponseReturnValue:
        """The job form for the job `key`; 404 for a key that is no job, or a removed one."""
        conn = db.connect(home)
        try:
            job = store.jobs(conn).get(key)
        finally:
            conn.close()
        if job is None:
            return render_template("error.html", message=NO_SUCH_JOB), 404
        return job_form(key, job.name)

    @app.get("/api/new-job")
    def new_job_entry() -> ResponseReturnValue:
        """A new job's form document, at a path no job's key can take (`/api/jobs/new/entry` is
        the entry of a job whose key is "new"); `?name=` gives the key made from that name."""
        conn = db.connect(home)
        try:
            return _new_entry_document(conn, request.args.get("name", ""))
        finally:
            conn.close()

    @app.get("/api/jobs/<key>/entry")
    def job_entry(key: str) -> ResponseReturnValue:
        """The job form's document for the job `key`; 404 for a key that is no job, or a removed
        one."""
        conn = db.connect(home)
        try:
            found = _entry_document(conn, key)
        finally:
            conn.close()
        if found is None:
            return {"error": NO_SUCH_JOB}, 404
        return found

    @app.post("/api/preview")
    def preview() -> ResponseReturnValue:
        """What a control would do if it were sent now (`whatif.preview`): the rules' refusal with
        the mistakes it names, one a line (`rules.mistakes_of`), or the lines. Nothing is written.
        A job to save also has a `warning` (`forms.folder_warning`), null when there is none.

        A drag (by moments) also has `to_label`, the time it was dropped at in words, `day`, the
        day document made from the state the rules would give, and `question`, asked when it is
        let go (both null for a refusal). A drag or a retime the page cannot turn into a request
        (`forms.Refused`) is answered as a refusal.

        Everything is read at one moment (`store.one_reading`): the request a drag becomes is
        made from the state the rules then judge it against."""
        now = clock.now()
        asked = _page_request(request.get_json(silent=True), now)
        if isinstance(asked, str):
            return {"error": asked}, 400
        conn = db.connect(home)
        try:
            with store.one_reading(conn):
                if _runs_sql(conn, asked):
                    return _refused(SQL_ON_THE_PAGE)
                unknown = _unknown_secrets(conn, asked)
                if unknown:
                    return {"refusal": "; ".join(unknown), "mistakes": unknown, "lines": []}
                sent = asked
                state = store.load_state(conn, now) if _made_here(asked) else None
                if state is not None:
                    try:
                        sent = _turned(asked, state, now, tz)
                    except forms.Refused as refused:
                        answer = _refused(str(refused))
                        if _is_drag(asked):
                            answer.update(_dropped(asked, state, None, now, tz))
                        return answer
                found = whatif.preview(conn, sent, now, tz, live=ask.scheduler_is_live(conn, now))
                answer: dict[str, Any] = {
                    "refusal": found.refusal,
                    "mistakes": rules.mistakes_of(found.refusal),
                    "lines": list(found.lines),
                }
                if asked.kind == "save_job":
                    answer["warning"] = forms.folder_warning(asked.args.get("job", {}))
                if state is not None and _is_drag(asked):
                    after = found.after
                    doc = (
                        None
                        if after is None
                        else day.document(conn, now, tz, state=after, boot=boot)
                    )
                    answer.update(_dropped(asked, state, doc, now, tz))
        finally:
            conn.close()
        return answer

    @app.post("/api/requests")
    def send_request() -> ResponseReturnValue:
        """A control, sent as the command line sends it (`ask.send`): the outcome, and the lines of
        `said.done` when it is done, else the sentence of `said.not_done`. A drag or a retime is
        sent as the request it becomes (`_turned`); one the page cannot turn into a request
        (`forms.Refused`) is refused, and nothing is sent."""
        now = clock.now()
        asked = _page_request(request.get_json(silent=True), now)
        if isinstance(asked, str):
            return {"error": asked}, 400
        conn = db.connect(home)
        try:
            if _runs_sql(conn, asked):
                return {"outcome": "refused", "lines": [f"Not done: {SQL_ON_THE_PAGE}"]}
            unknown = _unknown_secrets(conn, asked)
            if unknown:
                return {
                    "outcome": "refused",
                    "lines": [f"Not done: {'; '.join(unknown)}."],
                }
            before = store.load_state(conn, now)
            # Shared things that are already so are sent all the same, and said to change nothing.
            things = asked.args.get("things")  # the rules refuse a request with none
            already_so = asked.kind == "set_shared" and things == store.shared(conn)
            if _made_here(asked):
                try:
                    asked = _turned(asked, before, now, tz)
                except forms.Refused as refused:  # nothing is sent
                    return {
                        "outcome": "refused",
                        "lines": [said.not_done(asked, "refused", str(refused))[0]],
                    }
            outcome, reason = ask.send(conn, home, asked, clock, tz, wait_s=PAGE_WAIT_S)
            if outcome == "done":
                after = store.load_state(conn, clock.now())
                name = _name(conn, asked.job_key or "")
                lines = (
                    [said.NOTHING_CHANGED]
                    if already_so
                    else said.done(asked, name, before, after, tz)
                )
            else:
                lines = [said.not_done(asked, outcome, reason)[0]]
        finally:
            conn.close()
        return {"outcome": outcome, "lines": lines}

    # ------------------------------------------------------------ settings
    # The mail password never leaves the server: no answer, page or log line holds it, and the
    # mail routes log nothing from the request. A failure of the password store or the mail server
    # is answered and logged only by its safe sentence.

    @app.get("/settings")
    def settings_page() -> str:
        """The settings page: a shell `settings.js` fills from the settings document."""
        return render_template("settings.html", address=address(port), labels=doctor.LABELS)

    @app.get("/api/settings")
    def settings_document() -> ResponseReturnValue:
        """The saved mail settings (null when mail is not set up), the shared things and who uses
        them, the stored secrets with the states of their kept copies and files and who uses
        them, and the dashboard's address. The states are read with the database closed, within
        `SECRET_STATES_WAIT_S` seconds in all (`stored_secrets.States`): one not read by then is
        said not to have answered, so the page never holds a thread for long."""
        conn = db.connect(home)
        try:
            with store.one_reading(conn):
                saved = mail.load(conn)
                things, jobs = store.shared(conn), store.jobs(conn)
                defined = store.stored_secrets(conn)
                connected = store.connections(conn)
                connections_list = databases.document(conn, connected, jobs.values())
        finally:
            conn.close()
        states = secret_states.of(defined, within_s=app.config["SECRET_STATES_WAIT_S"])
        return {
            "mail": None if saved is None else _mail_document(saved),
            "shared": _shared_document(things, jobs),
            "secrets": _secrets_document(defined, states, jobs, connected),
            "connections": connections_list,
            "address": address(port),
        }

    @app.post("/api/settings/mail")
    def save_mail() -> ResponseReturnValue:
        """Save the mail settings, as `mail set` does: a password given is put in the password
        store first; with none given, the one stored is kept, and there must be one. A refusal
        is a 400 with its sentence, and nothing is saved."""
        form = _mail_form(request.get_json(silent=True))
        if isinstance(form, str):
            return {"error": form}, 400
        settings, password = form
        if password:
            try:
                secrets.put(mail.PASSWORD_NAME, password)
            except secrets.Unavailable as error:
                log.error("mail settings: the password was not saved (%s)", error)
                return {"error": mail.password_not_saved(error)}, 400
        else:
            try:
                stored = secrets.get(mail.PASSWORD_NAME)
            except secrets.Unavailable as error:
                log.error("mail settings: the stored password cannot be checked (%s)", error)
                why = f"The stored password cannot be checked ({error}), so nothing was changed."
                return {"error": why}, 400
            if not stored:
                return {"error": mail.NO_PASSWORD}, 400
        conn = db.connect(home)
        try:
            mail.save(conn, settings)
        finally:
            conn.close()
        return {"ok": True, "lines": [mail.set_up_words(settings.sender)]}

    @app.post("/api/settings/mail/test")
    def test_mail() -> ResponseReturnValue:
        """Send the test email with the saved settings, as `mail test` does."""
        conn = db.connect(home)
        try:
            sent, sentence = mail.send_test(conn)
        finally:
            conn.close()
        if not sent:
            log.warning("mail test: %s", sentence)
        return {"ok": sent, "lines": [sentence]}

    @app.post("/api/settings/secrets/preview")
    def preview_secret() -> ResponseReturnValue:
        """What a stored secret's change would do, as `change` would do it. The body never holds
        the value: `has_value` says one will be given. Nothing is written."""
        act = _secret_act(request.get_json(silent=True), preview=True)
        if act is None:
            return {"error": NOT_A_SECRET_CHANGE}, 400
        conn = db.connect(home)
        try:
            return {"refusal": None, "lines": stored_secrets.preview(conn, act)}
        except stored_secrets.Refused as refused:  # its text is a sentence made to be shown
            return {"refusal": str(refused), "lines": []}
        finally:
            conn.close()

    @app.post("/api/settings/secrets")
    def change_secret() -> ResponseReturnValue:
        """Change a stored secret through `stored_secrets.change`. The value goes from the body
        to the password store and nowhere else: not the requests table, not a log line, not an
        answer."""
        act = _secret_act(request.get_json(silent=True), preview=False)
        if act is None:
            return {"error": NOT_A_SECRET_CHANGE}, 400
        conn = db.connect(home)
        try:
            lines = stored_secrets.change(conn, act)
        except stored_secrets.Refused as refused:
            return {"outcome": "refused", "lines": [f"Not done: {refused}."]}
        finally:
            conn.close()
        return {"outcome": "done", "lines": lines}

    @app.post("/api/settings/connections/preview")
    def preview_connection() -> ResponseReturnValue:
        """What a database connection's change would do. Nothing is written."""
        try:
            act = databases.read_act(request.get_json(silent=True))
        except databases.NotAChange:
            return {"error": databases.NOT_A_CONNECTION_CHANGE}, 400
        except connections.Refused as refused:
            return {"refusal": str(refused), "lines": []}
        conn = db.connect(home)
        try:
            return {"refusal": None, "lines": connections.preview(conn, act)}
        except connections.Refused as refused:
            return {"refusal": str(refused), "lines": []}
        finally:
            conn.close()

    @app.post("/api/settings/connections")
    def change_connection() -> ResponseReturnValue:
        """Change a database connection through `connections.change`."""
        try:
            act = databases.read_act(request.get_json(silent=True))
        except databases.NotAChange:
            return {"error": databases.NOT_A_CONNECTION_CHANGE}, 400
        except connections.Refused as refused:
            return {"outcome": "refused", "lines": [f"Not done: {refused}."]}
        conn = db.connect(home)
        try:
            lines = connections.change(conn, act)
        except connections.Refused as refused:
            return {"outcome": "refused", "lines": [f"Not done: {refused}."]}
        finally:
            conn.close()
        return {"outcome": "done", "lines": lines}

    @app.post("/api/settings/connections/test")
    def test_connection() -> ResponseReturnValue:
        """Test a connection as the SQL program reaches it: it connects and signs in, and runs no
        query of the owner's. The sentence is the program's."""
        body = request.get_json(silent=True)
        name = body.get("name") if isinstance(body, dict) else None
        if not isinstance(name, str):
            return {"error": databases.NOT_A_CONNECTION_CHANGE}, 400
        ok, sentence = sql_launch.test(home, name)
        return {"ok": ok, "lines": [databases.tested_line(name, sentence)]}

    @app.post("/api/settings/secrets/keys")
    def secret_keys() -> ResponseReturnValue:
        """The names in a file, never their values, for the page's list of keys to choose from,
        read within `SECRET_STATES_WAIT_S` seconds (`stored_secrets.States`): a file not read by
        then is said not to have answered, and asking again while it is read starts no second
        read."""
        body = request.get_json(silent=True)
        path = body.get("path") if isinstance(body, dict) else None
        if not isinstance(path, str):
            return {"error": NO_PATH}, 400
        path = stored_secrets.clean_path(path)
        if not stored_secrets.is_full(path):
            reason = stored_secrets.NOT_FULL
        else:
            try:
                within_s = app.config["SECRET_STATES_WAIT_S"]
                return {"keys": secret_states.keys(path, within_s=within_s)}
            except secret_files.FileProblem as problem:
                reason = str(problem)
            except Exception as error:  # a file can fail in ways of its own; say only the kind
                reason = type(error).__name__
        return {"error": f"The keys cannot be read: {reason}."}, 400

    @app.post("/api/settings/checks")
    def run_checks() -> ResponseReturnValue:
        """doctor's checks, each with its level and its text as doctor words it. A POST: they
        write a probe to the password store and sign in to the mail server."""
        found = app.config["CHECKS"](home, clock)
        return {"checks": [{"level": result.level, "text": result.text} for result in found]}

    return app
