"""The picture of a route (ai2/routepicture.py): one SVG file drawn from
the route's own points and the region's place list."""
import json
import xml.etree.ElementTree as ET

import pytest

from ai2 import maps, routepicture
from test_maps import ROUTE, region  # noqa: F401  (the fake region fixture)

SVG = "{http://www.w3.org/2000/svg}"


def _route(**changes):
    r = dict(ROUTE)
    r.setdefault("towns", [])
    r.update(changes)
    return r


def _texts(svg: str) -> list[str]:
    return [t.text for t in ET.fromstring(svg).iter(SVG + "text")]


def test_the_picture_is_one_svg_with_the_ends_the_line_and_the_credits():
    svg = routepicture.svg(_route())
    root = ET.fromstring(svg)                       # well-formed XML, or this raises
    assert root.tag == SVG + "svg" and root.get("viewBox") == "0 0 1000 720" and root.get("width") == "100%"
    texts = _texts(svg)
    assert "A" in texts and "B" in texts and "N" in texts
    assert "Vivar del Cid" in texts and "Burgos" in texts, "both ends are named, without their province"
    assert any("10.2 km" in t for t in texts), "the sentence of the text answer is on the picture"
    assert any("OpenStreetMap" in t for t in texts) and any("2026-12-01" in t for t in texts)
    lines = list(root.iter(SVG + "polyline"))
    assert len(lines) == 2 and lines[0].get("points") == lines[1].get("points")


def test_names_with_xml_characters_do_not_break_the_file():
    svg = routepicture.svg(_route(**{"from": "Bar <A&B>, Here", "to": 'Café "Z"'},
                                  towns=[{"name": "R&D <Park>", "lat": ROUTE["points"][0][0] + 0.0005,
                                          "lon": ROUTE["points"][0][1] + 0.01, "population": 5}]))
    texts = _texts(svg)
    assert "Bar <A&B>" in texts and 'Café "Z"' in texts


def test_a_point_given_as_coordinates_keeps_both_numbers():
    texts = _texts(routepicture.svg(_route(**{"from": "42.34080, -3.70400"})))
    assert "42.34080, -3.70400" in texts


def test_both_ends_are_named_even_when_every_side_is_taken():
    # a route that turns back on itself around its start leaves no free side
    a = (42.0, -3.0)
    loop = [a, (42.0005, -3.0), (42.0005, -3.0008), (41.9995, -3.0008), (41.9995, -2.9992),
            (42.0005, -2.9992), (42.0003, -2.9999)]
    texts = _texts(routepicture.svg(_route(points=loop, km=0.4, **{"from": "Here", "to": "There"})))
    assert "Here" in texts and "There" in texts


def test_marks_come_at_round_steps_and_agree_with_the_distance():
    assert [routepicture.km_step(km) for km in (0.4, 6, 12, 13, 38.8, 140.9, 900)] == [0.5, 0.5, 1, 2, 5, 20, 100]
    points = [(42.0, -3.0 + i * 0.001) for i in range(1001)]       # a straight line east
    marks = routepicture.km_marks(points, 82.0)
    assert [km for km, _ in marks] == [10, 20, 30, 40, 50, 60, 70, 80]
    # the 40 km mark lies 40/82 of the way along
    assert marks[3][1][1] == pytest.approx(-3.0 + 40 / 82, abs=1e-3)
    assert routepicture.km_marks(points, 80.0)[-1][0] == 70, "no mark on top of the end"
    assert routepicture.km_marks([(42.0, -3.0)], 5) == [] and routepicture.km_marks(points, 0) == []


def test_the_scale_is_a_round_length_that_fits():
    assert routepicture.scale_bar(1.3) == (200, pytest.approx(200 / 1.3))
    assert routepicture.scale_bar(100)[0] == 20000
    assert routepicture.scale_bar(0.01)[0] == 50, "never shorter than the shortest step"


def test_thinning_keeps_the_ends_and_drops_what_cannot_be_seen():
    pixels = [(i * 0.1, 0.0) for i in range(1000)]
    thin = routepicture.thin(pixels)
    assert thin[0] == pixels[0] and thin[-1] == pixels[-1] and len(thin) < 120
    assert routepicture.thin(pixels[:2]) == pixels[:2]


def test_east_and_north_share_one_scale():
    f = routepicture.Frame([(60.0, 10.0), (60.1, 10.2)])           # far north, where meridians close in
    x0, y0 = f.xy(60.0, 10.0)
    x1, y1 = f.xy(60.1, 10.2)
    east_m, north_m = routepicture._meters((60.0, 10.0), (60.0, 10.2)), routepicture._meters((60.0, 10.0), (60.1, 10.0))
    assert (x1 - x0) / (y0 - y1) == pytest.approx(east_m / north_m, rel=0.01)
    south, west, north, east = f.bounds()
    assert south < 60.0 and north > 60.1 and west < 10.0 and east > 10.2


def test_towns_come_from_the_region_inside_the_drawing_largest_first(region):  # noqa: F811
    towns = routepicture.towns_near(region[0], [(41.15, 1.05), (41.35, 1.25)])
    names = [t["name"] for t in towns]
    assert names[0] == "Burgos" and "Vivar del Cid" in names
    assert "Fuera" not in names, "outside the drawing"
    assert "Paris" not in names, "a building is not a town"
    svg = routepicture.svg(_route(points=[(41.15, 1.05), (41.35, 1.25)], km=28.0, towns=towns,
                                  **{"from": "Reus", "to": "León"}))
    assert "Burgos" in _texts(svg) and "Vivar del Cid" in _texts(svg)


def test_a_town_at_an_end_is_not_named_twice():
    start = ROUTE["points"][0]
    svg = routepicture.svg(_route(towns=[{"name": "Vivar del Cid", "lat": start[0], "lon": start[1],
                                          "population": 100}]))
    assert _texts(svg).count("Vivar del Cid") == 1


def test_one_point_is_not_a_picture():
    with pytest.raises(ValueError):
        routepicture.svg(_route(points=ROUTE["points"][:1]))


def test_the_route_command_saves_it_beside_the_gpx(tmp_path, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(maps, "plan", lambda *a, **k: _route())
    assert cli.main(["route", "a", "b"]) == 0
    out = capsys.readouterr().out
    saved = sorted(p.name for p in (tmp_path / "ai2" / "routes").iterdir())
    assert len(saved) == 2 and saved[0].endswith(".gpx") and saved[1] == saved[0][:-4] + ".svg"
    assert f"Picture of the route: {tmp_path / 'ai2' / 'routes' / saved[1]}" in out

    assert cli.main(["route", "a", "b", "--gpx", str(tmp_path / "x" / "way.gpx"), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["picture"] == str(tmp_path / "x" / "way.svg") and "towns" not in data and "points" not in data
    ET.parse(data["picture"])

    assert cli.main(["route", "a", "b", "--no-gpx", "--json"]) == 0, "a picture without a GPX file"
    assert json.loads(capsys.readouterr().out)["picture"].endswith("-foot.svg")
    assert cli.main(["route", "a", "b", "--no-gpx", "--no-picture", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["picture"] is None


def test_chat_names_the_picture():
    from ai2 import chatroute
    text = chatroute.text_of({**{k: v for k, v in _route().items() if k not in ("points", "towns")},
                              "gpx": "/r/way.gpx", "picture": "/r/way.svg"})
    assert text.splitlines()[-1] == "Picture of the route: /r/way.svg"
