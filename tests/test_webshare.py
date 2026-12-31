"""`ai-2 share`: the pages over a real socket, and what they must not reach."""
import argparse
import ast
import http.client
import pathlib
import re
import socket
import sqlite3
import subprocess
import threading
import time
from urllib.parse import quote, urlencode

import pytest
import yaml

from ai2 import cli, doc, pack, packsearch, webshare


def vec(text):
    keys = ("madrid", "capital", "burn", "water", "secret", "x", "y", "z")
    return [1.0 if k in text.lower() else 0.05 for k in keys]


def add_pack(name, topics, title=None, **more):
    conn = doc.open_store(doc.index_path(name))
    doc.set_store_model(conn, "nomic-embed-text-v1.5", 8)
    for document, parts in topics.items():
        doc.add_document(conn, document, document, parts, [vec(p) for p in parts], words=9)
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

    def search(self, question, lang="en", **choice):
        """The form sent, and the page it leads to: (status, page)."""
        return self.get(self.found(question, **choice), lang)

    def found(self, question, **choice):
        return self.send("/search", q=question, **choice)

    def send(self, path, **form):
        """A form sent, and the address it leads to."""
        c = http.client.HTTPConnection(*self.server.server_address, timeout=20)
        try:
            c.request("POST", path, body=urlencode(form),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
            r = c.getresponse()
            r.read()
            assert r.status == 303
            return r.headers["Location"]
        finally:
            c.close()

    def find(self, query, pack=None, lang="en", **choice):
        """Find in titles, in everything or in one Knowledge Pack: (status, page)."""
        return self.get(self.send(f"/pack/{quote(pack, safe='')}/find" if pack else "/find", q=query, **choice), lang)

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


@pytest.fixture
def more(packs):
    """Beside First Aid (medicine) and Everyday Reference (places), both in English:"""
    add_pack("real8-finanzas-es", {"agua.txt": ["Agua\n\nwater capital en español."]}, "Finanzas", languages=["es"])
    add_pack("club", {"water.txt": ["Water\n\nwater of the club."]}, "Our club", languages=["fr"])
    add_pack("both", {"y.txt": ["Both\n\ny z"]}, "Two languages", languages=["en-US", "es"])


def listed(page):
    return re.findall(r'<h3>([^<]*)|href="/pack/([^"/]*)"', page)


def test_the_list_is_by_category_with_the_languages_by_name(more):
    with Site() as site:
        home = site.get("/")[1]
    assert [a or b for a, b in listed(home)] == [
        "Economics, business and work", "real8-finanzas-es", "Medicine and health", "first-aid", "Places", "everyday",
        "Other Knowledge Packs", "club", "both"]
    assert ">Finanzas (Español)<" in home and ">First Aid (English)<" in home and ">Our club (fr)<" in home
    assert ">Two languages (English, Español)<" in home


def test_a_language_shows_its_knowledge_packs_only(more):
    with Site() as site:
        links = re.findall(r'href="(/\?language=[^"]*)"', site.get("/")[1])
        spanish, unknown = site.get("/?language=es")[1], site.get("/?language=%3Cscript%3E&x=1&y=2")[1]
    assert links == ["/?language=en", "/?language=es", "/?language=fr"]
    assert [b for _, b in listed(spanish) if b] == ["real8-finanzas-es", "both"]
    assert ">Finanzas<" in spanish and ">Two languages (English, Español)<" in spanish
    assert '<strong><span lang="es">Español</span></strong>' in spanish and '<a href="/">All languages</a>' in spanish
    assert '<option value="es" selected>' in spanish            # and the search starts with it
    assert len([b for _, b in listed(unknown) if b]) == 5 and "script" not in unknown


def test_with_one_language_or_category_there_is_nothing_to_choose(packs):
    with Site() as site:
        home = site.get("/")[1]
        assert "?language=" not in home and 'name="language"' not in home and "(English)" not in home
        assert home.count("<select") == 1 and 'name="category"' in home


def test_a_choice_that_cannot_be_seen_does_not_hide_anything(packs):
    add_pack("plain", {"water.txt": ["Water\n\nwater of no language."]}, "No language", languages=[])
    with Site() as site:                            # English is the only language, so there is no list of them
        assert "No language" in site.get("/?language=en")[1]
        assert "/pack/plain/" in site.search("water", language="en")[1]


@pytest.mark.parametrize("choice", [{"language": "es"}, {"category": "06"}])
def test_a_search_does_not_switch_to_unrelated_packs_when_its_choice_disappears(packs, choice):
    add_pack("real8-finanzas-es", {"agua.txt": ["Agua\n\nwater en español."]}, "Finanzas", languages=["es"])
    with Site() as site:
        result = site.found("water", **choice)
        assert "/pack/real8-finanzas-es/" in site.get(result)[1]
        asked = len(site.asked)
        for name in ("real8-finanzas-es", "everyday"):
            pathlib.Path(doc.index_path(name)).unlink()
        for path in (result, site.found("another question", **choice)):
            page = site.get(path)[1]
            assert "No Knowledge Pack here is in that language and category" in page
            assert "/pack/first-aid/" not in page
        assert len(site.asked) == asked


def test_a_search_can_be_narrowed_and_the_page_keeps_the_choice(more):
    def hits(page):
        return re.findall(r'<h2[^>]*><a href="/pack/([^/"]*)/', page)
    with Site() as site:
        assert set(hits(site.search("water")[1])) == {"first-aid", "real8-finanzas-es", "club"}
        assert set(hits(site.search("water", language="es")[1])) == {"real8-finanzas-es", "both"}
        page = site.search("water", language="en", category="13")[1]
        assert hits(page) == ["first-aid"]
        assert '<option value="en" selected>' in page and '<option value="13" selected>Medicine and health<' in page
        assert hits(site.search("water", category="other")[1])[0] == "club"
        assert len(site.asked) == 4                             # the same words, not the same search


def test_a_choice_that_nothing_matches_says_so_and_asks_no_model(more):
    with Site() as site:
        for choice in ({"language": "fr", "category": "13"}, {"language": '"><script>'}, {"category": "99" * 100}):
            status, page = site.search("water", **choice)
            assert status == 200 and "is in that language and category" in page and "<script" not in page
        assert site.asked == []


def test_the_question_and_the_choice_are_not_in_the_address(more):
    with Site() as site:
        assert re.fullmatch(r"/found/[\w-]{12}", site.found("water", language="es", category="06"))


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
        status, page = site.search("How do I cool a burn?")
    assert status == 200 and "Cool a burn under running water." in page
    assert 'href="/pack/first-aid/burns.txt"' in page and "http-equiv" not in page
    assert "secret" not in page


def test_a_passage_from_the_middle_of_a_topic_shows_that_it_is_one(packs):
    add_pack("steps", {"boil.txt": ["Boiling\n\n1. Fill the pot.", "2. Heat the water."]})
    with Site() as site:
        assert "<p>… 2. Heat the water.</p>" in site.search("water")[1]
        first = site.search("capital")[1]
        assert "<p>Spain</p>" in first and "… Spain" not in first


def test_results_say_where_they_start_and_where_they_come_from(packs):
    add_pack("steps", {"boil.txt": ["Boiling\n\n1. Fill the pot.", "2. Heat the water."]}, "Steps",
             sources=[{"file": "boil.txt", "url": "https://example.org/boil?a=1&b=<2>"}])
    with Site() as site:
        page = site.search("water")[1]
    hit = next(h for h in page.split('<div class="hit">') if "Heat the water" in h)
    assert hit.index("starts partway") < hit.index("Read the complete topic") < hit.index("… 2. Heat")
    assert "Steps: boil.txt, part 2 of 2" in hit and "https://example.org/boil?a=1&amp;b=&lt;2&gt;" in hit


def test_the_passage_and_its_source_are_the_ones_gopher_shows(packs):
    """The page showed the topic's short answer where Gopher shows the passage,
    and left out the source (review of 2026-12-26)."""
    from ai2 import gopher
    first = "Conquest\n\nSearch terms, burn, water."
    add_pack("history", {"peru.txt": [first, "Search terms, burn, water.\n\nSHORT ANSWER\n\nIt was long.\n\nMORE\n\nText."]}, "History",
             sources=[{"file": "peru.txt", "url": "https://example.org/peru"}])
    conn = doc.open_store(doc.index_path("history"))
    assert doc.short_answer(conn, "peru.txt")
    conn.close()
    menus = gopher.Menus(gopher.Library(False), lambda model, text: vec(text), "127.0.0.1", 7071)
    menu = menus.search_all("burn water")
    with Site() as site:
        page = site.search("burn water")[1]
    for text in ("Search terms, burn, water.", "History: peru.txt, part 1 of 2", "https://example.org/peru"):
        assert text in menu and text in page
    assert "It was long." not in menu and "It was long." not in page


def test_two_search_models_give_the_topics_in_the_order_of_gopher(packs):
    """The page lists Knowledge Packs by title and Gopher by name, and with a
    group too small to weigh that decided the third topic (review of 2026-12-26)."""
    from ai2 import gopher
    for name, title, model in (("a-large", "Zebra", "nomic-embed-text-v2-moe"), ("b-small", "Apple", "nomic-embed-text-v1.5")):
        parts = 60 if name == "a-large" else 3
        add_pack(name, {f"{name}-{n}.txt": [f"{name} {n} " + "burn " * (n < 3)] for n in range(parts)}, title)
        conn = doc.open_store(doc.index_path(name))
        doc.set_store_model(conn, model, 8)
        conn.close()
    for name in ("everyday", "first-aid"):
        doc.remove_collection(name)
    menu = gopher.Menus(gopher.Library(False), lambda model, text: vec(text), "127.0.0.1", 7071).search_all("burn")
    with Site() as site:
        home, page = site.get("/")[1], site.search("burn")[1]
    assert home.index("Apple") < home.index("Zebra")
    want = re.findall(r"/doc/[^/]+/(\S+)", menu)
    assert len(want) == 3 and {w[0] for w in want} == {"a", "b"}
    assert re.findall(r'<h2[^>]*><a href="/pack/[^/]+/([^"]+)"', page) == want


def test_a_question_is_not_in_an_address_or_a_title(packs):
    """Those are what a browser keeps in its history, on a tablet of a whole class too."""
    with Site() as site:
        address = site.found("my private question")
        assert re.fullmatch(r"/found/[\w-]+", address)
        page = site.get(address)[1]
        assert "private" not in re.search("<title>(.*?)</title>", page)[1]
        assert 'method="post"' in page and 'autocomplete="off"' in page
        assert "private" not in " ".join(re.findall(r'href="([^"]*)"', page))


def test_a_result_page_is_forgotten_after_a_while(packs, monkeypatch):
    with Site() as site:
        address = site.found("capital")
        monkeypatch.setattr(webshare, "RESULT_IDLE", 0.0)
        status, page = site.get(address)
        assert status == 404 and "Type the question again" in page and 'name="q"' in page
        assert site.get("/search")[0] == 200


def test_an_empty_question_asks_for_one(packs):
    with Site() as site:
        assert "Type a question" in site.get(site.found(" "))[1] and site.asked == []


# ---------------------------------------------------------- find in titles

TERMS = {"search_terms_labels": ["Search terms"]}


@pytest.fixture
def titled(packs):
    """Knowledge Packs whose topics have search terms of their authors."""
    add_pack("first-aid", {"burns.txt": ["Burn or scald from heat\n\nSearch terms: hot oil, steam, boiling water\n\n"
                                         "Cool the burn under running water."],
                           "about-this-pack.txt": ["About this pack\n\nWho wrote it."]}, "First Aid", **TERMS)
    add_pack("water", {"boiling.txt": ["Boiling water\n\nSearch terms: make water safe\n\nHeat it until it bubbles."],
                       "note.txt": ["A note: hot oil is not water\n\nNothing else."]}, "Water and Sanitation", **TERMS)
    return packs


def titles(page):
    """The topics a page of titles lists, as (Knowledge Pack, document)."""
    return re.findall(r'<li><a href="/pack/([^/"]+)/([^"]+)">', page)


def test_the_question_box_offers_the_titles_and_enter_still_searches(packs):
    with Site() as site:
        form = re.search(r"<form.*?</form>", site.get("/")[1], re.S)[0]
    assert 'action="/search"' in form and form.count("<button") == 2
    assert form.index(">Search</button>") < form.index('formaction="/find">Find in titles</button>')


def test_titles_are_found_with_no_search_model_and_nothing_opens_by_itself(titled):
    with Site() as site:
        status, page = site.find("boiling water")
        assert status == 200 and titles(page) == [("water", "boiling.txt"), ("first-aid", "burns.txt")]
        assert "Search term: boiling water" in page and "Water and Sanitation" in page
        assert "Heat it until" not in page and "Cool the burn" not in page and "http-equiv" not in page
        assert site.get("/pack/first-aid/burns.txt")[0] == 200 and site.asked == []


def test_a_term_of_the_author_finds_its_topic_and_says_which_term(titled):
    with Site() as site:
        page = site.find("hot oil")[1]
        assert titles(page) == [("water", "note.txt"), ("first-aid", "burns.txt")]       # the title before the term
        item = next(i for i in page.split("<li>") if "burns.txt" in i)
        assert "Burn or scald from heat" in item and "First Aid · English · Search term: hot oil" in item
        assert titles(site.find("steam oil")[1]) == []                 # never words from two terms
        assert "No matching titles or search terms." in site.find("how do I cool a burn?")[1]


def test_the_order_is_the_one_of_the_window(titled):
    add_pack("twin", {"burns.txt": ["Burn or scald from heat\n\nSearch terms: hot oil"],
                      "more.txt": ["Burn or scald from heat"]}, "First Aid", **TERMS)
    with Site() as site:
        for query in ("burn", "hot oil", "boiling water", "Burn or scald from heat", "water"):
            window = packsearch.find_titles(query, webshare.Choice())
            page = site.find(query)[1]
            assert titles(page) == [(m.row.key, m.row.document) for m in window.matches] and window.matches, query
        page = site.find("Burn or scald from heat")[1]
        assert "First Aid · English · twin · burns.txt" in page and "First Aid · English · first-aid" in page


def test_one_knowledge_pack_has_its_contents_and_finds_in_itself(titled):
    with Site() as site:
        status, page = site.get("/pack/first-aid")
        assert status == 200 and 'action="/pack/first-aid/find"' in page and "<h2>Contents</h2>" in page
        assert page.index(">Burn or scald from heat<") < page.index(">About this pack<")
        status, page = site.find("hot oil", pack="first-aid", language="es", category="99")
        assert status == 200 and titles(page) == [("first-aid", "burns.txt")] and "note.txt" not in page
        assert 'href="/pack/first-aid">Show all topics</a>' in page and "Search term: hot oil" in page
        assert "First Aid · English · Search term: hot oil" in page     # its name and language beside each, here too
        assert 'value="hot oil"' in page and 'action="/pack/first-aid/find"' in page
        nothing = site.find("capital", pack="first-aid")[1]
        assert titles(nothing) == [] and "Show all topics" in nothing and "Spain" not in nothing


def test_no_words_give_the_list_again(titled):
    with Site() as site:
        assert site.send("/pack/first-aid/find", q="  ") == "/pack/first-aid"
        assert site.send("/find", q="", language="en") == "/?language=en" and site.send("/find", q="?!") != "/"
        assert titles(site.find("?! …")[1]) == []                      # punctuation alone finds nothing, not everything


def test_no_words_keep_the_language_and_the_category(more):
    """Review of the four pull requests together, 2026-12-31: Find in titles with no words gave
    the list in the language of the form and forgot its category."""
    def listed(page):
        return set(re.findall(r'<li><a href="/pack/([^/"]+)"', page))
    both = ('<option value="en" selected>', '<option value="13" selected>Medicine and health<')
    with Site() as site:
        everything = listed(site.get("/")[1])
        assert site.send("/find", q=" ", language="en", category="13") == "/?language=en&category=13"
        assert site.send("/find", q="", category="13") == "/?category=13" and site.send("/find", q="") == "/"
        page = site.get("/?language=en&category=13")[1]
        assert listed(page) == {"first-aid"} and all(option in page for option in both)
        # The category is named with the way out of it, and the languages keep it.
        assert '<strong>Medicine and health</strong>' in page and '<a href="/?language=en">All categories</a>' in page
        assert '<a href="/?category=13">All languages</a>' in page and 'href="/?language=es&amp;category=13"' in page
        assert "first-aid" in listed(site.get("/?category=13")[1]) < everything
        # A language and a category that no Knowledge Pack has together: said, with both ways out.
        said = "No Knowledge Packs match this language and category."
        assert said not in page and said not in site.get("/")[1]
        apart = site.get("/?language=es&category=13")[1]
        assert listed(apart) == set() and said in apart and '<a href="/?language=es">All categories</a>' in apart
        assert '<a href="/?category=13">All languages</a>' in apart
        # What is not a category here narrows nothing and is in no link.
        for wrong in ("/?category=99", "/?category=%3Cscript%3E", "/?language=en&category=" + "9" * 500):
            page = site.get(wrong)[1]
            assert "category=" not in page and "<script>" not in page and " selected>Medicine" not in page
        assert listed(site.get("/?category=99")[1]) == everything
        # Search and Ask a question with no words: the question box, with both.
        for path in ("/search", "/question"):
            address = site.send(path, q="  ", language="en", category="13")
            assert re.fullmatch(r"/asking/[\w-]{12}", address) and all(option in site.get(address)[1] for option in both)
            assert site.send(path, q="") == "/search"
        assert site.asked == []                                         # none of this searched anything


def test_a_knowledge_pack_that_is_not_shared_is_never_everything(titled):
    add_own("first-aid", "diary.txt", "Burn or scald: my secret diary.")           # an older AI-2 allowed it
    with Site() as site:
        for name in ("first-aid", "my-notes", "nothing", "..", ""):
            address = site.send(f"/pack/{quote(name, safe='')}/find", q="water")
            status, page = site.get(address)
            assert status == 404 and titles(page) == [] and "Boiling" not in page, name
        page = site.find("burn")[1] + site.find("secret")[1] + site.find("private.txt")[1] + site.find("diary")[1]
        assert titles(page) == [] and "secret" not in page.replace('value="secret"', "")


def test_what_was_typed_is_in_no_address_or_title(titled):
    with Site() as site:
        for address in (site.send("/find", q="my private words", language="en"),
                        site.send("/pack/water/find", q="my private words"),
                        site.send("/question", q="my private words")):
            assert re.fullmatch(r"/(titles|asking)/[\w-]{12}", address)
            page = site.get(address)[1]
            assert "private" not in re.search("<title>(.*?)</title>", page)[1]
            assert "private" not in " ".join(re.findall(r'(?:href|action)="([^"]*)"', page))
            assert 'value="my private words"' in page and 'autocomplete="off"' in page


def test_a_page_of_titles_is_looked_up_again_and_forgotten_after_a_while(titled, monkeypatch):
    with Site() as site:
        everything, one = site.send("/find", q="water"), site.send("/pack/water/find", q="water")
        assert titles(site.get(everything)[1]) == [("water", "note.txt"), ("water", "boiling.txt"),
                                                   ("first-aid", "burns.txt")]
        replace("water", {"boiling.txt": ["Boiling water\n\nAnother text."], "new.txt": ["Water of another pack"]},
                "Another Pack", **TERMS)
        assert titles(site.get(everything)[1]) == [("first-aid", "burns.txt")]
        assert site.get(one)[0] == 404 and site.get("/pack/water/boiling.txt")[0] == 404
        assert "Another" not in site.get(everything)[1] + site.get(one)[1]
        doc.remove_collection("first-aid")
        assert titles(site.get(everything)[1]) == []
        for kind in ("found", "asking"):                                   # one address, one kind of page
            assert site.get(everything.replace("/titles/", f"/{kind}/"))[0] == 404
        monkeypatch.setattr(webshare, "RESULT_IDLE", 0.0)
        status, page = site.get(everything)
        assert status == 404 and "Type the question again" in page and 'name="q"' in page
        assert site.get("/titles/nothing-like-it")[0] == 404 and site.get("/titles")[0] == 404


def test_an_address_opens_only_the_kind_of_page_it_was_made_for(titled):
    """The kind is kept with the question on this computer, so the address of
    the question box is no search and that of a search no question box
    (review of 2026-12-31)."""
    with Site() as site:
        made = {"asking": site.send("/question", q="boiling water"), "found": site.send("/search", q="boiling water"),
                "titles": site.send("/find", q="boiling water"), "one": site.send("/pack/water/find", q="boiling water")}
        assert site.asked == []
        for kind, address in made.items():
            kind = "titles" if kind == "one" else kind
            assert address.startswith(f"/{kind}/")
            for other in {"asking", "found", "titles"} - {kind}:
                status, page = site.get(address.replace(f"/{kind}/", f"/{other}/"))
                assert status == 404 and "Type the question again" in page and titles(page) == [], (kind, other)
        assert site.asked == []                             # opened as a search, the question box searched nothing
        assert site.get(made["asking"])[0] == 200 and site.asked == []
        assert site.get(made["found"])[0] == 200 and site.asked == ["boiling water"]


@pytest.mark.parametrize("where", ["/find", "/pack/water/find"])
def test_a_pack_replaced_while_titles_are_matched_gives_no_mixed_list(titled, monkeypatch, where):
    """Its rows were read and matched, and it was another Knowledge Pack by
    the time the list was made (review of 2026-12-31)."""
    match, calls = webshare.packcontents.find, []

    def find(query, rows):
        if not calls:
            replace("water", {"boiling.txt": ["Boiling water\n\nAnother text."], "new.txt": ["Water of another pack"]},
                    "Another Pack", **TERMS)
        calls.append({row.key for row in rows})
        return match(query, rows)
    monkeypatch.setattr(webshare.packcontents, "find", find)
    with Site() as site:
        status, page = site.get(site.send(where, q="water"))
    assert "water" in calls[0] and "Another" not in page and "/pack/water" not in page
    if where == "/find":                                    # matched again in what is still shared
        assert status == 200 and titles(page) == [("first-aid", "burns.txt")] and len(calls) == 2 and "water" not in calls[1]
    else:
        assert status == 404 and titles(page) == [] and len(calls) == 1


def test_only_the_name_of_a_shared_knowledge_pack_is_kept_and_forms_have_their_limits(titled, capfd):
    """Review of the four pull requests together, 2026-12-31: the name in the
    address of a form was kept as it came, however long."""
    with Site() as site:
        kept = site.server.results
        long = "x" * 5000
        address = site.send(f"/pack/{long}/find", q="water")
        assert site.get(address)[0] == 404
        assert kept.asked(address.rsplit("/", 1)[1]) == ("titles", "water", webshare.Choice(), "")
        address = site.send("/pack/water/find", q="water")
        assert kept.asked(address.rsplit("/", 1)[1])[3] == "water" and site.get(address)[0] == 200
        # What is typed is cut, a choice too, and a form that is too large is refused.
        address = site.send("/find", q="w" * 5000, language="e" * 500, category="9" * 500)
        kind, question, choice, name = kept.asked(address.rsplit("/", 1)[1])
        assert len(question) == webshare.MAX_QUESTION and name is None
        assert len(choice.language) == len(choice.category) == webshare.MAX_CHOICE
        for path in ("/find", "/search", "/question", "/pack/water/find"):
            c = http.client.HTTPConnection(*site.server.server_address, timeout=20)
            c.request("POST", path, body="q=" + "w" * webshare.MAX_FORM,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
            assert c.getresponse().status == 400, path
            c.close()
        site.get(site.send("/find", q="my private words"))
        site.get("/pack/water/boiling.txt")
    written = capfd.readouterr()
    assert written.out == "" and written.err == ""          # nobody's questions or reading are written down


def test_a_pack_replaced_while_a_topic_is_read_shows_none_of_it(titled, monkeypatch):
    read = webshare.read_topic

    def reading(shared, document):
        paragraphs = read(shared, document)
        replace("water", {"boiling.txt": ["Boiling water\n\nAnother text."]}, "Another Pack", **TERMS)
        return paragraphs
    monkeypatch.setattr(webshare, "read_topic", reading)
    with Site() as site:
        status, page = site.get("/pack/water/boiling.txt")
    assert status == 404 and "bubbles" not in page and "Another" not in page


def test_a_choice_narrows_the_titles_and_one_that_matches_nothing_says_so(titled):
    add_pack("agua", {"hervir.txt": ["Hervir el agua\n\nTérminos de búsqueda: water, agua segura"]}, "Agua",
             languages=["es"], search_terms_labels=["Términos de búsqueda"])
    with Site() as site:
        assert ("agua", "hervir.txt") in titles(site.find("water")[1])
        page = site.find("water", language="es")[1]
        assert titles(page) == [("agua", "hervir.txt")] and '<option value="es" selected>' in page
        assert titles(site.find("agua")[1]) == [("agua", "hervir.txt")]           # a whole word, never part of one
        status, page = site.find("water", language="fr")
        assert status == 200 and "is in that language and category" in page and titles(page) == []


def test_the_label_is_the_one_the_knowledge_pack_declares_or_its_exact_record(packs, monkeypatch):
    topic = {"a.txt": ["Right click\n\nSłowa kluczowe: menu kontekstowe, drugi przycisk\n\nText."],
             "b.txt": ["Countries\n\nSpain: a country in Europe, with the euro\n\nText."]}
    digest = {"index": {"sha256": "a" * 64}}
    record = {"id": "old", "revision": 1, "index_sha256": "a" * 64, "search_terms_labels": ["Słowa kluczowe"]}
    monkeypatch.setattr(pack, "search_terms_records", lambda: [record])
    add_pack("usb", topic, "From a USB stick", search_terms_labels=["Słowa kluczowe"])     # in no catalog
    add_pack("old", topic, "Published before", **digest)
    add_pack("both", topic, "Declares another", search_terms_labels=["Keywords"], **digest)
    add_pack("plain", topic, "No labels")
    for name, change in (("other-id", {}), ("other-revision", {"revision": 2}),
                         ("other-digest", {"index": {"sha256": "b" * 64}})):
        add_pack(name, topic, name, **{**digest, "id": "old" if name != "other-id" else name, **change})
    add_pack("broken", topic, "Broken", search_terms_labels=["Słowa kluczowe:"])
    with Site() as site:
        for lang in ("en", "es", "de"):
            assert titles(site.find("menu kontekstowe", lang=lang)[1]) == [("usb", "a.txt"), ("old", "a.txt")]
        assert titles(site.find("euro")[1]) == [] and titles(site.find("a country in Europe")[1]) == []
        assert len(titles(site.find("right click")[1])) == 8                       # the title always finds it
        assert "Słowa kluczowe: menu kontekstowe" in site.get("/pack/usb/a.txt")[1]  # and the topic keeps the paragraph


def test_the_way_to_the_question_box_keeps_the_text_and_searches_nothing(titled):
    with Site() as site:
        page = site.find("hot oil", pack="first-aid")[1]
        assert 'formaction="/question">Ask a question</button>' in page
        status, page = site.get(site.send("/question", q="hot oil"))
        assert status == 200 and 'action="/search"' in page and 'value="hot oil"' in page
        assert "Type a question" in page and titles(page) == [] and site.asked == []
        assert site.send("/question", q=" ") == "/search"
        everything = site.find("hot oil", category="99" * 100)[1]             # the same box, with the titles under it
        assert 'action="/search"' in everything and 'value="hot oil"' in everything


def test_the_pages_of_titles_speak_the_language_of_the_browser(titled):
    with Site() as site:
        assert "Buscar en los títulos" in site.get("/", lang="es")[1]
        page = site.find("hot oil", pack="first-aid", lang="de")[1]
        assert "Suchbegriff: hot oil" in page and "Alle Themen anzeigen" in page and "Eine Frage stellen" in page
        assert "No hay títulos ni términos de búsqueda que coincidan." in site.find("nada", lang="es")[1]
        assert "<h2>Inhaltsverzeichnis</h2>" in site.get("/pack/water", lang="de")[1]


def test_a_pack_that_cannot_be_read_any_more_is_named_and_the_others_are_found(titled, monkeypatch):
    with Site() as site:
        broken = site.server.library.get("water")
        monkeypatch.setattr(broken, "rows", lambda: (_ for _ in ()).throw(sqlite3.DatabaseError("damaged")))
        page = site.find("boiling water")[1]
        assert titles(page) == [("first-aid", "burns.txt")] and "Not searched this time: Water and Sanitation" in page


# --------------------------------------------------------------- privacy

def test_documents_of_ones_own_are_never_reached(packs):
    with Site() as site:
        for path in ("/pack/my-notes", "/pack/my-notes/private.txt", "/pack/..%2Fmy-notes", "/pack/%2e%2e/x",
                     "/pack/everyday/..%2F..%2Fmy-notes%2Findex.sqlite", "/chat", "/conversations", "/etc/passwd",
                     "/pack/everyday/private.txt", "//pack/my-notes", "/pack/", "/collections", "/pack/a\x00b".replace("\x00", "%00")):
            status, page = site.get(path)
            assert status == 404 and "secret" not in page, path
        assert "My secret notes" not in site.search("secret")[1]


def test_a_pack_an_older_ai2_put_documents_into_is_left_out(packs):
    """AI-2 up to 0.39.0 indexed a person's documents into installed Knowledge
    Packs, so a manifest does not show that everything there may be read."""
    add_own("everyday", "diary.txt", "My secret diary.")
    library = webshare.Library()
    assert library.state() == ("first-aid",) and "diary.txt" in library.held["everyday"]
    with Site() as site:
        assert "everyday" not in site.get("/")[1]
        for path in ("/pack/everyday", "/pack/everyday/diary.txt", "/pack/everyday/spain.txt"):
            assert site.get(path)[0] == 404
        page = site.search("secret diary")[1]
        assert "My secret" not in page and "diary.txt" not in page


def test_one_indexed_over_a_topic_of_the_pack_leaves_it_out_too(packs):
    add_own("everyday", "spain.txt", "My secret trip to Spain.")
    assert "everyday" in webshare.Library().held


def test_a_document_added_while_sharing_takes_the_pack_away(packs):
    with Site() as site:
        assert "Madrid" in site.search("capital")[1]
        add_own("everyday", "diary.txt", "My secret diary, capital.")
        assert "everyday" not in site.get("/")[1]
        page = site.search("capital")[1]                 # not the answer kept from before
        assert "Madrid" not in page and "secret" not in page
        assert site.get("/pack/everyday/spain.txt")[0] == 404


def test_a_pack_installed_while_sharing_is_not_shared_by_itself(packs):
    with Site() as site:
        add_pack("later", {"a.txt": ["Later"]})
        assert site.get("/pack/later")[0] == 404 and "later" not in site.get("/")[1]


def replace(name, *args, **more):
    pack_dir = pathlib.Path(doc.index_path(name)).parent
    pack_dir.rename(pack_dir.with_name(".old-" + name))
    add_pack(name, *args, **more)


def test_another_pack_under_the_same_name_is_not_shared(packs):
    with Site() as site:
        assert site.get("/pack/first-aid")[0] == 200
        replace("first-aid", {"burns.txt": ["Sums\n\nThe capital of sums."], "sums.txt": ["Sums"]}, "Basic Math")
        assert "Basic Math" not in site.get("/")[1] and "/pack/first-aid" not in site.get("/")[1]
        for path in ("/pack/first-aid", "/pack/first-aid/burns.txt", "/pack/first-aid/sums.txt"):
            assert site.get(path)[0] == 404
        page = site.search("capital")[1]
        assert "sums" not in page.lower() and "Madrid" in page
    assert webshare.Library().get("first-aid").title == "Basic Math"        # started again, it is


def test_an_update_of_the_same_pack_waits_for_a_new_start_and_the_person_is_told(packs, monkeypatch):
    monkeypatch.setattr(webshare, "LOOK_EVERY", 0.0)
    with Site() as site:
        told = []
        site.server.library.on_stop = told.append
        replace("first-aid", {"burns.txt": ["Burns\n\nCool a burn under running water."]}, "First Aid", revision=2)
        until(lambda: told)                                 # with nobody opening a page
        assert told == ["First Aid"] and site.get("/pack/first-aid")[0] == 404
        assert told == ["First Aid"]


def test_a_change_of_page_numbers_alone_counts_too(packs):
    library = webshare.Library()
    with sqlite3.connect(doc.index_path("first-aid")) as conn:
        conn.execute("UPDATE chunks SET page = 42, page_end = 43")
    conn.close()
    assert library.state() == ("everyday",)


def test_the_chat_opening_a_new_pack_does_not_stop_it(packs):
    """AI-2 adds its empty tables to the index of a new Knowledge Pack when it
    first opens it for writing: other bytes, the same content."""
    for table in ("checkpoint_parts", "index_checkpoints", "index_fingerprints"):
        with sqlite3.connect(doc.index_path("everyday")) as conn:
            conn.execute(f"DROP TABLE {table}")
        conn.close()
    library = webshare.Library()
    before = library._stamps["everyday"]
    doc.open_store(doc.index_path("everyday")).close()
    assert library._stamp("everyday") != before
    assert library.state() == ("everyday", "first-aid")


@pytest.mark.parametrize("title,revision", [("Basic Math", 1), ("First Aid", 2)])
def test_a_pack_replaced_during_a_search_gives_no_mixed_answer(packs, title, revision):
    """The answer was looked up in First Aid and shown with the name, license
    and links of what replaced it (review of 2026-12-26)."""
    changed = []

    def embed(model_id, text):
        if not changed:
            changed.append(True)
            replace("first-aid", {"burns.txt": ["Sums\n\nAdd the numbers."]}, title, attribution="By another.",
                    revision=revision)
        return vec(text)
    with Site(embed) as site:
        page = site.search("burn water")[1]
        assert "Cool a burn" not in page and "Add the numbers" not in page
        assert "By another." not in page and "/pack/first-aid" not in page
        assert "Madrid" in page and len(site.asked) == 2             # asked again of what is still shared


def test_a_pack_replaced_after_the_answer_was_kept(packs):
    with Site() as site:
        address = site.found("burn water")
        assert "Cool a burn" in site.get(address)[1]
        replace("first-aid", {"burns.txt": ["Sums"]}, "Basic Math")
        page = site.get(address)[1]
        assert "Cool a burn" not in page and "Basic Math" not in page


def test_starting_moves_no_file_of_an_old_ai2(packs):
    """0.14 and 0.15 kept one index, which `ai-2 doc` moves to its new place."""
    root = pathlib.Path(doc.doc_root())
    (root / "index.sqlite").write_bytes(b"old")
    before = sorted(str(f) for f in root.rglob("*"))
    with Site() as site:
        site.search("capital")
    assert sorted(str(f) for f in root.rglob("*")) == before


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
        assert "Madrid" in site.search("capital")[1]
    assert pathlib.Path(doc.index_path("everyday")).read_bytes() == before


# ------------------------------------------------------------- plain HTML

def test_text_from_a_pack_or_a_question_is_never_markup(packs):
    bad = "<script>alert(1)</script>"
    add_pack("odd", {'a"b<i>.txt': [f"{bad}\n\n{bad} burn"]}, title=bad, attribution=bad, license=bad,
             languages=['"><script>'], sources=[{"file": 'a"b<i>.txt', "url": 'javascript:"<b>'}])
    with Site() as site:
        pages = [site.get(p)[1] for p in ("/", "/pack/odd", "/pack/odd/" + quote('a"b<i>.txt'), )]
        pages += [site.search("burn")[1], site.search('"><script>x</script>')[1]]
        pages += [site.find(bad)[1], site.find("<i>", pack="odd")[1], site.find('"><script>x</script>')[1],
                  site.get(site.send("/question", q='"><script>x</script>'))[1]]
    assert all("<script" not in p and "<i>" not in p and "<b>" not in p for p in pages)
    assert "&lt;script&gt;" in pages[2] and "/pack/odd/a%22b%3Ci%3E.txt" in pages[5]


def test_a_term_of_an_author_is_never_markup(packs):
    add_pack("odd", {"a.txt": ["Title\n\nSearch terms: <b>bold</b> term, <script>x</script>\n\nText."]}, **TERMS)
    with Site() as site:
        page = site.find("bold term")[1]
    assert "Search term: &lt;b&gt;bold&lt;/b&gt; term" in page and "<b>" not in page and "<script" not in page


def test_no_script_and_nothing_from_elsewhere(packs):
    with Site() as site:
        for path in ("/", "/pack/everyday", "/pack/everyday/spain.txt", site.found("capital"),
                     site.send("/find", q="spain"), site.send("/pack/everyday/find", q="spain"),
                     site.send("/question", q="spain")):
            status, page, headers = site.ask(path)
            assert not re.search(r"<(script|img|link|iframe)|\son\w+=", page)
            assert all(u.startswith("/") for u in re.findall(r'(?:href|src|action)="([^"]*)"', page))
            assert headers["Content-Security-Policy"].startswith("default-src 'none'")
            assert headers["X-Content-Type-Options"] == "nosniff"


def test_only_reading_is_possible(packs):
    with Site() as site:
        status, page, _ = site.ask("/", method="HEAD")
        assert status == 200 and page == ""
        assert site.ask("/", method="POST")[0] == 400 and site.ask("/search", method="POST")[0] in (303, 400)
        for path in ("/pack/everyday", "/pack/everyday/spain.txt", "/pack/everyday/find/more", "/titles/x", "/found"):
            assert site.ask(path, method="POST")[0] == 400
        for method in ("PUT", "DELETE"):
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
        status, page = site.search("capital")
        assert status == 200 and '<meta http-equiv="refresh"' in page and "Searching" in page
        started = time.monotonic()
        assert site.get("/pack/everyday/spain.txt")[0] == 200
        assert time.monotonic() - started < 5
        assert "Searches before yours: 1" in site.search("burn")[1]
        slow.go.set()
        until(lambda: "Madrid" in site.search("capital")[1])
        assert "http-equiv" not in site.search("capital")[1]


def test_titles_are_found_while_a_question_waits_and_the_page_that_waits_offers_them(titled, slow):
    add_pack("agua", {"aceite.txt": ["Hot oil en la cocina"]}, "Agua", languages=["es"])      # so there is a choice
    with Site(slow) as site:
        waiting = site.search("hot oil", language="en")[1]
        assert "http-equiv" in waiting and "You can read now" in waiting
        form = re.search(r'<form action="/find".*?</form>', waiting, re.S)[0]
        assert 'type="hidden" name="q" value="hot oil"' in form and 'name="language" value="en"' in form
        assert ">Find in titles</button>" in form and 'type="search"' not in form
        started = time.monotonic()
        assert titles(site.find("hot oil", language="en")[1]) == [("water", "note.txt"), ("first-aid", "burns.txt")]
        assert titles(site.find("hot oil", pack="first-aid")[1]) == [("first-aid", "burns.txt")]
        assert time.monotonic() - started < 5 and site.asked == ["hot oil"]
        slow.go.set()


def test_a_full_line_and_a_search_that_fails_offer_the_titles_too(titled, slow, monkeypatch):
    with Site(slow, limit=1, per_reader=9) as site:
        site.search("one")
        until(lambda: site.asked)
        site.search("two")
        status, page = site.search("boiling water")
        assert status == 503 and 'formaction="/find"' in page and 'value="boiling water"' in page
        assert titles(site.find("boiling water")[1])[0] == ("water", "boiling.txt")
        slow.go.set()
    monkeypatch.setattr(webshare, "KEPT_INCOMPLETE", 0.0)
    with Site(lambda model_id, text: None) as site:
        page = site.search("boiling water")[1]
        assert "Search is not available right now" in page and 'formaction="/find"' in page
        assert titles(site.find("boiling water")[1])[0] == ("water", "boiling.txt")


def test_the_same_question_is_looked_up_once(packs, slow):
    with Site(slow) as site:
        threads = [threading.Thread(target=site.search, args=(q,))
                   for q in ("capital", "Capital", " capital  ", "CAPITAL") * 5]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        slow.go.set()
        until(lambda: "Madrid" in site.search("capital")[1])
        assert len(site.asked) == 1


def test_a_full_line_says_so_and_reading_goes_on(packs, slow):
    with Site(slow, limit=2, per_reader=9) as site:
        site.search("one")
        until(lambda: site.asked)
        assert [site.search(q)[0] for q in ("two", "three", "four")] == [200, 200, 503]
        assert "Many people are searching" in site.search("four")[1]
        assert site.search("two")[0] == 200              # its place in the line is kept
        assert site.get("/")[0] == 200


def test_one_device_cannot_fill_the_line(packs, slow):
    with Site(slow, per_reader=1) as site:
        site.search("one")
        until(lambda: site.asked)
        assert [site.search(q)[0] for q in ("two", "three")] == [200, 503]


def test_a_question_nobody_waits_for_is_dropped(packs, slow, monkeypatch):
    with Site(slow) as site:
        site.search("one")
        until(lambda: site.asked)
        site.search("two")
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
        assert "Search is not available right now" in site.search("capital")[1]
        broken[0] = False
        assert "Madrid" in site.search("capital")[1]


def test_a_search_that_breaks_does_not_end_the_others(packs, monkeypatch):
    find = webshare.look_up
    monkeypatch.setattr(webshare, "look_up", lambda library, embed, resident, q, choice:
                        1 / 0 if q == "bad" else find(library, embed, resident, q, choice))
    with Site() as site:
        assert "not available" in site.search("bad")[1]
        assert "Madrid" in site.search("capital")[1]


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


# ------------------------------------------- the Knowledge Packs window's side

def sharing(port=0, embed=None):
    s = webshare.Sharing(webshare.serve("127.0.0.1", port, webshare.Library(), embed or (lambda m, t: vec(t))))
    s.start()
    return s


def got(reader):
    """Everything the server still sends on this connection."""
    data = b""
    try:
        while more := reader.recv(65536):
            data += more
    except OSError:
        pass
    return data


@pytest.mark.parametrize("places", [1, 64])
def test_stopping_cuts_off_readers_who_are_connected_already(packs, monkeypatch, places):
    """Review of 2026-12-27: a connection opened before Stop still got a page
    after it. With one place the others wait for theirs."""
    monkeypatch.setattr(webshare, "CONNECTIONS", places)
    s = sharing()
    address = s.server.server_address
    assert s.url == f"http://127.0.0.1:{address[1]}/"
    readers = [socket.create_connection(address, timeout=5) for _ in range(3)]      # they say nothing yet
    time.sleep(0.3)
    started = time.monotonic()
    s.stop()
    assert time.monotonic() - started < 1.5
    for r in readers:
        try:
            r.sendall(b"GET /pack/first-aid HTTP/1.0\r\n\r\n")
        except OSError:
            pass
        assert got(r) == b""
        r.close()
    with pytest.raises(OSError):
        socket.create_connection(address, timeout=2)


def test_stopping_during_a_search_and_starting_again_at_once(packs):
    asked, go_on = threading.Event(), threading.Event()

    def embed(model_id, text):
        asked.set()
        go_on.wait(10)
        return vec(text)
    s = sharing(embed=embed)
    address = s.server.server_address
    reader = socket.create_connection(address, timeout=5)
    reader.sendall(f"GET /found/{s.server.results.add('found', 'burn')} HTTP/1.0\r\n\r\n".encode())
    assert asked.wait(5)
    s.stop()
    again = sharing(address[1])
    try:
        go_on.set()
        assert got(reader) == b""
        c = http.client.HTTPConnection(*address, timeout=5)
        c.request("GET", "/")
        assert c.getresponse().status == 200
        c.close()
    finally:
        go_on.set()
        reader.close()
        again.stop()


def test_a_page_of_titles_ends_with_stop_and_is_not_kept_for_the_next_start(packs):
    s = sharing()
    address = s.server.server_address
    word = s.server.results.add("titles", "burns")
    idle = socket.create_connection(address, timeout=5)         # connected before, asks afterwards
    c = http.client.HTTPConnection(*address, timeout=5)
    c.request("GET", "/titles/" + word)
    assert c.getresponse().status == 200
    c.close()
    s.stop()
    try:
        idle.sendall(f"GET /titles/{word} HTTP/1.0\r\n\r\n".encode())
    except OSError:
        pass
    assert got(idle) == b""
    idle.close()
    again = sharing(address[1])
    try:
        c = http.client.HTTPConnection(*address, timeout=5)
        c.request("GET", "/titles/" + word)
        assert c.getresponse().status == 404
        c.close()
    finally:
        again.stop()


def test_one_that_never_started_can_be_stopped(packs):
    s = webshare.Sharing(webshare.serve("127.0.0.1", 0, webshare.Library(), lambda m, t: vec(t)))
    s.stop()
    with pytest.raises(OSError):
        socket.create_connection(s.server.server_address, timeout=2)


def test_not_knowing_the_addresses_is_not_having_lost_one(monkeypatch):
    out = subprocess.CompletedProcess([], 0, stdout='[{"ifname": "wlan0", "addr_info": [{"local": "192.168.1.20"}]}]')
    monkeypatch.setattr(webshare.subprocess, "run", lambda *a, **k: out)
    assert webshare.has_address("192.168.1.20") is True and webshare.has_address("192.168.1.21") is False
    out.returncode = 1
    assert webshare.has_address("192.168.1.20") is None and webshare.addresses() == []


def test_the_code_is_a_picture_of_the_address_or_nothing(monkeypatch):
    asked = []

    def run(cmd, **kwargs):
        asked.append((cmd, kwargs["input"]))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"\x89PNG", stderr=b"")
    monkeypatch.setattr(webshare.subprocess, "run", run)
    assert webshare.qr_png("http://192.168.1.20:7080/") == b"\x89PNG"
    cmd, given = asked[0]
    assert cmd[0] == "qrencode" and given == b"http://192.168.1.20:7080/"
    assert not any("192.168" in part for part in cmd)       # other programs can read those, and it may be a password

    def missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(webshare.subprocess, "run", missing)
    assert webshare.qr_png("x") is None
