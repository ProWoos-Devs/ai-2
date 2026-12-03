#!/usr/bin/env python3
"""Builds the map data of one region for offline routing (000/Maps plan, step 3).

    python3 -I tools/build-map-region.py europe/spain/castilla-y-leon ES

The first argument is the region's path on Geofabrik's download server, the
second the two-letter country whose GeoNames place list goes with it. The
result is one file, out/map-<region>-<YYYYMMDD>.tar.zst (the date is the one
the OpenStreetMap data was current to), and its .sha256 beside it. Inside,
uncompressed so a machine can unpack it once and use it in place:

    manifest.json   what it is and where each part came from
    tiles.tar       Valhalla's routing data, read by Valhalla as it is
                    (mjolnir.tile_extract), never unpacked
    places.sqlite   the country's GeoNames places, for turning names into points;
                    regions and provinces carry their name in the country's
                    main language (Andalucía, not GeoNames' "Andalusia")
    region.poly     Geofabrik's outline of the region
    NOTICE.txt      the credits and licenses

Valhalla's tile builder comes from the pyvalhalla wheel of the same version as
the ai2-valhalla package (the package itself routes only and has no builder).
The build is stopped, by its PID, when the machine's available memory falls
under --min-free-mib, so it can run on a machine that has other work to do.
Standard library only; Python 3.14 or later (compression.zstd).

Nothing is published. The file goes up as a release asset by hand.
"""
import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import resource
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

VALHALLA = "3.9.3"
WHEEL = "pyvalhalla-3.9.3-cp312-abi3-manylinux_2_28_x86_64.whl"
WHEEL_URL = ("https://files.pythonhosted.org/packages/33/04/"
             "1ac26dad7a2933684b03a7569ad519777eeb1742c1942eba76144504d5a8/" + WHEEL)
WHEEL_SHA256 = "3b9aea5b8035ca5a5cb3073f8ca36a85402ec6cc6b629e47f3f1e7bc5a4d7873"
GEOFABRIK = "https://download.geofabrik.de/"
GEONAMES = "https://download.geonames.org/export/dump/"
FORMAT = 1
# The one fixed time stamped on every member of both tar files, so the bytes
# depend on the contents only.
EPOCH = 1764633600  # 2025-12-02 00:00 UTC, an arbitrary constant
UA = {"User-Agent": "ai2-map-build"}


# ---------------------------------------------------------------- pure helpers

def fold(name: str) -> str:
    """The search key of a place name: accents dropped, case folded, every run
    of non-letters made one space. "Vivar del Cid", "VIVAR DEL CID" and
    "vivar-del-cid" give the same key. Version "fold1" in the manifest; the
    reader must fold a question the same way."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.split(r"[^\w]+|_", s)).strip()


def read_poly(text: str) -> list[list[tuple[float, float]]]:
    """Osmosis .poly: a name line, then sections of "lon lat" lines each ended
    by END, the whole ended by END. A section whose name starts with "!" is a
    hole. Returns the outer rings and the holes in one list, each ring a list
    of (lon, lat); point_in_poly counts crossings over all of them, which
    gives the right answer for holes too."""
    lines = [l.strip() for l in text.splitlines()]
    rings, ring, i = [], None, 1
    while i < len(lines):
        l = lines[i]
        if ring is None:
            if l == "END":
                break
            if l:
                ring = []
        elif l == "END":
            rings.append(ring)
            ring = None
        elif l:
            lon, lat = l.split()[:2]
            ring.append((float(lon), float(lat)))
        i += 1
    if not rings:
        raise ValueError("no ring in the .poly file")
    return rings


def point_in_poly(lon: float, lat: float, rings) -> bool:
    inside = False
    for ring in rings:
        n = len(ring)
        for k in range(n):
            x1, y1 = ring[k]
            x2, y2 = ring[(k + 1) % n]
            if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return v, i


def _fields(b: bytes):
    """Yields (field number, value) of a protobuf message: an int for varints,
    bytes for length-delimited fields. Enough for the PBF header."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"protobuf wire type {wt}")
        yield num, v


def pbf_timestamp(path) -> int | None:
    """The osmosis_replication_timestamp of an .osm.pbf (seconds, UTC): the
    moment the data was current to, which Geofabrik writes into its extracts.
    Read from the first block, the OSMHeader; None when it is not there."""
    with open(path, "rb") as f:
        n = int.from_bytes(f.read(4), "big")
        header = dict(_fields(f.read(n)))
        if header.get(1) != b"OSMHeader":
            raise ValueError("the first block of the .pbf is not OSMHeader")
        blob = dict(_fields(f.read(header[3])))
    data = blob[1] if 1 in blob else zlib.decompress(blob[3])
    for num, v in _fields(data):
        if num == 32:
            return v
    return None


GEONAMES_COLUMNS = ("id", "name", "asciiname", "alternatenames", "lat", "lon", "class",
                    "code", "country", "cc2", "admin1", "admin2", "admin3", "admin4",
                    "population", "elevation", "dem", "timezone", "modified")


def main_language(country_info: str, country: str) -> str:
    """The first language GeoNames' countryInfo.txt gives for a country, as
    a plain code: "es-ES,ca,gl,eu,oc" for ES gives "es"."""
    for line in country_info.splitlines():
        f = line.split("\t")
        if not line.startswith("#") and len(f) > 15 and f[0] == country and f[15]:
            return f[15].split(",")[0].split("-")[0]
    raise ValueError(f"countryInfo.txt has no language for {country}")


def admin_names(alt_lines, language: str) -> dict[int, str]:
    """{geonameid: name} from GeoNames' alternate names of a country (columns
    alternateNameId, geonameid, isolanguage, name, isPreferredName,
    isShortName, isColloquial, isHistoric, from, to): the name in `language`
    marked short and preferred, else short, else preferred; the shorter when
    two tie. Colloquial and historic names never count. Used for regions and
    provinces only: for towns those marks pick wrong names too often
    ("Aljarafe" for Mairena del Aljarafe, "El Escorial" for San Lorenzo de
    El Escorial)."""
    best: dict[int, tuple] = {}
    for line in alt_lines:
        f = line.rstrip("\n").split("\t")
        if len(f) < 8 or f[2] != language or f[6] == "1" or f[7] == "1" or not f[3]:
            continue
        preferred, short = f[4] == "1", f[5] == "1"
        if not (preferred or short):
            continue
        rank = (0 if preferred and short else 1 if short else 2, len(f[3]), f[3])
        gid = int(f[1])
        if gid not in best or rank < best[gid]:
            best[gid] = rank
    return {gid: r[2] for gid, r in best.items()}


ADMIN_CODES = {"ADM1", "ADM2"}


def build_places(txt_lines, db_path, rings=None, local_names=None) -> dict:
    """GeoNames country file (tab separated, columns in GEONAMES_COLUMNS) to
    SQLite. places keeps one row per place; names has one row per distinct
    folded name or alternate name of it. in_region is 1 when the place lies
    inside the region outline. Every feature class is kept (towns, but also
    mountains, rivers, churches, stations), because any of them can be one
    end of a route. A region or province found in `local_names` ({geonameid:
    name}, from admin_names) is stored under that name; GeoNames' own name
    stays a search key."""
    if os.path.exists(db_path):
        os.remove(db_path)
    db = sqlite3.connect(db_path)
    db.executescript("""
        CREATE TABLE places(id INTEGER PRIMARY KEY, name TEXT NOT NULL, lat REAL NOT NULL,
            lon REAL NOT NULL, class TEXT, code TEXT, country TEXT, admin1 TEXT, admin2 TEXT,
            population INTEGER, elevation INTEGER, in_region INTEGER NOT NULL);
        CREATE TABLE names(key TEXT NOT NULL, id INTEGER NOT NULL, PRIMARY KEY(key, id))
            WITHOUT ROWID;
    """)
    places = names = inside = 0
    for line in txt_lines:
        f = line.rstrip("\n").split("\t")
        if len(f) != len(GEONAMES_COLUMNS):
            continue
        r = dict(zip(GEONAMES_COLUMNS, f))
        lat, lon = float(r["lat"]), float(r["lon"])
        within = 1 if rings is None or point_in_poly(lon, lat, rings) else 0
        name = r["name"]
        if r["code"] in ADMIN_CODES and local_names:
            name = local_names.get(int(r["id"]), name)
        db.execute("INSERT INTO places VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (int(r["id"]), name, lat, lon, r["class"], r["code"], r["country"],
                    r["admin1"], r["admin2"], int(r["population"] or 0),
                    int(r["elevation"]) if r["elevation"] else None, within))
        keys = {fold(x) for x in [name, r["name"], r["asciiname"], *r["alternatenames"].split(",")]}
        keys.discard("")
        db.executemany("INSERT INTO names VALUES (?,?)", [(k, int(r["id"])) for k in sorted(keys)])
        places += 1
        names += len(keys)
        inside += within
    db.commit()
    db.execute("VACUUM")
    db.close()
    return {"places": places, "names": names, "places_in_region": inside}


def deterministic_tar(dest, members: list[tuple[str, pathlib.Path]]) -> None:
    """A plain tar with fixed owner, mode and time, members in the given order."""
    with tarfile.open(dest, "w", format=tarfile.GNU_FORMAT) as tar:
        for arcname, path in members:
            ti = tar.gettarinfo(str(path), arcname)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            ti.mtime = EPOCH
            ti.mode = 0o755 if ti.isdir() else 0o644
            if ti.isdir():
                tar.addfile(ti)
            else:
                with open(path, "rb") as fh:
                    tar.addfile(ti, fh)


def tile_members(tiles: pathlib.Path):
    """Every file under the tile folder, sorted, with paths relative to it, the
    layout Valhalla expects inside tile_extract (e.g. 2/000/807/430.gph)."""
    return [(str(p.relative_to(tiles)), p) for p in sorted(tiles.rglob("*")) if p.is_file()]


# ----------------------------------------------------------------- the build

def say(msg):
    print(f"[map] {msg}", flush=True)


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class SameHostHttps(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to the host asked, and always over https.
    Geofabrik answers an https request for region-latest.osm.pbf with a
    redirect to plain http (to the dated file, 2026-12-03); that is taken
    as https on the same host. Any other host is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new.hostname != old.hostname or new.scheme not in ("http", "https"):
            raise urllib.error.URLError(f"{req.full_url} redirects to {newurl}; refused, "
                                        "only the same host over https is followed")
        newurl = urllib.parse.urlunsplit(("https", new.netloc, new.path, new.query, new.fragment))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(SameHostHttps())


def open_url(url, timeout=120):
    if not url.startswith("https://"):
        raise urllib.error.URLError(f"{url}: only https is fetched")
    return OPENER.open(urllib.request.Request(url, headers=UA), timeout=timeout)


def fetch(url, dest) -> dict:
    """Downloads url to dest (kept when already there) and returns its
    Last-Modified header and the address it finally came from, so a rerun
    after a failure does not fetch again."""
    dest = pathlib.Path(dest)
    meta = dest.with_name(dest.name + ".last-modified")
    where = dest.with_name(dest.name + ".url")
    if dest.exists() and meta.exists():
        return {"last_modified": meta.read_text(),
                "url": where.read_text() if where.exists() else url}
    with open_url(url) as r, open(str(dest) + ".part", "wb") as out:
        lm = r.headers.get("Last-Modified", "")
        final = r.geturl()
        while chunk := r.read(1 << 20):
            out.write(chunk)
    os.replace(str(dest) + ".part", dest)
    meta.write_text(lm)
    where.write_text(final)
    say(f"downloaded {final} ({dest.stat().st_size:,} bytes)")
    return {"last_modified": lm, "url": final}


def geofabrik_urls(region: str) -> dict:
    """Geofabrik's folder layout (2026-12): europe/spain/madrid/madrid-latest.osm.pbf,
    its .md5 beside it, and europe/spain/madrid/madrid.poly."""
    slug = region.rsplit("/", 1)[1]
    folder = f"{GEOFABRIK}{region}/"
    return {"extract": f"{folder}{slug}-latest.osm.pbf",
            "md5": f"{folder}{slug}-latest.osm.pbf.md5",
            "outline": f"{folder}{slug}.poly"}


def mem_available_kib() -> int:
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return 0


def run_guarded(cmd, min_free_mib, log) -> dict:
    """Runs the tile builder, stopping it (by its PID) when available memory
    falls under the floor. Returns seconds, peak RSS and the lowest
    MemAvailable seen."""
    t0, lowest = time.time(), mem_available_kib()
    with open(log, "w") as lf:
        p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT)
        stopped = False
        while p.poll() is None:
            avail = mem_available_kib()
            lowest = min(lowest, avail)
            if avail < min_free_mib * 1024 and not stopped:
                say(f"available memory {avail // 1024} MiB is under {min_free_mib} MiB, stopping the build")
                p.kill()
                stopped = True
            time.sleep(2)
    if stopped or p.returncode != 0:
        sys.exit(f"the tile build failed (exit {p.returncode}), see {log}")
    return {"seconds": round(time.time() - t0, 1),
            "peak_rss_mib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024,
            "lowest_mem_available_mib": lowest // 1024}


def tools_from_wheel(work: pathlib.Path) -> pathlib.Path:
    wheel = work / WHEEL
    fetch(WHEEL_URL, wheel)
    if sha256(wheel) != WHEEL_SHA256:
        sys.exit(f"{WHEEL} does not have the expected sha256")
    dest = work / "pyvalhalla"
    if not (dest / "valhalla" / "bin" / "valhalla_build_tiles").exists():
        with zipfile.ZipFile(wheel) as z:
            z.extractall(dest)
        for b in (dest / "valhalla" / "bin").iterdir():
            b.chmod(b.stat().st_mode | stat.S_IXUSR)
    return dest


def valhalla_python(pkg: pathlib.Path, code: str, *args) -> str:
    """Runs code with the wheel's valhalla module importable."""
    prog = f"import sys; sys.path.insert(0, {str(pkg)!r})\n" + code
    return subprocess.run([sys.executable, "-I", "-c", prog, *args], check=True,
                          capture_output=True, text=True).stdout


def self_check(pkg, tiles_tar, db_path, empty_dir) -> dict:
    """Routes on foot between the two most populous towns inside the region,
    from tiles.tar alone (tile_dir is an empty folder; get_config refuses
    one that does not exist), as a machine will."""
    db = sqlite3.connect(db_path)
    rows = db.execute("SELECT name, lat, lon FROM places WHERE in_region = 1 AND class = 'P' "
                      "ORDER BY population DESC, id LIMIT 2").fetchall()
    db.close()
    if len(rows) < 2:
        sys.exit("fewer than two towns inside the region outline")
    code = """
import json, sys
from valhalla import Actor, get_config
c = get_config(tile_extract=sys.argv[1], tile_dir=sys.argv[4])
a, b = json.loads(sys.argv[2]), json.loads(sys.argv[3])
r = Actor(c).route({"locations": [{"lat": a[1], "lon": a[2]}, {"lat": b[1], "lon": b[2]}],
                    "costing": "pedestrian"})
r = json.loads(r) if isinstance(r, str) else r
s = r["trip"]["summary"]
print(json.dumps({"from": a[0], "to": b[0], "km": round(s["length"], 2), "minutes": round(s["time"] / 60)}))
"""
    empty_dir.mkdir(exist_ok=True)
    out = valhalla_python(pkg, code, str(tiles_tar), json.dumps(rows[0]), json.dumps(rows[1]), str(empty_dir))
    return json.loads(out.strip().splitlines()[-1])


NOTICE = """Map data for offline routing in AI-2: {name}

Routing data (tiles.tar) and outline (region.poly)
Map data (c) OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0. https://www.openstreetmap.org/copyright
Extract made by Geofabrik GmbH: {extract_url}
tiles.tar is a database derived from that data by Valhalla {valhalla} (https://github.com/valhalla/valhalla) and is made available under the same ODbL 1.0: https://opendatacommons.org/licenses/odbl/1-0/
The data is current to {osm_date}.

Place names (places.sqlite)
From GeoNames (https://www.geonames.org/), licensed under Creative Commons Attribution 4.0: https://creativecommons.org/licenses/by/4.0/
Source files: {geonames_url} (last modified {geonames_date}), and for the names of regions and provinces in {language}, {alt_url} (last modified {alt_date}) and {info_url}. Changed by AI-2: converted to SQLite, some columns left out, regions and provinces named in {language}, a search key added for every name, and each place marked as inside or outside the region outline.

Built with https://github.com/ProWoos-Devs/ai-2 tools/build-map-region.py.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("region", help="Geofabrik path, e.g. europe/spain/castilla-y-leon")
    ap.add_argument("country", help="GeoNames country code, e.g. ES")
    ap.add_argument("--name", help="display name (default: from the path, e.g. Castilla Y Leon)")
    ap.add_argument("--work", type=pathlib.Path, help="working folder (default ~/ai2-map-build/<region>)")
    ap.add_argument("--out", type=pathlib.Path, default=pathlib.Path("out"))
    ap.add_argument("--min-free-mib", type=int, default=700,
                    help="stop the tile build when available memory falls under this (default 700)")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z]+(/[a-z0-9-]+)+", a.region):
        ap.error("region must look like europe/spain/castilla-y-leon")
    if not re.fullmatch(r"[A-Z]{2}", a.country):
        ap.error("country must be two capital letters, e.g. ES")
    slug = a.region.rsplit("/", 1)[1]
    name = a.name or slug.replace("-", " ").title()
    work = a.work or pathlib.Path.home() / "ai2-map-build" / slug
    work.mkdir(parents=True, exist_ok=True)
    a.out.mkdir(parents=True, exist_ok=True)

    pkg = tools_from_wheel(work)
    urls = geofabrik_urls(a.region)
    pbf = work / f"{slug}-latest.osm.pbf"
    # The dated file the -latest address led to, e.g. madrid-261201.osm.pbf.
    extract_url = fetch(urls["extract"], pbf)["url"]
    with open_url(urls["md5"], timeout=60) as r:
        md5_expected = r.read().decode().split()[0]
    md5 = hashlib.md5(pbf.read_bytes()).hexdigest()
    if md5 != md5_expected:
        sys.exit(f"{pbf.name}: md5 {md5}, Geofabrik says {md5_expected}; delete it and run again "
                 "(Geofabrik may have published a new extract meanwhile)")
    ts = pbf_timestamp(pbf)
    if not ts:
        sys.exit(f"{pbf.name} carries no replication timestamp, so the map date is unknown")
    osm_date = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    poly = work / "region.poly"
    fetch(urls["outline"], poly)
    rings = read_poly(poly.read_text())
    gn_url = f"{GEONAMES}{a.country}.zip"
    gn_zip = work / f"{a.country}.zip"
    gn_meta = fetch(gn_url, gn_zip)
    info_url = f"{GEONAMES}countryInfo.txt"
    info = work / "countryInfo.txt"
    fetch(info_url, info)
    language = main_language(info.read_text(encoding="utf-8"), a.country)
    alt_url = f"{GEONAMES}alternatenames/{a.country}.zip"
    alt_zip = work / f"alternatenames-{a.country}.zip"
    alt_meta = fetch(alt_url, alt_zip)
    say(f"extract md5 ok, data current to {osm_date}")

    tiles = work / "tiles"
    if tiles.exists():
        subprocess.run(["rm", "-rf", "--", str(tiles)], check=True)
    tiles.mkdir()
    conf = work / "valhalla.json"
    valhalla_python(pkg, "import json, sys\nfrom valhalla import get_config\n"
                         "json.dump(get_config(tile_extract='', tile_dir=sys.argv[1]), open(sys.argv[2], 'w'), indent=1)",
                    str(tiles), str(conf))
    say("building the routing tiles (the longest part)")
    build = run_guarded([str(pkg / "valhalla" / "bin" / "valhalla_build_tiles"), "-c", str(conf), str(pbf)],
                        a.min_free_mib, work / "build-tiles.log")
    say(f"tiles built in {build['seconds']} s, peak {build['peak_rss_mib']} MiB")

    stage = work / "stage"
    stage.mkdir(exist_ok=True)
    tiles_tar = stage / "tiles.tar"
    members = tile_members(tiles)
    deterministic_tar(tiles_tar, members)
    with zipfile.ZipFile(gn_zip) as z:
        txt = z.read(f"{a.country}.txt").decode("utf-8")
    with zipfile.ZipFile(alt_zip) as z:
        local = admin_names(io.StringIO(z.read(f"{a.country}.txt").decode("utf-8")), language)
    counts = build_places(io.StringIO(txt), stage / "places.sqlite", rings, local)
    say(f"{counts['places']:,} places, {counts['places_in_region']:,} inside the region")
    check = self_check(pkg, tiles_tar, stage / "places.sqlite", work / "no-tiles")
    say(f"self-check on foot {check['from']} to {check['to']}: {check['km']} km")
    (stage / "region.poly").write_bytes(poly.read_bytes())
    lons = [x for r in rings for x, _ in r]
    lats = [y for r in rings for _, y in r]
    (stage / "NOTICE.txt").write_text(NOTICE.format(
        name=name, extract_url=extract_url, valhalla=VALHALLA, osm_date=osm_date,
        geonames_url=gn_url, geonames_date=gn_meta["last_modified"], language=language,
        alt_url=alt_url, alt_date=alt_meta["last_modified"], info_url=info_url))
    manifest = {
        "format": FORMAT, "region": slug, "name": name, "country": a.country,
        "osm_data_current_to": osm_date,
        "bbox": [min(lons), min(lats), max(lons), max(lats)],
        "valhalla": VALHALLA,
        "valhalla_config": "valhalla.get_config defaults; no admin, timezone or elevation data",
        "source": {"extract": extract_url, "extract_md5": md5, "extract_bytes": pbf.stat().st_size,
                   "outline": urls["outline"],
                   "geonames": gn_url, "geonames_last_modified": gn_meta["last_modified"],
                   "geonames_sha256": sha256(gn_zip),
                   "admin_names": alt_url, "admin_names_last_modified": alt_meta["last_modified"],
                   "admin_names_sha256": sha256(alt_zip), "country_info": info_url},
        "names_language": language,
        "files": {n: {"bytes": (stage / n).stat().st_size, "sha256": sha256(stage / n)}
                  for n in ("tiles.tar", "places.sqlite", "region.poly", "NOTICE.txt")},
        "tiles": len(members),
        "places": counts, "name_fold": "fold1",
        "licenses": {"tiles.tar": "ODbL-1.0", "region.poly": "ODbL-1.0", "places.sqlite": "CC-BY-4.0"},
        "build": build | {"host_cpu_threads": os.cpu_count()}, "self_check": check,
    }
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")

    base = f"map-{slug}-{time.strftime('%Y%m%d', time.gmtime(ts))}"
    inner = work / f"{base}.tar"
    deterministic_tar(inner, [(n, stage / n) for n in
                              ("manifest.json", "NOTICE.txt", "region.poly", "places.sqlite", "tiles.tar")])
    from compression import zstd
    final = a.out / f"{base}.tar.zst"
    say("compressing (zstd level 19, a few minutes)")
    with open(inner, "rb") as src, zstd.open(final, "wb", level=19) as dst:
        while chunk := src.read(1 << 20):
            dst.write(chunk)
    inner.unlink()
    digest = sha256(final)
    (a.out / f"{base}.tar.zst.sha256").write_text(f"{digest}  {final.name}\n")
    say(f"done: {final} ({final.stat().st_size:,} bytes), sha256 {digest}")


if __name__ == "__main__":
    main()
