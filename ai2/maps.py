"""Offline routes between places: map regions and the route itself.

A map region is built on this computer by `ai-2 maps build` (ai2/mapbuild.py)
from one of the regions Geofabrik offers, whose list and outlines ship in
ai2/data/maps/geofabrik-regions.json.gz. Installed, a region is a folder:

    manifest.json   sources, dates, hashes
    NOTICE.txt      OpenStreetMap (ODbL 1.0) and GeoNames (CC BY 4.0) credits
    region.poly     the region's outline
    places.sqlite   every GeoNames place of the country, with folded name keys
    tiles.tar       Valhalla's routing data, read in place (mjolnir.tile_extract)

`ai-2 route` turns two names into points through places.sqlite, picks the
installed region whose outline holds both, and asks Valhalla (the ai2-valhalla
package, routing only) for the route with its default options: no judgment of
busy or unsafe roads (Rafael, 2026-12-02: "This is not Google Maps"). The answer
says it is calculated, with the date of the map data, and credits OpenStreetMap.

Nothing here touches the network except `build`.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import gzip
import importlib.resources
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import unicodedata

from .i18n import tr

VALHALLA_PY = "/usr/lib/ai2/valhalla/python"
VALHALLA_PACKAGE = "ai2-valhalla"
MEMBERS = ("manifest.json", "NOTICE.txt", "region.poly", "places.sqlite", "tiles.tar")
MODES = {"foot": "pedestrian", "bike": "bicycle", "car": "auto"}
MODE_WORDS = {"foot": "On foot", "bike": "By bicycle", "car": "By car"}   # in English: GPX names, --json
# Valhalla's own narrative languages for AI-2's four (its locales/ folder).
NARRATIVE = {"en": "en-US", "es": "es-ES", "de": "de-DE", "pl": "pl-PL"}
ASK_MAX = 9


class MapError(Exception):
    """Something the person can act on; the message says what."""


class PlaceUnknown(MapError):
    """A name that no installed map region's place list has, or no region at
    all: the world town list may still say which region to build."""


# ----------------------------------------------------------------- folders

def user_map_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ai2", "maps")


def map_dirs() -> list[str]:
    """Where installed regions are looked for. AI2_MAP_DIR alone when set (a
    test or a scratch run must not see the real ones)."""
    env = os.environ.get("AI2_MAP_DIR")
    if env:
        return [env]
    return [user_map_dir(), "/var/lib/ai2/maps"]


def map_dir() -> str:
    """Where `build` installs: the system folder when writable (root), else the user's."""
    env = os.environ.get("AI2_MAP_DIR")
    if env:
        return env
    if os.access("/var/lib/ai2", os.W_OK) or os.geteuid() == 0:
        return "/var/lib/ai2/maps"
    return user_map_dir()


def routes_dir() -> str:
    """Where `ai-2 route` saves GPX files."""
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ai2", "routes")


def installed() -> list[dict]:
    """Installed regions, first folder first; one per id."""
    out, seen = [], set()
    for d in map_dirs():
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            path = os.path.join(d, name)
            man = os.path.join(path, "manifest.json")
            if name in seen or not os.path.isfile(man):
                continue
            try:
                manifest = json.load(open(man, encoding="utf-8"))
            except (OSError, ValueError):
                continue
            info = {}
            try:
                info = json.load(open(os.path.join(path, "installed.json"), encoding="utf-8"))
            except (OSError, ValueError):
                pass
            seen.add(name)
            out.append({"id": name, "path": path, "manifest": manifest,
                        "built_from": info.get("from"),
                        "bytes": sum(os.path.getsize(os.path.join(path, m)) for m in MEMBERS
                                     if os.path.isfile(os.path.join(path, m)))})
    return out


def valhalla_available() -> bool:
    return os.path.isfile(os.path.join(_valhalla_py(), "valhalla", "__init__.py"))


def _valhalla_py() -> str:
    return os.environ.get("AI2_VALHALLA_PY") or VALHALLA_PY


# ---------------------------------------------------------- install, remove

def _swap_in(work: str, dest: str, region_id: str) -> str:
    """Put a checked region folder in place of the old one, if any."""
    final = os.path.join(dest, region_id)
    old = final + ".old"
    shutil.rmtree(old, ignore_errors=True)
    if os.path.isdir(final):
        os.replace(final, old)
    os.replace(work, final)
    shutil.rmtree(old, ignore_errors=True)
    return final


def remove(region_id: str) -> str:
    match = next((r for r in installed() if r["id"] == region_id), None)
    if match is None:
        raise MapError(tr('No map region "{region}" is installed (ai-2 maps list).').format(region=region_id))
    if not os.access(os.path.dirname(match["path"]), os.W_OK):
        raise MapError(tr("No permission to delete {folder} (try with sudo).").format(folder=match["path"]))
    shutil.rmtree(match["path"])
    return match["path"]


# ------------------------------------------------------------------- build

BUILD_WORK = ".build"            # inside the maps folder, so on the disk the region goes to
# Disk a build needs at its peak, from the Andalucía build on a 2011 laptop
# (2026-12-03: 199 MB extract, 1.1 GB of downloads and work files, 309 MB
# installed): the routing data exists twice while it is packed, beside the
# extract and the tile builder (306 MB unpacked). An estimate, not a rule.
BUILD_PER_EXTRACT_BYTE = 4
BUILD_FIXED = 700 * 1024 * 1024


def geofabrik_region(path: str) -> dict | None:
    """A region from the shipped Geofabrik outlines by its path (europe/spain/madrid)."""
    path = path.strip().strip("/")
    return next((r for r in _geofabrik_regions() if r["path"] == path), None)


def buildable(text: str = "") -> list[dict]:
    """The regions `build` takes, by path; with text, those whose path or
    name holds it (accents and capitals aside)."""
    want = fold(text)
    return sorted((r for r in _geofabrik_regions()
                   if not want or want in fold(r["path"].replace("/", " ").replace("-", " ")) or want in fold(r["name"])),
                  key=lambda r: r["path"])


def _bytes_under(folder: str) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        total += sum(os.path.getsize(os.path.join(root, f)) for f in files)
    return total


def build_target(path: str, country: str | None = None) -> tuple[dict, str]:
    """The Geofabrik region a build of path makes and the country whose place
    names go with it, or a MapError that says what to give instead."""
    region = geofabrik_region(path)
    if region is None:
        raise MapError(tr('"{path}" is not one of the regions AI-2 can build. Give a path as '
                          "ai-2 route names it, for example europe/spain/madrid.").format(path=path))
    country = (country or region["country"] or "").upper()
    if not country:
        raise MapError(tr("{name} ({path}) lies in more than one country. Add the two letters of the "
                          "country whose place names go with it, for example --country FR").format(
                              name=region["name"], path=region["path"]))
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise MapError(tr('"{country}" is not a two-letter country code, such as ES.').format(country=country))
    return region, country


def build(path: str, country: str | None = None, name: str | None = None, dest: str | None = None,
          say=print, min_free_mib: int = 700) -> str:
    """Build one of Geofabrik's regions on this computer and install it.
    The work files sit in the maps folder
    under .build/<id> and are removed when the region is installed; after a
    failure they stay, so the same command goes on from the downloads."""
    import urllib.error

    from . import mapbuild
    region, country = build_target(path, country)
    region_id = region["path"].rsplit("/", 1)[-1]
    dest = dest or map_dir()
    # europe/georgia and north-america/us/georgia would share a folder
    try:
        with open(os.path.join(dest, region_id, "installed.json"), encoding="utf-8") as f:
            other = json.load(f).get("from")
    except (OSError, ValueError):
        other = None
    if other and other != region["path"]:
        raise MapError(tr('The region "{id}" on this computer was built from {other}. Remove it first '
                          "(ai-2 maps remove {id}) to build {path}.").format(id=region_id, other=other,
                                                                             path=region["path"]))
    work = os.path.join(dest, BUILD_WORK, region_id)
    os.makedirs(work, exist_ok=True)
    try:
        with mapbuild.open_url(mapbuild.geofabrik_urls(region["path"])["extract"], timeout=60) as r:
            extract = int(r.headers.get("Content-Length") or 0)
    except (urllib.error.URLError, OSError) as exc:
        raise MapError(tr("Geofabrik could not be reached ({why}). Building a map region needs the "
                          "internet for its downloads.").format(why=exc)) from None
    st = os.statvfs(dest)
    free = st.f_bavail * st.f_frsize
    need = BUILD_PER_EXTRACT_BYTE * extract + BUILD_FIXED - _bytes_under(work)
    if free < need:
        raise MapError(tr("Not enough disk space in {folder}: {free} MB free, about {need} MB needed while "
                          "the map is built.").format(folder=dest, free=free // 2**20, need=need // 2**20))
    say(tr("OpenStreetMap data of {name}: {size} MB to download").format(name=region["name"],
                                                                          size=extract // 2**20))
    try:
        built = mapbuild.build_stage(region["path"], country, name or region["name"],
                                     pathlib.Path(work), min_free_mib, say)
    except (mapbuild.BuildError, urllib.error.URLError, subprocess.CalledProcessError, OSError,
            ValueError) as exc:
        raise MapError(tr("The build stopped: {why}\nWhat it downloaded stays in {folder}; the same "
                          "command goes on from there.").format(why=exc, folder=work)) from None
    new = os.path.join(dest, region_id + ".new")
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    for member in MEMBERS:
        os.replace(os.path.join(built["stage"], member), os.path.join(new, member))
    os.makedirs(os.path.join(new, "no-tiles"))   # Valhalla's config wants a tile folder
    with open(os.path.join(new, "installed.json"), "w", encoding="utf-8") as f:
        json.dump({"built": datetime.date.today().isoformat(), "from": region["path"]}, f, indent=1)
    final = _swap_in(new, dest, region_id)
    shutil.rmtree(work, ignore_errors=True)
    with contextlib.suppress(OSError):
        os.rmdir(os.path.join(dest, BUILD_WORK))
    return final


# ------------------------------------------------------------- outlines

def read_poly(text: str) -> list[list[tuple[float, float]]]:
    """Osmosis .poly to rings of (lon, lat); holes included, which the
    crossing count in inside() handles. Same reader as the build tool."""
    lines = [line.strip() for line in text.splitlines()]
    rings, ring = [], None
    for line in lines[1:]:
        if ring is None:
            if line == "END":
                break
            if line:
                ring = []
        elif line == "END":
            rings.append(ring)
            ring = None
        elif line:
            lon, lat = line.split()[:2]
            ring.append((float(lon), float(lat)))
    return rings


def inside(lat: float, lon: float, rings) -> bool:
    hit = False
    for ring in rings:
        n = len(ring)
        for k in range(n):
            x1, y1 = ring[k]
            x2, y2 = ring[(k + 1) % n]
            if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
                hit = not hit
    return hit


def region_rings(region: dict) -> list:
    if "_rings" not in region:
        with open(os.path.join(region["path"], "region.poly"), encoding="utf-8") as f:
            region["_rings"] = read_poly(f.read())
    return region["_rings"]


@functools.cache
def _geofabrik_regions() -> list[dict]:
    raw = importlib.resources.files("ai2").joinpath("data/maps/geofabrik-regions.json.gz").read_bytes()
    regions = json.loads(gzip.decompress(raw))["regions"]
    for r in regions:
        xs = [x for ring in r["rings"] for x, _ in ring]
        ys = [y for ring in r["rings"] for _, y in ring]
        r["box"] = (min(xs), max(xs), min(ys), max(ys))
        r["area"] = sum(abs(sum(ring[k - 1][0] * ring[k][1] - ring[k][0] * ring[k - 1][1]
                                for k in range(len(ring)))) / 2 for ring in r["rings"])
    return regions


def geofabrik_region_for(lat: float, lon: float) -> dict | None:
    """The smallest region Geofabrik offers as a download that holds the
    point, from the outlines shipped in ai2/data/maps/ (tools/geofabrik-regions.py),
    or None out at sea. Its "path" is what `ai-2 maps build` takes."""
    hits = [r for r in _geofabrik_regions()
            if r["box"][0] <= lon <= r["box"][1] and r["box"][2] <= lat <= r["box"][3]
            and inside(lat, lon, r["rings"])]
    return min(hits, key=lambda r: r["area"]) if hits else None


# ---------------------------------------------------------------- places

def fold(name: str) -> str:
    """The search key of a name ("fold1" in the manifest; the build tool
    writes the keys with the same function): accents dropped, case folded,
    every run of non-letters one space."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.split(r"[^\w]+|_", s)).strip()


COORDS = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


class Place(dict):
    """id, name, lat, lon, class, code, population, area (admin names)."""

    def label(self) -> str:
        bits = [self["name"]]
        if self.get("area"):
            bits.append(self["area"])
        return ", ".join(bits)


def kind(cls: str) -> str:
    """What a GeoNames feature class is, in words."""
    return {"P": tr("town or village"), "A": tr("administrative area"), "S": tr("building or spot"),
            "H": tr("water"), "T": tr("mountain or hill"), "L": tr("area"), "R": tr("road"),
            "V": tr("woodland")}.get(cls, tr("place"))


def _admin_names(db, row) -> str:
    """'Burgos, Castilla y León' from the country file's own ADM2 and ADM1 rows."""
    found = []
    if row["admin2"]:
        r = db.execute("SELECT name FROM places WHERE code = 'ADM2' AND country = ? AND admin1 = ? "
                       "AND admin2 = ? LIMIT 1", (row["country"], row["admin1"], row["admin2"])).fetchone()
        found.append(r and r[0])
    if row["admin1"]:
        r = db.execute("SELECT name FROM places WHERE code = 'ADM1' AND country = ? AND admin1 = ? "
                       "LIMIT 1", (row["country"], row["admin1"])).fetchone()
        found.append(r and r[0])
    # "Burgos" in the province of Burgos reads "Burgos, Castilla y León", not "Burgos, Burgos, ..."
    names, seen = [], {fold(row["name"])}
    for n in found:
        if not n:
            continue
        n = n.removeprefix("Provincia de ").removeprefix("Comunidad de ")
        if fold(n) not in seen:
            seen.add(fold(n))
            names.append(n)
    return ", ".join(names)


def _query(region: dict, sql: str, args: tuple) -> list[Place]:
    db = sqlite3.connect(f"file:{os.path.join(region['path'], 'places.sqlite')}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        out = []
        for row in db.execute(sql, args).fetchall():
            out.append(Place(id=row["id"], name=row["name"], lat=row["lat"], lon=row["lon"],
                             cls=row["class"], code=row["code"], population=row["population"] or 0,
                             area=_admin_names(db, row)))
        return out
    finally:
        db.close()


def find_places(text: str, regions: list[dict]) -> tuple[list[Place], bool]:
    """Places named `text` in the installed regions' place lists, best first,
    and whether the match was exact. "Name, Area" narrows by province or
    region (all the parts after the first comma). Without an exact match,
    names that start with the text."""
    # The first comma: "Treviño, Burgos, Castilla y León", as the answers
    # write a place, is Treviño in Burgos, Castilla y León.
    name, _, area = text.partition(",")
    key, area_key = fold(name), fold(area)
    found: dict[int, Place] = {}
    exact = True
    for sql, args in (("SELECT p.* FROM names n JOIN places p USING(id) WHERE n.key = ?", (key,)),
                      ("SELECT p.* FROM names n JOIN places p USING(id) WHERE n.key >= ? AND n.key < ? "
                       "LIMIT 200", (key, key + "\U0010ffff"))):
        for region in regions:
            for p in _query(region, sql, args):
                found.setdefault(p["id"], p)
        if found or not key:
            break
        exact = False
    places = list(found.values())
    if area_key:
        places = [p for p in places if area_key in fold(p.get("area", ""))]
    places.sort(key=lambda p: (p["cls"] != "P", -p["population"], p["name"]))
    return places, exact


DOMINANT_FACTOR = 10
DOMINANT_MIN_PEOPLE = 1000


def pick(places: list[Place], exact: bool) -> Place | None:
    """The one place meant, when there is little doubt: an exact name with a
    single town or village behind it (a town and its own municipality share
    a name), a single match of any kind, or a town at least ten times the
    size of the next town of that name and of at least 1,000 people (León the
    city, not the hamlets called León). In that last case the place carries
    `others`, so the answer can say how to ask for one of them."""
    if not exact:
        return None
    towns = [p for p in places if p["cls"] == "P"]
    if len(towns) == 1:
        return towns[0]
    if not towns and len(places) == 1:
        return places[0]
    if (len(towns) > 1 and towns[0]["population"] >= DOMINANT_MIN_PEOPLE
            and towns[0]["population"] >= DOMINANT_FACTOR * towns[1]["population"]):
        chosen = Place(towns[0])
        chosen["others"] = [p.label() for p in towns[1:4]]
        return chosen
    return None


def resolve(text: str, regions: list[dict], ask=None) -> Place:
    """A place from what was typed: "lat,lon", or a name. When a name is not
    clear, `ask(text, choices)` returns the chosen Place or None; without it
    the choices go into the error so the person can be more exact."""
    m = COORDS.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return Place(id=None, name=f"{lat:.5f}, {lon:.5f}", lat=lat, lon=lon, cls="", code="",
                         population=0, area="")
    if not regions:
        raise PlaceUnknown(tr("No map region is installed, so places cannot be looked up by name "
                          "(ai-2 maps available shows the regions that can be built)."))
    places, exact = find_places(text, regions)
    if not places or town_elsewhere(text, places, exact, regions):
        raise PlaceUnknown(tr('No place called "{name}" in the place lists of the installed map regions.').format(
            name=text))
    chosen = pick(places, exact)
    if chosen:
        return chosen
    choices = places[:ASK_MAX]
    if ask:
        chosen = ask(text, choices)
        if chosen:
            return chosen
        raise MapError(tr("No place chosen."))
    lines = [(tr('"{name}" could be more than one place. Name it the way it appears here (the part after '
                 "the comma is enough to tell them apart):") if exact else
              tr('"{name}" could be one of these. Name it the way it appears here (the part after the comma '
                 "is enough to tell them apart):")).format(name=text)]
    lines += [f"  \"{p.label()}\"  ({kind(p['cls'])})" for p in choices]
    raise MapError("\n".join(lines))


# ------------------------------------------------------------- world towns
# The towns of the world with at least 1,000 people (GeoNames cities1000,
# written by tools/world-places.py), for naming the region to build when no
# installed region knows a place. Read in place, never loaded whole.

WORLD_PLACES = "data/maps/world-places.sqlite"
WORLD_CHOICES = 50


@contextlib.contextmanager
def _world_db():
    path = importlib.resources.files("ai2").joinpath(WORLD_PLACES)
    db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        yield db
    finally:
        db.close()


def world_known(keys) -> set[str]:
    """Which of these folded names are towns of the world list."""
    keys = sorted({k for k in keys if k})
    if not keys:
        return set()
    with _world_db() as db:
        marks = ",".join("?" * len(keys))
        return {k for (k,) in db.execute(f"SELECT DISTINCT key FROM names WHERE key IN ({marks})", keys)}


def world_places(text: str) -> list[dict]:
    """Towns of the world list named `text` (before any comma), largest first."""
    key = fold(text.partition(",")[0])
    if not key:
        return []
    with _world_db() as db:
        rows = db.execute("SELECT p.name, p.lat, p.lon, p.population FROM names n JOIN places p USING(id) "
                          "WHERE n.key = ? ORDER BY p.population DESC, p.id LIMIT ?", (key, WORLD_CHOICES))
        return [{"name": n, "lat": lat, "lon": lon, "population": pop} for n, lat, lon, pop in rows]


def _large_enough(places: list[dict]) -> list[dict]:
    """The towns of one name worth taking: at least a tenth of the largest
    (DOMINANT_FACTOR), so "Paris" is never a hamlet in Arkansas just because
    a "London" lies next to it."""
    if not places:
        return []
    top = places[0]["population"]
    return [p for p in places if p["population"] * DOMINANT_FACTOR >= top]


def town_elsewhere(text: str, places: list[Place], exact: bool, regions: list[dict]) -> bool:
    """Whether `text` means a town outside the installed regions, although
    their place lists know the name: none of the places found is a town, the
    world list has a town of that name, and no such town lies inside an
    installed region. "Paris" with Spain's regions installed is the French
    capital, not a building called Paris in Madrid. A name narrowed by area
    ("Paris, Madrid", as an answer writes it) keeps the installed place."""
    if not exact or "," in text or any(p["cls"] == "P" for p in places):
        return False
    towns = _large_enough(world_places(text))
    if not towns:
        return False
    rings = [region_rings(r) for r in regions]
    return not any(inside(t["lat"], t["lon"], ring) for t in towns for ring in rings)


def region_name(region: dict) -> str:
    """Geofabrik's name of a region, without the second line some carry
    ("Województwo małopolskie<br />(Lesser Poland Voivodeship)")."""
    return re.split(r"<br\s*/?>", region["name"])[0].strip()


def _km(a: dict, b: dict) -> float:
    """Distance, near enough to tell which of two same-named towns is meant."""
    import math
    x = math.radians(b["lon"] - a["lon"]) * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    y = math.radians(b["lat"] - a["lat"])
    return 6371 * math.hypot(x, y)


def two_regions(origin: str, destination: str, first: tuple[str, bool], second: tuple[str, bool]) -> str:
    """What is said when the two ends lie in different regions; `first` and
    `second` are (the region's name, whether its map is on this computer).
    It says that no map to build would help, because the next thing a
    person tries is building the missing one, and which of the two maps
    the computer has."""
    said = tr("{origin} and {destination} lie in different map regions ({first}, {second}). AI-2 works out "
              "a route only inside one region, so it cannot work out this one, and building another map "
              "does not change that.").format(origin=origin, destination=destination,
                                               first=first[0], second=second[0])
    held = [name for name, here in (first, second) if here]
    if len(held) == 2:
        return said + " " + tr("This computer has both maps.")
    if held:
        return said + " " + tr("Of the two, this computer has the map of {region}.").format(region=held[0])
    return said + " " + tr("This computer has neither of the two maps.")


def world_hint(origin: str, destination: str, found: dict, regions: list[dict]) -> str | None:
    """The region to build, from the world town list, for the ends of a route
    that no installed region knows; `found` holds the ends that were found
    ("origin", "destination": Place). When a name fits towns in several
    countries, the pair of towns nearest each other is taken ("from Toledo to
    Madrid" is Toledo in Spain, not in Ohio). None when the list does not
    help, so the caller keeps its own message."""
    ends = {"origin": origin, "destination": destination}
    choices = {side: [found[side]] if side in found else _large_enough(world_places(text))
               for side, text in ends.items()}
    if not any(choices[side] for side in ends if side not in found):
        return None
    if choices["origin"] and choices["destination"]:
        pair = min(((a, b) for a in choices["origin"] for b in choices["destination"]),
                   key=lambda ab: (round(_km(*ab)), -ab[0].get("population", 0) - ab[1].get("population", 0)))
        chosen = dict(zip(("origin", "destination"), pair))
    else:
        chosen = {side: c[0] for side, c in choices.items() if c}
    where = {side: geofabrik_region_for(p["lat"], p["lon"]) for side, p in chosen.items()}
    if any(r is None for r in where.values()):
        return None

    def label(side):
        name, area = chosen[side]["name"], region_name(where[side])
        return name if fold(name) == fold(area) else f"{name}, {area}"

    have = {r["id"] for r in regions} | {r.get("built_from") for r in regions}

    def here(region):
        return region["path"] in have or region["path"].rsplit("/", 1)[-1] in have

    if len(where) == 2 and where["origin"]["path"] != where["destination"]["path"]:
        return two_regions(label("origin"), label("destination"),
                           *((region_name(where[side]), here(where[side])) for side in ("origin", "destination")))
    region = next(iter(where.values()))
    if here(region):
        return None
    unknown = [side for side in ("origin", "destination") if side in chosen and side not in found]
    if len(unknown) == 2:
        return tr("{origin} and {destination} are outside every map region on this computer. Their region can "
                  "be built on this computer: ai-2 maps build {path}").format(
                      origin=label("origin"), destination=label("destination"), path=region["path"])
    return tr("{place} is outside every map region AI-2 has. Its region can be built "
              "on this computer: ai-2 maps build {path}").format(place=label(unknown[0]), path=region["path"])


# ----------------------------------------------------------------- routing

def region_for(a: Place, b: Place, regions: list[dict]) -> dict:
    """The installed region whose outline holds both points, or a MapError
    that names the region to build."""
    def holding(p):
        return [r for r in regions if inside(p["lat"], p["lon"], region_rings(r))]
    ra, rb = holding(a), holding(b)
    both = [r for r in ra if r in rb]
    if both:
        return both[0]
    for p, rs in ((a, ra), (b, rb)):
        if not rs:
            build = geofabrik_region_for(p["lat"], p["lon"])
            if build:
                raise MapError(tr("{place} is outside every map region AI-2 has. Its region can be built "
                                  "on this computer: ai-2 maps build {path}").format(
                                      place=p.label(), path=build["path"]))
            raise MapError(tr("{place} is outside every map region AI-2 has. There is no region for it "
                              "yet.").format(place=p.label()))
    raise MapError(two_regions(a.label(), b.label(), (ra[0]["manifest"]["name"], True),
                               (rb[0]["manifest"]["name"], True)))


def narrative_language() -> str:
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            return NARRATIVE.get(value.split("_")[0].split(".")[0].lower(), "en-US")
    return "en-US"


def valhalla_route(region: dict, a: Place, b: Place, mode: str, language: str) -> dict:
    if not valhalla_available():
        raise MapError(tr("The routing engine is not installed: ai-2 install {package}").format(
            package=VALHALLA_PACKAGE))
    if _valhalla_py() not in sys.path:
        sys.path.insert(0, _valhalla_py())
    from valhalla import Actor, get_config
    config = get_config(tile_extract=os.path.join(region["path"], "tiles.tar"),
                        tile_dir=os.path.join(region["path"], "no-tiles"))
    request = {"locations": [{"lat": a["lat"], "lon": a["lon"]}, {"lat": b["lat"], "lon": b["lon"]}],
               "costing": MODES[mode], "directions_options": {"language": language, "units": "km"}}
    try:
        answer = Actor(config).route(request)
    except Exception as exc:   # Valhalla raises RuntimeError with its own JSON message
        text = str(exc)
        try:
            text = json.loads(text).get("error", text)
        except ValueError:
            pass
        hint = ""
        if "no path" in text.lower():
            # Seen with Treviño, Burgos: an enclave whose every road leaves the region's map.
            hint = " " + tr("The map holds only {region}; a way that has to leave it cannot be found.").format(
                region=region["manifest"].get("name", region["id"]))
        why = text.strip().rstrip(".") + "."     # Valhalla's own sentence has no full stop
        raise MapError(no_route(mode).format(origin=a.label(), destination=b.label(), why=why) + hint) from None
    return json.loads(answer) if isinstance(answer, str) else answer


def headline(mode: str) -> str:
    return {"foot": tr("On foot from {origin} to {destination}: {km} km, about {time}."),
            "bike": tr("By bicycle from {origin} to {destination}: {km} km, about {time}."),
            "car": tr("By car from {origin} to {destination}: {km} km, about {time}.")}[mode]


def no_route(mode: str) -> str:
    return {"foot": tr("No route found on foot from {origin} to {destination}: {why}"),
            "bike": tr("No route found by bicycle from {origin} to {destination}: {why}"),
            "car": tr("No route found by car from {origin} to {destination}: {why}")}[mode]


def decode_shape(encoded: str, precision: int = 6) -> list[tuple[float, float]]:
    """Valhalla's encoded polyline (six decimals) to (lat, lon) points."""
    points, index, lat, lon = [], 0, 0, 0
    factor = 10 ** precision
    while index < len(encoded):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        points.append((lat / factor, lon / factor))
    return points


def gpx(points, name: str, desc: str) -> str:
    from xml.sax.saxutils import escape
    trkpts = "\n".join(f'      <trkpt lat="{la:.6f}" lon="{lo:.6f}"/>' for la, lo in points)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx version="1.1" creator="AI-2" xmlns="http://www.topografix.com/GPX/1/1">\n'
            f"  <metadata><name>{escape(name)}</name><desc>{escape(desc)}</desc></metadata>\n"
            f"  <trk><name>{escape(name)}</name><trkseg>\n{trkpts}\n  </trkseg></trk>\n</gpx>\n")


def duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    return f"{minutes // 60} h {minutes % 60} min"


def plan(origin: str, destination: str, mode: str = "foot", ask=None,
         language: str | None = None) -> dict:
    """Everything `ai-2 route` prints, as data (also what Chat will use)."""
    regions = installed()
    found = {}
    try:
        found["origin"] = resolve(origin, regions, ask)
        found["destination"] = resolve(destination, regions, ask)
    except PlaceUnknown as unknown:
        if "origin" in found:
            hint = world_hint(origin, destination, found, regions)
        else:
            # the destination was not looked up yet; without asking, so a
            # name that fits several places does not stop the hint
            try:
                found["destination"] = resolve(destination, regions)
            except MapError:
                pass
            hint = world_hint(origin, destination, found, regions)
        raise MapError(hint) if hint else unknown
    a, b = found["origin"], found["destination"]
    region = region_for(a, b, regions)
    answer = valhalla_route(region, a, b, mode, language or narrative_language())
    leg = answer["trip"]["legs"][0]
    summary = answer["trip"]["summary"]
    man = region["manifest"]
    notes = [tr('"{typed}" taken as {place}; for another, name it like "{other}"').format(
                 typed=typed, place=p.label(), other=p["others"][0])
             for typed, p in ((origin, a), (destination, b)) if p.get("others")]
    return {
        "notes": notes,
        "from": a.label(), "to": b.label(), "mode": mode,
        "km": round(summary["length"], 2), "seconds": round(summary["time"]),
        "turns": [{"instruction": m["instruction"], "km": round(m.get("length", 0), 2)}
                  for m in leg["maneuvers"]],
        "points": (points := decode_shape(leg["shape"])),
        "towns": _towns(region, points),
        "region": man["name"], "map_date": man["osm_data_current_to"][:10],
        "credit": tr("Map data (c) OpenStreetMap contributors, ODbL 1.0. Place names: GeoNames, CC BY 4.0."),
    }


def _towns(region: dict, points) -> list[dict]:
    """The towns the picture of the route names; none when the place list
    cannot be read, because a route without them is still a route."""
    from . import routepicture
    try:
        return routepicture.towns_near(region, points)
    except (sqlite3.Error, OSError, ValueError):
        return []


def route_file(route: dict, ending: str) -> str:
    """Where a route's file goes when no place was given: the routes folder,
    named by the minute, the two places and the way of travel."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    slug = "-".join(fold(route[k].split(",")[0]).replace(" ", "-")[:30] for k in ("from", "to"))
    return os.path.join(routes_dir(), f"{stamp}-{slug}-{route['mode']}.{ending}")


def save_gpx(route: dict, path: str | None = None) -> str:
    if path is None:
        path = route_file(route, "gpx")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    name = f"{route['from']} - {route['to']} ({MODE_WORDS[route['mode']].lower()})"
    desc = (f"Calculated by AI-2 offline, {route['km']} km, map data of {route['map_date']}. "
            + route["credit"])
    with open(path, "w", encoding="utf-8") as f:
        f.write(gpx(route["points"], name, desc))
    return path


def render(route: dict) -> str:
    lines = [headline(route["mode"]).format(origin=route["from"], destination=route["to"],
                                            km=f"{route['km']:.1f}", time=duration(route["seconds"]))]
    lines += [f"({n})" for n in route.get("notes", [])] + [""]
    width = len(str(len(route["turns"])))
    for i, t in enumerate(route["turns"], 1):
        dist = f"  ({t['km']:.1f} km)" if t["km"] >= 0.05 else ""
        lines.append(f"{i:>{width}}. {t['instruction']}{dist}")
    lines += ["", tr("Calculated from the map of {region}, data of {date}.").format(
        region=route["region"], date=route["map_date"]),
              route["credit"]]
    return "\n".join(lines)
