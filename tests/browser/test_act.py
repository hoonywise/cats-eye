"""The page that acts, in a real browser: live updates that change only what changed, the job pane
with its controls, and the dialog that says what a control would do before it is sent."""

import re
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import pytest

from cats_eye import db, store, stored_secrets
from cats_eye.dashboard.app import FAILED
from tests.builders import World, after, at, job, local
from tests.cli_helpers import ended_elsewhere, removed, saved
from tests.dash_helpers import served_from

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page, Request, Response, Route

NOT_ANSWERING = (
    "The dashboard is not answering. It may be restarting. This page will catch up by itself."
)
UNSURE = (
    "The dashboard did not answer in time. The change may still be made: "
    "look at the page before you press Do it again."
)
RESTARTED = "Not done: the dashboard has restarted. This page will reload."
SELECTED = re.compile(r"\bsel\b")
PLACE = "line => parseFloat(line.style.left)"  # the now line's place, from 0 to 100
LENGTH = "bar => parseFloat(bar.style.width)"  # a bar's length, from 0 to 100


def is_day(response: "Response") -> bool:
    return urlparse(response.url).path == "/api/day"


def asks(page: "Page", count: int = 3) -> None:
    """Waits for the page's next `count` answers to its ask for the day's document."""
    for _ in range(count):
        with page.expect_response(is_day, timeout=6000):
            pass


def open_pane(page: "Page", url: str, key: str) -> None:
    """Opens the page and the job's pane, by its row, and waits for the pane's document."""
    page.goto(url)
    page.click(f".ce-row[data-job={key}] .ce-name")
    expect(page.locator("#pane-name")).to_have_text(key.capitalize())


def tab_to_job(page: "Page", key: str) -> None:
    """Tabs through the page until the job's name has the focus; fails when it never does."""
    on = "() => document.activeElement.closest('.ce-row[data-job]')?.dataset.job ?? null"
    for _ in range(40):
        page.keyboard.press("Tab")
        if page.evaluate(on) == key:
            return
    pytest.fail(f"the focus never reached the job {key} in 40 presses of Tab")


def the_dialog(page: "Page", control: str) -> "Locator":
    """Presses the control and gives the dialog once the lines of what it would do are shown."""
    page.click(f"button[data-control={control}]")
    page.wait_for_selector("dialog[open] li")
    return page.locator("dialog[open]")


def requests_made(home: Path) -> int:
    with closing(db.connect(home)) as conn:
        return conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]


def rewritten(page: "Page", address: str, change: Callable[[dict[str, Any]], None]) -> None:
    """The documents at `address` that Python makes, each changed by `change` on its way."""

    def answer(route: "Route") -> None:
        doc = route.fetch().json()
        change(doc)
        route.fulfill(json=doc)

    page.route(address, answer)


def set_when_given(given: dict[str, str | None], key: str) -> Callable[[dict[str, Any]], None]:
    """A change that sets the document's `key` to `given[key]` once that is not None."""

    def change(doc: dict[str, Any]) -> None:
        if given[key] is not None:
            doc[key] = given[key]

    return change


def forgotten_once_it_reloads(page: "Page", boot: dict[str, str | None]) -> None:
    """Stops saying that the dashboard started again as soon as the page asks to load anew. The
    page it gets is that start's own page, so a day document that still said otherwise would
    have it reload again and again."""

    def forget(request: "Request") -> None:
        if request.is_navigation_request():
            boot["boot"] = None

    page.on("request", forget)


# ---------------------------------------------------------------- the dialog before a change


def test_a_control_says_what_it_will_do_and_then_does_it(served, page):
    url, _, _ = served
    page.goto(url)
    page.click(".ce-row[data-job=publish] .ce-name")
    page.click("button[data-control=skip]")
    dialog = page.locator("dialog[open]")
    page.wait_for_selector("dialog[open] li")  # the preview's answer has come
    assert dialog.locator("li").all_inner_texts() == [
        "The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."
    ]
    dialog.get_by_role("button", name="Do it").click()
    page.wait_for_selector("dialog[open] .ce-outcome")
    assert "will be skipped" in page.locator("dialog[open] .ce-outcome").inner_text()


def test_the_dialog_is_titled_with_the_control_and_the_job_and_then_closes(served, page):
    url, _, home = served
    open_pane(page, url, "publish")
    dialog = the_dialog(page, "skip")
    expect(dialog.locator("h2")).to_have_text("Skip the next run · Publish")
    expect(dialog.get_by_role("button", name="Close")).to_be_hidden()
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome")).to_have_text(
        "The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."
    )
    expect(dialog.get_by_role("button", name="Do it")).to_be_hidden()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_hidden()
    dialog.get_by_role("button", name="Close").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == 1
    expect(page.locator("#pane-today li")).to_have_text(
        ["Its next run (Wed Dec 9, 9:00 AM) will be skipped."]
    )


def test_a_dialog_closed_while_its_request_is_on_its_way_still_says_and_gives_the_outcome(
    served, page, let_go
):
    """However the dialog is closed while the request is on its way, the answer opens it again
    with the outcome, and `ask` resolves to whether the request was done."""
    url, _, home = served
    open_pane(page, url, "publish")
    held: list[Route] = []
    page.route("**/api/requests", lambda route: held.append(route))  # a slow answer
    page.evaluate(
        """async (body) => {
            const { ask } = await import("/static/dialog.js");
            ask("Skip the next run · Publish", body).then((done) => { window.asked = done; });
        }""",
        {"kind": "skip", "job": "publish", "args": {}},
    )
    dialog = page.locator("dialog[open]")
    dialog.get_by_role("button", name="Do it").click()
    for _ in range(250):  # the request has reached the test
        if held:
            break
        page.wait_for_timeout(20)
    page.evaluate("document.getElementById('ask').close()")
    expect(page.locator("dialog[open]")).to_have_count(0)
    held[0].continue_()
    expect(dialog.locator(".ce-outcome")).to_have_text(
        "The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."
    )
    dialog.get_by_role("button", name="Close").click()
    page.wait_for_function("() => window.asked === true")
    assert requests_made(home) == 1


def test_cancel_changes_nothing(served, page):
    url, _, home = served
    open_pane(page, url, "publish")
    dialog = the_dialog(page, "skip")
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    asks(page, 1)
    assert requests_made(home) == 0
    expect(page.locator("#pane-today li")).to_have_count(0)


def test_a_refusal_is_said_and_can_only_be_closed(served, page, let_go):
    """A control the pane shows as usable that the rules refuse by the time it is pressed."""
    url, _, home = served

    def run_now_usable(doc):
        doc["controls"]["run_now"]["off"] = None

    rewritten(page, "**/api/jobs/publish", run_now_usable)
    open_pane(page, url, "publish")
    page.click("button[data-control=run_now]")
    dialog = page.locator("dialog[open]")
    expect(dialog.locator(".ce-refusal")).to_have_text(
        "Not possible: it is already running or waiting."
    )
    expect(dialog.get_by_role("button", name="Do it")).to_be_hidden()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_hidden()
    dialog.get_by_role("button", name="Close").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == 0


def paced(page: "Page", url: str, every_ms: int) -> None:
    """The home page at `url` asks for its documents every `every_ms`: its <html> says
    data-every-ms, as a test may make it."""

    def answer(route: "Route") -> None:
        got = route.fetch()
        body = got.text().replace("<html ", f'<html data-every-ms="{every_ms}" ', 1)
        route.fulfill(response=got, body=body)

    page.route(f"{url}/", answer)


def test_the_documents_are_asked_for_at_once_after_a_change(served, page, let_go):
    url, _, _ = served
    paced(page, url, 60_000)  # only the ask made at once after "Do it" can come in time
    open_pane(page, url, "publish")
    expect(page.locator("html")).to_have_attribute("data-every-ms", "60000")
    switch = page.locator("#pane-switch")
    expect(switch).to_have_attribute("aria-checked", "true")
    seen: list[str] = []  # in order: each ask by its path, and the answer to /api/requests
    page.on("request", lambda sent: seen.append(urlparse(sent.url).path))
    page.on(
        "response",
        lambda got: seen.append("answered") if urlparse(got.url).path == "/api/requests" else None,
    )
    dialog = the_dialog(page, "off")
    expect(dialog.locator("h2")).to_have_text("Turn off · Publish")
    expect(dialog.locator("li").first).to_have_text(
        "Publish will be off until it is turned on again."
    )
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li").first).to_have_text("Publish is off.")
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(page.locator("#jobs tr[data-job=publish]")).to_contain_text("off")
    done = seen.index("answered")
    for path in ("/api/day", "/api/jobs/publish"):
        assert path in seen[done:], path  # asked again after the answer: its timer is a minute


# ---------------------------------------------------------------- the job pane


def test_the_pane_opens_and_stays_open_through_updates(served, page, let_go):
    url, _, _ = served
    changed: dict[str, str | None] = {"state": None}
    rewritten(page, "**/api/jobs/publish", set_when_given(changed, "state"))
    open_pane(page, url, "publish")
    pane = page.locator("#pane")
    expect(page.locator("#jobs")).to_be_hidden()
    expect(page.locator(".ce-row[data-job=publish]")).to_have_class(SELECTED)
    pane.evaluate("pane => { pane.kept = true; }")
    page.locator("button[data-control=skip]").evaluate("button => { button.kept = true; }")
    changed["state"] = "⏸ a state that changed"
    expect(page.locator("#pane-state")).to_have_text("⏸ a state that changed")
    asks(page, 3)
    assert pane.evaluate("pane => pane.kept === true")
    assert page.locator("button[data-control=skip]").evaluate("button => button.kept === true")
    assert page.url.endswith("#job=publish")
    page.reload()
    expect(page.locator("#pane-name")).to_have_text("Publish")
    expect(page.locator("#jobs")).to_be_hidden()
    expect(page.locator(".ce-row[data-job=publish]")).to_have_class(SELECTED)


def test_the_pane_opens_from_the_keyboard(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator(".ce-row[data-job=publish]")).to_have_count(1)
    tab_to_job(page, "publish")
    focused = page.locator(":focus")
    expect(focused).to_have_role("button")
    expect(focused).to_have_accessible_name("Publish")
    page.keyboard.press("Enter")
    expect(page.locator("#pane-name")).to_have_text("Publish")
    assert page.url.endswith("#job=publish")
    page.get_by_role("button", name="Back to all jobs").click()
    listed = page.locator("#jobs tr[data-job=download]").get_by_role("button", name="Download")
    listed.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#pane-name")).to_have_text("Download")


def test_a_row_drawn_again_keeps_the_focus_on_its_job_name(served, page, let_go):
    url, _, _ = served
    changed: dict[str, str | None] = {"rule": None}

    def change(doc: dict[str, Any]) -> None:
        for row in doc["rows"]:
            if row["key"] == "refresh" and changed["rule"] is not None:
                row["rule"] = changed["rule"]

    rewritten(page, "**/api/day*", change)
    page.goto(url)
    expect(page.locator(".ce-row[data-job=refresh]")).to_have_count(1)
    tab_to_job(page, "refresh")
    name = page.locator(".ce-row[data-job=refresh] .ce-job")
    expect(name).to_be_focused()
    page.locator(".ce-row[data-job=refresh]").evaluate("row => { row.kept = true; }")
    changed["rule"] = "a rule said another way"  # Refresh's row is made again
    page.wait_for_function(
        "() => document.querySelector('.ce-row[data-job=refresh]').kept !== true", timeout=8000
    )
    expect(name).to_be_focused()


def test_the_focus_follows_the_dialog_and_the_pane(served, page):
    url, _, _ = served
    page.goto(url)
    expect(page.locator(".ce-row[data-job=publish]")).to_have_count(1)
    tab_to_job(page, "publish")
    page.keyboard.press("Enter")
    expect(page.locator("#pane-name")).to_have_text("Publish")
    expect(page.locator("#pane-name")).to_be_focused()
    dialog = the_dialog(page, "skip")
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li").first).to_be_visible()
    expect(dialog.get_by_role("button", name="Close")).to_be_focused()


def test_a_pane_opened_by_reload_does_not_take_the_focus(served, page):
    url, _, _ = served
    page.goto(f"{url}#job=publish")
    expect(page.locator("#pane-name")).to_have_text("Publish")
    expect(page.locator("#pane-name")).not_to_be_focused()


def test_back_to_all_jobs_and_a_line_of_the_job_list(served, page):
    url, _, _ = served
    open_pane(page, url, "publish")
    page.get_by_role("button", name="Back to all jobs").click()
    expect(page.locator("#pane")).to_be_hidden()
    expect(page.locator("#jobs")).to_be_visible()
    expect(page.locator(".ce-row.sel")).to_have_count(0)
    assert urlparse(page.url).fragment == ""
    page.locator("#jobs tr[data-job=download] td").first.click()
    expect(page.locator("#pane-name")).to_have_text("Download")
    assert page.url.endswith("#job=download")
    expect(page.locator(".ce-row[data-job=download]")).to_have_class(SELECTED)


def test_a_job_that_is_not_there_has_a_pane_that_says_so(served, page, page_errors):
    url, _, _ = served
    page.goto(f"{url}#job=nothing")
    expect(page.locator("#pane")).to_be_visible()
    expect(page.locator("#pane-error")).to_have_text("There is no such job.")
    expect(page.locator("#pane-cols")).to_be_hidden()
    expect(page.locator("#pane-head-act")).to_be_hidden()
    # the browser logs the 404 itself (once for each ask), and only that
    assert page_errors and all("404" in error for error in page_errors)
    page_errors.clear()


def test_a_job_removed_while_its_pane_is_open_says_so_once(served, page):
    """Build is done for the day. Removed (as `jobs load` would), its open pane says so in place
    of the switch, offers nothing to do, and keeps what the job did under "How it ran"."""
    url, _, home = served
    open_pane(page, url, "build")
    expect(page.locator("#pane-head-act")).to_be_visible()
    with closing(db.connect(home)) as conn:
        removed(conn, "build", local(9, 30))
    expect(page.locator("#pane-removed")).to_have_text(
        "removed Tue Dec 8, 9:30 AM", timeout=10_000
    )  # the next ask draws it
    expect(page.locator("#pane-head-act")).to_be_hidden()
    expect(page.locator("#pane-today-col")).to_be_hidden()
    expect(page.locator("#pane-cols")).to_have_class(re.compile(r"\bce-two\b"))
    expect(page.locator("#pane-rules-title")).to_have_text("How it ran")
    expect(page.locator("#pane-rules .ce-rule").first).to_be_visible()
    expect(page.locator("#pane-runs li")).to_have_count(1)
    expect(page.locator("#pane").get_by_text(re.compile("there is no job called"))).to_have_count(0)


def test_a_removed_jobs_run_can_be_stopped_until_it_ends(served, page):
    """Refresh is removed while its 8:45 run goes on: Stop alone, usable, until the run ends."""
    url, _, home = served
    with closing(db.connect(home)) as conn:
        removed(conn, "refresh", local(9, 30))
    open_pane(page, url, "refresh")
    expect(page.locator("#pane-today-col")).to_be_visible()
    expect(page.locator("#pane-cols button[data-control=stop]")).to_be_enabled()
    for kind in ("run_now", "rerun", "skip", "move"):
        expect(page.locator(f"#pane-cols button[data-control={kind}]")).to_be_hidden()
    expect(page.locator("#pane-head-act")).to_be_hidden()
    ended_elsewhere(home, "refresh", local(9, 30))
    expect(page.locator("#pane-today-col")).to_be_hidden(timeout=10_000)
    expect(page.locator("#pane-cols")).to_have_class(re.compile(r"\bce-two\b"))


def test_the_focus_stays_in_the_pane_when_the_column_holding_it_goes(served, page):
    """Stop has the focus, as the dialog leaves it, when the removed job's run ends: the column
    goes, and the focus moves to the job's name, not to the top of the page."""
    url, _, home = served
    with closing(db.connect(home)) as conn:
        removed(conn, "refresh", local(9, 30))
    open_pane(page, url, "refresh")
    page.locator("#pane-cols button[data-control=stop]").focus()
    ended_elsewhere(home, "refresh", local(9, 30))
    expect(page.locator("#pane-today-col")).to_be_hidden(timeout=10_000)
    expect(page.locator("#pane-name")).to_be_focused()


def test_the_focus_stays_in_the_pane_when_the_switch_goes(served, page):
    """The switch has the focus when the job is removed: the focus moves to the job's name."""
    url, _, home = served
    open_pane(page, url, "build")
    page.locator("#pane-switch").focus()
    with closing(db.connect(home)) as conn:
        removed(conn, "build", local(9, 30))
    expect(page.locator("#pane-head-act")).to_be_hidden(timeout=10_000)
    expect(page.locator("#pane-name")).to_be_focused()


def test_the_next_job_after_a_removed_one_has_its_whole_pane(served, page):
    """From a removed job's pane to another job's: the switch, the column and "How it starts"
    come back."""
    url, _, home = served
    with closing(db.connect(home)) as conn:
        removed(conn, "build", local(9, 30))
    open_pane(page, url, "build")
    expect(page.locator("#pane-removed")).to_be_visible()
    page.click(".ce-row[data-job=download] .ce-name")
    expect(page.locator("#pane-name")).to_have_text("Download")
    expect(page.locator("#pane-removed")).to_be_hidden()
    expect(page.locator("#pane-head-act")).to_be_visible()
    expect(page.locator("#pane-today-col")).to_be_visible()
    expect(page.locator("#pane-cols")).not_to_have_class(re.compile(r"\bce-two\b"))
    expect(page.locator("#pane-rules-title")).to_have_text("How it starts")


def test_a_running_row_is_kept_through_updates(served, page):
    url, clock, _ = served
    page.goto(url)
    row = page.locator(".ce-row[data-job=refresh]")
    running = row.locator(".ce-bar.ce-run")
    expect(running).to_have_count(1)
    row.evaluate("row => { row.dataset.marker = 'kept'; }")
    length = running.evaluate(LENGTH)
    clock.advance(minutes=10)
    asks(page, 3)
    expect(row).to_have_attribute("data-marker", "kept")
    assert running.evaluate(LENGTH) > length


def test_the_run_page_is_not_painted_like_a_bar(served, page):
    url, _, _ = served
    open_pane(page, url, "build")
    bar = page.locator(".ce-row[data-job=build] .ce-bar").first
    bar_colour = bar.evaluate("el => getComputedStyle(el).backgroundColor")
    page.locator(".ce-runrow a").first.click()
    section = page.locator("section.ce-runpage")
    expect(section).to_be_visible()
    painted = section.evaluate("el => getComputedStyle(el).backgroundColor")
    plain = page.locator("body").evaluate("el => getComputedStyle(el).backgroundColor")
    assert painted != bar_colour
    assert painted in (plain, "rgba(0, 0, 0, 0)")


def test_the_usual_length_is_a_label_and_its_value(served, page):
    url, _, _ = served
    open_pane(page, url, "report")  # no usual length yet
    usual = page.locator(".ce-usual")
    expect(usual.locator(".ce-rule-label")).to_have_text("Usual length")
    expect(usual.locator("#pane-usual")).to_have_text("no estimate yet")
    page.get_by_role("button", name="Back to all jobs").click()
    page.click(".ce-row[data-job=publish] .ce-name")
    expect(page.locator("#pane-name")).to_have_text("Publish")
    expect(usual.locator(".ce-rule-label")).to_have_text("Usual length")
    expect(usual.locator("#pane-usual")).to_have_text("2m")


def test_the_pane_shows_the_jobs_document(served, page):
    url, _, _ = served
    open_pane(page, url, "download")
    doc = page.request.get(url + "/api/jobs/download").json()
    expect(page.locator("#pane-state")).to_have_text(doc["state"])
    expect(page.locator("#pane-switch")).to_have_attribute("aria-checked", "true")
    rules = page.locator("#pane-rules .ce-rule")
    expect(rules).to_have_count(len(doc["rules"]))
    for shown, rule in zip(rules.all(), doc["rules"], strict=True):
        expect(shown.locator(".ce-rule-label")).to_have_text(rule["label"])
        expect(shown.locator(".ce-rule-text")).to_have_text(rule["text"])
        if "more" in rule:
            expect(shown.locator(".ce-rule-more")).to_have_text(rule["more"])
    expect(page.locator("#pane-usual")).to_have_text(doc["usual"])
    [run] = doc["runs"]
    shown_run = page.locator("#pane-runs .ce-runrow")
    expect(shown_run).to_have_count(1)
    expect(shown_run.get_by_role("link")).to_have_attribute("href", run["output"])
    expect(shown_run).to_contain_text(run["day"])
    expect(shown_run).to_contain_text(run["span"])
    expect(shown_run).to_contain_text(f"{run['symbol']} {run['words']}")


def test_a_control_the_rules_refuse_is_switched_off_with_the_reason(served, page):
    url, _, _ = served
    open_pane(page, url, "publish")
    run_now = page.locator("button[data-control=run_now]")
    expect(run_now).to_be_disabled()
    reason = page.locator(".ce-act", has=run_now).locator(".ce-why")
    expect(reason).to_have_text("it is already running or waiting")
    expect(run_now).to_have_accessible_description("it is already running or waiting")
    skip = page.locator("button[data-control=skip]")
    expect(skip).to_be_enabled()
    expect(page.locator(".ce-act", has=skip).locator(".ce-why")).to_have_text("")


def test_run_now_can_take_the_jobs_after_it(served, page):
    url, _, _ = served
    open_pane(page, url, "build")
    expect(page.locator("button[data-control=rerun]")).to_be_hidden()  # its last run worked
    page.get_by_label("then run the jobs that start after it").check()
    dialog = the_dialog(page, "run_now")
    expect(dialog.locator("li").first).to_have_text(
        "Build will be asked to run now, and then the jobs that start after it."
    )


@pytest.fixture
def served_failed(home):
    """Build failed at 6:12 and Report starts after it; 9:30 now."""
    w = World(
        job("build", start=at("05:30")),
        job("report", start=after("build")),
        start=local(5),
    )
    w.to(local(6, 12))
    w.finish("build", exit_code=3)
    w.to(local(9, 30))
    saved(home, w, {"build": 42 * 60}).close()
    with served_from(home) as served:
        yield served


def test_run_again_after_a_failure_takes_the_jobs_after_it(served_failed, page):
    url, _, _ = served_failed
    open_pane(page, url, "build")
    rerun = page.locator("button[data-control=rerun]")
    expect(rerun).to_have_text("Run again, then the jobs after it")
    with page.expect_request("**/api/preview") as sent:
        dialog = the_dialog(page, "rerun")
    assert sent.value.post_data_json == {
        "kind": "run_now",
        "job": "build",
        "args": {"with_followers": True},
    }
    expect(dialog.locator("h2")).to_have_text("Run again, then the jobs after it · Build")
    expect(dialog.locator("li").first).to_have_text(
        "Build will be asked to run now, and then the jobs that start after it."
    )


def test_move_takes_the_run_chosen_and_a_time_in_5_minute_steps(served, page):
    url, _, _ = served
    open_pane(page, url, "download")
    which, to = page.locator("#pane-move-from"), page.locator("#pane-move-to")
    expect(which.locator("option")).to_have_text(["12:00 PM", "6:00 PM"])
    expect(to).to_have_attribute("step", "300")
    which.select_option("18:00")
    to.fill("19:00")
    with page.expect_request("**/api/preview") as sent:
        dialog = the_dialog(page, "move")
    assert sent.value.post_data_json == {
        "kind": "move",
        "job": "download",
        "args": {"to": "19:00", "from": "18:00"},
    }
    expect(dialog.locator("li")).to_have_text(["Today's 6:00 PM run of Download moves to 7:00 PM."])
    dialog.get_by_role("button", name="Just today").click()
    expect(dialog.locator(".ce-outcome")).to_have_text(
        "Today's 6:00 PM run of Download moves to 7:00 PM."
    )
    dialog.get_by_role("button", name="Close").click()
    expect(page.locator("#pane-today li")).to_have_text(["Its 6:00 PM run is moved to 7:00 PM."])


def test_move_takes_the_run_shown_once_the_one_picked_has_started(served, page, let_go):
    url, _, _ = served
    offered: dict[str, str | None] = {"only": None}

    def change(doc: dict[str, Any]) -> None:
        if offered["only"] is not None:  # the 12:00 PM run has started since
            doc["moves"] = [m for m in doc["moves"] if m["from"] == offered["only"]]

    rewritten(page, "**/api/jobs/download", change)
    open_pane(page, url, "download")
    which, to = page.locator("#pane-move-from"), page.locator("#pane-move-to")
    expect(which.locator("option")).to_have_text(["12:00 PM", "6:00 PM"])
    which.select_option("12:00")
    to.fill("13:00")
    offered["only"] = "18:00"
    expect(which.locator("option")).to_have_text(["6:00 PM"], timeout=10000)
    with page.expect_request("**/api/preview") as sent:
        dialog = the_dialog(page, "move")
    assert sent.value.post_data_json == {
        "kind": "move",
        "job": "download",
        "args": {"to": "13:00", "from": "18:00"},
    }
    assert dialog.locator("li").all_inner_texts() == [
        "Today's 6:00 PM run of Download moves to 1:00 PM."
    ]


def test_move_takes_the_run_shown_when_the_picked_run_leaves_a_longer_list(served, page, let_go):
    url, _, _ = served
    offered: dict[str, list[str] | None] = {"only": None}
    labels = {"11:00": "11:00 AM", "12:00": "12:00 PM", "18:00": "6:00 PM", "20:00": "8:00 PM"}

    def change(doc: dict[str, Any]) -> None:
        runs = offered["only"] or list(labels)
        doc["moves"] = [{"from": run, "label": labels[run]} for run in runs]

    rewritten(page, "**/api/jobs/download", change)
    open_pane(page, url, "download")
    which, to = page.locator("#pane-move-from"), page.locator("#pane-move-to")
    expect(which.locator("option")).to_have_count(4)
    which.select_option("12:00")
    to.fill("21:00")
    offered["only"] = ["18:00", "20:00"]
    expect(which.locator("option")).to_have_text(["6:00 PM", "8:00 PM"], timeout=10000)
    with page.expect_request("**/api/preview") as sent:
        page.click("button[data-control=move]")
    assert sent.value.post_data_json["args"] == {"to": "21:00", "from": "18:00"}


def test_move_with_one_run_or_none_left_offers_no_choice(served, page):
    url, _, _ = served
    open_pane(page, url, "publish")
    move = page.locator("button[data-control=move]")
    expect(move).to_be_disabled()
    expect(page.locator(".ce-act", has=move).locator(".ce-why")).to_have_text(
        "it has no run left today"
    )
    expect(page.locator("#pane-move-from")).to_be_hidden()


def test_a_field_being_typed_in_is_kept_through_updates(served, page, let_go):
    url, _, _ = served
    changed: dict[str, str | None] = {"state": None}
    rewritten(page, "**/api/jobs/download", set_when_given(changed, "state"))
    open_pane(page, url, "download")
    which, to = page.locator("#pane-move-from"), page.locator("#pane-move-to")
    which.select_option("18:00")
    to.fill("19:35")
    changed["state"] = "○ a state that changed"
    expect(page.locator("#pane-state")).to_have_text("○ a state that changed")
    asks(page, 2)
    assert to.input_value() == "19:35"
    assert which.input_value() == "18:00"
    assert to.evaluate("field => field === document.activeElement")


def test_a_choice_being_made_is_redrawn_once_it_is_left(served, page, let_go):
    url, _, _ = served
    more: dict[str, bool] = {"runs": False}

    def a_third_run(doc):
        if more["runs"]:
            doc["moves"].append({"from": "23:00", "label": "11:00 PM"})

    rewritten(page, "**/api/jobs/download", a_third_run)
    open_pane(page, url, "download")
    which = page.locator("#pane-move-from")
    expect(which.locator("option")).to_have_count(2)
    which.focus()
    more["runs"] = True
    asks(page, 2)
    expect(which.locator("option")).to_have_count(2)  # not while it is being chosen from
    page.locator("#pane-name").click()  # the choice is left
    expect(which.locator("option")).to_have_text(["12:00 PM", "6:00 PM", "11:00 PM"])


# ---------------------------------------------------------------- live updates


def test_the_day_is_drawn_while_the_panes_ask_hangs(served, page, let_go):
    url, clock, _ = served
    open_pane(page, url, "download")
    held: list[Route] = []
    page.route("**/api/jobs/download", held.append)  # never answered
    line = page.locator(".ce-row[data-job=build] .ce-now")
    before = line.evaluate(PLACE)
    clock.advance(minutes=10)
    page.wait_for_function(
        """before => parseFloat(document.querySelector(".ce-row[data-job=build] .ce-now")
            .style.left) > before + 1.0""",
        arg=before,
        timeout=6000,  # well under the 10 seconds a hanging ask is given
    )
    assert held


def test_the_day_is_drawn_when_the_pane_cannot_be_drawn(served, page, let_go):
    url, clock, _ = served
    broken: dict[str, bool] = {"on": False}

    def change(doc: dict[str, Any]) -> None:
        if broken["on"]:
            del doc["controls"]  # a document the pane cannot draw

    rewritten(page, "**/api/jobs/download", change)
    open_pane(page, url, "download")
    line = page.locator(".ce-row[data-job=build] .ce-now")
    before = line.evaluate(PLACE)
    broken["on"] = True
    clock.advance(minutes=10)
    page.wait_for_function(
        """before => parseFloat(document.querySelector(".ce-row[data-job=build] .ce-now")
            .style.left) > before + 1.0""",
        arg=before,
        timeout=6000,
    )
    clock.advance(minutes=10)  # and the next ask is made too
    page.wait_for_function(
        """before => parseFloat(document.querySelector(".ce-row[data-job=build] .ce-now")
            .style.left) > before + 2.0""",
        arg=before,
        timeout=6000,
    )


def test_the_earlier_days_choice_is_set_again_once_it_is_left(served, page, let_go):
    url, _, _ = served
    changed: dict[str, str | None] = {"title": None}
    rewritten(page, "**/api/day*", set_when_given(changed, "title"))
    page.goto(url)
    earlier = page.locator("#earlier")
    expect(earlier).to_have_value("")
    earlier.focus()
    earlier.evaluate("select => { select.value = select.options[1].value; }")  # no change event
    changed["title"] = "Another title"  # the day's part is drawn, but the choice is being made
    expect(page.locator("#day-title")).to_have_text("Another title", timeout=8000)
    expect(earlier).not_to_have_value("")
    page.locator("#pane-name").evaluate("() => document.activeElement.blur()")  # the choice is left
    expect(earlier).to_have_value("", timeout=8000)


def test_the_now_line_moves_between_asks(served, page, let_go):
    url, clock, _ = served
    page.goto(url)
    line = page.locator(".ce-row[data-job=build] .ce-now")
    expect(line).to_have_count(1)
    before = line.evaluate(PLACE)
    clock.advance(minutes=10)  # 10 minutes of the 14 hours shown: 1.19 of 100
    page.wait_for_function(
        """before => {
            const place = parseFloat(document.querySelector(".ce-row[data-job=build] .ce-now")
                .style.left);
            return place > before + 1.0 && place < before + 1.4;
        }""",
        arg=before,
        timeout=6000,
    )

    held: list[Route] = []
    page.route("**/api/day", lambda route: held.append(route))  # no answer while watched
    running = page.locator(".ce-row[data-job=refresh] .ce-bar.ce-run")  # from 8:45 to "now"
    start, length = line.evaluate(PLACE), running.evaluate(LENGTH)
    page.wait_for_timeout(2000)
    assert line.evaluate(PLACE) > start
    assert running.evaluate(LENGTH) > length
    page.unroute("**/api/day")
    for route in held:
        route.continue_()


def test_only_what_changed_is_redrawn(served, page, let_go):
    url, _, _ = served
    changed: dict[str, str | None] = {"rule": None}

    def publish_rule(doc):
        for row in doc["rows"]:
            if row["key"] == "publish" and changed["rule"] is not None:
                row["rule"] = changed["rule"]

    rewritten(page, "**/api/day", publish_rule)
    page.goto(url)
    build = page.locator(".ce-row[data-job=build]")
    publish = page.locator(".ce-row[data-job=publish]")
    listed = page.locator("#jobs tr[data-job=build]")
    expect(build).to_have_count(1)
    for marked in (build, publish, listed):
        marked.evaluate("found => { found.kept = true; }")
    changed["rule"] = "a rule that changed"
    expect(publish.locator("small")).to_have_text("a rule that changed")
    asks(page, 3)
    assert build.evaluate("row => row.kept === true")
    assert listed.evaluate("line => line.kept === true")
    assert publish.evaluate("row => row.kept === undefined")  # drawn again: a new element


def test_the_page_says_when_the_dashboard_does_not_answer(served, page, page_errors, let_go):
    url, _, _ = served
    page.goto(url)
    notices = page.locator("#notices")
    expect(page.locator(".ce-row[data-job=build]")).to_have_count(1)
    expect(notices).to_be_hidden()
    page.route("**/api/day", lambda route: route.abort())
    expect(notices).to_have_text(NOT_ANSWERING, timeout=6000)
    page.unroute("**/api/day")
    expect(notices).to_be_hidden(timeout=6000)
    page_errors.clear()  # the refused requests, as Chromium logs them


def test_an_answer_that_is_an_error_says_its_own_sentence(served, page, page_errors, let_go):
    """The dashboard answered: it is not restarting, so its own sentence is the notice."""
    url, _, _ = served
    page.goto(url)
    notices = page.locator("#notices")
    expect(page.locator(".ce-row[data-job=build]")).to_have_count(1)
    page.route("**/api/day", lambda route: route.fulfill(status=500, json={"error": FAILED}))
    expect(notices).to_have_text(FAILED, timeout=6000)
    page.route("**/api/day", lambda route: route.fulfill(status=500, body="<p>broken</p>"))
    expect(notices).to_have_text(NOT_ANSWERING, timeout=6000)  # not the dashboard's answer
    page.unroute_all()
    expect(notices).to_be_hidden(timeout=6000)
    page_errors.clear()  # the 500s, as Chromium logs them


def test_the_page_reloads_itself_when_the_dashboard_has_restarted(served, page, let_go):
    url, _, _ = served
    boot: dict[str, str | None] = {"boot": None}
    rewritten(page, "**/api/day", set_when_given(boot, "boot"))
    page.goto(url)
    expect(page.locator(".ce-row[data-job=build]")).to_have_count(1)
    page.evaluate("window.kept = true")
    forgotten_once_it_reloads(page, boot)
    with page.expect_event("load", timeout=6000):
        boot["boot"] = "a later start"
    assert page.evaluate("window.kept") is None


def test_a_page_served_by_an_earlier_start_reloads(served, page, let_go):
    url, _, _ = served
    served_so: list[str] = []

    def earlier(route: "Route") -> None:
        """The first time, the page as an earlier start of the dashboard served it."""
        if served_so:
            route.continue_()
            return
        served_so.append("earlier")
        text = route.fetch().text()
        old = re.search(r'<meta name="cats-eye-boot" content="([^"]*)">', text)
        assert old is not None
        route.fulfill(
            response=route.fetch(),
            body=text.replace(old.group(0), '<meta name="cats-eye-boot" content="an earlier">'),
        )

    loads: list[str] = []
    page.on("load", lambda _: loads.append("load"))
    page.route(url, earlier)
    page.goto(url)
    page.wait_for_function("() => document.querySelector('.ce-row') !== null", timeout=6000)
    page.wait_for_timeout(500)  # a reload, once the first answer shows the earlier start
    assert served_so == ["earlier"]
    assert loads == ["load", "load"]
    expect(page.locator("meta[name=cats-eye-boot]")).not_to_have_attribute("content", "an earlier")


def test_a_page_with_a_dialog_open_reloads_when_it_closes(served, page, let_go):
    url, _, _ = served
    boot: dict[str, str | None] = {"boot": None}
    rewritten(page, "**/api/day", set_when_given(boot, "boot"))
    open_pane(page, url, "publish")
    dialog = the_dialog(page, "skip")
    page.evaluate("window.kept = true")
    boot["boot"] = "a later start"
    asks(page, 2)
    assert page.evaluate("window.kept") is True  # not while the dialog is open
    forgotten_once_it_reloads(page, boot)
    with page.expect_event("load", timeout=6000):
        dialog.get_by_role("button", name="Cancel").click()
    assert page.evaluate("window.kept") is None
    expect(page.locator("#pane-name")).to_have_text("Publish")  # the address kept the pane


def test_a_page_left_open_across_a_restart_says_so_and_reloads(served, page, page_errors, let_go):
    """The dashboard has restarted: the page's token is an old one, so its request is refused, and
    the day's document comes from a later start."""
    url, _, home = served
    boot: dict[str, str | None] = {"boot": None}

    def refused(route):
        answer = route.fetch()
        assert answer.status == 403
        boot["boot"] = "a later start"  # from the moment the page's token is refused
        route.fulfill(response=answer)

    rewritten(page, "**/api/day", set_when_given(boot, "boot"))
    page.route("**/api/preview", refused)
    open_pane(page, url, "publish")
    page.locator('meta[name="cats-eye-token"]').evaluate("meta => { meta.content = 'old'; }")
    page.click("button[data-control=skip]")
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text(RESTARTED)
    expect(dialog.get_by_role("button", name="Do it")).to_be_hidden()
    page.evaluate("window.kept = true")
    forgotten_once_it_reloads(page, boot)
    with page.expect_event("load", timeout=6000):
        dialog.get_by_role("button", name="Close").click()
    assert page.evaluate("window.kept") is None
    assert requests_made(home) == 0
    assert page_errors and all("403" in error for error in page_errors)  # the refusal
    page_errors.clear()


def test_a_refusal_with_no_restart_is_not_said_to_be_one(served, page, page_errors):
    """The page knows the start of the dashboard that gave it its token: while that start still
    answers, a refused request is not taken for a restart, and the page does not reload."""
    url, _, home = served
    open_pane(page, url, "publish")
    boot = page.locator('meta[name="cats-eye-boot"]').get_attribute("content")
    assert boot and boot == page.request.get(url + "/api/day").json()["boot"]
    page.locator('meta[name="cats-eye-token"]').evaluate("meta => { meta.content = 'old'; }")
    page.evaluate("window.kept = true")
    page.click("button[data-control=skip]")
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-failed")).to_have_text("The dashboard is not answering.")
    expect(dialog.get_by_text(RESTARTED)).to_be_hidden()
    dialog.get_by_role("button", name="Close").click()
    asks(page, 1)
    assert page.evaluate("window.kept") is True
    assert requests_made(home) == 0
    assert page_errors and all("403" in error for error in page_errors)  # the refusal
    page_errors.clear()


def test_a_request_that_got_no_answer_in_time_says_the_change_may_be_made(served, page, let_go):
    url, _, _ = served
    open_pane(page, url, "publish")
    page.evaluate("document.documentElement.dataset.answerWithinMs = '600'")
    held: list[Route] = []
    page.route("**/api/requests", lambda route: held.append(route))  # never answered
    dialog = the_dialog(page, "skip")
    dialog.get_by_role("button", name="Do it").click()
    expect(page.locator("#ask-unsure")).to_have_text(UNSURE, timeout=6000)
    expect(page.locator("#ask-failed")).to_be_hidden()
    assert held


def test_a_secret_notice_is_on_the_home_page_and_the_pane(served, page):
    url, _, home = served
    sentence = (
        "Download did not get the kept copy of report-token when it last started "
        "(Tue Dec 8, 8:45 AM); it used the file."
    )
    with closing(db.connect(home)) as conn:
        was = store.get_job(conn, "download")
        assert was is not None
        state = store.load_state(conn, local(9, 30))
        named = replace(was, secrets={"REPORT_TOKEN": "report-token"})
        with db.transaction(conn):
            store.save_state(
                conn, state, replace(state, jobs={**state.jobs, "download": named}), local(9, 30)
            )
        store.put_stored_secret(
            conn,
            stored_secrets.Secret("report-token", True, r"C:\work\reports\.env", "REPORT_TOKEN"),
        )
        one = stored_secrets.Given(
            "REPORT_TOKEN", "report-token", stored_secrets.FILE, "it has no kept copy here", "x"
        )
        store.record_secret_uses(conn, "download", [one], local(8, 45), None)
    page.goto(url)
    expect(page.locator("#notices")).to_contain_text(sentence)
    page.click(".ce-row[data-job=download] .ce-name")
    expect(page.locator("#pane-secrets")).to_be_visible()
    expect(page.locator("#pane-secrets")).to_have_text(sentence)
    page.click("#pane-back")
    expect(page.locator("#pane-secrets")).to_be_hidden()
