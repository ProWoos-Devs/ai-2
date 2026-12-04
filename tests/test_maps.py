"""ai-2 maps and ai-2 route (ai2/maps.py): catalog, install, place lookup,
choice of region, and the route as printed and saved. Valhalla itself is
exercised only by the last test, where the engine and a real region exist."""
import hashlib
import http.server
import importlib.resources
import importlib.util
import io
import json
import os
import pathlib
import sqlite3
import tarfile
import threading

import pytest

from ai2 import maps

SQUARE = "sq\n1\n 0.0 40.0\n 2.0 40.0\n 2.0 42.0\n 0.0 42.0\nEND\nEND\n"


# ------------------------------------------------------------------ catalog

def test_catalog_entries_are_complete_and_their_outlines_ship():
    for e in maps.load_catalog():
        for key in ("id", "name", "country", "file", "url", "sha256", "size_bytes",
                    "unpacked_bytes", "osm_data_current_to", "valhalla", "outline", "outline_sha256"):
            assert e.get(key), (e.get("id"), key)
        assert e["url"].startswith("https://") and e["url"].endswith("/" + e["file"])
        assert len(e["sha256"]) == 64
        text = maps.outline_text(e).encode()
        assert hashlib.sha256(text).hexdigest() == e["outline_sha256"], e["id"]
        assert maps.read_poly(text.decode())


def test_the_outline_files_are_package_data():
    import tomllib
    data = tomllib.loads(pathlib.Path("pyproject.toml").read_text())
    assert "data/maps/*.poly" in data["tool"]["setuptools"]["package-data"]["ai2"]
    assert "data/maps/*.json.gz" in data["tool"]["setuptools"]["package-data"]["ai2"]


def test_catalog_outline_names_a_point_in_castilla_y_leon_and_not_madrid():
    assert [e["id"] for e in maps.catalog_regions_for(42.34, -3.70)] == ["castilla-y-leon"]
    assert maps.catalog_regions_for(40.4168, -3.7038) == []


@pytest.mark.parametrize("lat, lon, path", [
    (40.4168, -3.7038, "europe/spain/madrid"),
    (42.34, -3.70, "europe/spain/castilla-y-leon"),
    (35.889, -5.32, "europe/spain/ceuta"),            # inside Morocco's outline too: the smaller wins
    (40.7128, -74.006, "north-america/us/new-york"),
    (6.52, 3.37, "africa/nigeria"),
    (30.0, -40.0, None),                              # the Atlantic
])
def test_the_geofabrik_region_to_build_anywhere_in_the_world(lat, lon, path):
    found = maps.geofabrik_region_for(lat, lon)
    assert (found and found["path"]) == path


_gr_spec = importlib.util.spec_from_file_location(
    "geofabrik_regions", pathlib.Path(__file__).resolve().parent.parent / "tools" / "geofabrik-regions.py")
geofabrik_regions = importlib.util.module_from_spec(_gr_spec)
_gr_spec.loader.exec_module(geofabrik_regions)


def test_the_outline_file_keeps_the_smallest_regions_with_the_path_the_build_tool_takes():
    def region(rid, parent, path, **extra):
        square = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
        return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [square]},
                "properties": {"id": rid, "name": rid.title(), **({"parent": parent} if parent else {}),
                               "urls": {"pbf": f"https://download.geofabrik.de/{path}/{rid}-latest.osm.pbf"},
                               **extra}}
    index = {"features": [region("europe", None, "europe"),
                          region("spain", "europe", "europe/spain", **{"iso3166-1:alpha2": ["ES"]}),
                          region("madrid", "spain", "europe/spain/madrid"),
                          region("alps", "europe", "europe/alps", **{"iso3166-1:alpha2": ["AT", "CH"]})]}
    out = geofabrik_regions.build(index)
    assert [(r["path"], r["country"]) for r in out["regions"]] == [("europe/alps", None),
                                                                   ("europe/spain/madrid", "ES")]
    assert "ODbL" in out["credit"]


# ------------------------------------------------------------- names, shapes

def test_fold_matches_the_build_steps():
    """A question is folded as the place lists were folded when built."""
    from ai2 import mapbuild
    samples = ["Vivar del Cid", "VIVAR-DEL-CID", "León", "Kraków", "Straße", " A Coruña / La Coruña "]
    assert maps.fold("Vivar del Cid") == maps.fold("VIVAR-DEL-CID") == "vivar del cid"
    assert [maps.fold(s) for s in samples] == [mapbuild.fold(s) for s in samples]


def _encode(points, precision=6):
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        for value, prev in ((lat, plat), (lon, plon)):
            v = round(value * 10 ** precision) - round(prev * 10 ** precision)
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = lat, lon
    return "".join(out)


def test_shape_decodes_to_the_points_valhalla_encoded():
    pts = [(42.42308, -3.68008), (42.41, -3.69), (42.340811, -3.703981)]
    got = maps.decode_shape(_encode(pts))
    assert all(abs(a - c) < 1e-6 and abs(b - d) < 1e-6 for (a, b), (c, d) in zip(got, pts))


def test_inside_with_a_hole():
    rings = maps.read_poly("x\n1\n 0 0\n 10 0\n 10 10\n 0 10\nEND\n!h\n 4 4\n 6 4\n 6 6\n 4 6\nEND\nEND\n")
    assert maps.inside(1, 1, rings) and not maps.inside(5, 5, rings) and not maps.inside(11, 1, rings)


# ------------------------------------------------------------ a fake region

def _places_db(path, rows):
    """The schema tools/build-map-region.py writes."""
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE places(id INTEGER PRIMARY KEY, name TEXT NOT NULL, lat REAL NOT NULL,
            lon REAL NOT NULL, class TEXT, code TEXT, country TEXT, admin1 TEXT, admin2 TEXT,
            population INTEGER, elevation INTEGER, in_region INTEGER NOT NULL);
        CREATE TABLE names(key TEXT NOT NULL, id INTEGER NOT NULL, PRIMARY KEY(key, id)) WITHOUT ROWID;
    """)
    for (pid, name, lat, lon, cls, code, a1, a2, pop, alts) in rows:
        db.execute("INSERT INTO places VALUES (?,?,?,?,?,?,'ES',?,?,?,NULL,1)",
                   (pid, name, lat, lon, cls, code, a1, a2, pop))
        for key in {maps.fold(n) for n in [name, *alts]}:
            db.execute("INSERT INTO names VALUES (?,?)", (key, pid))
    db.commit()
    db.close()


ROWS = [
    (1, "Castilla y León", 41.5, 1.0, "A", "ADM1", "55", "", 2_400_000, []),
    (2, "Provincia de Burgos", 41.5, 1.0, "A", "ADM2", "55", "09", 360_000, []),
    (3, "Cantabria", 43.0, -4.0, "A", "ADM1", "39", "", 580_000, []),
    (4, "Burgos", 41.2, 1.1, "P", "PPLA2", "55", "09", 170_000, ["Burgos city"]),
    (5, "Burgos", 41.2, 1.1, "A", "ADM3", "55", "09", 178_000, []),
    (6, "Vivar del Cid", 41.3, 1.2, "P", "PPL", "55", "09", 0, ["Bivar"]),
    (7, "Treviño", 41.4, 1.3, "P", "PPL", "55", "09", 0, []),
    (8, "Treviño", 43.1, -4.1, "P", "PPL", "39", "", 0, []),
    (9, "León", 41.6, 1.4, "P", "PPLA2", "55", "09", 120_000, []),
    (10, "León", 41.7, 1.5, "P", "PPL", "55", "09", 30, []),
    (11, "Fuera", 45.0, 5.0, "P", "PPL", "55", "09", 50, []),
]


def _region_files(tmp, region_id="castilla-y-leon", extra=None, bad_member=None):
    """A complete region archive in the format of tools/build-map-region.py."""
    src = tmp / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "tiles.tar").write_bytes(b"pretend tiles")
    _places_db(src / "places.sqlite", ROWS)
    (src / "region.poly").write_text(SQUARE)
    (src / "NOTICE.txt").write_text("credits\n")
    files = {n: {"bytes": (src / n).stat().st_size,
                 "sha256": hashlib.sha256((src / n).read_bytes()).hexdigest()}
             for n in ("tiles.tar", "places.sqlite", "region.poly", "NOTICE.txt")}
    if bad_member:
        files[bad_member]["sha256"] = "0" * 64
    (src / "manifest.json").write_text(json.dumps({
        "format": 1, "region": region_id, "name": "Castilla y León",
        "osm_data_current_to": "2026-12-01T20:58:13Z", "files": files}))
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for n in maps.MEMBERS:
            tar.add(src / n, n)
        if extra:
            info = tarfile.TarInfo(extra)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    try:
        from compression import zstd
    except ImportError:                    # before Python 3.14: the zstd program
        import subprocess
        return subprocess.run(["zstd", "-cq"], input=raw.getvalue(), capture_output=True, check=True).stdout
    return zstd.compress(raw.getvalue())


@pytest.fixture
def served(tmp_path):
    root = tmp_path / "www"
    root.mkdir()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), lambda *a, **k: Quiet(*a, directory=str(root), **k))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", root
    httpd.shutdown()


def _entry(url, data, file="map-test.tar.zst"):
    return {"id": "castilla-y-leon", "name": "Castilla y León", "file": file, "url": f"{url}/{file}",
            "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data), "unpacked_bytes": 10_000,
            "osm_data_current_to": "2026-12-01T20:58:13Z"}


def test_pull_installs_a_checked_region_and_remove_deletes_it(tmp_path, served, monkeypatch):
    url, root = served
    data = _region_files(tmp_path)
    (root / "map-test.tar.zst").write_bytes(data)
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    path = maps.pull(_entry(url, data))
    assert sorted(os.listdir(path)) == sorted([*maps.MEMBERS, "no-tiles", "installed.json"])
    assert not (tmp_path / "maps" / "map-test.tar.zst").exists(), "the download is removed once unpacked"
    (have,) = maps.installed()
    assert have["id"] == "castilla-y-leon" and have["archive_sha256"] == hashlib.sha256(data).hexdigest()
    maps.remove("castilla-y-leon")
    assert maps.installed() == []


@pytest.mark.parametrize("kind", ["bad_member", "other_region", "extra_member", "bad_archive_hash"])
def test_pull_refuses_a_region_that_does_not_check_out_and_keeps_the_old_one(tmp_path, served, monkeypatch, kind):
    url, root = served
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    good = _region_files(tmp_path / "good")
    (root / "map-test.tar.zst").write_bytes(good)
    maps.pull(_entry(url, good))
    bad = {"bad_member": lambda: _region_files(tmp_path / "b", bad_member="tiles.tar"),
           "other_region": lambda: _region_files(tmp_path / "b", region_id="galicia"),
           "extra_member": lambda: _region_files(tmp_path / "b", extra="../evil"),
           "bad_archive_hash": lambda: good + b"tail"}[kind]()
    (root / "map-new.tar.zst").write_bytes(bad)
    entry = _entry(url, bad, "map-new.tar.zst")
    if kind == "bad_archive_hash":
        entry["sha256"] = hashlib.sha256(good).hexdigest()
    with pytest.raises((maps.MapError, RuntimeError)):
        maps.pull(entry)
    (have,) = maps.installed()
    assert have["archive_sha256"] == hashlib.sha256(good).hexdigest(), "the old copy stays"
    assert sorted(os.listdir(tmp_path / "maps")) == ["castilla-y-leon"], "nothing half-made is left"


def test_pull_unpacks_with_the_zstd_program_before_python_3_14(tmp_path, served, monkeypatch):
    url, root = served
    data = _region_files(tmp_path)
    (root / "map-test.tar.zst").write_bytes(data)
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    monkeypatch.setitem(__import__("sys").modules, "compression", None)   # as on Python 3.12
    path = maps.pull(_entry(url, data))
    assert sorted(os.listdir(path)) == sorted([*maps.MEMBERS, "no-tiles", "installed.json"])
    (root / "map-bad.tar.zst").write_bytes(b"not zstd at all")
    with pytest.raises(maps.MapError):
        maps.pull(_entry(url, b"not zstd at all", "map-bad.tar.zst"))
    (have,) = maps.installed()
    assert have["archive_sha256"] == hashlib.sha256(data).hexdigest(), "the old copy stays"


def test_pull_refuses_plain_http_to_another_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    entry = _entry("http://example.org", b"x")
    with pytest.raises(maps.MapError, match="https"):
        maps.pull(entry)


@pytest.fixture
def region(tmp_path, monkeypatch):
    d = tmp_path / "maps" / "castilla-y-leon"
    d.mkdir(parents=True)
    _places_db(d / "places.sqlite", ROWS)
    (d / "region.poly").write_text(SQUARE)
    (d / "manifest.json").write_text(json.dumps({"region": "castilla-y-leon", "name": "Castilla y León",
                                                 "osm_data_current_to": "2026-12-01T20:58:13Z"}))
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    return maps.installed()


def test_a_town_beats_its_own_municipality_and_reads_without_repeats(region):
    p = maps.resolve("BURGOS", region)
    assert p["id"] == 4 and p.label() == "Burgos, Castilla y León"
    assert maps.resolve("bivar", region)["id"] == 6, "alternate names count"


def test_two_villages_of_one_name_are_asked_about(region):
    asked = []
    chosen = maps.resolve("Treviño", region, ask=lambda t, c: asked.append(c) or c[1])
    assert len(asked[0]) == 2 and chosen["id"] == asked[0][1]["id"]
    for typed in ("Treviño, Burgos", "Treviño, Burgos, Castilla y León"):
        assert maps.resolve(typed, region)["id"] == 7, "the label an answer shows can be typed back"
    with pytest.raises(maps.MapError, match='"Treviño, Cantabria"'):
        maps.resolve("Treviño", region)
    assert maps.resolve("Treviño, Cantabria", region)["id"] == 8


def test_a_city_ten_times_the_next_is_taken_and_the_answer_says_so(region):
    p = maps.resolve("León", region)
    assert p["id"] == 9 and p["others"] == ["León, Burgos, Castilla y León"]


def test_a_partial_name_is_never_taken_without_asking(region):
    with pytest.raises(maps.MapError, match="one of these"):
        maps.resolve("Viv", region)


def test_coordinates_need_no_place_list():
    p = maps.resolve("42.42308, -3.68008", [])
    assert (p["lat"], p["lon"]) == (42.42308, -3.68008)
    with pytest.raises(maps.MapError, match="No map region is installed"):
        maps.resolve("Burgos", [])


def test_region_for_names_the_region_to_pull(region, monkeypatch):
    a, b = maps.resolve("Burgos", region), maps.resolve("Vivar del Cid", region)
    assert maps.region_for(a, b, region)["id"] == "castilla-y-leon"
    outside = maps.resolve("Fuera", region)
    monkeypatch.setattr(maps, "catalog_regions_for", lambda lat, lon: [{"id": "provence", "name": "Provence"}])
    with pytest.raises(maps.MapError, match="ai-2 maps pull provence"):
        maps.region_for(a, outside, region)
    monkeypatch.setattr(maps, "catalog_regions_for", lambda lat, lon: [])
    monkeypatch.setattr(maps, "geofabrik_region_for", lambda lat, lon: {"path": "europe/somewhere"})
    with pytest.raises(maps.MapError, match="can be built on this computer: ai-2 maps build europe/somewhere"):
        maps.region_for(a, outside, region)
    monkeypatch.setattr(maps, "geofabrik_region_for", lambda lat, lon: None)
    with pytest.raises(maps.MapError, match=r"There is no region for it yet\.$"):
        maps.region_for(a, outside, region)


def test_without_the_engine_the_route_says_what_to_install(region, monkeypatch):
    monkeypatch.setenv("AI2_VALHALLA_PY", "/nonexistent")
    with pytest.raises(maps.MapError, match="ai-2 install ai2-valhalla"):
        maps.plan("Burgos", "Vivar del Cid")


ROUTE = {"notes": [], "from": "Vivar del Cid, Castilla y León", "to": "Burgos, Castilla y León", "mode": "foot",
         "km": 10.24, "seconds": 7140, "turns": [{"instruction": "Walk south.", "km": 0.6},
                                                 {"instruction": "You have arrived.", "km": 0.0}],
         "points": [(42.42308, -3.68008), (42.34081, -3.70398)], "region": "Castilla y León",
         "map_date": "2026-12-01", "credit": "Map data (c) OpenStreetMap contributors, ODbL 1.0."}


def test_the_answer_says_calculated_with_the_map_date_and_credit():
    text = maps.render(ROUTE)
    assert text.startswith("On foot from Vivar del Cid, Castilla y León to Burgos, Castilla y León: "
                           "10.2 km, about 1 h 59 min.")
    assert "1. Walk south.  (0.6 km)" in text and "2. You have arrived." in text
    assert "data of 2026-12-01" in text and "OpenStreetMap contributors" in text


def test_gpx_is_saved_where_the_routes_go(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    path = maps.save_gpx(ROUTE)
    assert path.startswith(str(tmp_path / "ai2" / "routes")) and path.endswith("vivar-del-cid-burgos-foot.gpx")
    import xml.etree.ElementTree as ET
    pts = ET.parse(path).getroot().findall(".//{http://www.topografix.com/GPX/1/1}trkpt")
    assert [(float(p.get("lat")), float(p.get("lon"))) for p in pts] == ROUTE["points"]


def test_the_commands_are_wired(region, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(maps, "load_catalog", lambda: [])
    assert cli.main(["maps", "list"]) == 0
    assert "castilla-y-leon" in capsys.readouterr().out
    assert cli.main(["route", "Burgos", "Nowhere-at-all", "--no-gpx"]) == 1
    assert 'No place called "Nowhere-at-all"' in capsys.readouterr().err
    monkeypatch.setattr(maps, "plan", lambda *a, **k: dict(ROUTE))
    assert cli.main(["route", "a", "b", "--bike", "--json", "--no-gpx"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["km"] == 10.24 and "points" not in out and out["gpx"] is None


# ---------------------------------------------------- the real engine, if here

REAL = os.environ.get("AI2_TEST_MAP_DIR")


@pytest.mark.skipif(not (REAL and os.path.isdir(os.path.join(REAL, "castilla-y-leon"))
                         and maps.valhalla_available()),
                    reason="needs AI2_TEST_MAP_DIR with castilla-y-leon installed and the ai2-valhalla engine")
def test_real_route_vivar_del_cid_to_burgos(monkeypatch):
    monkeypatch.setenv("AI2_MAP_DIR", REAL)
    r = maps.plan("Vivar del Cid", "Burgos", "foot", language="es-ES")
    assert 9 < r["km"] < 12 and r["map_date"] == "2026-12-01"
    assert r["turns"][0]["instruction"].startswith("Camine") and len(r["points"]) > 50


# ------------------------------------------------------------ ai-2 maps build

class _Head:
    headers = {"Content-Length": str(50 * 2**20)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_build(monkeypatch, calls, fail=None):
    from ai2 import mapbuild

    def build_stage(region, country, name, work, min_free_mib, say):
        calls.append((region, country, name, min_free_mib))
        (work / "downloaded.pbf").write_bytes(b"x")
        if fail:
            raise fail
        stage = work / "stage"
        stage.mkdir()
        slug = region.rsplit("/", 1)[-1]
        for m in maps.MEMBERS:
            (stage / m).write_text("{}" if m == "manifest.json" else m)
        (stage / "manifest.json").write_text(json.dumps({"region": slug, "name": name,
                                                         "osm_data_current_to": "2026-12-01T20:21:00Z"}))
        say("built")
        return {"stage": stage, "manifest": {}}

    monkeypatch.setattr(mapbuild, "open_url", lambda url, timeout=120: _Head())
    monkeypatch.setattr(mapbuild, "build_stage", build_stage)


def test_build_installs_a_geofabrik_region_where_pull_would(tmp_path, monkeypatch):
    calls, said = [], []
    _fake_build(monkeypatch, calls)
    path = maps.build("europe/spain/madrid", dest=str(tmp_path), say=said.append)
    assert path == str(tmp_path / "madrid")
    assert calls == [("europe/spain/madrid", "ES", "Madrid", 700)], "country and name from Geofabrik's outlines"
    assert sorted(os.listdir(path)) == sorted([*maps.MEMBERS, "installed.json", "no-tiles"])
    assert json.load(open(os.path.join(path, "installed.json")))["from"] == "europe/spain/madrid"
    assert not (tmp_path / maps.BUILD_WORK).exists(), "the work files go once the region is in place"
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path))
    assert [r["id"] for r in maps.installed()] == ["madrid"]
    assert "built" in said


def test_a_failed_build_keeps_its_downloads_and_installs_nothing(tmp_path, monkeypatch):
    from ai2 import mapbuild
    _fake_build(monkeypatch, [], fail=mapbuild.BuildError("Geofabrik's md5 differs"))
    with pytest.raises(maps.MapError, match="the same command goes on from there"):
        maps.build("europe/spain/madrid", dest=str(tmp_path), say=lambda line: None)
    assert (tmp_path / maps.BUILD_WORK / "madrid" / "downloaded.pbf").exists()
    assert not (tmp_path / "madrid").exists()


@pytest.mark.parametrize("path, country, match", [
    ("europe/spain", None, "not one of the regions AI-2 can build"),       # Spain has subregions
    ("europe/narnia", None, "not one of the regions AI-2 can build"),
    ("europe/alps", None, "more than one country"),
    ("europe/spain/madrid", "Spain", "two-letter country code"),
])
def test_build_refuses_what_it_cannot_build_before_downloading(tmp_path, monkeypatch, path, country, match):
    calls = []
    _fake_build(monkeypatch, calls)
    with pytest.raises(maps.MapError, match=match):
        maps.build(path, country=country, dest=str(tmp_path), say=lambda line: None)
    assert calls == []


def test_a_region_across_countries_builds_with_the_country_given(tmp_path, monkeypatch):
    calls = []
    _fake_build(monkeypatch, calls)
    maps.build("africa/canary-islands", country="es", dest=str(tmp_path), say=lambda line: None)
    assert calls[0][:2] == ("africa/canary-islands", "ES")


def test_build_checks_the_disk_first(tmp_path, monkeypatch):
    calls = []
    _fake_build(monkeypatch, calls)
    monkeypatch.setattr(maps, "BUILD_FIXED", 10**15)
    with pytest.raises(maps.MapError, match="Not enough disk space"):
        maps.build("europe/spain/madrid", dest=str(tmp_path), say=lambda line: None)
    assert calls == []


def test_build_never_overwrites_a_region_built_from_another_path(tmp_path, monkeypatch):
    calls = []
    _fake_build(monkeypatch, calls)
    maps.build("north-america/us/georgia", dest=str(tmp_path), say=lambda line: None)
    with pytest.raises(maps.MapError, match="built from north-america/us/georgia"):
        maps.build("europe/georgia", dest=str(tmp_path), say=lambda line: None)
    assert len(calls) == 1


def test_maps_build_on_the_command_line(tmp_path, monkeypatch, capsys):
    from ai2 import cli
    calls = []
    _fake_build(monkeypatch, calls)
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path))
    monkeypatch.setattr(maps, "valhalla_available", lambda: True)
    assert cli.main(["maps", "build", "europe/spain/madrid", "--min-free-mib", "900"]) == 0
    out = capsys.readouterr().out
    assert calls[0][3] == 900 and "Installed the map of Madrid (data of 2026-12-01)" in out
    assert cli.main(["maps", "build", "europe/spain"]) == 1


def test_available_lists_what_build_takes(tmp_path, monkeypatch, capsys):
    from ai2 import cli
    spain = [r["path"] for r in maps.buildable("spain")]
    assert "europe/spain/madrid" in spain and "europe/spain" not in spain, "only the smallest downloads"
    assert [r["path"] for r in maps.buildable("castilla y leon")] == ["europe/spain/castilla-y-leon"]
    assert [r["path"] for r in maps.buildable("Castilla-y-León")] == ["europe/spain/castilla-y-leon"]
    assert len(maps.buildable()) == len(maps._geofabrik_regions())
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path))
    assert cli.main(["maps", "available", "madrid"]) == 0
    out = capsys.readouterr().out
    assert "europe/spain/madrid" in out and "ai-2 maps build <path>" in out
    assert cli.main(["maps", "available", "narnia"]) == 1


def test_a_refused_build_says_only_why(tmp_path, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path))
    assert cli.main(["maps", "build", "europe/alps"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "--country FR" in err


def test_remove_says_how_to_get_the_region_back(tmp_path, monkeypatch, capsys):
    from ai2 import cli
    _fake_build(monkeypatch, [])
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path))
    maps.build("europe/spain/madrid", dest=str(tmp_path), say=lambda line: None)
    assert cli.main(["maps", "remove", "madrid"]) == 0
    assert "ai-2 maps build europe/spain/madrid" in capsys.readouterr().out
