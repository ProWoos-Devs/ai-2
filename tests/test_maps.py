"""ai-2 maps and ai-2 route (ai2/maps.py): place lookup,
choice of region, and the route as printed and saved. Valhalla itself is
exercised only by the last test, where the engine and a real region exist."""
import importlib.util
import json
import os
import pathlib
import sqlite3

import pytest

from ai2 import maps

SQUARE = "sq\n1\n 0.0 40.0\n 2.0 40.0\n 2.0 42.0\n 0.0 42.0\nEND\nEND\n"


def test_the_geofabrik_outlines_are_package_data():
    import tomllib
    data = tomllib.loads(pathlib.Path("pyproject.toml").read_text())
    assert "data/maps/*.json.gz" in data["tool"]["setuptools"]["package-data"]["ai2"]
    assert "data/maps/*.sqlite" in data["tool"]["setuptools"]["package-data"]["ai2"]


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
    """The schema ai2/mapbuild.py writes."""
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
    (12, "Paris", 41.3, 1.4, "S", "BLDG", "55", "09", 0, []),          # buildings, no town of that name
    (13, "Paris", 43.2, -4.2, "S", "HTL", "39", "", 0, []),
    (14, "Reus", 41.1, 1.0, "S", "BLDG", "55", "09", 0, []),           # the town Reus lies inside the square
    (15, "Reus", 41.2, 1.2, "S", "RSTN", "55", "09", 0, []),
]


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


# ------------------------------------------------------- the world town list

def test_the_world_list_finds_a_town_by_any_of_its_latin_names():
    assert {"helsinki", "munich", "munchen", "monaco di baviera"} <= maps.world_known(
        ["helsinki", "munich", "munchen", "monaco di baviera", "no such town at all"])
    assert maps.world_places("München")[0]["name"] == "Munich"
    assert maps.world_places("nowhere at all, really") == []


@pytest.mark.parametrize("origin, destination, want", [
    ("Helsinki", "Espoo", "Their region can be built on this computer: ai-2 maps build europe/finland"),
    ("Nairobi", "Mombasa", "ai-2 maps build africa/kenya"),
    ("Toledo", "Talavera de la Reina", "ai-2 maps build europe/spain/castilla-la-mancha"),   # Spain, not Ohio
    ("Paris", "London", "lie in different map regions (Ile-de-France, Greater London)"),   # not Arkansas
    ("Kraków", "Zakopane", "Kraków, Województwo małopolskie and Zakopane"),                # no <br /> in the name
])
def test_with_no_region_the_route_names_the_region_to_build(tmp_path, monkeypatch, origin, destination, want):
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    with pytest.raises(maps.MapError) as got:
        maps.plan(origin, destination)
    assert want in str(got.value)


def test_two_regions_says_that_no_map_would_help_and_which_maps_are_here(tmp_path, monkeypatch):
    said = maps.two_regions("London, Greater London", "Madrid", ("Greater London", False), ("Madrid", True))
    assert said.startswith("London, Greater London and Madrid lie in different map regions (Greater London, Madrid). ")
    assert "only inside one region" in said and "building another map does not change that" in said
    assert said.endswith("Of the two, this computer has the map of Madrid.")
    assert maps.two_regions("A", "B", ("X", True), ("Y", True)).endswith("This computer has both maps.")
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    with pytest.raises(maps.MapError, match="This computer has neither of the two maps."):
        maps.plan("Paris", "London")


def test_one_town_the_list_knows_is_enough_and_none_keeps_the_old_message(tmp_path, monkeypatch):
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    with pytest.raises(maps.MapError, match="Nairobi, Kenya is outside every map region AI-2 has.*africa/kenya"):
        maps.plan("Nairobi", "Some hamlet nobody lists")
    with pytest.raises(maps.MapError, match="No map region is installed"):
        maps.plan("Some hamlet nobody lists", "Another one")


def test_a_place_of_an_installed_region_and_a_town_elsewhere(region, monkeypatch):
    """Burgos is found in the installed region (whose square outline sits at
    41.5, 1.0 in the test data); Helsinki only in the world list."""
    with pytest.raises(maps.MapError, match="lie in different map regions"):
        maps.plan("Burgos", "Helsinki")


def test_a_town_elsewhere_beats_buildings_of_its_name(region):
    """The installed lists know "Paris" only as buildings, so Paris the town is
    meant; typed as an answer writes it, the building is kept."""
    with pytest.raises(maps.MapError, match="Paris, Ile-de-France and London, Greater London lie in different"):
        maps.plan("Paris", "London")
    with pytest.raises(maps.MapError, match="Paris, Ile-de-France and Burgos, .* lie in different"):
        maps.plan("Paris", "Burgos")
    assert maps.resolve("Paris, Cantabria", region)["id"] == 13
    with pytest.raises(maps.MapError, match='"Reus" could be more than one place'):
        maps.resolve("Reus", region)            # its town is inside an installed region: still asked about


def test_the_tool_keeps_latin_names_only(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("world_places", "tools/world-places.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    line = "\t".join(["2643743", "London", "London", "Londres,Londra,Лондон,ロンドン", "51.50853", "-0.12574",
                      "P", "PPLC", "GB", "", "ENG", "", "", "", "8961989", "", "25", "Europe/London", "2024-01-01"])
    (row,) = tool.rows(line)
    assert row[:6] == (2643743, "London", 51.509, -0.126, "GB", 8961989)
    assert row[6] == ["london", "londra", "londres"], "Cyrillic and Japanese names left out"
    out = tmp_path / "w.sqlite"
    assert tool.write(line + "\n", out, source="test") == 1
    import sqlite3
    db = sqlite3.connect(out)
    assert sorted(k for (k,) in db.execute("SELECT key FROM names")) == ["london", "londra", "londres"]
    assert "GeoNames" in db.execute("SELECT value FROM meta WHERE key = 'credit'").fetchone()[0]


def test_coordinates_need_no_place_list():
    p = maps.resolve("42.42308, -3.68008", [])
    assert (p["lat"], p["lon"]) == (42.42308, -3.68008)
    with pytest.raises(maps.MapError, match="No map region is installed"):
        maps.resolve("Burgos", [])


def test_region_for_names_the_region_to_build(region, monkeypatch):
    a, b = maps.resolve("Burgos", region), maps.resolve("Vivar del Cid", region)
    assert maps.region_for(a, b, region)["id"] == "castilla-y-leon"
    outside = maps.resolve("Fuera", region)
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
    assert cli.main(["maps", "list"]) == 0
    assert "castilla-y-leon" in capsys.readouterr().out
    assert cli.main(["route", "Burgos", "Nowhere-at-all", "--no-gpx"]) == 1
    assert 'No place called "Nowhere-at-all"' in capsys.readouterr().err
    monkeypatch.setattr(maps, "plan", lambda *a, **k: dict(ROUTE))
    assert cli.main(["route", "a", "b", "--bike", "--json", "--no-gpx", "--no-picture"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["km"] == 10.24 and "points" not in out and out["gpx"] is None and out["picture"] is None
    assert cli.main(["maps", "remove", "castilla-y-leon"]) == 0
    assert "Removed" in capsys.readouterr().out and maps.installed() == []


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
