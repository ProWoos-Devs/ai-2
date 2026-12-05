#!/usr/bin/env python3
"""Writes ai2/data/maps/world-places.sqlite, the towns of the world with at
least 1,000 people, so `ai-2 route` and AI-2 Chat can tell which map region
to build for a place when no installed map region knows it, even when no map
region is installed at all.

    python3 -I tools/world-places.py [cities1000.zip]

Without an argument it downloads GeoNames' cities1000.zip
(https://download.geonames.org/export/dump/cities1000.zip, about 11 MB).
Each town keeps its name, its plain-letter name and its other names written
in Latin letters ("Munich", "München", "Múnich" for the same city), each as
a folded search key the way ai2/maps.py folds what is typed; names in other
scripts are left out to keep the file small, because the questions AI-2
understands as route questions are in English, Spanish, German and Polish.
Coordinates are rounded to three decimals (about 100 m), enough to find the
region. The same input gives the same rows. Standard library only, plus
ai2.maps for the folding.
"""
import io
import pathlib
import sqlite3
import sys
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ai2.maps import fold  # noqa: E402

SOURCE = "https://download.geonames.org/export/dump/cities1000.zip"
OUT = ROOT / "ai2" / "data" / "maps" / "world-places.sqlite"
CREDIT = ("Town names from GeoNames (https://www.geonames.org/), cities1000, "
          "licensed under Creative Commons Attribution 4.0 (https://creativecommons.org/licenses/by/4.0/). "
          "Changed by AI-2: only the names in Latin letters, a search key for every name, "
          "coordinates rounded to three decimals, most columns left out.")
MAX_NAME = 60


def latin(name: str) -> bool:
    """Whether every letter of `name` is a Latin one (Basic Latin to Latin
    Extended-B, and Latin Extended Additional for Vietnamese)."""
    return all(not ch.isalpha() or ord(ch) < 0x250 or 0x1E00 <= ord(ch) <= 0x1EFF for ch in name)


def rows(text: str):
    """(id, name, lat, lon, country, population, keys) for each line of a
    GeoNames cities file."""
    for line in text.splitlines():
        c = line.split("\t")
        if len(c) < 15:
            continue
        names = {c[1], c[2]} | {a for a in c[3].split(",") if a and len(a) <= MAX_NAME and latin(a)}
        keys = sorted({fold(n) for n in names} - {""})
        yield (int(c[0]), c[1], round(float(c[4]), 3), round(float(c[5]), 3), c[8],
               int(c[14] or 0), keys)


def write(text: str, out: pathlib.Path, source: str = SOURCE) -> int:
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("""
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE places(id INTEGER PRIMARY KEY, name TEXT NOT NULL, lat REAL NOT NULL,
            lon REAL NOT NULL, country TEXT, population INTEGER NOT NULL);
        CREATE TABLE names(key TEXT NOT NULL, id INTEGER NOT NULL, PRIMARY KEY(key, id)) WITHOUT ROWID;
    """)
    count = 0
    for pid, name, lat, lon, country, population, keys in sorted(rows(text)):
        db.execute("INSERT INTO places VALUES (?,?,?,?,?,?)", (pid, name, lat, lon, country, population))
        db.executemany("INSERT INTO names VALUES (?,?)", [(k, pid) for k in keys])
        count += 1
    db.executemany("INSERT INTO meta VALUES (?,?)", [("source", source), ("credit", CREDIT),
                                                     ("places", str(count))])
    db.commit()
    db.execute("VACUUM")
    db.close()
    tmp.replace(out)
    return count


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        data = pathlib.Path(argv[0]).read_bytes()
    else:
        req = urllib.request.Request(SOURCE, headers={"User-Agent": "ai-2 tools/world-places.py"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        text = z.read("cities1000.txt").decode("utf-8")
    count = write(text, OUT)
    print(f"{OUT}: {count} places, {OUT.stat().st_size // 1024} KiB")


if __name__ == "__main__":
    main()
