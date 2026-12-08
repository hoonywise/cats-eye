import pytest

from cats_eye import durations


@pytest.mark.parametrize("text, seconds", [("90s", 90), ("5m", 300), ("2h", 7200), ("1d", 86400)])
def test_parse(text, seconds):
    assert durations.parse(text) == seconds


@pytest.mark.parametrize("bad", ["5", "5 m", "-5m", "0m", "1h30m", "m", ""])
def test_parse_refuses(bad):
    with pytest.raises(ValueError):
        durations.parse(bad)


@pytest.mark.parametrize(
    "seconds, text, shown",
    [
        (7200, "2h", "2h"),
        (5400, "90m", "1h 30m"),
        (90, "90s", "1m 30s"),
        (2520, "42m", "42m"),
        (45, "45s", "45s"),
    ],
)
def test_text_and_show(seconds, text, shown):
    assert durations.text(seconds) == text and durations.parse(text) == seconds
    assert durations.show(seconds) == shown
