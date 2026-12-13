"""The requests that change one job, the shared things, or every job from a file the page has
changed since."""

import copy
import pickle
from dataclasses import replace

import pytest

from cats_eye import rules
from cats_eye.dashboard import forms
from cats_eye.model import Request
from tests.builders import LA, World, after, at, job, local

REPORT = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["10:00"]}}
UNDO = "these jobs were last changed on the page, and this file would undo that: "
UNDO_END = (
    ". To keep a copy of the jobs as they are now, run jobs save first; "
    "to load this file anyway, add --replace"
)


def test_a_job_is_added_and_its_times_count_from_now():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("save_job", "report", job=REPORT, new=True) is None
    added = w.state.jobs["report"]
    assert (added.name, added.start, added.on, added.on_since) == (
        "Report",
        at("10:00"),
        True,
        local(7),
    )
    assert added.changed_on_page and not w.state.jobs["a"].changed_on_page


def test_a_changed_rule_counts_from_now_and_drops_the_changes_made_for_the_old_one():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("skip", "a") is None
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    assert w.state.changes == () and w.state.jobs["a"].on_since == local(7)
    w.to(local(9))
    assert [(r.due_at, r.state.value) for r in w.runs("a")] == [(local(9), "running")]


@pytest.mark.parametrize("kind", ["move", "skip"])
def test_a_page_save_keeps_todays_changes_for_the_times_the_job_still_has(kind):
    """At 8:00 today's 09:00 run is moved to 16:00, and the 15:00 run is moved to 17:00 or skipped
    (the 09:00 run moved away, the 15:00 one starts next, so `skip` takes it). At 8:10 A is saved
    with 09:30 in place of 09:00: the 15:00 change stays, the 09:00 one goes with its time."""
    w = World(job("a", start=at("09:00", "15:00")), start=local(7))
    w.to(local(8))
    assert w.request("move", "a", **{"from": "09:00", "to": "16:00"}) is None
    if kind == "move":
        assert w.request("move", "a", **{"from": "15:00", "to": "17:00"}) is None
    else:
        assert w.request("skip", "a") is None
    w.to(local(8, 10))
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:30", "15:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    assert [(c.kind, c.slot) for c in w.state.changes] == [(kind, local(15))]
    w.to(local(9, 30))
    w.finish("a")
    w.to(local(18))
    if kind == "move":
        w.finish("a")
    runs = [(r.slot, r.due_at, r.state.value) for r in w.runs("a")]
    assert runs[0] == (local(9, 30), local(9, 30), "succeeded")
    if kind == "move":
        assert runs[1:] == [(local(15), local(17), "succeeded")]
    else:
        assert runs[1:] == [(local(15), local(15), "skipped")]


def test_a_page_save_drops_a_move_onto_one_of_its_new_times():
    """Today's 15:00 run was moved to 9:30; then the form saves A with 09:30 in place of 09:00.
    The move is dropped, as it was before such changes were kept: else the 09:30 run and the
    moved 15:00 run would both start at 9:30, and one of them would be called missed."""
    w = World(job("a", start=at("09:00", "15:00")), start=local(7))
    w.to(local(8))
    assert w.request("move", "a", **{"from": "15:00", "to": "09:30"}) is None
    w.to(local(8, 10))
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:30", "15:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    assert w.state.changes == ()
    to_come = rules.runs_to_come_today(w.state, "a", local(8, 10), w.tz)
    assert to_come == {local(9, 30): local(9, 30), local(15): local(15)}
    w.to(local(9, 30))
    assert [(r.due_at, r.state.value) for r in w.runs("a")] == [(local(9, 30), "running")]


def test_a_page_save_drops_todays_changes_when_it_takes_today_out_of_the_days():
    """Today (a Tuesday) the 15:00 run was moved to 17:00; then A is saved with the same time on
    every day but Tuesday. The move goes with the day, as before such changes were kept: A has no
    run today."""
    w = World(job("a", start=at("15:00")), start=local(7))
    w.to(local(8))
    assert w.request("move", "a", **{"from": "15:00", "to": "17:00"}) is None
    w.to(local(8, 10))
    days = ["mon", "wed", "thu", "fri", "sat", "sun"]
    later = {
        "name": "A",
        "command": "true",
        "folder": ".",
        "start": {"at": ["15:00"], "days": days},
    }
    assert w.request("save_job", "a", job=later, new=False) is None
    assert w.state.changes == ()
    assert rules.runs_to_come_today(w.state, "a", local(8, 10), w.tz) == {}
    w.to(local(23, 59))
    assert w.runs("a") == []


def test_a_job_that_is_off_stays_off_when_its_entry_does_not_say():
    w = World(job("a", start=at("08:00"), on=False), start=local(7))
    entry = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["08:00"]}}
    assert w.request("save_job", "a", job=entry, new=False) is None
    assert w.state.jobs["a"].on is False


@pytest.mark.parametrize(
    "key, entry, new, reason",
    [
        ("a", REPORT, True, 'there is already a job with the key "a"'),
        ("nothing", REPORT, False, 'there is no job called "nothing"'),
        ("report", {**REPORT, "start": {"at": ["25:00"]}}, True, "report: "),
        (
            "report",
            {**REPORT, "start": {"after": "report"}},
            True,
            "report: it cannot start after itself",
        ),
        ("report", {**REPORT, "name": "A"}, True, '"A" is the name of two jobs: a, report'),
        (
            "a",
            {**REPORT, "name": "A", "start": {"after": "b"}},
            False,
            "the chain a, b loops back on itself",
        ),
    ],
)
def test_a_job_that_cannot_be_saved_is_refused_in_the_jobs_files_words(key, entry, new, reason):
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    before = w.state
    refused = w.request("save_job", key, job=entry, new=new)
    assert refused is not None and reason in refused and w.state.jobs == before.jobs


STALE = "A was changed since this form was opened. Open it again to see the change"


def test_a_save_from_a_form_opened_before_the_job_changed_is_refused():
    """The form sends the entry it was filled from as `was`. A job changed since (a jobs file
    loaded, another tab) is not put back as the form had it."""
    w = World(job("a", start=at("08:00")), start=local(7))
    opened = forms.entry_of(w.state.jobs["a"])  # as the form was filled
    elsewhere = {**opened, "command": "python a2.py"}
    assert w.request("save_job", "a", job=elsewhere, new=False) is None
    before = w.state.jobs
    later = {**opened, "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False, was=opened) == STALE
    assert w.state.jobs == before and w.state.jobs["a"].command == "python a2.py"


def test_a_save_from_a_form_of_the_job_as_it_is_is_accepted():
    """On or off is not part of the entry: turning the job off meanwhile is no change to it."""
    w = World(job("a", start=at("08:00")), start=local(7))
    opened = forms.entry_of(w.state.jobs["a"])
    assert w.request("off", "a") is None
    later = {**opened, "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False, was=opened) is None
    assert w.state.jobs["a"].start == at("09:00") and w.state.jobs["a"].on is False


def test_was_is_not_looked_at_for_a_new_job():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("save_job", "report", job=REPORT, new=True, was={"name": "Old"}) is None
    assert w.state.jobs["report"].name == "Report"


def test_a_job_needs_a_key():
    """The page lets the person type a new job's key, so an empty one is said plainly. A key with
    other characters is refused in the jobs file's own words."""
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("save_job", None, job=REPORT, new=True) == "the job needs a key"
    assert w.request("save_job", "", job=REPORT, new=True) == "the job needs a key"
    assert w.request("save_job", "Report", job=REPORT, new=True) == (
        "Report: a job key uses lowercase letters, digits and hyphens"
    )
    assert list(w.state.jobs) == ["a"]


def test_every_mistake_of_an_entry_is_named():
    w = World(job("a", start=at("08:00")), start=local(7))
    entry = {**REPORT, "name": "A", "start": {"at": ["25:00"]}}
    assert w.request("save_job", "report", job=entry, new=True) == (
        'report: "25:00" is not a time; use HH:MM from 00:00 to 23:59; '
        '"A" is the name of two jobs: a, report'
    )


def test_a_jobs_file_refusal_keeps_each_mistake():
    """Its text is every mistake joined with "; ", as always; each mistake is kept whole, though
    the jobs file's own sentences and what was typed can hold "; " too."""
    w = World(job("a", start=at("08:00")), start=local(7))
    entry = {**REPORT, "name": "A", "start": {"at": ["9; 10"]}}
    asked = Request("save_job", "report", {"job": entry, "new": True})
    _, refused = rules.request(w.state, asked, w.now, LA, live=True)
    assert refused == (
        'report: "9; 10" is not a time; use HH:MM from 00:00 to 23:59; '
        '"A" is the name of two jobs: a, report'
    )
    assert rules.mistakes_of(refused) == [
        'report: "9; 10" is not a time; use HH:MM from 00:00 to 23:59',
        '"A" is the name of two jobs: a, report',
    ]
    file = {"jobs": {"x": {"name": "X", "command": "true", "folder": ".", "too_long": "2x"}}}
    _, refused = rules.request(
        w.state, Request("load_jobs", None, {"file": file}), w.now, LA, live=True
    )
    assert rules.mistakes_of(refused) == [
        "x: too_long: '2x' is not a duration; write it like 90s, 5m, 2h or 1d"
    ]


def test_the_mistakes_of_any_refusal():
    """Another refusal is one mistake, whatever it holds; no refusal, none."""
    assert rules.mistakes_of(None) == []
    sentence = "Load starts after it; change or remove it first"
    assert rules.mistakes_of(sentence) == [sentence]


def test_a_refusal_copied_keeps_its_mistakes():
    refused = rules.Refusal(['x: "9; 10" is not a time', "x: folder is missing"])
    for again in (copy.copy(refused), pickle.loads(pickle.dumps(refused))):
        assert again == refused and rules.mistakes_of(again) == list(refused.mistakes)


def test_removing_a_job():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    assert w.request("remove_job", "a") == "B starts after it; change or remove it first"
    assert w.request("remove_job", "b") is None
    assert list(w.state.jobs) == ["a"] and w.state.removed_on_page == {"b"}


def test_a_job_several_start_after_cannot_be_removed():
    w = World(
        job("a", start=at("08:00")),
        job("load", start=after("a")),
        job("report", start=after("a"), on=False),  # off, it still starts after a
        start=local(7),
    )
    assert w.request("remove_job", "a") == (
        "Load, Report start after it; change or remove them first"
    )
    assert w.request("remove_job", "nothing") == 'there is no job called "nothing"'


def test_a_file_that_would_undo_a_change_made_on_the_page_is_refused():
    a = job("a", start=at("08:00"))
    w = World(a, start=local(7))
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    refused = w.load(a)  # the older file
    assert refused is not None and refused.startswith(
        "these jobs were last changed on the page, and this file would undo that: A."
    )
    assert w.load(replace(a, start=at("09:00"))) is None  # a file that says the same is no undo
    assert not w.state.jobs["a"].changed_on_page


def test_a_file_that_removes_a_job_changed_on_the_page_is_refused():
    a, b = job("a", start=at("08:00")), job("b", start=at("09:00"))
    w = World(a, b, start=local(7))
    entry = {"name": "B", "command": "true", "folder": ".", "start": {"at": ["10:00"]}}
    assert w.request("save_job", "b", job=entry, new=False) is None
    assert w.load(a) == UNDO + "B" + UNDO_END
    assert list(w.state.jobs) == ["a", "b"]


def test_a_file_that_does_not_say_on_keeps_a_job_turned_off_on_the_page():
    """Off on the page, and the file does not say: the job stays off, as it would for any job,
    so the file changes nothing about it."""
    a = job("a", start=at("08:00"))
    w = World(a, start=local(7))
    off = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["08:00"]}, "on": False}
    assert w.request("save_job", "a", job=off, new=False) is None
    assert w.load(a) is None
    assert w.state.jobs["a"].on is False
    assert w.request("save_job", "a", job=off, new=False) is None
    assert w.load(a, says_on=("a",)) == UNDO + "A" + UNDO_END  # this one turns it back on


def test_replace_loads_the_file_anyway():
    a, b = job("a", start=at("08:00")), job("b", start=at("09:00"))
    w = World(a, b, start=local(7))
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:30"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    assert w.request("remove_job", "b") is None
    assert w.load(a, b) == UNDO + "A, B" + UNDO_END
    assert w.load(a, b, replace_page=True) is None
    assert w.state.jobs["a"].start == at("08:00") and list(w.state.jobs) == ["a", "b"]
    assert not any(j.changed_on_page for j in w.state.jobs.values())
    assert w.state.removed_on_page == frozenset()


def test_a_file_that_brings_back_a_job_removed_on_the_page_is_refused():
    a, b = job("a", start=at("08:00")), job("b", start=at("09:00"))
    w = World(a, b, start=local(7))
    assert w.request("remove_job", "b") is None
    assert w.load(a, b) == UNDO + "B" + UNDO_END
    assert list(w.state.jobs) == ["a"]
    assert w.load(a) is None  # a file without it undoes nothing
    assert w.state.removed_on_page == frozenset()


def test_saving_a_job_again_takes_it_off_the_removed_list():
    w = World(job("a", start=at("08:00")), job("b", start=at("09:00")), start=local(7))
    assert w.request("remove_job", "b") is None
    entry = {"name": "B", "command": "true", "folder": ".", "start": {"at": ["09:00"]}}
    assert w.request("save_job", "b", job=entry, new=True) is None
    assert w.state.removed_on_page == frozenset() and w.state.jobs["b"].changed_on_page


def test_a_removed_jobs_waiting_run_is_skipped_and_its_running_run_goes_on():
    w = World(
        job("x", start=at("08:00"), shares=("t",)),
        job("y", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8))
    assert w.states() == {"x": "running", "y": "waiting_turn"}  # X comes first by name
    assert w.request("remove_job", "y") is None
    assert (w.run("y").state.value, w.run("y").reason) == ("skipped", rules.REMOVED)
    assert w.request("remove_job", "x") is None
    assert w.run("x").state.value == "running"
    w.finish("x")
    assert w.run("x").state.value == "succeeded"
    assert w.state.removed_on_page == {"x", "y"}


def test_a_job_shared_thing_may_be_new():
    w = World(job("a", start=at("08:00"), shares=("bi-token",)), start=local(7))
    entry = {**REPORT, "shares": ["bi-token", "new-thing"]}
    assert w.request("save_job", "report", job=entry, new=True) is None
    assert w.state.jobs["report"].shares == ("bi-token", "new-thing")
    # A new thing is declared as a jobs file would declare it, so its key must be one.
    entry = {**REPORT, "name": "Mail", "shares": ["New thing"]}
    assert w.request("save_job", "mail", job=entry, new=True) == (
        "New thing: a shared key uses lowercase letters, digits and hyphens"
    )


def test_set_shared():
    w = World(
        job("refresh", start=at("08:45"), shares=("bi-token",)),
        job("publish", start=at("09:00"), shares=("bi-token",)),
        job("build", start=at("05:30"), shares=("t", "t")),  # named once in a refusal
        start=local(7),
    )
    state = w.state
    keeps = {"bi-token": "BI token", "t": None, "spare": None}
    asked = Request("set_shared", None, {"things": keeps})
    assert rules.request(state, asked, w.now, LA, live=True) == (state, None)
    assert w.request("set_shared", things={"t": None}) == (
        '"bi-token" is shared by Refresh, Publish; change those jobs first'
    )
    assert w.request("set_shared", things={"bi-token": None}) == (
        '"t" is shared by Build; change that job first'
    )
    assert w.request("set_shared", things={**keeps, "Spare": None}) == (
        "Spare: a shared key uses lowercase letters, digits and hyphens"
    )
    assert w.request("set_shared", things={**keeps, "spare": ""}) == "spare: name must be text"


@pytest.mark.parametrize(
    "kind, key, args, reason",
    [
        ("save_job", "report", {"new": True}, "the request has no job"),
        ("save_job", "report", {"job": REPORT, "new": "yes"}, "new must be true or false"),
        ("save_job", "a", {"job": REPORT, "new": False, "was": []}, "was must be a job's entry"),
        ("save_job", "a", {"job": REPORT, "new": False, "was": None}, "was must be a job's entry"),
        ("set_shared", None, {}, "the request has no shared things"),
        ("load_jobs", None, {"file": {"jobs": {}}, "replace": 1}, "replace must be true or false"),
    ],
)
def test_a_request_with_the_wrong_args_is_refused(kind, key, args, reason):
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request(kind, key, **args) == reason
