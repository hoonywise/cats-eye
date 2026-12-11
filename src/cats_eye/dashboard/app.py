"""The dashboard's web app: its security rules and its pages.

The rules hold for every answer, the files under /static/ and the errors included:
- the Host must be the local address on our port;
- anything but GET and HEAD must carry the page's token and come from our own pages (Origin);
  OPTIONS is always refused, as there is nothing to allow another site;
- no answer lets another site read it or frame it, and none carries an Access-Control- header;
- an error in a view is logged by its class name and where it was raised, and answered without
  its text or a traceback."""

import hmac
from datetime import date, tzinfo
from pathlib import Path

from flask import Flask, Response, abort, render_template, request
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

from cats_eye import db, logs, times
from cats_eye.clock import Clock
from cats_eye.dashboard import HOST, day

TOKEN_HEADER = "X-Cats-Eye-Token"
FAILED = "Something went wrong. The dashboard log has details."
NOT_A_DAY = "The day must be a date written as YYYY-MM-DD."
NOT_YET = "That day has not come yet."
_EVERY_ANSWER = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def _named(host: str, port: int) -> str:
    """The host and port as a browser sends them in Host and Origin: without port 80, which is
    http's own (Werkzeug drops it from `request.host` too)."""
    return host if port == 80 else f"{host}:{port}"


def _same(given: str, token: str) -> bool:
    # As bytes: compare_digest refuses text that is not ASCII, and a header can hold any.
    return hmac.compare_digest(given.encode(), token.encode())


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
        return {"token": token}

    @app.get("/")
    def home_page() -> str:
        return render_template("base.html")

    @app.get("/api/day")
    def day_document() -> ResponseReturnValue:
        """The day document: today's, or with `?day=YYYY-MM-DD` that of a day before today."""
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
            if shown_day > times.local_day(now, tz):
                return {"error": NOT_YET}, 400
        conn = db.connect(home)
        try:
            return day.document(conn, now, tz, shown_day, boot=boot)
        finally:
            conn.close()

    return app
