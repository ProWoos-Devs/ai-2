"""A picture of a route: the line of the way, its two ends, the towns near
it, marks every few kilometers, a scale and north, as one SVG file.

It is drawn from what `maps.plan` already holds (the route's points and
the region's place list), so it needs no download and no other program.
It shows where the way runs. It is not a map: the roads around the route
are not drawn.

SVG because it is plain text Python can write by itself, it stays sharp at
any size, and Firefox and the image viewer both open it."""
from __future__ import annotations

import math
from xml.sax.saxutils import escape

from . import maps
from .i18n import tr

WIDTH, HEIGHT = 1000, 720
LEFT, RIGHT, TOP, BOTTOM = 40, 40, 84, 64      # the frame around the drawing
EDGE = 0.10                                    # empty space around the route, as a part of its size
MIN_SPAN_M = 400                               # a very short route still gets some ground around it
MAX_TOWNS = 25
KM_STEPS = (0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)
MAX_KM_MARKS = 12
SCALE_STEPS_M = (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000)

PAPER, FRAME, GROUND = "#ffffff", "#9aa0a6", "#f6f4ee"
WAY, WAY_EDGE, INK, FAINT = "#0b6e2e", "#ffffff", "#1c1c1c", "#6b7075"
START, END = "#0b6e2e", "#b3261e"
FONT = "DejaVu Sans, Noto Sans, Liberation Sans, Arial, sans-serif"

EARTH_M = 6371008.8


def _meters(a, b) -> float:
    """Great-circle distance between two (lat, lon) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_M * math.asin(min(1.0, math.sqrt(h)))


class Frame:
    """Latitude and longitude to the drawing's pixels: east and north kept
    at one scale at the route's middle latitude, the route centered."""

    def __init__(self, points):
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        self.mid_lat = (min(lats) + max(lats)) / 2
        self.kx = math.cos(math.radians(self.mid_lat))       # a degree of longitude is shorter than one of latitude
        m_per_deg = math.pi * EARTH_M / 180
        min_deg = MIN_SPAN_M / m_per_deg
        span_x = max((max(lons) - min(lons)) * self.kx, min_deg)
        span_y = max(max(lats) - min(lats), min_deg)
        span_x *= 1 + 2 * EDGE
        span_y *= 1 + 2 * EDGE
        self.box_w, self.box_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
        self.px_per_deg = min(self.box_w / span_x, self.box_h / span_y)
        self.cx = (min(lons) + max(lons)) / 2
        self.cy = self.mid_lat
        self.m_per_px = m_per_deg / self.px_per_deg

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        x = LEFT + self.box_w / 2 + (lon - self.cx) * self.kx * self.px_per_deg
        y = TOP + self.box_h / 2 - (lat - self.cy) * self.px_per_deg
        return x, y

    def holds(self, x: float, y: float, margin: float = 0) -> bool:
        return LEFT + margin <= x <= WIDTH - RIGHT - margin and TOP + margin <= y <= HEIGHT - BOTTOM - margin

    def bounds(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) of everything the drawing shows."""
        half_h = self.box_h / 2 / self.px_per_deg
        half_w = self.box_w / 2 / self.px_per_deg / self.kx
        return self.cy - half_h, self.cx - half_w, self.cy + half_h, self.cx + half_w


def thin(pixels: list[tuple[float, float]], step: float = 1.0) -> list[tuple[float, float]]:
    """Drop the points closer than `step` pixels to the last one kept; the
    line looks the same and the file stays small. The ends always stay."""
    if len(pixels) < 3:
        return list(pixels)
    kept = [pixels[0]]
    for p in pixels[1:-1]:
        if abs(p[0] - kept[-1][0]) >= step or abs(p[1] - kept[-1][1]) >= step:
            kept.append(p)
    kept.append(pixels[-1])
    return kept


def km_step(km: float) -> float:
    """The distance between two marks along the way: the smallest round
    step that gives at most MAX_KM_MARKS marks."""
    for step in KM_STEPS:
        if km / step <= MAX_KM_MARKS:
            return step
    return KM_STEPS[-1]


def km_marks(points, km: float) -> list[tuple[float, tuple[float, float]]]:
    """[(km, (lat, lon))] at every round step along the route. The points'
    own length is stretched to `km`, the engine's figure, so the last mark
    agrees with the distance in the text."""
    if len(points) < 2 or km <= 0:
        return []
    lengths = [_meters(a, b) for a, b in zip(points, points[1:])]
    total = sum(lengths)
    if total <= 0:
        return []
    step = km_step(km)
    marks, done, nxt = [], 0.0, step
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        while length > 0 and (done + length) / total * km >= nxt and nxt < km - 1e-9:
            part = (nxt / km * total - done) / length
            marks.append((nxt, (a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part)))
            nxt = round(nxt + step, 3)
        done += length
    return marks


def scale_bar(m_per_px: float, room_px: float = 220) -> tuple[int, float]:
    """(meters, pixels) of the longest round length that fits in `room_px`."""
    best = SCALE_STEPS_M[0]
    for meters in SCALE_STEPS_M:
        if meters / m_per_px <= room_px:
            best = meters
    return best, best / m_per_px


def _distance_words(meters: int) -> str:
    return f"{meters // 1000} km" if meters >= 1000 else f"{meters} m"


def _number(km: float) -> str:
    return f"{km:g} km"


def _short(label: str) -> str:
    """"Burgos" of "Burgos, Castilla y León"; a point given as lat,lon stays whole."""
    return label if maps.COORDS.match(label) else label.split(",")[0]


class Labels:
    """Places the names so that none lies over another: a name that would
    is tried on the other sides of its point and left out if none is free."""

    def __init__(self, frame: Frame):
        self.frame = frame
        self.taken: list[tuple[float, float, float, float]] = []
        self.line: list[tuple[float, float, float, float]] = []

    def reserve(self, x0, y0, x1, y1) -> None:
        self.taken.append((x0, y0, x1, y1))

    def reserve_line(self, pixels, half: float = 5, every: float = 8) -> None:
        """Keep names off the route's own line."""
        for (x0, y0), (x1, y1) in zip(pixels, pixels[1:]):
            steps = max(1, int(math.hypot(x1 - x0, y1 - y0) // every))
            for i in range(steps + 1):
                x, y = x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps
                self.line.append((x - half, y - half, x + half, y + half))

    def clear(self, x: float, y: float, half: float = 4) -> bool:
        """Whether a point's own dot would lie on no name or mark already
        drawn. The route's line does not count: a town the way passes
        through is the one most worth naming."""
        return self._free((x - half, y - half, x + half, y + half), False)

    def _inside(self, box) -> bool:
        return self.frame.holds(box[0], box[1], 2) and self.frame.holds(box[2], box[3], 2)

    def _free(self, box, off_line: bool) -> bool:
        x0, y0, x1, y1 = box
        if not self._inside(box):
            return False
        return all(x1 < a or x0 > c or y1 < b or y0 > d
                   for a, b, c, d in (self.taken + self.line if off_line else self.taken))

    def place(self, x: float, y: float, text: str, size: int, gap: float, off_line: bool = True,
              must: bool = False):
        """(x, y, anchor) for `text` beside the point, or None when every
        side is taken. `off_line` keeps it off the route's line as well.
        With `must` the name is drawn in any case: on the first side that
        only crosses the line, else on the first side inside the frame."""
        w, h = len(text) * size * 0.6, size
        sides = []
        for anchor, tx, ty in (("start", x + gap, y + h * 0.35), ("end", x - gap, y + h * 0.35),
                               ("middle", x, y - gap - 2), ("middle", x, y + gap + h)):
            x0 = tx if anchor == "start" else tx - w if anchor == "end" else tx - w / 2
            sides.append(((x0 - 2, ty - h, x0 + w + 2, ty + h * 0.3), (tx, ty, anchor)))
        tries = [lambda box: self._free(box, off_line)]
        if must:
            tries += [lambda box: self._free(box, False), self._inside, lambda box: True]
        for fits in tries:
            for box, spot in sides:
                if fits(box):
                    self.reserve(*box)
                    return spot
        return None


def _text(x, y, text, size, fill=INK, anchor="start", weight="normal", halo=True) -> str:
    outline = f' stroke="{PAPER}" stroke-width="3" paint-order="stroke" stroke-linejoin="round"' if halo else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}"{outline}>{escape(text)}</text>')


def towns_near(region: dict, points, limit: int = MAX_TOWNS) -> list[dict]:
    """The towns and villages of the region's place list that lie inside
    the drawing, the largest first."""
    south, west, north, east = Frame(points).bounds()
    found = maps._query(region,
                        "SELECT * FROM places WHERE class = 'P' AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
                        "ORDER BY population DESC, name LIMIT ?", (south, north, west, east, limit))
    return [{"name": p["name"], "lat": p["lat"], "lon": p["lon"], "population": p["population"]} for p in found]


def svg(route: dict) -> str:
    """The picture of `route` (what `maps.plan` returns) as SVG text."""
    points = route["points"]
    if len(points) < 2:
        raise ValueError("a route needs two points to be drawn")
    frame = Frame(points)
    labels = Labels(frame)
    line = thin([frame.xy(la, lo) for la, lo in points])
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in line)
    (ax, ay), (bx, by) = line[0], line[-1]
    a_name, b_name = _short(route["from"]), _short(route["to"])

    # no size in pixels: the picture fills whatever window shows it, whole and in proportion
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="100%" '
           f'viewBox="0 0 {WIDTH} {HEIGHT}" font-family="{FONT}">',
           f"<title>{escape(a_name)} - {escape(b_name)}</title>",
           f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{PAPER}"/>',
           f'<rect x="{LEFT}" y="{TOP}" width="{frame.box_w}" height="{frame.box_h}" fill="{GROUND}" '
           f'stroke="{FRAME}"/>',
           _text(LEFT, 34, f"{a_name} - {b_name}", 24, weight="bold", halo=False),
           _text(LEFT, 62, maps.headline(route["mode"]).format(
               origin=route["from"], destination=route["to"], km=f"{route['km']:.1f}",
               time=maps.duration(route["seconds"])), 15, halo=False)]

    # the corners that hold the scale and north are kept free of names
    meters, bar = scale_bar(frame.m_per_px)
    sx, sy = LEFT + 16, HEIGHT - BOTTOM - 16
    labels.reserve(sx - 6, sy - 26, sx + bar + 6, sy + 6)
    nx, ny = WIDTH - RIGHT - 26, TOP + 46
    labels.reserve(nx - 16, TOP + 4, nx + 16, ny + 8)
    for x, y in ((ax, ay), (bx, by)):
        labels.reserve(x - 13, y - 13, x + 13, y + 13)

    out.append(f'<polyline points="{path}" fill="none" stroke="{WAY_EDGE}" stroke-width="8" '
               f'stroke-linejoin="round" stroke-linecap="round"/>')
    out.append(f'<polyline points="{path}" fill="none" stroke="{WAY}" stroke-width="4" '
               f'stroke-linejoin="round" stroke-linecap="round"/>')

    names = []        # drawn after the line and the marks, so they stay readable
    labels.reserve_line(line)
    marks = []
    for km, (la, lo) in km_marks(points, route["km"]):
        x, y = frame.xy(la, lo)
        if math.hypot(x - ax, y - ay) < 16 or math.hypot(x - bx, y - by) < 16:
            continue
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{PAPER}" stroke="{WAY}" stroke-width="2"/>')
        labels.reserve(x - 5, y - 5, x + 5, y + 5)
        marks.append((km, x, y))

    for label, x, y in ((a_name, ax, ay), (b_name, bx, by)):
        tx, ty, anchor = labels.place(x, y, label, 16, 16, must=True)
        names.append(_text(tx, ty, label, 16, anchor=anchor, weight="bold"))

    # the towns before the marks' figures: where both want one spot, the name of a city says more
    ends = {maps.fold(a_name), maps.fold(b_name)}
    for town in route.get("towns", []):
        x, y = frame.xy(town["lat"], town["lon"])
        if not frame.holds(x, y, 6) or maps.fold(town["name"]) in ends:
            continue
        if math.hypot(x - ax, y - ay) < 14 or math.hypot(x - bx, y - by) < 14:
            continue
        if not labels.clear(x, y):
            continue
        spot = labels.place(x, y, town["name"], 13, 7) or labels.place(x, y, town["name"], 13, 7, off_line=False)
        if spot:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{FAINT}"/>')
            labels.reserve(x - 4, y - 4, x + 4, y + 4)
            names.append(_text(spot[0], spot[1], town["name"], 13, fill=FAINT, anchor=spot[2]))

    for km, x, y in marks:
        # beside the line where there is room, else on it
        spot = labels.place(x, y, _number(km), 12, 8) or labels.place(x, y, _number(km), 12, 8, off_line=False)
        if spot:
            names.append(_text(spot[0], spot[1], _number(km), 12, fill=WAY, anchor=spot[2], weight="bold"))

    out += names
    for letter, x, y, color in (("A", ax, ay, START), ("B", bx, by, END)):
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="11" fill="{color}" stroke="{PAPER}" stroke-width="2"/>')
        out.append(_text(x, y + 5, letter, 14, fill=PAPER, anchor="middle", weight="bold", halo=False))

    out.append(f'<path d="M{sx:.1f},{sy - 6:.1f} V{sy:.1f} H{sx + bar:.1f} V{sy - 6:.1f}" fill="none" '
               f'stroke="{INK}" stroke-width="2"/>')
    out.append(_text(sx + bar / 2, sy - 9, _distance_words(meters), 13, anchor="middle"))
    out.append(f'<path d="M{nx},{ny} L{nx - 7},{ny - 4} L{nx},{ny - 26} L{nx + 7},{ny - 4} Z" fill="{INK}"/>')
    out.append(_text(nx, ny - 30, "N", 13, anchor="middle", weight="bold"))

    foot = HEIGHT - BOTTOM + 22
    out.append(_text(LEFT, foot, tr("Calculated from the map of {region}, data of {date}.").format(
        region=route["region"], date=route["map_date"]), 13, fill=FAINT, halo=False))
    out.append(_text(LEFT, foot + 20, route["credit"], 13, fill=FAINT, halo=False))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def save(route: dict, path: str) -> str:
    import os
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg(route))
    return path
