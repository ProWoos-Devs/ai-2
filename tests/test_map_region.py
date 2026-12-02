"""tools/build-map-region.py: the parts that need no download and no Valhalla."""
import importlib.util
import pathlib
import sqlite3
import tarfile
import zlib

import pytest

_spec = importlib.util.spec_from_file_location("build_map_region", "tools/build-map-region.py")
bmr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bmr)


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


def _row(gid, name, alt, lat, lon, cls="P", pop="0"):
    cols = [str(gid), name, name, alt, str(lat), str(lon), cls, "PPL", "ES", "", "55", "09",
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
        bmr.main(["spain", "ES", "--work", str(work), "--out", str(out)])
    with pytest.raises(SystemExit):
        bmr.main(["europe/spain/castilla-y-leon", "es", "--work", str(work), "--out", str(out)])
    assert not work.exists() and not out.exists()
