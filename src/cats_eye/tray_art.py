"""The tray icon's pixels: the header's eye (`.ce-eye` in the dashboard's style sheet) in its four
looks, drawn here in plain Python so the tray needs no image file and no drawing library."""

_BODY = {"good": "#0aac23", "busy": "#fbb315", "bad": "#dc3c3d", "none": "#666666"}
_PUPIL = "#0b0b0b"
_TALL = 17 / 28  # the eye's height for its width, as in eye.svg
_SAMPLES = 4  # points along each side of a pixel, to smooth the edges


def pixels(look: str, size: int) -> bytes:
    """A square icon `size` pixels a side, as top-down BGRA with straight (not premultiplied)
    alpha: an edge pixel has its shape's full colour, and an alpha of how much of it is covered.
    `look` is `good`, `busy`, `bad` or `none`; any other raises KeyError."""
    body, pupil = _bgr(_BODY[look]), _bgr(_PUPIL)
    ring = 0
    if look == "bad":
        # The ring and the gap inside it, each `ring` whole pixels thick, take their room from
        # the eye.
        ring = max(1, round(size / 18))
    across = size / 2 - 2 * ring
    down = across * _TALL
    whole = round(down)  # sizes the bad look's pupil, which the snapping below must not shrink
    if ring:
        # Top and bottom of the eye and the ring go on pixel edges, which in an icon of odd size
        # are half a pixel off the whole numbers, so that a small icon keeps a clear gap.
        edge = size % 2 / 2
        down = round(down - edge) + edge
    # the pupil's half width and half height, by the header's sizes in its eye 28 wide
    half = {
        "good": (across * 2 / 14, across * 6.5 / 14),  # a slit
        "busy": (across * 4.5 / 14, across * 4.5 / 14),
        # wider for its eye than the header's: the eye is smaller here, and this pupil must
        # still be clearly the widest of the three
        "bad": (whole * 0.86, whole * 0.86),
        "none": None,
    }[look]

    def colour(x: float, y: float) -> bytes | None:
        """The colour at a point measured from the centre, or None where nothing is."""
        if half and _inside(x, y, *half):
            return pupil
        if _inside(x, y, across, down):
            return body
        if ring and _inside(x, y, across + 2 * ring, down + 2 * ring):
            if not _inside(x, y, across + ring, down + ring):
                return body
        return None

    steps = [(i + 0.5) / _SAMPLES - size / 2 for i in range(_SAMPLES)]
    out = bytearray()
    for row in range(size):
        for column in range(size):
            found = [colour(column + dx, row + dy) for dy in steps for dx in steps]
            covered = [c for c in found if c is not None]
            if not covered:
                out += bytes(4)
                continue
            out += bytes(round(sum(part) / len(covered)) for part in zip(*covered, strict=True))
            out.append(round(255 * len(covered) / len(found)))
    return bytes(out)


def _inside(x: float, y: float, across: float, down: float) -> bool:
    """Whether a point is in the ellipse about the centre with these half width and height."""
    return (x / across) ** 2 + (y / down) ** 2 <= 1


def _bgr(colour: str) -> bytes:
    """`#rrggbb` as the three bytes blue, green, red."""
    return bytes.fromhex(colour[1:])[::-1]
