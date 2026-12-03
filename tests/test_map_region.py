"""Building a map region (ai2/mapbuild.py and tools/build-map-region.py):
the parts that need no download and no Valhalla."""
import importlib.util
import pathlib
import sqlite3
import tarfile
import zlib

import pytest

from ai2 import mapbuild as bmr

_spec = importlib.util.spec_from_file_location("build_map_region", "tools/build-map-region.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def test_fold_makes_one_key_for_the_ways_a_name_is_typed():
    assert bmr.fold("Vivar del Cid") == bmr.fold("VIVAR-DEL-CID") == "vivar del cid"
    assert bmr.fold("León") == "leon" and bmr.fold("Kraków") == "krakow"
    assert bmr.fold("Straße") == "strasse"
    assert bmr.fold("  A Coruña / La Coruña ") == "a coruna la coruna"


POLY = """region
1
   0.0 0.0
   10.0 0.0
   10.0 10.0
   0.0 10.0
END
!hole
   4.0 4.0
   6.0 4.0
   6.0 6.0
   4.0 6.0
END
2
   20.0 20.0
   22.0 20.0
   22.0 22.0
END
END
"""


def test_outline_with_a_hole_and_a_second_area():
    rings = bmr.read_poly(POLY)
    assert len(rings) == 3
    assert bmr.point_in_poly(1, 1, rings)
    assert not bmr.point_in_poly(5, 5, rings), "inside the hole"
    assert bmr.point_in_poly(21.5, 20.5, rings), "inside the second area"
    assert not bmr.point_in_poly(15, 15, rings)


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(num, value):
    if isinstance(value, int):
        return _varint(num << 3) + _varint(value)
    return _varint(num << 3 | 2) + _varint(len(value)) + value


def test_map_date_read_from_the_pbf_header(tmp_path):
    header_block = _field(4, b"OsmSchema-V0.6") + _field(16, b"osmium") + _field(32, 1764633600)
    raw = zlib.compress(header_block)
    blob = _field(2, len(header_block)) + _field(3, raw)
    blob_header = _field(1, b"OSMHeader") + _field(3, len(blob))
    pbf = tmp_path / "x.osm.pbf"
    pbf.write_bytes(len(blob_header).to_bytes(4, "big") + blob_header + blob)
    assert bmr.pbf_timestamp(pbf) == 1764633600
    no_ts = _field(4, b"OsmSchema-V0.6")
    blob = _field(1, no_ts)
    blob_header = _field(1, b"OSMHeader") + _field(3, len(blob))
    pbf.write_bytes(len(blob_header).to_bytes(4, "big") + blob_header + blob)
    assert bmr.pbf_timestamp(pbf) is None


def _row(gid, name, alt, lat, lon, cls="P", pop="0", code="PPL"):
    cols = [str(gid), name, name, alt, str(lat), str(lon), cls, code, "ES", "", "55", "09",
            "", "", pop, "", "800", "Europe/Madrid", "2026-01-01"]
    return "\t".join(cols) + "\n"


def test_place_list_keeps_every_name_and_marks_the_region(tmp_path):
    rings = bmr.read_poly(POLY)
    lines = [_row(1, "Vivar del Cid", "Bivar,VIVAR DEL CID", 1, 1, pop="300"),
             _row(2, "Hueco", "", 5, 5),            # in the hole
             _row(3, "Fuera", "", 15, 15, cls="T"),
             "broken line\n"]
    db_path = tmp_path / "places.sqlite"
    counts = bmr.build_places(lines, db_path, rings)
    assert counts == {"places": 3, "names": 4, "places_in_region": 1}
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT id FROM names WHERE key = ?", (bmr.fold("vivar-del-cid"),)).fetchall() == [(1,)]
    assert db.execute("SELECT id FROM names WHERE key = 'bivar'").fetchall() == [(1,)]
    assert dict(db.execute("SELECT id, in_region FROM places")) == {1: 1, 2: 0, 3: 0}


def test_the_main_language_is_the_first_one_geonames_gives():
    info = ("#ISO\tISO3\n"
            + "\t".join(["ES", "ESP", "724", "SP", "Spain", "Madrid", "1", "1", "EU", ".es", "EUR", "Euro",
                          "34", "#####", "", "es-ES,ca,gl,eu,oc", "2510769", "PT", ""]) + "\n"
            + "\t".join(["DE", "DEU", "276", "GM", "Germany", "Berlin", "1", "1", "EU", ".de", "EUR", "Euro",
                          "49", "#####", "", "de", "2921044", "AT", ""]) + "\n")
    assert bmr.main_language(info, "ES") == "es"
    assert bmr.main_language(info, "DE") == "de"
    with pytest.raises(ValueError):
        bmr.main_language(info, "FR")


def _alt(gid, lang, name, pref="", short="", colloquial="", historic=""):
    return "\t".join(["1", str(gid), lang, name, pref, short, colloquial, historic, "", ""]) + "\n"


def test_region_names_in_the_main_language_short_first():
    lines = [_alt(1, "es", "Comunidad Autónoma de Andalucía", pref="1"),
             _alt(1, "es", "Andalucía", short="1"),
             _alt(1, "en", "Andalusia", pref="1", short="1"),
             _alt(2, "es", "Islas Baleares", short="1"),
             _alt(2, "es", "Baleares", short="1"),
             _alt(3, "es", "Asturias", pref="1"),
             _alt(3, "es", "Principado de Asturias"),
             _alt(4, "es", "Reino de Aragón", pref="1", short="1", historic="1"),
             _alt(4, "es", "Aragón", short="1"),
             _alt(5, "es", "Islas Afortunadas", short="1", colloquial="1"),
             _alt(6, "es", "Sevilla"),
             "broken\n"]
    assert bmr.admin_names(lines, "es") == {1: "Andalucía", 2: "Baleares", 3: "Asturias", 4: "Aragón"}


def test_only_regions_and_provinces_take_the_local_name(tmp_path):
    lines = [_row(1, "Andalusia", "Andalucia", 1, 1, cls="A", code="ADM1"),
             _row(2, "Province of Córdoba", "", 1, 1, cls="A", code="ADM2"),
             _row(3, "Mairena del Aljarafe", "", 1, 1),
             _row(4, "Málaga", "", 1, 1, cls="A", code="ADM3")]
    local = {1: "Andalucía", 2: "Córdoba", 3: "Aljarafe", 4: "Malaga town"}
    db_path = tmp_path / "places.sqlite"
    bmr.build_places(lines, db_path, None, local)
    db = sqlite3.connect(db_path)
    assert dict(db.execute("SELECT id, name FROM places")) == {
        1: "Andalucía", 2: "Córdoba", 3: "Mairena del Aljarafe", 4: "Málaga"}
    assert db.execute("SELECT id FROM names WHERE key = 'andalusia'").fetchall() == [(1,)], "old name still found"
    assert db.execute("SELECT id FROM names WHERE key = 'cordoba'").fetchall() == [(2,)]


def test_tar_bytes_depend_only_on_the_contents(tmp_path):
    for d in ("a", "b"):
        tiles = tmp_path / d / "tiles"
        (tiles / "2" / "000").mkdir(parents=True)
        (tiles / "2" / "000" / "1.gph").write_bytes(b"one")
        (tiles / "0").mkdir()
        (tiles / "0" / "2.gph").write_bytes(b"two")
        bmr.deterministic_tar(tmp_path / d / "t.tar", bmr.tile_members(tiles))
    a, b = (tmp_path / d / "t.tar" for d in ("a", "b"))
    assert a.read_bytes() == b.read_bytes()
    with tarfile.open(a) as t:
        assert t.getnames() == ["0/2.gph", "2/000/1.gph"]
        assert {m.mtime for m in t.getmembers()} == {bmr.EPOCH}


def test_arguments_are_checked_before_anything_is_downloaded(tmp_path):
    work, out = tmp_path / "work", tmp_path / "out"
    with pytest.raises(SystemExit):
        tool.main(["spain", "ES", "--work", str(work), "--out", str(out)])
    with pytest.raises(SystemExit):
        tool.main(["europe/spain/castilla-y-leon", "es", "--work", str(work), "--out", str(out)])
    assert not work.exists() and not out.exists()


def test_geofabrik_addresses_follow_its_folder_layout():
    assert bmr.geofabrik_urls("europe/spain/madrid") == {
        "extract": "https://download.geofabrik.de/europe/spain/madrid/madrid-latest.osm.pbf",
        "md5": "https://download.geofabrik.de/europe/spain/madrid/madrid-latest.osm.pbf.md5",
        "outline": "https://download.geofabrik.de/europe/spain/madrid/madrid.poly"}


def _redirect(old, new):
    import urllib.request
    req = urllib.request.Request(old, headers=bmr.UA)
    return bmr.SameHostHttps().redirect_request(req, None, 307, "Temporary Redirect", {}, new)


def test_a_redirect_to_plain_http_on_the_same_host_is_taken_over_https():
    """What Geofabrik answers for -latest.osm.pbf since 2026-12."""
    got = _redirect("https://download.geofabrik.de/europe/spain/madrid/madrid-latest.osm.pbf",
                    "http://download.geofabrik.de/europe/spain/madrid/madrid-261201.osm.pbf")
    assert got.full_url == "https://download.geofabrik.de/europe/spain/madrid/madrid-261201.osm.pbf"


@pytest.mark.parametrize("new", [
    "https://mirror.example.org/europe/spain/madrid/madrid-261201.osm.pbf",
    "http://download.geofabrik.de.example.org/madrid.osm.pbf",
    "ftp://download.geofabrik.de/madrid.osm.pbf",
])
def test_a_redirect_to_another_host_or_scheme_is_refused(new):
    import urllib.error
    with pytest.raises(urllib.error.URLError, match="refused"):
        _redirect("https://download.geofabrik.de/europe/spain/madrid/madrid-latest.osm.pbf", new)


def test_only_https_addresses_are_fetched():
    import urllib.error
    with pytest.raises(urllib.error.URLError, match="only https"):
        bmr.open_url("http://download.geofabrik.de/index-v1.json")
