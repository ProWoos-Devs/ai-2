#!/usr/bin/env python3
"""Writes ai2/data/maps/geofabrik-regions.json.gz, the outline of every region
Geofabrik offers as a download, so `ai-2 route` can name the region to build
for a place that no map region of AI-2 covers, anywhere in the world, without
a network.

    python3 -I tools/geofabrik-regions.py [index-v1.json]

Without an argument it downloads https://download.geofabrik.de/index-v1.json
(about 3.5 MB). Only the smallest regions are kept, those that are not the
parent of another (Madrid, not Spain), because the smallest region is the one
cheapest to build. Each outline is simplified to about 1 km (Geofabrik's own
outlines run a little outside the borders anyway) and its points rounded to
three decimals. The same index gives the same bytes. Standard library only.
"""
import gzip
import json
import pathlib
import sys
import urllib.request

INDEX = "https://download.geofabrik.de/index-v1.json"
SERVER = "https://download.geofabrik.de/"
OUT = pathlib.Path(__file__).resolve().parent.parent / "ai2" / "data" / "maps" / "geofabrik-regions.json.gz"
TOLERANCE = 0.01   # degrees, about 1 km
CREDIT = ("Region outlines from Geofabrik's download index (https://download.geofabrik.de/), "
          "(c) Geofabrik GmbH and OpenStreetMap contributors, ODbL 1.0.")


def simplify(points, tolerance):
    """Douglas-Peucker on (lon, lat) points; the first and last stay."""
    if len(points) < 3:
        return points
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = points[a], points[b]
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy or 1e-18
        worst, at = -1.0, -1
        for i in range(a + 1, b):
            px, py = points[i]
            u = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
            ex, ey = ax + u * dx - px, ay + u * dy - py
            if ex * ex + ey * ey > worst:
                worst, at = ex * ex + ey * ey, i
        if at > 0 and worst > tolerance * tolerance:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [points[i] for i in sorted(keep)]


def country_of(region_id, regions):
    """The one ISO country code of the region or its nearest ancestor that
    has exactly one, or None (a region across countries)."""
    while region_id:
        props = regions[region_id]
        codes = props.get("iso3166-1:alpha2") or []
        if len(codes) == 1:
            return codes[0]
        if len(codes) > 1:
            return None
        region_id = props.get("parent")
    return None


def build(index: dict) -> dict:
    features = index["features"]
    regions = {f["properties"]["id"]: f["properties"] for f in features}
    parents = {p.get("parent") for p in regions.values()}
    out = []
    for f in features:
        props = f["properties"]
        pbf = props.get("urls", {}).get("pbf", "")
        if props["id"] in parents or not f.get("geometry") or not (
                pbf.startswith(SERVER) and pbf.endswith("-latest.osm.pbf")):
            continue
        geometry = f["geometry"]
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        rings = []
        for polygon in polygons:
            for ring in polygon:
                ring = simplify([(round(x, 3), round(y, 3)) for x, y in ring], TOLERANCE)
                if len(ring) >= 4:
                    rings.append([[x, y] for x, y in ring])
        if rings:
            # The index gives europe/spain/madrid/madrid-latest.osm.pbf; the
            # path tools/build-map-region.py takes is europe/spain/madrid.
            path = pbf[len(SERVER):].rsplit("/", 1)[0]
            out.append({"path": path, "name": props["name"],
                        "country": country_of(props["id"], regions), "rings": rings})
    out.sort(key=lambda r: r["path"])
    return {"source": INDEX, "credit": CREDIT, "tolerance_degrees": TOLERANCE, "regions": out}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        text = pathlib.Path(argv[0]).read_text(encoding="utf-8")
    else:
        req = urllib.request.Request(INDEX, headers={"User-Agent": "ai2-map-build"})
        with urllib.request.urlopen(req, timeout=120) as r:
            text = r.read().decode("utf-8")
    data = build(json.loads(text))
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    OUT.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
    print(f"{OUT}: {len(data['regions'])} regions, {OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
