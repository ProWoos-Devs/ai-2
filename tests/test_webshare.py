"""`ai-2 share`: the pages over a real socket, and what they must not reach."""
import argparse
import ast
import http.client
import pathlib
import re
import sqlite3
import threading
import time
from urllib.parse import quote

import pytest
import yaml

from ai2 import cli, doc, pack, webshare


def vec(text):
    keys = ("madrid", "capital", "burn", "water", "secret", "x", "y", "z")
    return [1.0 if k in text.lower() else 0.05 for k in keys]


def add_pack(name, topics, title=None, **more):
    conn = doc.open_store(doc.index_path(name))
    doc.set_store_model(conn, "nomic-embed-text-v1.5", 8)
    for document, parts in topics.items():
        doc.add_document(conn, document, document, parts, [vec(p) for p in parts], words=9, pages=[(1, 1)] * len(parts))
    conn.close()
    manifest = {"id": name, "title": title or name, "version": "2026-12-01", "license": "MIT",
                "attribution": "Made by somebody.", "format": 1, "languages": ["en"], **more}
    pathlib.Path(doc.index_path(name)).with_name("manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def add_own(collection, document, text):
    """A document of the person's own, indexed the way `ai-2 doc index` does."""
    conn = doc.open_store(doc.index_path(collection))
    doc.set_store_model(conn, "nomic-embed-text-v1.5", 8)
    doc.add_document(conn, document, f"/home/me/{document}", [text], [vec(text)], words=4)
    conn.close()


@pytest.fixture
def packs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("AI2_SYSTEM_DOC_DIR", str(tmp_path / "system"))
    add_pack("everyday", {"spain.txt": ["Spain\n\nThe capital of Spain is Madrid.\n\nMONEY\n\nThe euro is used."],
                          "start-here.txt": ["Start here\n\nWhat this is."]}, "Everyday Reference",
             sources=[{"file": "spain.txt", "url": "https://example.org/spain"}])
    add_pack("first-aid", {"burns.txt": ["Burns\n\nCool a burn under running water."]}, "First Aid")
    add_own("my-notes", "private.txt", "My secret notes.")
    return tmp_path


class Site:
    def __init__(self, embed=None, **limits):
        self.asked = []

        def counted(model_id, text):
            self.asked.append(text)
            return (embed or (lambda m, t: vec(t)))(model_id, text)
        self.server = webshare.serve("127.0.0.1", 0, webshare.Library(), counted)
        for name, value in limits.items():
            setattr(self.server.searches, name, value)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def ask(self, path, method="GET", lang="en"):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=20)
        try:
            c.request(method, path, headers={"Accept-Language": lang})
            r = c.getresponse()
            return r.status, r.read().decode(), r.headers
        finally:
            c.close()

    def get(self, path, lang="en"):
        return self.ask(path, lang=lang)[:2]


def until(true, seconds=10):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


# --------------------------------------------------------------- reading

def test_the_first_page_searches_and_browses(packs):
    with Site() as site:
        status, home = site.get("/")
    assert status == 200
    assert home.index('name="q"') < home.index("Browse Knowledge Packs") < home.index('href="/pack/everyday"')
    assert 'href="/pack/first-aid"' in home and "my-notes" not in home


def test_a_knowledge_pack_lists_its_topics_start_here_first(packs):
    with Site() as site:
        status, page = site.get("/pack/everyday")
    assert status == 200 and page.index(">Start here<") < page.index(">Spain<")
    assert "Made by somebody." in page


def test_a_topic_is_whole_with_its_source_and_license(packs):
    with Site() as site:
        status, page = site.get("/pack/everyday/spain.txt")
    assert status == 200 and page.count("<h1>Spain</h1>") == 1 and "<p>Spain</p>" not in page
    assert "<p>The capital of Spain is Madrid.</p>" in page and "<h2>MONEY</h2>" in page
    assert "https://example.org/spain" in page and "(MIT)" in page and "Made by somebody." in page


def test_the_pages_speak_the_language_of_the_browser(packs):
    with Site() as site:
        assert '<html lang="es">' in site.get("/", lang="fr;q=0.9,es-MX;q=0.8,en;q=0.1")[1]
        assert "Wissenspakete ansehen" in site.get("/", lang="de")[1]
        assert "Browse Knowledge Packs" in site.get("/", lang="en-US,es;q=0.5")[1]


def test_search_gives_the_passages_and_no_model_has_a_part(packs):
    with Site() as site:
        status, page = site.get("/search?q=" + quote("How do I cool a burn?"))
    assert status == 200 and "Cool a burn under running water." in page
    assert 'href="/pack/first-aid/burns.txt"' in page and "http-equiv" not in page
    assert "secret" not in page


def test_a_passage_from_the_middle_of_a_topic_shows_that_it_is_one(packs):
    add_pack("steps", {"boil.txt": ["Boiling\n\n1. Fill the pot.", "2. Heat the water."]})
    with Site() as site:
        assert "<p>… 2. Heat the water.</p>" in site.get("/search?q=water")[1]
        first = site.get("/search?q=capital")[1]
        assert "<p>Spain</p>" in first and "… Spain" not in first


def test_an_empty_question_asks_for_one(packs):
    with Site() as site:
        assert "Type a question" in site.get("/search?q=+")[1] and site.asked == []


# --------------------------------------------------------------- privacy

def test_documents_of_ones_own_are_never_reached(packs):
    with Site() as site:
        for path in ("/pack/my-notes", "/pack/my-notes/private.txt", "/pack/..%2Fmy-notes", "/pack/%2e%2e/x",
                     "/pack/everyday/..%2F..%2Fmy-notes%2Findex.sqlite", "/chat", "/conversations", "/etc/passwd",
                     "/pack/everyday/private.txt", "//pack/my-notes", "/pack/", "/collections", "/pack/a\x00b".replace("\x00", "%00")):
            status, page = site.get(path)
            assert status == 404 and "secret" not in page, path
        assert "My secret notes" not in site.get("/search?q=secret")[1]


def test_a_pack_an_older_ai2_put_documents_into_is_left_out(packs):
    """AI-2 up to 0.39.0 indexed a person's documents into installed Knowledge
    Packs, so a manifest does not show that everything there may be read."""
    add_own("everyday", "diary.txt", "My secret diary.")
    library = webshare.Library()
    assert library.names == ["first-aid"] and "diary.txt" in library.held["everyday"]
    with Site() as site:
        assert "everyday" not in site.get("/")[1]
        for path in ("/pack/everyday", "/pack/everyday/diary.txt", "/pack/everyday/spain.txt"):
            assert site.get(path)[0] == 404
        page = site.get("/search?q=secret+diary")[1]
        assert "My secret" not in page and "diary.txt" not in page


def test_one_indexed_over_a_topic_of_the_pack_leaves_it_out_too(packs):
    add_own("everyday", "spain.txt", "My secret trip to Spain.")
    assert "everyday" in webshare.Library().held


def test_a_document_added_while_sharing_takes_the_pack_away(packs):
    with Site() as site:
        assert "Madrid" in site.get("/search?q=capital")[1]
        add_own("everyday", "diary.txt", "My secret diary, capital.")
        assert "everyday" not in site.get("/")[1]
        page = site.get("/search?q=capital")[1]                 # not the answer kept from before
        assert "Madrid" not in page and "secret" not in page
        assert site.get("/pack/everyday/spain.txt")[0] == 404


def test_a_pack_installed_while_sharing_is_not_shared_by_itself(packs):
    with Site() as site:
        add_pack("later", {"a.txt": ["Later"]})
        assert site.get("/pack/later")[0] == 404 and "later" not in site.get("/")[1]


def test_a_pack_that_cannot_be_read_is_left_out(packs):
    pathlib.Path(doc.index_path("everyday")).write_bytes(b"not a database, " * 100)
    assert "everyday" in webshare.Library().held


def test_nothing_of_the_chat_is_loaded():
    source = pathlib.Path(webshare.__file__).read_text(encoding="utf-8")
    names = {a.name for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert not names & {"gopher", "chatstore", "chatterm", "chatroute", "runner", "cli", "open_store"}
    assert "open_store(" not in source


def test_indexes_are_opened_for_reading_only(packs, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("opened for writing")
    monkeypatch.setattr(doc, "open_store", refuse)
    before = pathlib.Path(doc.index_path("everyday")).read_bytes()
    with Site() as site:
        assert site.get("/pack/everyday/spain.txt")[0] == 200
        assert "Madrid" in site.get("/search?q=capital")[1]
    assert pathlib.Path(doc.index_path("everyday")).read_bytes() == before


# ------------------------------------------------------------- plain HTML

def test_text_from_a_pack_or_a_question_is_never_markup(packs):
    bad = "<script>alert(1)</script>"
    add_pack("odd", {'a"b<i>.txt': [f"{bad}\n\n{bad} burn"]}, title=bad, attribution=bad, license=bad,
             languages=['"><script>'], sources=[{"file": 'a"b<i>.txt', "url": 'javascript:"<b>'}])
    with Site() as site:
        pages = [site.get(p)[1] for p in ("/", "/pack/odd", "/pack/odd/" + quote('a"b<i>.txt'), "/search?q=burn",
                                          "/search?q=" + quote('"><script>x</script>'))]
    assert all("<script" not in p and "<i>" not in p and "<b>" not in p for p in pages)
    assert "&lt;script&gt;" in pages[2]


def test_no_script_and_nothing_from_elsewhere(packs):
    with Site() as site:
        for path in ("/", "/pack/everyday", "/pack/everyday/spain.txt", "/search?q=capital"):
            status, page, headers = site.ask(path)
            assert not re.search(r"<(script|img|link|iframe)|\son\w+=", page)
            assert all(u.startswith("/") for u in re.findall(r'(?:href|src|action)="([^"]*)"', page))
            assert headers["Content-Security-Policy"].startswith("default-src 'none'")
            assert headers["X-Content-Type-Options"] == "nosniff"


def test_only_reading_is_possible(packs):
    with Site() as site:
        status, page, _ = site.ask("/", method="HEAD")
        assert status == 200 and page == ""
        for method in ("POST", "PUT", "DELETE"):
            assert site.ask("/", method=method)[0] == 501


# -------------------------------------------------------------- the queue

@pytest.fixture
def slow(monkeypatch):
    """A search model that waits until it is told to go on."""
    monkeypatch.setattr(webshare, "ANSWER_WAIT", 0.05)
    go = threading.Event()

    def embed(model_id, text):
        assert go.wait(20)
        return vec(text)
    embed.go = go
    yield embed
    go.set()


def test_reading_goes_on_during_a_search_and_the_page_waits(packs, slow):
    with Site(slow) as site:
        status, page = site.get("/search?q=capital")
        assert status == 200 and '<meta http-equiv="refresh"' in page and "Searching" in page
        started = time.monotonic()
        assert site.get("/pack/everyday/spain.txt")[0] == 200
        assert time.monotonic() - started < 5
        assert "Searches before yours: 1" in site.get("/search?q=burn")[1]
        slow.go.set()
        until(lambda: "Madrid" in site.get("/search?q=capital")[1])
        assert "http-equiv" not in site.get("/search?q=capital")[1]


def test_the_same_question_is_looked_up_once(packs, slow):
    with Site(slow) as site:
        threads = [threading.Thread(target=site.get, args=(f"/search?q={q}",))
                   for q in ("capital", "Capital", "+capital++", "CAPITAL") * 5]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        slow.go.set()
        until(lambda: "Madrid" in site.get("/search?q=capital")[1])
        assert len(site.asked) == 1


def test_a_full_line_says_so_and_reading_goes_on(packs, slow):
    with Site(slow, limit=2, per_reader=9) as site:
        site.get("/search?q=one")
        until(lambda: site.asked)
        assert [site.get(f"/search?q={q}")[0] for q in ("two", "three", "four")] == [200, 200, 503]
        assert "Many people are searching" in site.get("/search?q=four")[1]
        assert site.get("/search?q=two")[0] == 200              # its place in the line is kept
        assert site.get("/")[0] == 200


def test_one_device_cannot_fill_the_line(packs, slow):
    with Site(slow, per_reader=1) as site:
        site.get("/search?q=one")
        until(lambda: site.asked)
        assert [site.get(f"/search?q={q}")[0] for q in ("two", "three")] == [200, 503]


def test_a_question_nobody_waits_for_is_dropped(packs, slow, monkeypatch):
    with Site(slow) as site:
        site.get("/search?q=one")
        until(lambda: site.asked)
        site.get("/search?q=two")
        monkeypatch.setattr(webshare, "ABANDONED", 0.0)
        slow.go.set()
        until(lambda: site.server.searches._now is None and not site.server.searches._line)
        assert site.asked == ["one"]


def test_a_search_that_fails_is_said_and_tried_again(packs, monkeypatch):
    monkeypatch.setattr(webshare, "KEPT_INCOMPLETE", 0.0)
    broken = [True]

    def embed(model_id, text):
        if broken[0]:
            raise RuntimeError("the embedding server did not start")
        return vec(text)
    with Site(embed) as site:
        assert "Search is not available right now" in site.get("/search?q=capital")[1]
        broken[0] = False
        assert "Madrid" in site.get("/search?q=capital")[1]


def test_a_search_that_breaks_does_not_end_the_others(packs, monkeypatch):
    find = webshare.look_up
    monkeypatch.setattr(webshare, "look_up", lambda library, embed, resident, q:
                        1 / 0 if q == "bad" else find(library, embed, resident, q))
    with Site() as site:
        assert "not available" in site.get("/search?q=bad")[1]
        assert "Madrid" in site.get("/search?q=capital")[1]


# ------------------------------------------------- the address and the command

@pytest.mark.parametrize("address", ["0.0.0.0", "8.8.8.8", "::", "example.org", "", "224.0.0.1"])
def test_only_one_address_of_a_local_network(packs, address):
    assert webshare.address_problem(address)
    with pytest.raises(ValueError):
        webshare.serve(address, 0, webshare.Library(), None)


def test_local_addresses_are_accepted():
    assert [webshare.address_problem(a) for a in ("192.168.1.20", "10.42.0.1", "172.16.0.9", "127.0.0.1")] == [None] * 4


def run(monkeypatch, found, host=None):
    """The command as far as serving, which ends at once as with Ctrl-C."""
    used = []

    class Fake:
        def __init__(self, address, port):
            self.server_address = (address, port)
            used.append(address)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            used.append("closed")
    monkeypatch.setattr(webshare, "addresses", lambda: found)
    monkeypatch.setattr(webshare, "serve", lambda host, port, *a: Fake(host, port))
    code = cli.cmd_share(argparse.Namespace(host=host, port=webshare.PORT, wait=1))
    return code, used


def test_the_command_names_the_address_the_packs_and_who_can_read(packs, monkeypatch, capsys):
    code, used = run(monkeypatch, [("wlan0", "192.168.1.20")])
    out = capsys.readouterr().out
    assert code == 0 and used == ["192.168.1.20", "closed"]
    assert "http://192.168.1.20:7080/" in out and "Everyday Reference" in out and "First Aid" in out
    assert "Everyone who can reach that address can read" in out and "my-notes" not in out


def test_two_networks_have_to_be_chosen_between(packs, monkeypatch, capsys):
    two = [("wlan0", "192.168.1.20"), ("eth0", "10.0.0.5")]
    assert run(monkeypatch, two) == (1, [])
    assert "ai-2 share --host 10.0.0.5" in capsys.readouterr().err
    assert run(monkeypatch, two, host="10.0.0.5")[0] == 0


def test_no_network_and_all_networks_are_refused(packs, monkeypatch):
    assert run(monkeypatch, []) == (1, [])
    assert run(monkeypatch, [], host="0.0.0.0") == (1, [])


def test_the_command_says_which_pack_is_left_out_and_what_to_do(packs, monkeypatch, capsys):
    add_own("everyday", "diary.txt", "My secret diary.")
    monkeypatch.setattr(pack, "catalog_entry", lambda i: {"id": i} if i == "everyday" else None)
    assert run(monkeypatch, [("wlan0", "192.168.1.20")])[0] == 0
    said = capsys.readouterr()
    assert "Not shared: everyday" in said.err and "diary.txt" in said.err
    assert "ai-2 knowledge install everyday" in said.err and "Everyday Reference" not in said.out


def test_nothing_to_share_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("AI2_SYSTEM_DOC_DIR", str(tmp_path / "system"))
    assert run(monkeypatch, [("wlan0", "192.168.1.20")]) == (1, [])


def test_the_default_port_is_the_one_of_the_module():
    assert "default=7080" in pathlib.Path(cli.__file__).read_text(encoding="utf-8") and webshare.PORT == 7080
