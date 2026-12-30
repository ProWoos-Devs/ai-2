"""Find in titles compares text: whole titles, whole words, and the search
terms an author wrote under a label the Knowledge Pack declares. Small made-up
topics, so it runs with no file, model or network."""
import unicodedata

import pytest

from ai2 import packcontents
from ai2.packcontents import EXACT, TERM, WORDS, Row, find, labels_problem, terms


def row(title, *found, pack="First Aid", key="first-aid", document=None, first=None):
    return Row(key, pack, document or title.lower().replace(" ", "-") + ".txt", title, first or title, tuple(found))


def titles(matches):
    return [(m.rank, m.row.title) for m in matches]


def test_the_whole_title_comes_before_its_words_and_those_before_a_search_term():
    rows = [row("Installation and Wi-Fi", pack="AI-2 Hilfe", key="ai2-help-de"),
            row("Installation", pack="AI-2 Hilfe", key="ai2-help-de"),
            row("Installation", pack="AI-2 Help", key="ai2-help"),
            row("First steps", "installation", "setup", pack="AI-2 Help", key="ai2-help")]
    found = find("installation", rows)
    assert [(m.rank, m.row.title, m.row.key) for m in found] == [
        (EXACT, "Installation", "ai2-help"), (EXACT, "Installation", "ai2-help-de"),
        (WORDS, "Installation and Wi-Fi", "ai2-help-de"), (TERM, "First steps", "ai2-help")]
    assert found[-1].term == "installation" and found[0].term is None


def test_every_alternative_stays_and_a_topic_is_listed_once_at_its_best():
    rows = [row("Boiling water", "boil", "boiling water", pack="Water and Sanitation", key="water"),
            row("Burn or scald from heat", "hot oil", "boiling water"),
            row("Clean hands and boiling water", pack="Health and Hygiene", key="health")]
    found = find("Boiling water", rows)
    assert titles(found) == [(EXACT, "Boiling water"), (WORDS, "Clean hands and boiling water"),
                             (TERM, "Burn or scald from heat")]
    assert find("hot oil", rows)[0].term == "hot oil" and len(find("hot oil", rows)) == 1


def test_only_whole_words_and_never_two_terms_joined():
    rows = [row("Nicaragua"), row("Agua potable"), row("Río", "agua de lluvia", "pozo"),
            row("Cooking", "hot plate", "olive oil")]
    assert titles(find("agua", rows)) == [(WORDS, "Agua potable"), (TERM, "Río")]
    assert find("hot oil", rows) == []                  # one word from each of two terms is no match
    assert find("How do I cool a burn?", [row("Burn or scald from heat", "burn", "scald")]) == []


def test_accents_stay_and_case_spaces_and_composition_do_not_matter():
    composed, apart = "Inquisición", unicodedata.normalize("NFD", "Inquisición")
    assert composed != apart
    rows = [row(apart + "  española"), row("Inquisicion sin acento")]
    assert titles(find("  INQUISICIÓN ", rows)) == [(WORDS, apart + "  española")]
    assert titles(find("inquisicion", rows)) == [(WORDS, "Inquisicion sin acento")]
    assert titles(find("año", [row("Año nuevo"), row("Ano")])) == [(WORDS, "Año nuevo")]


@pytest.mark.parametrize("title, query, found", [
    ("Die Straße überqueren", "STRASSE", True),             # ß and ss are one letter without case
    ("Как вскипятить воду", "воду", True),
    ("Как вскипятить воду", "вод", False),
    ("كَيْفَ تَغْلِي الماء", "تَغْلِي", True),                       # marks stay on their letters
    ("Chapter 12: wells", "12", True),
    ("Chapter 12: wells", "1", False),
    ("Wi-Fi with no internet", "wi fi", True),              # a hyphen stands between two words
    ("Wi-Fi with no internet", "wifi", False),
    ("如何煮沸水", "如何煮沸水", True),                       # no spaces: the whole title
    ("如何煮沸水", "煮沸", False),                            # and never a piece of it
])
def test_whole_words_in_other_scripts(title, query, found):
    assert bool(find(query, [row(title)])) is found


def test_punctuation_alone_finds_nothing():
    rows = [row("What now?"), row("...")]
    assert find("?", rows) == find("  ", rows) == find("...", rows) == find("", rows) == []


def test_a_shortened_title_is_still_found_by_its_whole_first_line():
    long = "How to connect the computer to a wireless network that is not on the list"
    assert titles(find(long, [row(long[:20] + "…", first=long)])) == [(EXACT, long[:20] + "…")]


def test_ties_go_by_title_then_pack_then_id_then_document():
    rows = [row("Water", pack="B", key="b"), row("Water", pack="A", key="z"), row("Water", pack="A", key="a"),
            row("Water", pack="A", key="a", document="again.txt"), row("Air", pack="Z", key="q")]
    found = find("water", rows)
    assert [(m.row.pack, m.row.key, m.row.document) for m in found] == [
        ("A", "a", "again.txt"), ("A", "a", "water.txt"), ("A", "z", "water.txt"), ("B", "b", "water.txt")]


def test_terms_are_the_paragraph_after_the_title_under_a_declared_label():
    topic = ["Burns", "Search terms: burn,  hot   oil , scald,, steam burn.", "Cool the burn."]
    assert terms(topic, ["Search terms"]) == ["burn", "hot oil", "scald", "steam burn"]
    assert terms(topic, ["Słowa kluczowe", "Search terms"]) == ["burn", "hot oil", "scald", "steam burn"]
    assert terms(["Oparzenia", "Słowa kluczowe: gorący olej, para"], ["Słowa kluczowe"]) == ["gorący olej", "para"]
    assert terms(topic, []) == [] and terms(["Burns"], ["Search terms"]) == []
    # the label exactly as declared, with its colon, at the start, and in that paragraph only
    for other in (["search terms"], ["Search"], ["Search terms "], ["Términos de búsqueda"]):
        assert terms(topic, other) == []
    assert terms(["Burns", "See Search terms: burn"], ["Search terms"]) == []
    assert terms(["Burns", "Cool it.", "Search terms: burn"], ["Search terms"]) == []
    assert terms(["Spain", "Capital: Madrid, a city"], ["Search terms"]) == []      # ordinary prose with a colon
    assert terms(["Burns", "Search terms:"], ["Search terms"]) == []
    assert terms(["Burns", "Search terms: burn, burn"], ["Search terms"]) == ["burn"]


def test_an_unfinished_paragraph_loses_its_last_term():
    cut = ["Mitos", "Términos de búsqueda: inquisición, leyenda negra de la"]
    assert terms(cut, ["Términos de búsqueda"], finished=False) == ["inquisición"]
    whole = ["Mitos", "Términos de búsqueda: inquisición, leyenda negra de la Inquisición.", "Texto."]
    assert terms(whole, ["Términos de búsqueda"]) == ["inquisición", "leyenda negra de la Inquisición"]
    found = find("leyenda negra de la Inquisición", [row("Mitos", *terms(whole, ["Términos de búsqueda"]))])
    assert found[0].term == "leyenda negra de la Inquisición"
    assert find("leyenda negra de la", [row("Mitos", *terms(cut, ["Términos de búsqueda"], False))]) == []


def test_a_paragraph_without_end_is_bounded():
    many = ["T", "Search terms: " + ", ".join(f"term {n}" for n in range(500)) + ", " + "x" * 500]
    got = terms(many, ["Search terms"])
    assert len(got) == packcontents.TERMS_MAX and all(len(t) <= packcontents.TERM_MAX for t in got)


@pytest.mark.parametrize("labels, usable", [
    (["Search terms"], True), (["Search terms", "Términos de búsqueda", "Słowa kluczowe"], True),
    ([], False), ("Search terms", False), (None, False), ([""], False), ([" x"], False), (["a:"], False),
    (["a\nb"], False), ([3], False), (["a", "a"], False), (["x" * 81], False), (["a"] * 0 + [str(n) for n in range(17)], False),
])
def test_a_declaration_of_labels(labels, usable):
    assert (labels_problem(labels) is None) is usable
