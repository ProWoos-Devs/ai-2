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
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from ai2.mapbuild import (  # noqa: E402
    FORMAT,
    GEONAMES,
    NOTICE,
    VALHALLA,
    admin_names,
    build_places,
    deterministic_tar,
    fetch,
    geofabrik_urls,
    main_language,
    open_url,
    pbf_timestamp,
    read_poly,
    run_guarded,
    say,
    self_check,
    sha256,
    tile_members,
    tools_from_wheel,
    valhalla_python,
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
