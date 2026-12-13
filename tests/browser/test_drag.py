"""Dragging a run to a new time on the timeline, in a real browser: the piece follows the pointer
in 5-minute steps, the day is drawn as the dashboard says it would be, and letting go asks "just
today, or from now on". The job pane's Move dialog offers the same choice."""

import re
from collections.abc import Iterator
from contextlib import closing
from datetime import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import pytest

from cats_eye import db, store
from cats_eye.clock import FakeClock
from cats_eye.model import Job
from tests.browser.conftest import HEIGHT, WIDTH
from tests.browser.test_act import UNSURE, paced, requests_made
from tests.builders import World, after, at, every, job, local
from tests.cli_helpers import saved
from tests.dash_helpers import served_from

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Page, Request, Route

B_BAR = ".ce-row[data-job=b] .ce-bar.ce-plan"
C_BAR = ".ce-row[data-job=c] .ce-bar.ce-plan"
# The page has taken the drop: it asks its question, or it has put everything back.
SETTLED = """() => !document.getElementById("pop").hidden
    || !document.querySelector(".ce-app").classList.contains("previewing")"""
# The page has no preview on its way, so the answer for the latest moment is drawn.
NOT_ASKING = "() => !document.querySelector('.ce-app').hasAttribute('data-asking')"
# Counts in the page the asks for a preview on their way, and the most there were at once.
COUNT_PREVIEWS = """(() => {
    const fetched = window.fetch.bind(window);
    const counted = { sent: 0, onTheirWay: 0, most: 0 };
    window.previews = counted;
    window.fetch = (path, options) => {
        if (!String(path).endsWith("/api/preview")) return fetched(path, options);
        counted.sent += 1;
        counted.onTheirWay += 1;
        counted.most = Math.max(counted.most, counted.onTheirWay);
        return fetched(path, options).finally(() => { counted.onTheirWay -= 1; });
    };
})();"""


@pytest.fixture
def let_go(page):
    """For a test that holds answers on their way: a route still at it when the test ends is let
    go before the page closes. Asked for after `page`, so it ends first."""
    yield
    page.unroute_all(behavior="ignoreErrors")


def served_world(home: Path, world: World, usual: dict[str, int | None]):
    world.to(local(8, 10))
    saved(home, world, usual).close()
    return served_from(home, local(8, 10))


@pytest.fixture
def served_for_drag(home: Path) -> Iterator[tuple[str, FakeClock, Path]]:
    """The world of the day document's first drag test, at 8:10: a (at 8:00) is running, b is at
    10:00, c starts after b, d repeats every 6 hours."""
    world = World(
        job("a", start=at("08:00")),
        job("b", start=at("10:00")),
        job("c", start=after("b")),
        job("d", start=every("6h")),
        start=local(7),
    )
    with served_world(home, world, {"a": 3600, "b": 600, "c": 60, "d": 60}) as served:
        yield served


@pytest.fixture
def served_two_times(home: Path) -> Iterator[tuple[str, FakeClock, Path]]:
    """At 8:10, b runs at 10:00 and at 11:00."""
    world = World(job("b", start=at("10:00", "11:00")), start=local(7))
    with served_world(home, world, {"b": 600}) as served:
        yield served


@pytest.fixture
def served_off_the_grid(home: Path) -> Iterator[tuple[str, FakeClock, Path]]:
    """At 8:10, b runs at 9:03, a time off the 5-minute grid."""
    world = World(job("b", start=at("09:03")), start=local(7))
    with served_world(home, world, {"b": 600}) as served:
        yield served


@pytest.fixture
def served_before_the_earliest(home: Path) -> Iterator[tuple[str, FakeClock, Path]]:
    """At 8:10:30, b runs at 8:11: the earliest a run may be dragged to is 8:15, after it."""
    world = World(job("b", start=at("08:11")), start=local(7))
    world.to(local(8, 10, 30))
    saved(home, world, {"b": 600}).close()
    with served_from(home, local(8, 10, 30)) as served:
        yield served


def drag(page: "Page", selector: str, dx: float) -> None:
    """Presses the middle of the element, moves the mouse `dx` pixels across in ten steps, and
    stops there without letting go. It returns once the page has no preview on its way
    (`NOT_ASKING`): the answer for where the mouse stopped is drawn, so what the test measures is
    not drawn again under it."""
    box = page.locator(selector).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y, steps=10)
    page.wait_for_function(NOT_ASKING)


def drop(page: "Page") -> None:
    """Lets go, and waits until the page has taken it."""
    page.mouse.up()
    page.wait_for_function(SETTLED)


def changes(home: Path) -> list[str]:
    with closing(db.connect(home)) as conn:
        return [c.kind for c in store.load_state(conn, local(8, 10)).changes]


def stored(home: Path, key: str) -> Job:
    with closing(db.connect(home)) as conn:
        return store.load_state(conn, local(8, 10)).jobs[key]


def clock_time(label: str) -> time:
    """The clock time a label such as "11:10 AM" names."""
    found = re.fullmatch(r"(\d+):(\d\d) (AM|PM)", label)
    assert found is not None, label
    hour = int(found[1]) % 12 + (12 if found[3] == "PM" else 0)
    return time(hour, int(found[2]))


def dropped_at(question: str) -> time:
    """The time a question such as "Move B from 10:00 AM to 11:10 AM?" moves the run to."""
    found = re.search(r" to (\d+:\d\d [AP]M)\?$", question)
    assert found is not None, question
    return clock_time(found[1])


def hour_width(page: "Page") -> float:
    """How many pixels an hour takes on the timeline, every hour of the range being labelled."""
    return page.evaluate(
        """() => document.querySelector(".ce-row[data-job] .ce-track").clientWidth
            / (document.querySelectorAll(".ce-hours span").length - 1)"""
    )


def is_day(request: "Request") -> bool:
    return urlparse(request.url).path == "/api/day"


# ---------------------------------------------------------------- dragging on the timeline


def test_a_drag_snaps_previews_and_asks(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    bar = ".ce-row[data-job=b] .ce-bar.ce-plan"
    page.wait_for_selector(bar)
    before = page.locator(".ce-row[data-job=c] .ce-bar.ce-plan").bounding_box()["x"]
    drag(page, bar, 97)  # an odd distance, so the time must snap
    page.wait_for_selector(".ce-app.previewing")
    said = page.locator("#bubble").inner_text()
    assert re.match(r"1[01]:[0-5][05] AM", said)  # a 5-minute time
    assert page.locator(".ce-row[data-job=c] .ce-bar.ce-plan").bounding_box()["x"] > before
    drop(page)
    question = page.locator("#pop")
    assert question.inner_text().startswith("Move B from 10:00 AM to ")
    assert [b.inner_text() for b in question.get_by_role("button").all()] == [
        "Just today",
        "From now on",
        "Cancel",
    ]
    question.get_by_role("button", name="Just today").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    with closing(db.connect(home)) as conn:
        assert [c.kind for c in store.load_state(conn, local(8, 10)).changes] == ["move"]


def test_a_done_drag_keeps_the_run_where_it_was_dropped(served_for_drag, page, let_go):
    """The day asked for once the move is done is held back: meanwhile B stays where it was
    dropped, no longer as a preview, and the day that comes is drawn with B there too."""
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    before = page.locator(B_BAR).bounding_box()["x"]
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    dropped = page.locator(B_BAR).bounding_box()["x"]
    assert dropped > before + 50
    held: list[Route] = []
    holding = [True]

    def hold(route: "Route") -> None:
        if holding[0]:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/day", hold)
    page.locator("#pop").get_by_role("button", name="Just today").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    expect(page.locator("#pop")).to_be_hidden()
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(25)
    assert held  # the day was asked for at once
    page.wait_for_timeout(200)
    assert abs(page.locator(B_BAR).bounding_box()["x"] - dropped) < 1
    expect(page.locator("#ranges button").first).to_be_disabled()  # still held
    holding[0] = False
    for route in held:
        route.continue_()
    expect(page.locator("#ranges button").first).to_be_enabled()  # the day came and was drawn
    assert abs(page.locator(B_BAR).bounding_box()["x"] - dropped) < 1
    assert changes(home) == ["move"]


def test_cancel_puts_it_back(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    before = page.locator(B_BAR).bounding_box()["x"]
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    assert page.locator(B_BAR).bounding_box()["x"] > before + 50
    drop(page)
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    expect(page.locator("#pop")).to_be_hidden()
    expect(page.locator("#bubble")).to_be_hidden()
    assert abs(page.locator(B_BAR).bounding_box()["x"] - before) < 1
    assert changes(home) == [] and requests_made(home) == 0


def test_from_now_on_changes_the_rule(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    pop = page.locator("#pop")
    new_time = dropped_at(page.locator("#pop-question").inner_text())
    pop.get_by_role("button", name="From now on").click()
    expect(pop.get_by_role("button", name="Do it")).to_be_visible()
    expect(pop.locator("#pop-lines li").first).to_have_text("B will be saved.")
    assert [b.inner_text() for b in pop.get_by_role("button").all()] == ["Do it", "Cancel"]
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))
    pop.get_by_role("button", name="Do it").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    expect(pop).to_be_hidden()
    assert new_time != time(10) and stored(home, "b").start == at(f"{new_time:%H:%M}")
    assert changes(home) == []  # not a move: the rule changed


def test_a_run_that_cannot_move_says_why(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    bubble = page.locator("#bubble")
    running = "Already running. You can stop it, but not move it."
    for bar, why in (
        (".ce-row[data-job=a] .ce-bar.ce-run", running),
        (C_BAR, "It starts after B, so it follows that job. Drag B instead."),
    ):
        box = page.locator(bar).bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        expect(bubble).to_have_text(why, use_inner_text=True)
        bubble_box = bubble.bounding_box()
        assert bubble_box is not None and bubble_box["y"] + bubble_box["height"] <= box["y"]
        page.mouse.move(box["x"] + 200, box["y"], steps=5)  # nothing to drag
        page.mouse.up()
        expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    expect(bubble).to_be_hidden(timeout=5000)  # after about 3 seconds
    assert requests_made(home) == 0


def test_a_long_reason_in_the_bubble_wraps_inside_the_window(served_for_drag, page):
    """In a narrow window the reason D cannot be dragged (it repeats) wraps inside it; at the
    usual width a drag's time and words stay on one line."""
    url, _, _ = served_for_drag
    page.set_viewport_size({"width": 420, "height": HEIGHT})
    page.goto(url)
    mark = page.locator(".ce-row[data-job=d] .ce-track > *").first
    box = mark.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    bubble = page.locator("#bubble")
    expect(bubble).to_have_text(re.compile(r"^It repeats, so"), use_inner_text=True)
    said = bubble.bounding_box()
    assert said is not None and said["x"] >= 0 and said["x"] + said["width"] <= 420
    lines = "() => document.getElementById('bubble-text').getClientRects().length"
    assert page.evaluate(lines) > 1
    page.mouse.up()
    expect(bubble).to_be_hidden(timeout=5000)
    page.set_viewport_size({"width": WIDTH, "height": HEIGHT})
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    assert page.evaluate(lines) == 1
    drop(page)
    page.keyboard.press("Escape")


def test_a_run_cannot_be_dragged_into_the_past(served_for_drag, page):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, -700)
    # The earliest the document allows: now, at 8:10. Earlier steps may be drawn on the way.
    expect(page.locator("#bubble")).to_have_text(re.compile(r"^8:10 AM · "), use_inner_text=True)
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))
    expect(page.locator("#bubble-refusal")).to_be_hidden()
    page.wait_for_timeout(300)  # no later answer says otherwise
    assert page.locator("#bubble").inner_text().startswith("8:10 AM · ")
    drop(page)
    expect(page.locator("#pop-question")).to_have_text("Move B from 10:00 AM to 8:10 AM?")


def test_a_run_off_the_grid_moved_away_and_back_is_put_back(served_off_the_grid, page):
    """Back where it was pressed, the run is at its own 9:03, not the nearest 5 minutes: let go
    there, everything is put back and nothing is asked."""
    url, _, home = served_off_the_grid
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 97, y, steps=10)
    bubble = page.locator("#bubble")
    expect(bubble).to_have_text(re.compile(r"^\d+:[0-5][05] AM · "), use_inner_text=True)
    page.mouse.move(x + 1, y, steps=10)
    expect(page.locator("#bubble")).to_have_text(re.compile(r"^9:03 AM · "), use_inner_text=True)
    drop(page)
    expect(page.locator("#pop")).to_be_hidden()
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    assert abs(page.locator(B_BAR).bounding_box()["x"] - box["x"]) < 1
    assert changes(home) == [] and requests_made(home) == 0


def test_a_drag_never_moves_a_run_against_the_pointer(served_before_the_earliest, page):
    """Dragged to the left, the 8:11 run cannot go earlier (8:15 is the earliest); it stays at
    8:11 rather than going later, so nothing is asked, and let go, everything is put back."""
    url, _, home = served_before_the_earliest
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    asked: list[str] = []
    page.on("request", lambda sent: asked.append(sent.url) if "/api/preview" in sent.url else None)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 30, y, steps=5)
    page.wait_for_timeout(300)
    assert asked == []
    expect(page.locator("#bubble")).to_be_hidden()
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    drop(page)
    expect(page.locator("#pop")).to_be_hidden()
    assert abs(page.locator(B_BAR).bounding_box()["x"] - box["x"]) < 1
    assert changes(home) == [] and requests_made(home) == 0


def test_a_time_the_rules_refuse_is_said_while_dragging(served_two_times, page):
    """The 10:00 run dragged onto 11:00, a time b already has: the bubble gives the rules'
    reason, the day is drawn as it is meanwhile, and letting go there puts everything back."""
    url, _, home = served_two_times
    page.goto(url)
    first = f"{B_BAR} >> nth=0"
    page.wait_for_selector(first)
    before = page.locator(first).bounding_box()["x"]
    drag(page, first, hour_width(page))
    expect(page.locator("#bubble")).to_have_text(
        "Not possible: it already has a run at that time.", use_inner_text=True
    )
    # The day is drawn as it is while the bubble refuses: no frame, the bar at its real time.
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    assert abs(page.locator(first).bounding_box()["x"] - before) < 1
    drop(page)
    expect(page.locator("#pop")).to_be_hidden()
    expect(page.locator("#bubble")).to_be_hidden()
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    assert abs(page.locator(first).bounding_box()["x"] - before) < 1
    assert requests_made(home) == 0


def test_a_drag_whose_preview_fails_shows_the_day_as_it_is(
    served_for_drag, page, page_errors, let_go
):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    before = page.locator(B_BAR).bounding_box()["x"]
    answered: list[int] = []

    def fail_after_the_first(route: "Route") -> None:
        if not answered:
            answered.append(1)
            route.continue_()
        else:
            route.abort()

    page.route("**/api/preview", fail_after_the_first)
    drag(page, B_BAR, 97)  # the first step's moment is not the last: it is asked again
    expect(page.locator("#bubble")).to_have_text(
        "The dashboard is not answering.", use_inner_text=True
    )
    assert len(answered) == 1
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    assert abs(page.locator(B_BAR).bounding_box()["x"] - before) < 1
    drop(page)
    expect(page.locator("#pop")).to_be_hidden()
    assert page_errors and all("ERR_FAILED" in error for error in page_errors)  # the aborted asks
    page_errors.clear()


def test_a_send_refused_meanwhile_is_said_and_closed(served_for_drag, page):
    """The question was asked at 8:10; by the time "Just today" is pressed, the time chosen has
    passed. The rules' reason is said with only Close, and the timeline is put back."""
    url, clock, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    clock.advance(hours=4)
    pop = page.locator("#pop")
    pop.get_by_role("button", name="Just today").click()
    expect(pop.locator("#pop-outcome")).to_have_text("Not done: that time has already passed.")
    assert [b.inner_text() for b in pop.get_by_role("button").all()] == ["Close"]
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    expect(page.locator("#pop-close")).to_be_focused()
    pop.get_by_role("button", name="Close").click()
    expect(pop).to_be_hidden()
    assert changes(home) == []


def test_the_hours_shown_cannot_change_while_a_drag_is_previewed(served_for_drag, page):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    chips = page.locator("#ranges button")
    assert chips.count() >= 2
    expect(chips.first).to_be_enabled()
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    expect(page.locator("#pop-question")).to_be_visible()
    for chip in chips.all():
        expect(chip).to_be_disabled()
    pressed = page.locator('#ranges button[aria-pressed="true"]').get_attribute("data-range")
    chips.last.click(force=True)  # does nothing
    assert (
        page.locator('#ranges button[aria-pressed="true"]').get_attribute("data-range") == pressed
    )
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    for chip in chips.all():
        expect(chip).to_be_enabled()
    chips.last.click()
    expect(chips.last).to_have_attribute("aria-pressed", "true")


def test_a_screen_reader_is_not_told_every_step_of_a_drag(served_for_drag, page):
    """The bubble is a status for the reason a piece cannot be dragged; while dragging it is not
    read out, and the question that takes the focus is."""
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    bubble = page.locator("#bubble")
    expect(bubble).to_have_attribute("role", "status")
    box = page.locator(C_BAR).bounding_box()
    assert box is not None
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(bubble).to_have_text(re.compile(r"^It starts after B"), use_inner_text=True)
    assert bubble.get_attribute("aria-live") is None  # a status is read out
    expect(bubble).to_be_hidden(timeout=5000)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    expect(bubble).to_be_visible()
    expect(bubble).to_have_attribute("aria-live", "off")
    drop(page)
    expect(page.locator("#pop-today")).to_be_focused()
    page.keyboard.press("Escape")
    page.wait_for_selector(".ce-app:not(.previewing)")
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(bubble).to_have_text(re.compile(r"^It starts after B"), use_inner_text=True)
    assert bubble.get_attribute("aria-live") is None


def test_a_drag_sent_with_no_answer_says_the_change_may_still_be_made(
    served_for_drag, page, let_go
):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    page.evaluate("document.documentElement.dataset.answerWithinMs = '600'")
    held: list[Route] = []
    page.route("**/api/requests", lambda route: held.append(route))  # never answered
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    page.locator("#pop").get_by_role("button", name="Just today").click()
    expect(page.locator("#pop-outcome li")).to_have_text(
        [UNSURE, "The dashboard is not answering."], timeout=6000
    )
    assert held
    assert [b.inner_text() for b in page.locator("#pop").get_by_role("button").all()] == ["Close"]
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    page.locator("#pop").get_by_role("button", name="Close").click()
    expect(page.locator("#pop")).to_be_hidden()


def test_escape_is_cancel_and_the_focus_starts_on_just_today(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    expect(page.locator("#pop-today")).to_be_focused()
    pop = page.locator("#pop").bounding_box()
    assert pop is not None and pop["x"] >= 0 and pop["x"] + pop["width"] <= 1280
    page.keyboard.press("Escape")
    expect(page.locator("#pop")).to_be_hidden()
    page.wait_for_selector(".ce-app:not(.previewing)")
    assert requests_made(home) == 0


def test_escape_while_dragging_puts_everything_back(served_for_drag, page):
    """Escape with the run still held: everything is put back, moving on does nothing, and the
    release opens no pane."""
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    page.keyboard.press("Escape")
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    expect(page.locator("#bubble")).to_be_hidden()
    assert abs(page.locator(B_BAR).bounding_box()["x"] - box["x"]) < 1
    page.mouse.move(box["x"] + box["width"] / 2 + 40, box["y"] + box["height"] / 2, steps=4)
    page.mouse.up()
    page.wait_for_timeout(200)
    expect(page.locator("#pop")).to_be_hidden()
    expect(page.locator("#pane")).to_be_hidden()
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))
    expect(page.locator("#ranges button").first).to_be_enabled()
    assert changes(home) == [] and requests_made(home) == 0


def test_only_the_pointer_that_pressed_drives_the_drag(served_for_drag, page):
    """Another pointer (a second finger) moving and lifting while B is dragged changes nothing:
    no new time is asked about and the run is not let go."""
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    said = page.locator("#bubble").inner_text()
    asked: list[str] = []
    page.on("request", lambda sent: asked.append(sent.url) if "/api/preview" in sent.url else None)
    page.evaluate(
        """() => {
            const other = { pointerId: 99, isPrimary: false, bubbles: true, clientY: 300 };
            window.dispatchEvent(new PointerEvent("pointermove", { ...other, clientX: 1100 }));
            window.dispatchEvent(new PointerEvent("pointerup", { ...other, clientX: 1100 }));
            window.dispatchEvent(new PointerEvent("pointercancel", { ...other, clientX: 1100 }));
        }"""
    )
    page.wait_for_timeout(300)
    assert asked == []
    expect(page.locator("#pop")).to_be_hidden()
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))
    assert page.locator("#bubble").inner_text() == said
    drop(page)
    expect(page.locator("#pop-today")).to_be_focused()


def test_just_today_from_the_keyboard(served_for_drag, page):
    """The focus is on Just today once the drag is let go: Enter sends the move."""
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    expect(page.locator("#pop-today")).to_be_focused()
    page.keyboard.press("Enter")
    page.wait_for_selector(".ce-app:not(.previewing)")
    expect(page.locator("#pop")).to_be_hidden()
    assert changes(home) == ["move"]


def test_a_press_that_does_not_move_opens_the_pane_and_a_drag_does_not(served_for_drag, page):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    page.keyboard.press("Escape")
    page.wait_for_selector(".ce-app:not(.previewing)")
    expect(page.locator("#pane")).to_be_hidden()
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.locator("#pane-name")).to_have_text("B")
    expect(page.locator(".ce-app")).not_to_have_class(re.compile(r"\bpreviewing\b"))


def test_the_day_is_asked_for_while_dragging_but_not_drawn_on_the_timeline(
    served_for_drag, page, let_go
):
    """The page keeps asking for the day while a run is dragged and while its question is open;
    the timeline keeps the preview, so B stays where it was dropped."""
    url, _, _ = served_for_drag
    paced(page, url, 200)
    page.goto(url)
    page.wait_for_selector(B_BAR)
    before = page.locator(B_BAR).bounding_box()["x"]
    asked: list[str] = []
    page.on("request", lambda sent: asked.append("day") if is_day(sent) else None)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    dropped = page.locator(B_BAR).bounding_box()["x"]
    assert dropped > before + 50
    asked.clear()
    page.wait_for_timeout(1000)
    assert asked  # while dragging
    assert page.locator(B_BAR).bounding_box()["x"] == dropped
    drop(page)
    asked.clear()
    page.wait_for_timeout(1000)
    assert asked  # while the question is open
    assert page.locator(B_BAR).bounding_box()["x"] == dropped
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    assert abs(page.locator(B_BAR).bounding_box()["x"] - before) < 1


def test_a_job_chosen_while_the_question_is_open_shows_its_pane(served_for_drag, page):
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    page.locator("#jobs tr[data-job=a] button").click()
    expect(page.locator("#pane-name")).to_have_text("A")
    expect(page.locator("#pane-head-act")).to_be_visible()
    expect(page.locator("button[data-control=stop]")).to_be_enabled()  # A is running
    expect(page.locator("#pop")).to_be_visible()
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))


def test_a_change_sent_while_the_question_is_open_is_drawn_in_the_job_list(served_for_drag, page):
    """D's pane is open when B is dragged; D is turned off from it while the question is open.
    The job list, behind the pane, says so at once."""
    url, _, _ = served_for_drag
    page.goto(url)
    page.locator("#jobs tr[data-job=d] button").click()
    expect(page.locator("#pane-switch")).to_be_enabled()
    on_or_off = page.locator("#jobs tr[data-job=d] td").nth(4)
    expect(on_or_off).to_have_text("on")
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    page.locator("#pane-switch").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_role("button", name="Do it").click()
    dialog.get_by_role("button", name="Close").click()
    expect(on_or_off).to_have_text("off")
    expect(page.locator("#pop")).to_be_visible()
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))


def test_a_moment_reached_while_an_ask_is_on_its_way_is_asked_when_it_is_answered(
    served_for_drag, page, let_go
):
    """The first ask's answer is held back while the pointer goes on: no other ask is sent until
    it comes, and then the one ask sent is for the latest moment."""
    url, _, _ = served_for_drag
    held: list[Route] = []
    asks: list[str] = []

    def answer(route: "Route") -> None:
        if not held:
            held.append(route)
        else:
            route.continue_()

    def asked(sent: "Request") -> None:
        if urlparse(sent.url).path == "/api/preview":
            body = sent.post_data_json
            assert body is not None
            asks.append(body["args"]["to_at"])

    page.route("**/api/preview", answer)
    page.on("request", asked)
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 97, y, steps=10)
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(25)
    page.wait_for_timeout(200)
    assert held and len(asks) == 1  # the pointer has gone on, and nothing else is asked
    page.mouse.move(x + 2 * hour_width(page), y, steps=10)
    page.wait_for_timeout(200)
    assert len(asks) == 1
    with page.expect_response("**/api/preview"):
        held[0].continue_()
    expect(page.locator("#bubble")).to_have_text(re.compile(r"^12:00 PM · "), use_inner_text=True)
    assert len(asks) == 2 and asks[1].endswith("T20:00:00Z")
    drop(page)
    assert page.locator("#pop-question").inner_text() == "Move B from 10:00 AM to 12:00 PM?"


def test_a_drop_before_the_first_answer_waits_for_it(served_for_drag, page, let_go):
    """The first ask's answer is held back, and the run is let go meanwhile: the page waits for
    an answer for the time it was let go at, and then asks its question."""
    url, _, _ = served_for_drag
    held: list[Route] = []

    def answer(route: "Route") -> None:
        if not held:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/preview", answer)
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 97, y, steps=10)
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(25)
    assert held
    page.mouse.up()
    page.wait_for_timeout(200)
    expect(page.locator("#pop")).to_be_hidden()  # no answer yet
    held[0].continue_()
    expect(page.locator("#pop-question")).to_have_text(re.compile(r"^Move B from 10:00 AM to "))
    expect(page.locator("#pop-today")).to_be_focused()
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")


def row_order(page: "Page") -> list[str]:
    return page.eval_on_selector_all(
        ".ce-row[data-job]", "(rows) => rows.map((row) => row.dataset.job)"
    )


def test_rows_keep_their_places_while_a_drag_is_previewed(served_for_drag, page):
    """The day document orders rows by their first entry, so B dragged past D's noon run would
    move B's row (and C's, which follows it) below D's while the pointer is held."""
    url, _, _ = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)
    before = row_order(page)
    assert before == ["a", "b", "c", "d"]
    drag(page, B_BAR, 2.5 * hour_width(page))  # 10:00 to 12:30
    expect(page.locator("#bubble")).to_have_text(re.compile(r"^12:30 PM · "), use_inner_text=True)
    assert row_order(page) == before
    drop(page)
    assert row_order(page) == before
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")


def test_a_drag_keeps_one_preview_ask_on_its_way_at_a_time(served_for_drag, page, let_go):
    """Each answer is held for a moment, and the mouse moves in many steps meanwhile: no more than
    one ask is on its way at any time, as the page counts them, and the last moment is still the
    one asked about."""
    url, _, home = served_for_drag

    def slow(route: "Route") -> None:
        page.wait_for_timeout(80)
        route.continue_()

    page.add_init_script(COUNT_PREVIEWS)
    page.route("**/api/preview", slow)
    page.goto(url)
    page.wait_for_selector(B_BAR)
    box = page.locator(B_BAR).bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 1.5 * hour_width(page), y, steps=30)  # 10:00 to 11:30
    expect(page.locator("#bubble")).to_have_text(re.compile(r"^11:30 AM · "), use_inner_text=True)
    counted = page.evaluate("() => window.previews")
    assert counted["sent"] >= 2 and counted["most"] == 1
    drop(page)
    assert page.locator("#pop-question").inner_text() == "Move B from 10:00 AM to 11:30 AM?"
    page.locator("#pop").get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    assert requests_made(home) == 0


# ---------------------------------------------------------------- the button that does the same


def move_dialog(page: "Page", url: str, to: str):
    page.goto(url)
    page.click(".ce-row[data-job=b] .ce-name")
    expect(page.locator("#pane-name")).to_have_text("B")
    page.locator("#pane-move-to").fill(to)
    page.click("button[data-control=move]")
    page.wait_for_selector("dialog[open] li")
    return page.locator("dialog[open]")


def test_the_move_button_offers_the_same_choice(served_for_drag, page):
    url, _, home = served_for_drag
    dialog = move_dialog(page, url, "11:00")
    expect(dialog.locator("#ask-lines li").first).to_have_text(
        "Today's 10:00 AM run of B moves to 11:00 AM."
    )
    assert [b.inner_text() for b in dialog.get_by_role("button").all()] == [
        "Just today",
        "From now on",
        "Cancel",
    ]
    dialog.get_by_role("button", name="Just today").click()
    expect(dialog.locator(".ce-outcome")).to_have_text(
        "Today's 10:00 AM run of B moves to 11:00 AM."
    )
    dialog.get_by_role("button", name="Close").click()
    assert changes(home) == ["move"]


def test_the_move_dialog_from_now_on_changes_the_times(served_for_drag, page):
    url, _, home = served_for_drag
    with page.expect_request("**/api/preview") as moved:
        dialog = move_dialog(page, url, "11:15")
    with page.expect_request("**/api/preview") as retimed:
        dialog.get_by_role("button", name="From now on").click()
    assert retimed.value.post_data_json == {
        "kind": "retime",
        "job": "b",
        "args": moved.value.post_data_json["args"],
    }
    expect(dialog.locator("#ask-lines li")).to_have_text(
        [
            "B will be saved.",
            "B moves from about 10:00 AM to about 11:15 AM.",
            "C moves from about 10:10 AM to about 11:25 AM.",
        ]
    )
    assert [b.inner_text() for b in dialog.get_by_role("button").all()] == ["Do it", "Cancel"]
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome")).to_have_text("B is saved.")
    dialog.get_by_role("button", name="Close").click()
    assert stored(home, "b").start == at("11:15")
    assert changes(home) == []


def test_the_move_dialog_from_now_on_refused_leaves_just_today(served_for_drag, page):
    """D repeats: from now on is refused, saying why, and Just today is still offered, and
    works."""
    url, _, home = served_for_drag
    page.goto(url)
    page.click(".ce-row[data-job=d] .ce-name")
    expect(page.locator("#pane-name")).to_have_text("D")
    page.locator("#pane-move-to").fill("13:00")
    page.click("button[data-control=move]")
    dialog = page.locator("dialog[open]")
    dialog.get_by_role("button", name="From now on").click()
    expect(dialog.locator(".ce-refusal")).to_have_text(
        "Not possible: it repeats, so it has no set time to change."
    )
    assert [b.inner_text() for b in dialog.get_by_role("button").all()] == ["Just today", "Cancel"]
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    assert requests_made(home) == 0
    dialog.get_by_role("button", name="Just today").click()
    expect(dialog.locator(".ce-outcome")).to_have_text(
        "Today's 12:00 PM run of D moves to 1:00 PM."
    )
    dialog.get_by_role("button", name="Close").click()
    assert changes(home) == ["move"]


def test_a_failed_from_now_on_leaves_just_today(served_for_drag, page, page_errors, let_go):
    """The ask for "From now on" gets no answer: the question says so, and Just today is still
    offered, with the preview of the move still drawn, and works."""
    url, _, home = served_for_drag
    page.goto(url)
    page.wait_for_selector(B_BAR)

    def no_answer_for_from_now_on(route: "Route") -> None:
        body = route.request.post_data_json
        if body is not None and body["kind"] == "retime":
            route.abort()
        else:
            route.continue_()

    page.route("**/api/preview", no_answer_for_from_now_on)
    drag(page, B_BAR, 97)
    page.wait_for_selector(".ce-app.previewing")
    drop(page)
    pop = page.locator("#pop")
    pop.get_by_role("button", name="From now on").click()
    expect(page.locator("#pop-failed")).to_have_text("The dashboard is not answering.")
    assert [b.inner_text() for b in pop.get_by_role("button").all()] == ["Just today", "Cancel"]
    expect(page.locator("#pop-question")).to_be_visible()
    expect(page.locator(".ce-app")).to_have_class(re.compile(r"\bpreviewing\b"))
    pop.get_by_role("button", name="Just today").click()
    expect(pop).to_be_hidden()
    assert changes(home) == ["move"]
    assert page_errors and all("ERR_FAILED" in error for error in page_errors)  # the aborted ask
    page_errors.clear()
