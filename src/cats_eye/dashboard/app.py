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
from datetime import date, tzinfo
from pathlib import Path, PurePosixPath

from flask import Flask, Response, abort, render_template, request
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

from cats_eye import ask, db, logs, said, store, today, whatif
from cats_eye.clock import Clock, show
from cats_eye.dashboard import HOST, day, pane
from cats_eye.model import WORDS, Request, RunState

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
# The page's six controls; Run again is Run now with the jobs after it.
PAGE_KINDS = frozenset({"run_now", "skip", "move", "stop", "on", "off"})
PAGE_WAIT_S = 5.0  # how long a control waits for a running scheduler to answer
NOT_A_REQUEST = 'The request must be an object with "kind", "job" and "args".'
# The arguments each control may send, with the type of each.
_PAGE_ARGS: dict[str, dict[str, type]] = {
    "run_now": {"with_followers": bool},
    "move": {"to": str, "from": str},
}
_PAGE_BODY = frozenset({"kind", "job", "args"})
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


def _page_request(body: object) -> Request | str:
    """The request one of the page's controls sends, or why the body is not one (a sentence).
    Only its shape is checked: what its values mean, a time included, is for the rules."""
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
        if not isinstance(value, allowed[name]):
            kept = "true or false" if allowed[name] is bool else "a time written as HH:MM"
            return f"{name} must be {kept}."
    return Request(kind, job, dict(args))


def _name(conn: sqlite3.Connection, key: str) -> str:
    job = store.get_job(conn, key)
    return key if job is None else job.name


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

    @app.post("/api/preview")
    def preview() -> ResponseReturnValue:
        """What a control would do if it were sent now (`whatif.preview`): the rules' refusal, or
        the lines. Nothing is written."""
        asked = _page_request(request.get_json(silent=True))
        if isinstance(asked, str):
            return {"error": asked}, 400
        now = clock.now()
        conn = db.connect(home)
        try:
            found = whatif.preview(conn, asked, now, tz, live=ask.scheduler_is_live(conn, now))
        finally:
            conn.close()
        return {"refusal": found.refusal, "lines": list(found.lines)}

    @app.post("/api/requests")
    def send_request() -> ResponseReturnValue:
        """A control, sent as the command line sends it (`ask.send`): the outcome, and the lines of
        `said.done` when it is done, else the sentence of `said.not_done`."""
        asked = _page_request(request.get_json(silent=True))
        if isinstance(asked, str):
            return {"error": asked}, 400
        conn = db.connect(home)
        try:
            before = store.load_state(conn, clock.now())
            outcome, reason = ask.send(conn, home, asked, clock, tz, wait_s=PAGE_WAIT_S)
            if outcome == "done":
                after = store.load_state(conn, clock.now())
                name = _name(conn, asked.job_key or "")
                lines = said.done(asked, name, before, after, tz)
            else:
                lines = [said.not_done(asked, outcome, reason)[0]]
        finally:
            conn.close()
        return {"outcome": outcome, "lines": lines}

    return app
