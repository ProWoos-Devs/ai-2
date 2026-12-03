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
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from ai2.mapbuild import (  # noqa: E402
    BuildError,
    build_stage,
    deterministic_tar,
    pbf_timestamp,
    say,
    sha256,
)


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

    try:
        built = build_stage(a.region, a.country, name, work, a.min_free_mib)
    except BuildError as exc:
        sys.exit(str(exc))
    stage, manifest = built["stage"], built["manifest"]
    ts = pbf_timestamp(work / f"{slug}-latest.osm.pbf")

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
