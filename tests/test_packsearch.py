"""The search of the Knowledge Packs window, without its window: what it reads,
whose it says it is, and that it leaves everything as it was."""
import pathlib
import shutil
import sqlite3

import pytest
from test_webshare import Site, add_own, add_pack, packs, replace, vec  # noqa: F401

from ai2 import cli, doc, gopher, knowledgesearch, packsearch, webshare
from ai2.webshare import Choice


@pytest.fixture
def ask(packs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "_question_embedder", lambda *a: lambda model, text: vec(text))
    monkeypatch.setattr(cli, "_resident_embedder", lambda: None)
    return lambda question, **choice: packsearch.search(question, Choice(**choice))


def titles(answer):
    return [(hit["pack"].title, hit["title"]) for hit in answer.hits]


def index(name):
    return pathlib.Path(doc.index_path(name))


def own_over(name, document, text):
    """What an older AI-2 allowed: a document of one's own indexed into a Knowledge Pack."""
    conn = doc.open_store(doc.index_path(name))
    doc.forget(conn, document)
    conn.close()
    add_own(name, document, text)


def files(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_result_carries_its_topic_and_its_source(ask):
    hit = ask("capital of Madrid").hits[0]
    assert hit["topic"] == ["The capital of Spain is Madrid.", "MONEY", "The euro is used."]
    replace("everyday", {"spain.txt": ["Sums\n\nThe capital of sums."]}, "Basic Math")
    assert hit["pack"].title == "Everyday Reference" and hit["url"] == "https://example.org/spain"
    new = next(h for h in ask("capital").hits if h["document"] == "spain.txt")
    assert (new["pack"].title, new["title"], new["topic"], new["url"]) == ("Basic Math", "Sums",
                                                                          ["The capital of sums."], None)


@pytest.mark.parametrize("times", [1, 99])
def test_a_pack_replaced_during_the_search_is_never_mixed(ask, monkeypatch, times):
    excerpt, done = knowledgesearch.excerpt, []

    def replaced(conn, manifest, hit):
        if hit["doc"] == "spain.txt" and len(done) < times:
            shutil.rmtree(index("everyday").parent.with_name(".old-everyday"), ignore_errors=True)
            done.append(1)
            replace("everyday", {"spain.txt": [f"Sums\n\nThe capital of sums {len(done)}."]}, "Basic Math")
        return excerpt(conn, manifest, hit)
    monkeypatch.setattr(knowledgesearch, "excerpt", replaced)
    answer = ask("capital")
    found = [h for h in answer.hits if h["document"] == "spain.txt"]
    if times == 1:
        assert [(h["pack"].title, h["topic"], h["url"]) for h in found] == [("Basic Math", ["The capital of sums 1."], None)]
    else:
        assert not found and answer.omitted == ["Basic Math"] and len(done) == packsearch.TRIES


def test_a_search_does_not_bring_back_a_removed_pack(ask, packs):  # noqa: F811
    home = index("first-aid").parent
    shutil.copytree(home, packs / "system" / "first-aid")
    packsearch.Sources()
    shutil.rmtree(home)
    before = files(packs)
    everyday = webshare.category_of("everyday", {"id": "everyday"})
    assert titles(ask("burn", category=everyday)) and not home.exists()
    assert ("First Aid", "Burns") in titles(ask("burn")) and not home.exists()
    assert webshare.Library().get("first-aid").path.startswith(str(packs / "system"))
    assert files(packs) == before


def test_what_is_ones_own_in_a_pack_of_an_older_ai2_is_not_its_makers(ask):
    own_over("everyday", "spain.txt", "My secret trip to the capital.")
    published = webshare.category_of("everyday", {"id": "everyday"})
    theirs, mine = ask("capital secret", category=published), ask("capital secret", category=packsearch.OWN)
    assert titles(theirs) == [("Everyday Reference", "Start here")]
    hit = next(h for h in mine.hits if h["document"] == "spain.txt")
    assert hit["pack"].title == "My documents" and hit["topic"] == ["My secret trip to the capital."]
    assert not hit["pack"].manifest and hit["url"] is None
    assert {h["pack"].name for h in mine.hits} == {"everyday (own)", "my-notes"}
    assert "spain.txt" not in {h["document"] for h in ask("capital secret", language="en").hits}
    assert webshare.Library().get("everyday") is None           # and in a browser all of it stays out


def test_an_index_from_before_page_numbers_is_read_as_it_is(ask):
    conn = sqlite3.connect(index("first-aid"))
    conn.executescript("ALTER TABLE chunks DROP COLUMN page; ALTER TABLE chunks DROP COLUMN page_end;")
    conn.close()
    own_before = index("first-aid").read_bytes()
    assert ("First Aid", "Burns") in titles(ask("burn water"))
    assert index("first-aid").read_bytes() == own_before


@pytest.mark.parametrize("damage", ["UPDATE chunks SET vec = substr(vec, 1, length(vec) - 1)",
                                    "UPDATE chunks SET vec = substr(vec, 1, length(vec) - 4)",
                                    "UPDATE chunks SET text = NULL", "UPDATE chunks SET text = CAST(x'ff' AS TEXT)",
                                    "UPDATE chunks SET vec = NULL", "UPDATE chunks SET text = x'ff'",
                                    "DROP TABLE chunks", "DROP TABLE meta"])
def test_a_damaged_pack_does_not_stop_the_others(ask, damage):
    conn = sqlite3.connect(index("first-aid"))
    conn.execute(damage)
    conn.commit()
    conn.close()
    answer = ask("burn water capital")
    assert "Everyday Reference" in [t for t, _ in titles(answer)] and "First Aid" not in [t for t, _ in titles(answer)]
    assert answer.omitted == ["First Aid"] and not answer.failed
    assert not ask("burn", category=webshare.category_of("everyday", {"id": "everyday"})).omitted


@pytest.mark.parametrize("damage", ["text = NULL", "text = CAST(x'ff' AS TEXT)"])
def test_a_topic_damaged_further_on_gives_its_place_to_a_healthy_one(ask, damage):
    parts = ["Water\n\nWater to drink", "and more."]
    add_pack("bad", {f"{n}.txt": parts for n in range(5)}, "Damaged")
    conn = sqlite3.connect(index("bad"))
    conn.execute(f"UPDATE chunks SET {damage} WHERE ord = 1")
    conn.commit()
    conn.close()
    answer = ask("water")
    assert ("First Aid", "Burns") in titles(answer) and answer.omitted == ["Damaged"]


def test_a_topic_renamed_during_the_search_is_found(ask, monkeypatch):
    done = []

    def during(model, text):
        if not done:
            done.append(1)
            replace("everyday", {"madrid.txt": ["Madrid\n\nThe capital."]}, "Revised")
        return vec(text)
    monkeypatch.setattr(cli, "_question_embedder", lambda *a: during)
    answer = ask("capital")
    assert ("Revised", "Madrid") in titles(answer) and not answer.omitted


@pytest.mark.parametrize("damage", ["text = NULL", "vec = substr(vec, 1, length(vec) - 1)", "file"])
def test_the_chat_and_the_browser_search_the_others_too(packs, monkeypatch, damage):  # noqa: F811
    with Site() as site:                    # shared before it was damaged
        if damage == "file":
            index("first-aid").write_bytes(b"not an index " * 99)
        else:
            conn = sqlite3.connect(index("first-aid"))
            conn.execute(f"UPDATE chunks SET {damage}")
            conn.commit()
            conn.close()
        assert "The capital of Spain is Madrid." in site.search("capital")[1]
    menus = gopher.Menus(gopher.Library(), lambda model, text: vec(text), "127.0.0.1", 7070)
    page = menus.search_all("capital")
    assert "The capital of Spain is Madrid." in page and "Not searched this time: First Aid" in page
    monkeypatch.setattr(doc, "STANDING_MIN_PARTS", 1)
    assert "everyday/spain.txt" in str(menus.chat_passages("capital of Madrid"))
    assert menus.follows("everyday", "capital", "Madrid")
    assert not menus.follows("first-aid", "burn", "water")


def test_a_damaged_store_counts_for_nothing_in_the_ordinary_score(packs):  # noqa: F811
    stores = {name: doc.open_store_readonly(doc.index_path(name)) for name in ("everyday", "first-aid")}
    alone, both, failed = [0.0, 0], [0.0, 0], {}
    doc.closest_documents({"everyday": stores["everyday"]}, vec("burn"), tally=alone)
    conn = sqlite3.connect(index("first-aid"))
    doc.add_document(conn, "z.txt", "z.txt", ["Z"], [vec("z")], words=1)
    conn.execute("UPDATE chunks SET vec = x'00' WHERE id = 2")
    conn.commit()
    conn.close()
    doc.closest_documents(stores, vec("burn"), tally=both, failed=failed)
    assert both == alone and list(failed) == ["first-aid"]
    with pytest.raises(ValueError):
        doc.closest_documents(stores, vec("burn"))
    for conn in stores.values():
        conn.close()


def test_the_models_asked_for_are_those_of_what_is_there_now(ask, monkeypatch):
    monkeypatch.setattr(packsearch.runtime, "find_model_file", lambda name: None)
    assert [m["id"] for m in packsearch.missing_models(Choice())] == ["nomic-embed-text-v1.5"]
    assert packsearch.missing_models(Choice(language="de")) == []


def installed(name):
    return next(entry for entry in webshare.installed() if entry.name == name)


def test_open_only_reads_the_selected_pack_without_a_model(packs, monkeypatch):  # noqa: F811
    add_pack("everyday", {"about-this-pack.txt": ["About"], "z.txt": ["apple\n\nOne."]}, "Everyday",
             sources=[{"file": "spain.txt", "url": "https://example.org/spain"}])
    entry = installed("everyday")
    before = files(packs)
    opened = []
    original = doc.open_store_readonly

    def track(path):
        opened.append(path)
        return original(path)
    monkeypatch.setattr(doc, "open_store_readonly", track)
    monkeypatch.setattr(cli, "_question_embedder", lambda *a: pytest.fail("tried to search"))
    source = packsearch.contents(entry, webshare.stamp(entry.name))
    assert [title for _, title in sorted(source.titles.items(), key=webshare.topic_order)] == [
        "Start here", "apple", "Spain", "About"]
    hit = packsearch.topic(source, "spain.txt")
    assert hit["topic"] == ["The capital of Spain is Madrid.", "MONEY", "The euro is used."]
    assert hit["url"] == "https://example.org/spain" and hit["pack"].manifest == entry.manifest
    assert opened == [str(index(entry.name))] * 2 and files(packs) == before


def test_contents_only_lists_published_topics_of_a_mixed_pack(packs):  # noqa: F811
    own_over("everyday", "spain.txt", "Private notes")
    add_own("everyday", "notes.txt", "More notes")
    source = packsearch.contents(installed("everyday"), webshare.stamp("everyday"))
    assert source.titles == {"start-here.txt": "Start here"}
    assert packsearch.topic(source, "spain.txt") is None
    assert packsearch.topic(source, "notes.txt") is None
    assert webshare.Library().get("everyday") is None


@pytest.mark.parametrize("when", ["before", "titles", "topic", "reading"])
def test_open_disposes_of_a_stale_edition(packs, monkeypatch, when):  # noqa: F811
    entry, stamp = installed("everyday"), webshare.stamp("everyday")

    def change():
        replace("everyday", {"spain.txt": ["New title\n\nNew text."]}, entry.title)

    if when == "before":
        change()
    if when == "titles":
        original = knowledgesearch.topic_title
        def changed(*args):
            if webshare.stamp("everyday") == stamp:
                change()
            return original(*args)
        monkeypatch.setattr(knowledgesearch, "topic_title", changed)
    source = packsearch.contents(entry, stamp)
    if when in ("before", "titles"):
        assert source is None
        return
    if when == "topic":
        change()
    else:
        read = source.read
        def changed_read(document):
            paragraphs = read(document)
            change()
            return paragraphs
        monkeypatch.setattr(source, "read", changed_read)
    assert packsearch.topic(source, "spain.txt") is None


def test_open_handles_empty_damaged_and_removed_packs(packs):  # noqa: F811
    add_pack("empty", {})
    assert not packsearch.contents(installed("empty"), webshare.stamp("empty")).titles
    index("first-aid").write_bytes(b"broken" * 99)
    assert packsearch.contents(installed("first-aid"), webshare.stamp("first-aid")) is None
    source = packsearch.contents(installed("everyday"), webshare.stamp("everyday"))
    shutil.rmtree(index("everyday").parent)
    assert packsearch.topic(source, "spain.txt") is None and not index("everyday").exists()
