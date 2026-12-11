"""The home screen in a real browser, drawn from the day document of the forecast tests' morning."""

import re
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from cats_eye import db, store
from cats_eye.clock import to_text
from cats_eye.dashboard import END_ASKED
from tests.builders import World, at, job, local
from tests.cli_helpers import saved
from tests.dash_helpers import asked_to_end, dash_beat, save_setting, served_from

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import FloatRect, Locator


CUT = "label => label.scrollWidth > label.clientWidth"  # the label is cut short
NOT_ANSWERING = "The dashboard is not answering."
EYE_STATES = re.compile(r"\b(good|busy|bad)\b")
COLOUR = "found => getComputedStyle(found).backgroundColor"


def box(found: "Locator") -> "FloatRect":
    place = found.bounding_box()
    assert place is not None
    return place


def test_the_morning_is_drawn(served, page):
    url, _, _ = served
    page.goto(url)
    page.wait_for_selector(".ce-row[data-job=refresh] .ce-lab")
    assert page.locator(".ce-row[data-job]").evaluate_all(
        "rows => rows.map(r => r.dataset.job)"
    ) == [
        "build",
        "download",
        "refresh",
        "publish",
        "report",
        "load",
    ]
    refresh = page.locator(".ce-row[data-job=refresh]")
    assert refresh.locator(".ce-lab").inner_text() == "● running, ends about 10:02 AM"
    assert refresh.locator(".ce-bar.ce-run").count() == 1
    assert refresh.locator(".ce-bar.ce-exp").count() == 1
    assert page.locator(".ce-sum").first.inner_text().startswith("1 running, 1 waiting")
    assert page.locator(".ce-eye").get_attribute("title") == "running or waiting"
    assert page.locator(".ce-foot").inner_text() == "▲ now, 9:30 AM"


def test_each_mark_of_the_morning_is_drawn_by_its_look(served, page):
    url, _, _ = served
    page.goto(url)
    page.wait_for_selector(".ce-row[data-job=refresh] .ce-lab")

    def row(key):
        return page.locator(f".ce-row[data-job={key}]")

    assert row("build").locator(".ce-bar.ce-ok").count() == 1
    assert row("publish").locator(".ce-wait").count() == 1
    assert row("publish").locator(".ce-bar.ce-plan").count() == 1
    assert row("report").locator(".ce-bar.ce-plan").count() == 1  # no estimate: a small pill
    assert box(row("report").locator(".ce-bar.ce-plan"))["width"] <= 10
    assert row("download").locator(".ce-dia:not(.plan)").count() == 1  # looked: not yet
    assert row("download").locator(".ce-dia.plan").count() == 2  # it will look again
    assert row("load").locator(".ce-bar, .ce-wait, .ce-dia, .ce-none").count() == 0
    assert row("load").locator(".ce-lab").inner_text() == "○ after Download"


def _every_look() -> dict[str, Any]:
    """A day document with one row for each look a mark can have, as Python would write it."""
    midnight = local(0)
    hours = [midnight + timedelta(hours=n) for n in range(25)]

    def at(h: int, m: int = 0) -> str:
        return to_text(local(h, m))

    marks = {
        "ok": [("ok", at(6), at(7))],
        "bad": [("bad", at(7), at(8))],
        "stopped": [("stopped", at(8), at(9))],
        "running": [("run", at(9), "now"), ("expected", "now", at(11))],
        "planned": [("planned", at(12), at(13))],
        "pill": [("planned", at(13, 30), None)],
        "wait": [("wait", at(14), at(15))],
        "not_yet": [("not_yet", at(16), None)],
        "not_yet_planned": [("not_yet_planned", at(17), None)],
        "none": [("none", at(18), None)],
    }
    rows = [
        {
            "key": key,
            "name": key,
            "on": True,
            "rule": "",
            "pieces": [
                {
                    "run": None,
                    "state": "planned",
                    "symbol": "○",
                    "words": key,
                    "tip": f"{key}: its tip",
                    "marks": [{"look": look, "start": s, "end": e} for look, s, e in drawn],
                    "label_at": drawn[-1][2] or drawn[-1][1],
                }
            ],
        }
        for key, drawn in marks.items()
    ]
    ticks = [{"at": to_text(hour), "label": f"{n % 12 or 12}"} for n, hour in enumerate(hours)]
    day = {"id": "day", "label": "Whole day", "start": ticks[0]["at"], "end": ticks[-1]["at"]}
    return {
        "now": at(10),
        "is_today": True,
        "now_label": "now, 10:00 AM",
        "ranges": [{**day, "ticks": ticks}],
        "rows": rows,
    }


@pytest.fixture
def served_looks(home):
    """A dashboard whose day has a run that succeeded (Build), one that failed (Refresh), one the
    owner stopped (Publish) and one running (Report), at 9:30."""
    w = World(
        job("build", start=at("05:30")),
        job("refresh", start=at("06:30")),
        job("publish", start=at("07:30")),
        job("report", start=at("09:00")),
        start=local(5),
    )
    w.to(local(6, 12))
    w.finish("build")
    w.to(local(7))
    w.finish("refresh", exit_code=3)
    w.to(local(7, 50))
    assert w.request("stop", "publish") is None
    w.finish("publish", stopped=True)
    w.to(local(9, 30))
    saved(home, w, {"report": 3600}).close()
    with served_from(home) as served:
        yield served


def test_failed_and_stopped_bars_have_a_shape_of_their_own(served_looks, page):
    url, _, _ = served_looks
    page.goto(url)

    def computed(key, look, name):
        bar = page.locator(f".ce-row[data-job={key}] .ce-bar.{look}")
        return bar.evaluate(f"bar => getComputedStyle(bar).{name}")

    for theme in ("Light", "Dark"):
        page.get_by_role("button", name=theme, exact=True).click()
        expect(page.locator(".ce-row[data-job=report] .ce-bar.ce-exp")).to_have_count(1)
        assert computed("build", "ce-ok", "backgroundImage") == "none"  # solid
        bad = computed("refresh", "ce-bad", "backgroundImage")
        assert bad != "none" and bad != computed("report", "ce-exp", "backgroundImage")
        assert computed("publish", "ce-stop", "backgroundColor") == "rgba(0, 0, 0, 0)"  # hollow
        assert computed("publish", "ce-stop", "borderTopStyle") != "none"
        assert computed("publish", "ce-stop", "borderTopWidth") != "0px"


def test_every_look_has_its_own_shape(served, page):
    url, _, _ = served
    page.goto(url)
    page.evaluate(
        """async (doc) => {
            const { draw } = await import("/static/timeline.js");
            const root = document.createElement("div");
            root.id = "looks";
            document.body.append(root);
            draw(root, doc, "day", Date.parse(doc.now));
        }""",
        _every_look(),
    )

    def drawn(key, shape):
        return page.locator(f"#looks .ce-row[data-job={key}] {shape}")

    for key, shape in (
        ("ok", ".ce-bar.ce-ok"),
        ("bad", ".ce-bar.ce-bad"),
        ("stopped", ".ce-bar.ce-stop"),
        ("running", ".ce-bar.ce-run"),
        ("running", ".ce-bar.ce-exp"),
        ("planned", ".ce-bar.ce-plan"),
        ("pill", ".ce-bar.ce-plan"),
        ("wait", ".ce-wait"),
        ("not_yet", ".ce-dia:not(.plan)"),
        ("not_yet_planned", ".ce-dia.plan"),
        ("none", ".ce-none"),
    ):
        assert drawn(key, shape).count() == 1, (key, shape)
    track = box(page.locator("#looks .ce-row[data-job=ok] .ce-track"))
    hour = track["width"] / 24
    assert abs(box(drawn("planned", ".ce-bar"))["width"] - hour) <= 1  # 12 to 1 PM
    assert box(drawn("pill", ".ce-bar"))["width"] <= 10  # no end: a small pill
    assert abs(box(drawn("wait", ".ce-wait"))["width"] - hour) <= 1
    running = box(drawn("running", ".ce-bar.ce-run"))
    assert abs(running["width"] - hour) <= 1  # 9 AM to now, 10 AM
    assert drawn("ok", ".ce-lab").get_attribute("title") == "ok: its tip"


def test_a_moments_place_is_a_number_from_0_to_100(served, page):
    url, _, _ = served
    page.goto(url)
    places = page.evaluate(
        """async () => {
            const { position } = await import("/static/timeline.js");
            const range = { start: "2026-12-08T13:00:00Z", end: "2026-12-09T03:00:00Z" };
            return ["2026-12-08T12:00:00Z", "2026-12-08T13:00:00Z", "2026-12-08T20:00:00Z",
                    "2026-12-09T03:00:00Z", "2026-12-09T05:00:00Z"]
                .map((moment) => position(range, Date.parse(moment)));
        }"""
    )
    assert places == [0, 0, 50, 100, 100]


def test_the_api_sends_the_token_and_json_and_says_what_failed(served, page, page_errors):
    url, _, _ = served
    sent = []

    def answer(route):
        sent.append(route.request)
        route.fulfill(status=200, json={"done": True})

    page.route("**/api/try", answer)
    page.route("**/api/refused", lambda route: route.fulfill(status=400, json={"error": "No."}))
    page.route("**/api/broken", lambda route: route.fulfill(status=500, body="<p>broken</p>"))
    page.goto(url)
    said = page.evaluate(
        """async () => {
            const api = await import("/static/api.js");
            const said = [await api.post("/api/try", { job: "build" })];
            for (const path of ["/api/refused", "/api/broken"]) {
                try {
                    await api.get(path);
                } catch (error) {
                    said.push(error.message);
                }
            }
            return said;
        }"""
    )
    assert said == [{"done": True}, "No.", "The dashboard is not answering."]
    [request] = sent
    token = page.locator('meta[name="cats-eye-token"]').get_attribute("content")
    assert (request.method, request.headers["x-cats-eye-token"]) == ("POST", token)
    assert request.headers["content-type"] == "application/json"
    assert request.post_data_json == {"job": "build"}
    assert len(page_errors) == 2 and all("status of" in error for error in page_errors)
    page_errors.clear()  # the 400 and the 500, as Chromium logs them


def test_the_now_line_is_where_now_is(served, page):
    url, _, _ = served
    page.goto(url)
    page.get_by_role("button", name="Whole day", exact=True).click()
    expect(page.locator(".ce-hours span").first).to_have_text("12 AM")
    track = box(page.locator(".ce-row[data-job=build] .ce-track"))
    line = box(page.locator(".ce-row[data-job=build] .ce-now"))
    assert abs((line["x"] - track["x"]) / track["width"] * 100 - 39.6) <= 0.5  # 9:30 of 24 hours


def test_the_two_ranges(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator("#ranges button")).to_have_text(["5 AM to 7 PM", "Whole day"])
    expect(page.locator(".ce-hours span").first).to_have_text("5 AM")
    whole = page.get_by_role("button", name="Whole day", exact=True)
    whole.click()
    expect(page.locator(".ce-hours span").first).to_have_text("12 AM")
    expect(whole).to_have_attribute("aria-pressed", "true")
    page.reload()
    expect(page.locator(".ce-hours span").first).to_have_text("12 AM")
    expect(whole).to_have_attribute("aria-pressed", "true")


def test_the_theme_switch(served, page):
    url, _, _ = served
    page.goto(url)
    html = page.locator("html")

    def background():
        return page.evaluate("getComputedStyle(document.body).backgroundColor")

    light = background()
    page.get_by_role("button", name="Dark", exact=True).click()
    expect(html).to_have_attribute("data-theme", "dark")
    assert background() != light
    page.reload()
    expect(html).to_have_attribute("data-theme", "dark")
    expect(page.get_by_role("button", name="Dark", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.get_by_role("button", name="System", exact=True).click()
    assert page.evaluate("document.documentElement.hasAttribute('data-theme')") is False
    assert background() == light  # the page's system setting is light


def test_an_earlier_day(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator(".ce-row[data-job=build] .ce-now")).to_have_count(1)
    expect(page.locator("#day-after")).to_be_hidden()  # nothing after today
    page.locator("#day-before").click()
    expect(page).to_have_url(re.compile(r"\?day=2026-12-07$"))
    expect(page.locator("#day-title")).to_have_text("Mon Dec 7")
    expect(page.locator(".ce-now")).to_have_count(0)
    expect(page.locator(".ce-foot")).to_have_text("")
    expect(page.locator("#day-after")).to_have_attribute("href", "/?day=2026-12-08")
    page.locator("#today").click()
    expect(page).to_have_url(url + "/")
    expect(page.locator("#day-title")).to_have_text("Tue Dec 8")
    expect(page.locator(".ce-row[data-job=build] .ce-now")).to_have_count(1)


def test_an_earlier_day_can_be_picked_from_the_list_and_by_date(served, page):
    url, _, _ = served
    page.goto(url)
    page.locator("#earlier").select_option("2026-12-05")
    expect(page).to_have_url(re.compile(r"\?day=2026-12-05$"))
    expect(page.locator("#day-title")).to_have_text("Sat Dec 5")
    field = page.locator("#pick-day")
    expect(field).to_have_attribute("min", "2026-09-09")
    expect(field).to_have_attribute("max", "2026-12-08")
    field.fill("2026-11-20")
    page.get_by_role("button", name="Show", exact=True).click()
    expect(page).to_have_url(re.compile(r"\?day=2026-11-20$"))
    expect(page.locator("#day-title")).to_have_text("Fri Nov 20")


def test_today_and_on_or_off_are_the_documents_own(served, page):
    """The page works out no date and makes no word: change them in the document on its way,
    and the page shows the changed ones."""
    url, _, _ = served

    def rewritten(route):
        doc = route.fetch().json()
        doc["today"] = "2026-12-20"
        for listed in doc["jobs"]:
            listed["on_words"] = f"{listed['key']} is on"
        route.fulfill(json=doc)

    page.route("**/api/day?day=2026-12-05", rewritten)
    page.goto(url + "/?day=2026-12-05")
    expect(page.locator("#day-title")).to_have_text("Sat Dec 5")
    expect(page.locator("#pick-day")).to_have_attribute("max", "2026-12-20")
    expect(page.locator("#jobs tr[data-job=refresh]")).to_contain_text("refresh is on")


def test_a_notice_is_shown(served, page):
    url, _, home = served
    page.goto(url)
    page.wait_for_selector(".ce-row[data-job=refresh] .ce-lab")
    expect(page.locator("#notices")).to_be_hidden()
    with closing(db.connect(home)) as conn:
        store.beat(conn, "scheduler", 1, local(9, 28))  # two minutes before now: stale
    expect(page.locator("#notices")).to_have_text("The scheduler is not running.", timeout=4000)
    expect(page.locator(".ce-eye")).to_have_attribute("title", "needs attention")


def test_a_day_that_is_not_kept_is_said_and_the_page_stays_usable(served, page, page_errors):
    url, _, _ = served
    page.goto(url + "/?day=2026-09-01")
    expect(page.locator("#notices")).to_have_text("That day is no longer kept.")
    page.locator("#today").click()
    expect(page.locator(".ce-row[data-job=refresh] .ce-lab")).to_have_text(
        "● running, ends about 10:02 AM"
    )
    expect(page.locator("#notices")).to_be_hidden()
    assert page_errors and all("400" in error for error in page_errors)  # the refusals
    page_errors.clear()


def test_a_dashboard_that_does_not_answer_is_said(served, page, page_errors):
    url, _, home = served
    page.goto(url)
    page.wait_for_selector(".ce-row[data-job=refresh] .ce-lab")
    beat = dash_beat(home)
    assert beat is not None
    save_setting(home, END_ASKED, asked_to_end(beat))
    expect(page.locator("#notices")).to_have_text(NOT_ANSWERING, timeout=10_000)
    expect(page.locator(".ce-eye")).to_have_attribute("title", NOT_ANSWERING)
    expect(page.locator(".ce-row[data-job=refresh] .ce-lab")).to_be_visible()  # still shown
    page_errors.clear()  # the failed requests, as Chromium logs them


def test_the_header_says_what_it_knows_only_while_the_dashboard_answers(served, page, page_errors):
    url, _, _ = served
    page.goto(url)
    eye, summary, notices = (
        page.locator(".ce-eye"),
        page.locator("#summary"),
        page.locator("#notices"),
    )
    expect(eye).to_have_class(re.compile(r"\bbusy\b"))
    busy = eye.evaluate(COLOUR)
    page.route("**/api/day", lambda route: route.abort())  # no answer comes
    expect(eye).to_have_attribute("title", NOT_ANSWERING, timeout=4000)
    expect(eye).not_to_have_class(EYE_STATES)
    knows_nothing = eye.evaluate(COLOUR)
    assert knows_nothing != busy
    assert len(set(re.findall(r"\d+", knows_nothing))) == 1  # a grey: red, green and blue alike
    expect(eye).to_have_attribute("aria-label", NOT_ANSWERING)
    expect(summary).to_have_text("")
    expect(notices).to_have_text(NOT_ANSWERING)
    page.unroute("**/api/day")  # the answers come back
    expect(eye).to_have_class(re.compile(r"\bbusy\b"), timeout=4000)
    expect(eye).to_have_attribute("title", "running or waiting")
    expect(eye).to_have_attribute("aria-label", "running or waiting")
    expect(summary).to_have_text(re.compile(r"^1 running, 1 waiting"))
    expect(notices).to_be_hidden()
    page_errors.clear()  # the refused requests, as Chromium logs them


def test_a_job_name_with_html_in_it_is_shown_as_typed(served, page):
    url, clock, home = served
    with closing(db.connect(home)) as conn:
        before = store.load_state(conn, clock.now())
        build = replace(before.jobs["build"], name="<b>Build</b>")
        after = replace(before, jobs={**before.jobs, "build": build})
        with db.transaction(conn):
            store.save_state(conn, before, after, clock.now())
    page.goto(url)
    expect(page.locator(".ce-row[data-job=build] .ce-name")).to_contain_text("<b>Build</b>")
    expect(page.locator("#jobs tr[data-job=build]")).to_contain_text("<b>Build</b>")
    assert page.locator(".ce-name b").count() == 0


def test_the_job_list(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator("#jobs tbody tr")).to_have_count(6)
    refresh = page.locator("#jobs tr[data-job=refresh]")
    for said in ("at 8:45 AM", "shares bi-token", "1h 17m", "on", "never ran"):
        expect(refresh).to_contain_text(said)
    days = refresh.locator("a")
    expect(days).to_have_count(5)
    expect(days).to_have_text(["–"] * 5)
    expect(days.first).to_have_attribute("title", "Thu Dec 3: no run")
    expect(days.first).to_have_attribute("href", "/?day=2026-12-03")


def test_a_label_the_end_of_the_track_would_cut_moves_before_its_piece(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator("#ranges button[aria-pressed=true]")).to_have_text("5 AM to 7 PM")
    download = page.locator(".ce-row[data-job=download]")
    labels, diamonds = download.locator(".ce-lab"), download.locator(".ce-dia")
    expect(labels).to_have_count(3)
    last = labels.nth(2)  # 6 PM: after its diamond, the track ends an hour later
    assert last.inner_text() == "○ planned, ends about 6:01 PM"
    assert not last.evaluate(CUT)  # shown in full
    shown, its_mark, before = box(last), box(diamonds.nth(2)), box(labels.nth(1))
    assert shown["x"] + shown["width"] <= its_mark["x"] + 0.5  # it ends before its diamond
    assert shown["x"] >= before["x"] + before["width"]  # and begins after the label before it
    doc = page.request.get(url + "/api/day").json()
    (row,) = [row for row in doc["rows"] if row["key"] == "download"]
    assert last.get_attribute("title") == row["pieces"][2]["tip"]


LAST_DOWNLOAD_LABEL_CUT = """cut => {
    const label = document.querySelectorAll(".ce-row[data-job=download] .ce-lab")[2];
    return label !== undefined && (label.scrollWidth > label.clientWidth) === cut;
}"""


def test_the_labels_are_laid_out_again_when_the_window_changes(served, page):
    url, _, _ = served
    page.goto(url)
    last = page.locator(".ce-row[data-job=download] .ce-lab").nth(2)
    expect(last).to_have_text("○ planned, ends about 6:01 PM")
    assert not last.evaluate(CUT)  # in full, before its diamond
    page.set_viewport_size({"width": 700, "height": 900})  # no room on either side
    page.wait_for_function(LAST_DOWNLOAD_LABEL_CUT, arg=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.wait_for_function(LAST_DOWNLOAD_LABEL_CUT, arg=False)
    assert last.inner_text() == "○ planned, ends about 6:01 PM"


def test_a_label_sits_after_its_marks_and_stops_where_the_next_piece_begins(served, page):
    url, _, _ = served
    page.set_viewport_size({"width": 700, "height": 900})  # narrow, so labels must be cut
    page.goto(url)
    page.get_by_role("button", name="Whole day", exact=True).click()
    expect(page.locator(".ce-hours span").first).to_have_text("12 AM")
    download = page.locator(".ce-row[data-job=download]")
    labels, diamonds = download.locator(".ce-lab"), download.locator(".ce-dia")
    expect(labels).to_have_count(3)
    second, its_mark, next_mark = box(labels.nth(1)), box(diamonds.nth(1)), box(diamonds.nth(2))
    assert second["x"] >= its_mark["x"] + its_mark["width"]
    assert second["x"] + second["width"] <= next_mark["x"] + 0.5
    assert labels.nth(1).evaluate(CUT)
    load = page.locator(".ce-row[data-job=load]")
    assert box(load.locator(".ce-lab"))["x"] - box(load.locator(".ce-track"))["x"] <= 10

    # The last label has room neither before the end of the track nor between the second label
    # and its own diamond: it stays after its mark, cut short.
    third = box(labels.nth(2))
    assert third["x"] >= next_mark["x"] + next_mark["width"]
    assert labels.nth(2).evaluate(CUT)

    # Each label's title holds the full tip, cut or not.
    doc = page.request.get(url + "/api/day").json()
    for row in doc["rows"]:
        titles = page.locator(f".ce-row[data-job={row['key']}] .ce-lab").evaluate_all(
            "labels => labels.map(label => label.title)"
        )
        assert titles == [piece["tip"] for piece in row["pieces"]]
