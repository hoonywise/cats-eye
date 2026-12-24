"""The home screen in a real browser, drawn from the day document of the forecast tests' morning."""

import re
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from cats_eye import db, store
from cats_eye.clock import to_text
from cats_eye.dashboard import END_ASKED
from tests.browser.conftest import HEIGHT, WIDTH
from tests.builders import World, after, at, every, job, local
from tests.cli_helpers import saved
from tests.dash_helpers import asked_to_end, dash_beat, save_setting, served_from

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import FloatRect, Locator, Page


CUT = "label => label.scrollWidth > label.clientWidth"  # the label is cut short
NOT_ANSWERING = "The dashboard is not answering."  # the eye's words
# The notice while the dashboard does not answer.
WILL_CATCH_UP = (
    "The dashboard is not answering. It may be restarting. This page will catch up by itself."
)
EYE_STATES = re.compile(r"\b(good|busy|bad)\b")
COLOUR = "found => getComputedStyle(found).backgroundColor"
CLEAR = "rgba(0, 0, 0, 0)"  # a computed background with nothing in it
EYE_WORDS = ".ce-brand + *"  # what is shown right after the brand name
# The eye's pupil, as [width, border radius]; null when the eye has none.
PUPIL = """eye => {
    const pupil = getComputedStyle(eye, "::after");
    return pupil.content === "none" ? null : [pupil.width, pupil.borderRadius];
}"""


def box(found: "Locator") -> "FloatRect":
    place = found.bounding_box()
    assert place is not None
    return place


def right(place: "FloatRect") -> float:
    return place["x"] + place["width"]


def overlap(one: "FloatRect", other: "FloatRect") -> bool:
    """The two boxes share some width (on the same line: the tests compare boxes in one row)."""
    return one["x"] < right(other) and other["x"] < right(one)


def draw_into(page: "Page", doc: dict[str, Any], range_id: str, root_id: str = "drawn") -> None:
    """Draws the day document `doc` with the page's own timeline.js into a new element with the id
    `root_id` at the end of the page, showing the range `range_id`, with now the document's."""
    page.evaluate(
        """async ([doc, rangeId, rootId]) => {
            const { draw } = await import("/static/timeline.js");
            const root = document.createElement("div");
            root.id = rootId;
            document.body.append(root);
            draw(root, doc, rangeId, Date.parse(doc.now));
        }""",
        [doc, range_id, root_id],
    )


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
    draw_into(page, _every_look(), "day", "looks")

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

    def logged_failing(path):
        """Waits for an error the browser logs about the path, in whatever words it uses: the
        path may be in its text or only in where it says the error came from."""
        return page.expect_console_message(
            lambda message: (
                message.type == "error"
                and path in f"{message.text} {message.location.get('url', '')}"
            )
        )

    with logged_failing("/api/refused"), logged_failing("/api/broken"):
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
    page_errors.clear()  # the 400 and the 500, as the browser logs them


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
    expect(field).to_have_attribute("min", "2026-09-10")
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
        store.beat(
            conn, "scheduler", 1, local(9, 28), started_at=local(9, 28)
        )  # two minutes before now: stale
    expect(page.locator("#notices")).to_have_text("The scheduler is not running.", timeout=4000)
    expect(page.locator(".ce-eye")).to_have_attribute("title", "needs attention")


def test_a_day_that_is_not_kept_is_said_and_the_page_stays_usable(served, page, page_errors):
    url, _, _ = served
    page.goto(url + "/?day=2026-09-01")
    expect(page.locator("#notices")).to_have_text("That day is no longer kept.")
    expect(page.locator("#tab-icon")).to_have_attribute("href", ends("eye-none.svg"))
    expect(page).to_have_title("cats-eye")  # the dashboard did answer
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
    expect(page.locator("#notices")).to_have_text(WILL_CATCH_UP, timeout=10_000)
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
    expect(notices).to_have_text(WILL_CATCH_UP)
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


def test_the_lines_between_the_job_lists_rows_run_straight_across(served, page):
    """Each cell draws its own piece of the line above its row, so the cells of a row start at
    the same height, end at the same height and touch."""
    url, _, _ = served
    page.goto(url)
    rows = page.locator("#jobs tbody tr")
    expect(rows).to_have_count(6)
    for row in rows.all():
        cells = [box(cell) for cell in row.locator("th, td").all()]
        assert len(cells) == 7
        for one, following in zip(cells, cells[1:], strict=False):
            assert following["y"] == pytest.approx(one["y"], abs=0.1)
            assert following["height"] == pytest.approx(one["height"], abs=0.1)
            assert following["x"] == pytest.approx(right(one), abs=0.1)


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


def test_the_labels_are_laid_out_again_when_the_window_changes(served, page):
    url, _, _ = served
    page.goto(url)
    download = page.locator(".ce-row[data-job=download]")
    last = download.locator(".ce-lab").nth(2)
    expect(last).to_have_text("○ planned, ends about 6:01 PM")
    assert not last.evaluate(CUT)  # in full, before its diamond
    page.set_viewport_size({"width": 700, "height": 900})
    # Under 24 px of room after its diamond, and no room before it: not shown at all, and its
    # diamond still holds its words.
    expect(last).to_be_hidden()
    doc = page.request.get(url + "/api/day").json()
    (row,) = [row for row in doc["rows"] if row["key"] == "download"]
    assert download.locator(".ce-dia").nth(2).get_attribute("title") == row["pieces"][2]["tip"]
    page.set_viewport_size({"width": WIDTH, "height": HEIGHT})
    expect(last).to_be_visible()
    assert not last.evaluate(CUT)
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


# ---------------------------------------------------------------- labels that share a row


@pytest.fixture
def served_load(home):
    """Download runs at 6:00 AM and 11:50 PM, 15 minutes each; Load, after Download, ran 6:15 to
    6:40 and succeeded. At 9:30 the plan gives Load one more piece, with no start: its Download
    ends tomorrow."""
    w = World(
        job("download", start=at("06:00", "23:50")),
        job("load", start=after("download")),
        start=local(5),
    )
    w.to(local(6, 15))
    w.finish("download")
    w.to(local(6, 40))
    w.finish("load")
    w.to(local(9, 30))
    saved(home, w, {"download": 15 * 60, "load": 25 * 60}).close()
    with served_from(home) as served:
        yield served


def test_a_piece_with_no_marks_is_labelled_after_everything_else_in_its_row(served_load, page):
    url, _, _ = served_load
    page.goto(url)
    load = page.locator(".ce-row[data-job=load]")
    labels = load.locator(".ce-lab")
    expect(labels).to_have_text(["✓ succeeded (25m)", "○ after Download"])
    done, coming = box(labels.nth(0)), box(labels.nth(1))
    assert coming["x"] > right(done)
    bar = box(load.locator(".ce-bar.ce-ok"))
    middle = [bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2]
    on_top = "([x, y]) => document.elementFromPoint(x, y).className"
    assert page.evaluate(on_top, middle) == "ce-bar ce-ok"  # nothing covers the green bar


@pytest.fixture
def served_sync(home):
    """Sync runs every 15 minutes until it succeeds and usually takes 47 minutes. At 9:30 its
    9:15 run is running, expected to end at 10:02; the 9:30, 9:45 and 10:00 runs are skipped,
    each a cross at its due time."""
    w = World(job("sync", start=every("15m", start="09:15", until_success=True)), start=local(9))
    w.to(local(9, 15))
    w.to(local(9, 30))
    saved(home, w, {"sync": 47 * 60}).close()
    with served_from(home) as served:
        yield served


def test_a_running_label_is_given_room_before_the_skips_under_it(served_sync, page):
    url, _, _ = served_sync
    page.goto(url)
    sync = page.locator(".ce-row[data-job=sync]")
    labels = sync.locator(".ce-lab")
    expect(labels).to_have_count(4)  # running, then the three skips
    running = labels.nth(0)
    expect(running).to_be_visible()
    expect(running).to_have_text("● running, ends about 10:02 AM")
    assert not running.evaluate(CUT)  # its full text
    expected = box(sync.locator(".ce-bar.ce-exp"))
    assert box(running)["x"] >= right(expected) - 0.5
    for n in (1, 2, 3):
        shown = labels.nth(n).bounding_box()  # None: not shown, too little room
        assert shown is None or not overlap(shown, expected), n
    doc = page.request.get(url + "/api/day").json()
    (row,) = [row for row in doc["rows"] if row["key"] == "sync"]
    skips = [piece["tip"] for piece in row["pieces"] if piece["state"] == "skipped"]
    assert len(skips) == 3
    titles = sync.locator(".ce-none").evaluate_all("crosses => crosses.map(c => c.title)")
    assert titles == skips  # the words of a label not shown are on its cross


def _a_skip_under_a_running_run() -> dict[str, Any]:
    """A day document with one row: a run running from 9 AM, expected to end at 2 PM, and a skip
    at 10 AM (now), with nothing to the right of the skip's label before the running label."""

    def at(h: int) -> str:
        return to_text(local(h))

    ticks = [{"at": to_text(local(0) + timedelta(hours=n)), "label": str(n)} for n in range(25)]
    piece = {"run": None, "symbol": "○", "tip": "its tip"}
    running = [("run", at(9), "now"), ("expected", "now", at(14))]
    skip = [("none", at(10), None)]
    return {
        "now": at(10),
        "is_today": True,
        "now_label": "now, 10:00 AM",
        "ranges": [
            {
                "id": "day",
                "label": "Whole day",
                "start": at(0),
                "end": ticks[-1]["at"],
                "ticks": ticks,
            }
        ],
        "rows": [
            {
                "key": "sync",
                "name": "Sync",
                "on": True,
                "rule": "",
                "pieces": [
                    {
                        **piece,
                        "state": state,
                        "words": words,
                        "label_at": drawn[-1][2] or at(10),
                        "marks": [{"look": look, "start": s, "end": e} for look, s, e in drawn],
                    }
                    for state, words, drawn in (
                        ("running", "running", running),
                        ("skipped", "skipped", skip),
                    )
                ],
            }
        ],
    }


def test_a_label_over_another_pieces_mark_does_not_hide_it(served, page):
    url, _, _ = served
    page.goto(url)
    draw_into(page, _a_skip_under_a_running_run(), "day")
    running, skip = page.locator("#drawn .ce-lab").all()
    expected = box(page.locator("#drawn .ce-bar.ce-exp"))
    assert overlap(box(skip), expected)  # its room runs to the running label
    assert skip.evaluate(COLOUR) == CLEAR  # so the expected bar shows through it
    assert running.evaluate(COLOUR) != CLEAR  # over no mark: its background as before


def _moment(h: int, m: int, s: int = 0) -> str:
    """Today's local moment h:m:s, as the day document writes moments."""
    return to_text(local(h, m) + timedelta(seconds=s))


def _piece(
    state: str, symbol: str, words: str, marks: list[tuple[str, str, str | None]]
) -> dict[str, Any]:
    """A piece of the row "Export test", labelled at the end of its last mark (or its start)."""
    return {
        "run": None,
        "state": state,
        "symbol": symbol,
        "words": words,
        "tip": f"Export test: {words}",
        "marks": [{"look": look, "start": s, "end": e} for look, s, e in marks],
        "label_at": marks[-1][2] or marks[-1][1],
    }


def _one_row(
    now: str, pieces: list[dict[str, Any]], *ranges: tuple[str, int, int]
) -> dict[str, Any]:
    """A day document with one row, "Export test", of these pieces, now at `now`, and each range
    as (its id, its first hour, its last hour) of today, with a tick on each hour."""

    def shown(range_id: str, first: int, last: int) -> dict[str, Any]:
        hours = [local(0) + timedelta(hours=h) for h in range(first, last + 1)]
        ticks = [{"at": to_text(hour), "label": str(hour.hour)} for hour in hours]
        return {
            "id": range_id,
            "label": range_id,
            "start": ticks[0]["at"],
            "end": ticks[-1]["at"],
            "ticks": ticks,
        }

    return {
        "now": now,
        "is_today": True,
        "now_label": "now",
        "ranges": [shown(*found) for found in ranges],
        "rows": [
            {"key": "export", "name": "Export test", "on": True, "rule": "", "pieces": pieces}
        ],
    }


def _three_short_runs_minutes_apart() -> dict[str, Any]:
    """An export that succeeded at 7:48 PM, failed at 7:59 and succeeded again at 8:00, each run a
    few seconds long, at 8:02; seen from 7 AM to 10 PM ("evening") or on the whole day ("day")."""
    return _one_row(
        _moment(20, 2),
        [
            _piece(
                "succeeded",
                "✓",
                "succeeded (2s)",
                [("ok", _moment(19, 48, 10), _moment(19, 48, 12))],
            ),
            _piece("failed", "✗", "failed (3s)", [("bad", _moment(19, 59, 5), _moment(19, 59, 8))]),
            _piece(
                "succeeded", "✓", "succeeded (4s)", [("ok", _moment(20, 0, 10), _moment(20, 0, 14))]
            ),
        ],
        ("evening", 7, 22),
        ("day", 0, 24),
    )


@pytest.mark.parametrize(("width", "range_id"), [(WIDTH, "evening"), (900, "day")])
def test_runs_minutes_apart_label_the_newest_after_its_own_mark(served, page, width, range_id):
    """A run that began after another ended stops that run's label, however close the two are on
    the track (on the whole day in a narrow window, a minute is less than a pixel): the words after
    the newest mark are the newest run's, not an older one's."""
    url, _, _ = served
    page.set_viewport_size({"width": width, "height": HEIGHT})
    page.goto(url)
    draw_into(page, _three_short_runs_minutes_apart(), range_id)
    labels = page.locator("#drawn .ce-lab")
    expect(labels).to_have_count(3)
    assert labels.nth(1).bounding_box() is None  # the failed run's: no room before the newest mark
    assert labels.nth(2).inner_text() == "✓ succeeded (4s)"
    bars = page.locator("#drawn .ce-bar")
    first, newest, said = box(bars.nth(0)), box(bars.nth(2)), box(labels.nth(2))
    # It begins at the newest run's own mark: past its start, within the gap after its end.
    assert newest["x"] < said["x"] <= right(newest) + 6
    oldest = labels.nth(0).bounding_box()  # not shown, or moved before the first mark
    assert oldest is None or right(oldest) <= first["x"]


def test_a_cross_just_after_a_run_ends_stops_that_runs_label(served, page):
    """A skip two minutes after a run is drawn as a cross centred on its moment, so its drawn edge
    lies before the run's end; by its moment it begins later, and the run's label is not drawn
    over it and past it."""
    url, _, _ = served
    page.goto(url)
    doc = _one_row(
        _moment(20, 5),
        [
            _piece("succeeded", "✓", "succeeded (3m)", [("ok", _moment(19, 55), _moment(19, 58))]),
            _piece("skipped", "–", "skipped", [("none", _moment(20, 0), None)]),
        ],
        ("evening", 7, 22),
    )
    draw_into(page, doc, "evening")
    done, skip = page.locator("#drawn .ce-lab").all()
    bar, cross = box(page.locator("#drawn .ce-bar.ce-ok")), box(page.locator("#drawn .ce-none"))
    shown = done.bounding_box()  # not shown, or moved before its own bar
    assert shown is None or right(shown) <= bar["x"]
    expect(skip).to_be_visible()
    assert box(skip)["x"] >= cross["x"] + cross["width"] / 2


def test_a_running_label_with_a_run_planned_in_its_gap_moves_before_its_piece(served, page):
    """A run planned to start a minute and a half after the running one is expected to end leaves
    the running label no room after it; with the end of the track near, it moves before its piece,
    in full, as it would with nothing planned there."""
    url, _, _ = served
    page.goto(url)
    running: list[tuple[str, str, str | None]] = [
        ("run", _moment(15, 30), "now"),
        ("expected", "now", _moment(15, 43, 30)),
    ]
    planned: list[tuple[str, str, str | None]] = [("planned", _moment(15, 45), _moment(15, 58, 30))]
    doc = _one_row(
        _moment(15, 35),
        [
            _piece("running", "●", "running, ends about 3:43 PM", running),
            _piece("planned", "○", "planned, ends about 3:58 PM", planned),
        ],
        ("busy", 9, 17),
    )
    draw_into(page, doc, "busy")
    said = page.locator("#drawn .ce-lab").nth(0)
    expect(said).to_be_visible()
    expect(said).to_have_class(re.compile(r"\bbefore\b"))
    assert not said.evaluate(CUT)
    assert right(box(said)) <= box(page.locator("#drawn .ce-bar.ce-run"))["x"]


# ---------------------------------------------------------------- the eye in shape and words


def test_the_eye_says_its_state_in_words_after_the_brand(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator(EYE_WORDS)).to_have_text("running or waiting")
    expect(page.locator(".ce-eye")).to_have_attribute("title", "running or waiting")


def test_after_a_failure_the_eye_says_it_needs_attention(served_looks, page):
    url, _, _ = served_looks
    page.goto(url)
    expect(page.locator(EYE_WORDS)).to_have_text("needs attention")
    expect(page.locator(".ce-eye")).to_have_attribute("title", "needs attention")


def test_each_state_of_the_eye_has_a_pupil_of_its_own(served, page, page_errors):
    url, _, _ = served
    eye = page.locator(".ce-eye")
    shown = {"eye": "busy"}

    def rewritten(route):  # the document Python made, with the eye's state changed
        doc = route.fetch().json()
        doc["eye"] = shown["eye"]
        route.fulfill(json=doc)

    page.route("**/api/day", rewritten)
    pupils = {}
    for state in ("good", "busy", "bad"):
        shown["eye"] = state
        page.goto(url)
        expect(eye).to_have_class(re.compile(rf"\b{state}\b"))
        pupils[state] = eye.evaluate(PUPIL)
    assert None not in pupils.values()
    widths = {width for width, _ in pupils.values()}
    radii = {radius for _, radius in pupils.values()}
    assert len(widths) == 3 and len(radii) == 3, pupils

    page.unroute("**/api/day")
    page.route("**/api/day", lambda route: route.abort())  # no answer comes
    page.reload()
    expect(page.locator(EYE_WORDS)).to_have_text(NOT_ANSWERING)
    expect(eye).not_to_have_class(EYE_STATES)
    assert eye.evaluate(PUPIL) is None  # the grey eye with no pupil
    page_errors.clear()  # the refused requests, as the browser logs them


# ---------------------------------------------------------------- the browser tab


def ends(name: str) -> re.Pattern[str]:
    """An address that ends in the file `name`."""
    return re.compile(rf"/{re.escape(name)}$")


@pytest.fixture
def served_passed(home):
    """A dashboard whose day has one run, which succeeded."""
    w = World(job("build", start=at("05:30")), start=local(5))
    w.to(local(6, 12))
    w.finish("build")
    w.to(local(9, 30))
    saved(home, w).close()
    with served_from(home) as served:
        yield served


@pytest.mark.parametrize(
    ("dashboard", "look", "words"),
    [
        ("served", "busy", "running or waiting"),
        ("served_looks", "bad", "needs attention"),
        ("served_passed", "good", "nothing needs attention"),
    ],
)
def test_the_tab_icon_and_title_follow_the_eye(request, page, dashboard, look, words):
    url, _, _ = request.getfixturevalue(dashboard)
    page.goto(url)
    expect(page.locator("#tab-icon")).to_have_attribute("href", ends(f"eye-{look}.svg"))
    expect(page).to_have_title(f"cats-eye · {words}")
    address = page.locator("#tab-icon").get_attribute("href")
    assert page.request.get(url + address).headers["content-type"].startswith("image/svg+xml")


def test_the_tab_icon_is_written_only_when_the_look_changes(served, page, let_go):
    url, _, _ = served
    shown = {"eye": "busy", "words": "first"}

    def rewritten(route):  # the document Python made, with the eye changed
        doc = route.fetch().json()
        doc["eye"], doc["eye_words"] = shown["eye"], shown["words"]
        route.fulfill(json=doc)

    page.route("**/api/day", rewritten)
    page.goto(url)
    expect(page).to_have_title("cats-eye · first")
    page.evaluate(
        """() => {
            window.writes = 0;
            const count = (changes) => { window.writes += changes.length; };
            new MutationObserver(count).observe(document.getElementById("tab-icon"), {
                attributes: true,
            });
        }"""
    )
    shown["words"] = "second"  # the header is drawn again, with the same look
    expect(page).to_have_title("cats-eye · second", timeout=6000)
    assert page.evaluate("window.writes") == 0
    shown["eye"] = "good"
    expect(page.locator("#tab-icon")).to_have_attribute("href", ends("eye-good.svg"), timeout=6000)
    assert page.evaluate("window.writes") == 1


@pytest.mark.parametrize(
    ("failure", "title"),
    [
        ("no answer", "cats-eye · not answering"),
        ("not the dashboard's answer", "cats-eye · not answering"),
        ("a reason", "cats-eye"),
    ],
)
def test_the_tab_says_not_answering_only_when_the_dashboard_did_not_answer(
    served, page, page_errors, let_go, failure, title
):
    url, _, _ = served
    page.goto(url)
    icon = page.locator("#tab-icon")
    expect(icon).to_have_attribute("href", ends("eye-busy.svg"))

    def refused(route):
        if failure == "no answer":
            route.abort()
        elif failure == "a reason":
            route.fulfill(status=500, json={"error": "Something went wrong."})
        else:
            route.fulfill(status=502, body="Bad gateway")

    page.route("**/api/day", refused)
    expect(icon).to_have_attribute("href", ends("eye-none.svg"), timeout=6000)
    expect(page).to_have_title(title)
    page.unroute("**/api/day")
    expect(icon).to_have_attribute("href", ends("eye-busy.svg"), timeout=6000)
    expect(page).to_have_title("cats-eye · running or waiting")
    page_errors.clear()  # the refused requests, as Chromium logs them


def test_other_pages_keep_the_plain_eye(served, page):
    url, _, _ = served
    page.goto(url + "/settings")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#tab-icon")).to_have_attribute("href", ends("eye.svg"))
    expect(page).to_have_title("Settings - cats-eye")


# ---------------------------------------------------------------- the hours


@pytest.fixture
def served_nothing(home):
    """A dashboard with no jobs."""
    db.connect(home).close()
    with served_from(home) as served:
        yield served


@pytest.mark.parametrize("shown", ["2026-03-08", "2026-11-01"])  # 23 hours, 25 hours
def test_the_last_hour_of_a_short_or_long_day_is_labelled(served_nothing, page, shown):
    url, clock, _ = served_nothing
    clock.set(local(12, day=date.fromisoformat(shown) + timedelta(days=1)))  # a day still kept
    page.goto(f"{url}/?day={shown}")
    page.get_by_role("button", name="Whole day", exact=True).click()
    labels = page.locator(".ce-hours span")
    expect(labels.first).to_have_text("12 AM")
    expect(labels.last).to_have_text("12 AM")
    track, last = box(page.locator(".ce-hours")), box(labels.last)
    assert abs(right(last) - right(track)) <= 1  # at the right edge
    before = box(labels.nth(labels.count() - 2))
    assert right(before) <= last["x"]  # the label before it is not drawn over it


# ---------------------------------------------------------------- a request with no answer


def test_a_request_that_never_answers_is_given_up(served, page, page_errors):
    url, _, _ = served
    page.goto(url)
    eye, notices = page.locator(".ce-eye"), page.locator("#notices")
    expect(eye).to_have_class(re.compile(r"\bbusy\b"))
    page.evaluate("document.documentElement.dataset.answerWithinMs = '300'")
    held = []
    page.route("**/api/day", lambda route: held.append(route))  # never answered
    expect(notices).to_have_text(WILL_CATCH_UP, timeout=6000)
    expect(eye).to_have_attribute("title", NOT_ANSWERING)
    assert held  # the page asked, and gave up waiting
    page.unroute("**/api/day")  # the answers come back
    expect(eye).to_have_class(re.compile(r"\bbusy\b"), timeout=6000)
    expect(notices).to_be_hidden()
    page_errors.clear()  # requests given up, if the browser logs them
