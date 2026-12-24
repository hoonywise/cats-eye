"""The tray icon's pixels: the header's eye in its four looks."""

import time
from itertools import pairwise

import pytest

from cats_eye import tray_art

LOOKS = ("good", "busy", "bad", "none")
SIZES = (16, 17, 20, 24, 28, 32, 40, 48)
BODY = {"good": "#0aac23", "busy": "#fbb315", "bad": "#dc3c3d", "none": "#666666"}
PUPIL = "#0b0b0b"
CLEAR = bytes(4)


def bgra(colour: str) -> bytes:
    """An opaque pixel of `#rrggbb`."""
    return bytes.fromhex(colour[1:])[::-1] + b"\xff"


def at(data: bytes, size: int, x: int, y: int) -> bytes:
    """The pixel `x` across and `y` down."""
    start = (y * size + x) * 4
    return data[start : start + 4]


def dark(data: bytes, size: int) -> int:
    """How many pixels of the middle row are pupil: opaque, and nearer black than any body."""
    row = [at(data, size, x, size // 2) for x in range(size)]
    return sum(1 for p in row if p[3] == 255 and max(p[:3]) < 0x40)


def runs(line: list[bytes]) -> int:
    """How many separate pieces a line of pixels holds, parted by pixels that are mostly clear."""
    solid = [p[3] >= 128 for p in line]
    return sum(1 for before, here in pairwise([False, *solid]) if here and not before)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("look", LOOKS)
def test_each_look_has_its_body_colour_and_a_clear_corner(look, size):
    data = tray_art.pixels(look, size)
    assert len(data) == size * size * 4
    for x in (0, size - 1):
        for y in (0, size - 1):
            assert at(data, size, x, y) == CLEAR
    # three quarters of the way to the eye's right end: past every pupil, short of the ring
    assert at(data, size, size * 3 // 4, size // 2) == bgra(BODY[look])


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("look", LOOKS)
def test_the_centre_is_the_pupil_except_when_grey(look, size):
    centre = at(tray_art.pixels(look, size), size, size // 2, size // 2)
    assert centre == bgra(BODY["none"] if look == "none" else PUPIL)


@pytest.mark.parametrize("size", SIZES)
def test_the_slit_is_narrower_than_the_busy_pupil_which_is_smaller_than_the_bad_one(size):
    none, good, busy, bad = (
        dark(tray_art.pixels(look, size), size) for look in ("none", "good", "busy", "bad")
    )
    assert none == 0 < good < busy < bad


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("look", LOOKS)
def test_only_the_bad_look_has_a_ring(look, size):
    data = tray_art.pixels(look, size)
    down = [at(data, size, size // 2, y) for y in range(size)]
    across = [at(data, size, x, size // 2) for x in range(size)]
    # with a ring there are three pieces in a line through the middle: ring, eye, ring
    assert runs(down) == runs(across) == (3 if look == "bad" else 1)


@pytest.mark.parametrize("look", ("good", "busy", "none"))
def test_an_eye_with_no_ring_fills_the_width_at_the_headers_shape(look):
    data = tray_art.pixels(look, 56)
    opaque = [(x, y) for y in range(56) for x in range(56) if at(data, 56, x, y)[3]]
    xs, ys = [x for x, _ in opaque], [y for _, y in opaque]
    assert (min(xs), max(xs)) == (0, 55)
    assert max(ys) - min(ys) + 1 == 34  # 17/28 of 56


def test_an_edge_pixel_has_its_shapes_colour_and_part_of_the_alpha():
    data = tray_art.pixels("busy", 32)
    pixels = [data[i : i + 4] for i in range(0, len(data), 4)]
    edges = [p for p in pixels if 0 < p[3] < 255]
    assert edges
    assert {p[:3] for p in edges} == {bgra(BODY["busy"])[:3]}


def test_an_unknown_look_is_an_error():
    with pytest.raises(KeyError):
        tray_art.pixels("asleep", 16)


def test_the_four_looks_are_drawn_quickly():
    start = time.perf_counter()
    for look in LOOKS:
        tray_art.pixels(look, 32)
    assert time.perf_counter() - start < 0.5
