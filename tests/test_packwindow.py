"""The sharing page of the Knowledge Packs window, on a virtual screen. Where
there is no GTK or no Xvfb, as in the package's build container, it is skipped."""
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("xvfb-run") or importlib.util.find_spec("gi") is None,
                                reason="needs GTK and xvfb-run")


def drive(case, home):
    env = {**os.environ, "XDG_DATA_HOME": str(home / "data"), "AI2_SYSTEM_DOC_DIR": str(home / "system"),
           "XDG_STATE_HOME": str(home / "state"), "GDK_BACKEND": "x11", "LC_ALL": "C.UTF-8", "LANGUAGE": "en"}
    out = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", sys.executable,
                          str(pathlib.Path(__file__).with_name("packwindow_driver.py")), case],
                         env=env, capture_output=True, text=True, timeout=90)
    line = next((x for x in out.stdout.splitlines() if x.startswith("SEEN")), None)
    assert line, out.stdout + out.stderr
    return json.loads(line[4:])


def test_the_list_is_by_category_and_a_language_button_narrows_it(tmp_path):
    seen = drive("home", tmp_path)
    assert "“Browse and update”: First Aid" in seen["all"]          # revision 1 here, a newer one in the catalog
    seen = {k: v.partition("All languages")[2] if isinstance(v, str) and k in ("all", "Español", "English", "back") else v
            for k, v in seen.items()}
    order = ["Economics, business and work", "Finanzas", "Español  ·  real8-finanzas-es", "Medicine and health",
             "First Aid", "English  ·  first-aid", "Other Knowledge Packs", "Knowledge Pack number 0"]
    at = [seen["all"].index(x) for x in order]
    assert at == sorted(at)
    assert "Finanzas" in seen["Español"] and "First Aid" not in seen["Español"] and "Medicine" not in seen["Español"]
    assert "First Aid" in seen["English"] and "Finanzas" not in seen["English"]
    assert seen["back"] == seen["English"]
    assert "every language are shared, not only the ones in English" in seen["share, English"]
    # The language buttons are gone, and so is the filter they set.
    assert "All languages" not in seen["one language"] and "No language given" in seen["one language"]
    assert "No language given" not in seen["English"]
    assert "every language" not in seen["share, all"]


def test_installed_packs_open_without_search_and_back_restores_the_list(tmp_path):
    seen = drive("contents", tmp_path)
    assert seen["home"].count("Open") == 12 and seen["home"].count("Remove") == 9
    shown = [re.sub(r"<[^>]+>", "", words) for words in seen["contents"]]       # headings carry their markup
    assert shown == ["Back", "Ayuda de AI-2", "Español", "Contents", "Find in titles", "Inicio",
                     *(f"Capítulo {i:02}" for i in range(32)), "Acerca de"]
    assert all(text in seen["topic"] for text in
               ("Primero.", "Último.", "https://example.org/about", "Made by somebody.", "MIT", "2026-12-01"))
    left, back = seen["scroll"]
    assert left > 100 and abs(back - left) < 1 and seen["focused topic"] == "Acerca de"
    assert seen["focused pack"] == "Open Ayuda de AI-2" and seen["back"].count("Open") == 1
    assert "Ayuda de AI-2" in seen["remove"]
    assert "This pack has changed. Open it again." in seen["changed"] and "Acerca de" not in seen["changed"]


def test_find_in_titles_needs_no_search_model_and_opens_nothing_by_itself(tmp_path):
    seen = drive("find", tmp_path)
    found = "Burn or scald from heat\nFirst Aid  ·  English  ·  Search term: hot oil"
    assert found in seen["term"] and "Find in titles" in seen["term"] and "Cool the burn." not in seen["term"]
    assert "Also searches terms supplied by the author." in seen["term"]
    assert not any("diary" in text for text in seen["term"])                       # never a document of one's own
    assert "Cool the burn." in seen["topic"] and "Search terms: burn, scald, hot oil" in seen["topic"]
    assert found in seen["back"] and seen["focus"] == found
    assert "Actualizar el sistema\nAyuda de AI-2  ·  Español" in seen["title"]
    assert "No matching titles or search terms." in seen["none"] and "Search" in seen["none"]
    assert seen["contents"][-3:] == ["Start here", "Burn or scald from heat", "Cuts and scrapes"]
    assert "Cuts and scrapes\nFirst Aid  ·  English  ·  Search term: blood" in seen["in pack"]
    assert "Burn or scald from heat" not in seen["in pack"] and "Show all topics" in seen["in pack"]
    assert "Press." in seen["in pack topic"] and seen["in pack back"] == seen["in pack"]
    assert seen["all again"] == seen["contents"] == seen["cleared"]
    assert "No matching titles or search terms." in seen["in pack none"] and "Ask a question" in seen["in pack none"]
    assert seen["question"] == "volcano" and "Installed Knowledge Packs" in seen["home"]
    assert seen["never"] == []


def test_the_question_keeps_its_language_and_category_whatever_the_list_shows(tmp_path):
    """Review of #282, 2026-12-31: the list of installed Knowledge Packs put its own language
    back into the question box each time the first page was drawn."""
    seen = drive("asked", tmp_path)
    aid = seen["category"]
    assert aid not in ("all", "other")
    assert seen["fresh"] == ["", ["all", "all"], ["All languages"], ""]
    assert seen["chosen"] == ["", ["en", aid], ["All languages"], ""]
    assert seen["list on all languages"] == ["volcano", ["en", aid], ["All languages"], ""]
    assert seen["list chosen"] == ["volcano", ["es", aid], ["Español"], "es"]
    assert seen["list differs"] == ["", ["en", aid], ["Español"], "es"]
    assert seen["list back to all"] == ["", ["all", aid], ["All languages"], ""]


def test_titles_keep_the_choice_tell_twins_apart_and_never_show_a_changed_pack(tmp_path):
    """Review of the four pull requests together, 2026-12-31."""
    seen = drive("titles", tmp_path)
    language, category = seen["chosen"]
    assert language == "en" and category not in ("all", "other")
    assert "No matching titles or search terms." in seen["none"]
    assert seen["back from none"] == ["volcano", [language, category]]
    assert seen["asked from pack"] == ["volcano", [language, category]]
    assert seen["same"] == ["Same title\nField Notes  ·  English  ·  notes-a",
                            "Same title\nField Notes  ·  English  ·  notes-b"]
    assert seen["twice"] == ["Twice told\nDup  ·  English  ·  dup  ·  a.txt",
                             "Twice told\nDup  ·  English  ·  dup  ·  b.txt"]
    assert seen["markup"] == ["<b>Bold</b> & brave\nMarks  ·  English  ·  Search term: <i>slanted</i>"]
    assert seen["markup read as text"] == [True]
    changed = seen["back to a changed pack"]
    assert not any("Cuts and scrapes" in text or "Another Pack" in text for text in changed)
    assert "No matching titles or search terms." in changed and "Find in titles" in changed
    assert seen["opened a changed pack"] == ["This pack has changed. Open it again.",
                                             ["Same title\nField Notes  ·  English"]]
    assert seen["could not read"] == ["Could not read Field Notes.", ["Same title\nField Notes  ·  English"]]
    assert seen["never"] == []


def test_the_creator_takes_the_authors_search_term_labels(tmp_path):
    seen = drive("labels", tmp_path)
    hint = "Copy each heading exactly as it appears in your topics, without the colon. Use one line per heading."
    error = "Enter each heading only once and leave out the colon."
    assert "Search term labels (optional)" in seen["editor"] and hint in seen["editor"] and error not in seen["editor"]
    position = seen["editor"].index
    assert position("Document language (or enter a language code)") < position("Search term labels (optional)") \
        < position("Paste notes (optional)")
    for key, kept in (("wrong e", "Słowa kluczowe\nSłowa kluczowe"), ("wrong :", "Słowa kluczowe:")):
        shown, focused, text = seen[key]
        assert error in shown and focused and text == kept
    assert seen["made after wrong"] == []
    assert seen["made"] == [["Pomoc", "pl", "Jak kliknąć", ["Słowa kluczowe", "Search terms"]]]
    assert seen["never"] == []


def test_a_question_is_searched_in_the_window(tmp_path):
    seen = drive("search", tmp_path)
    assert "Search Knowledge Packs" in seen["home"]
    # Without its model the download is offered. Cancelled, the page stays and it is offered again; after
    # Read now the next question finds titles and nothing is asked.
    assert "Installed Knowledge Packs" in seen["no model"] and "Closest passages" not in seen["no model"]
    for page in (seen["no model, read"], seen["no model again"]):
        assert "You can read the topics without the search model." in page and "Download search model" in page
    assert len(seen["asked"]) == 2
    assert seen["pulled"] == [["model", "pull", "nomic-embed-text-v1.5"]]
    assert seen["capital"].index("The capital of Spain is Madrid.") < seen["capital"].index("Source: https://example.org/spain")
    assert "A passage may not answer it" in seen["capital"]
    for text in ("Spain", "MONEY", "The euro is used.", "Everyday Reference (MIT)", "Made by somebody.", "example.org/spain"):
        assert text in seen["topic"]
    assert seen["back"] == seen["capital"]
    # The license and the author are on the page where the passage is read, once, and not under one's own.
    assert seen["capital"].count("Everyday Reference (MIT)") == 1
    assert seen["capital"].count("Made by somebody.") == seen["capital"].count("From the Knowledge Pack ")
    assert "(MIT)" not in seen["own"] and "Made by" not in seen["own"]
    burn = seen["burn"]
    assert burn.index("starts partway") < burn.index("Read the complete topic") < burn.index("… Cool a burn")
    assert "First Aid: " in seen["Spanish"] and "Everyday Reference" not in seen["Spanish"]
    # Nothing here is shared, so documents of one's own are searched too.
    assert "My secret notes." in seen["own"] and "Everyday Reference" not in seen["own"]
    assert "My secret notes." in seen["own topic"] and "license" not in seen["own topic"]
    assert "Not searched this time: First Aid" in seen["broken"] and "The capital of sums" in seen["broken"]
    # A topic opened after its Knowledge Pack was replaced is the one that was found; the next search finds the new one.
    for page in (seen["to be replaced"], seen["replaced, topic"]):
        assert "The capital of Spain" in page and "Made by somebody." in page and "sums" not in page
    for page in (seen["replaced, again"], seen["replaced, again, topic"]):
        assert "The capital of sums." in page and "Basic Math (MIT)" in page and "Made by a teacher." in page
        assert "Spain" not in page and "example.org" not in page and "Everyday" not in page
    # Back finds the place, however short the topic was.
    assert len(seen["places"]) == 20
    for left, found, above in seen["places"]:
        assert left > 100 and above < left and abs(found - left) < 1, seen["places"]
    assert "No Knowledge Pack here is in that language" in seen["gone"]


def test_a_question_can_be_read_now_whatever_the_search_model_does(tmp_path):
    seen = drive("read-now", tmp_path)
    without = "You can read the topics without the search model."
    found = "Actualizar el sistema\nAyuda de AI-2  ·  Español"
    # The question about a missing search model: reading first, and where Enter lands.
    shown, safe, answers = seen["dialog"]
    assert shown == ["The search model needs a one-time download of 345 MB.", without, "Read now",
                     "Download search model", "Search available packs", "Cancel"]
    assert safe == "Read now" and answers == ["read", "download", "available", "cancel"]
    shown, safe, answers = seen["dialog, own"]              # nothing to read by title, nothing else to search
    assert "Read now" not in shown and "Search available packs" not in shown and without not in shown
    assert safe == "Cancel" and answers == ["download", "cancel"]
    # Cancel, Escape and closing the dialog are one answer.
    assert seen["dismissed"] == ["cancel", "cancel", "cancel"]
    # Cancel leaves the page with the question, its language and category, refuses nothing, and the
    # next search asks again.
    kept = ["Actualizar el sistema", ["es", "all"]]
    page, left, asked, refused = seen["cancel"]
    assert "Installed Knowledge Packs" in page and left == kept and asked == [[345, True, False]] and refused == []
    page, left, asked, refused = seen["cancel again"]
    assert "Installed Knowledge Packs" in page and left == kept and asked == [[345, True, False]] * 2
    assert refused == [] and seen["before any download"] == [[], []]    # no download and no search model so far
    # Read now declines for this window: the titles now, and for the next question without asking.
    page, offer, refused = seen["read"]
    assert offer == [430, True, False] and refused == ["nomic-embed-text-v1.5", "nomic-embed-text-v2-moe"]
    assert seen["declined"][1] == 3
    for page in (page, seen["declined"][0], seen["declined back"]):
        assert without in page and "Download search model" in page and found in page and "Abre" not in page
    assert "Abre Actualizaciones" in seen["declined topic"] and "Made by somebody." in seen["declined topic"]
    assert "No matching titles or search terms." in seen["declined, nothing"]
    page, text = seen["declined, nothing, back"]            # the list is one press away, with the text
    assert "Installed Knowledge Packs" in page and text == "capital of Madrid"
    # Documents of one's own alone, after declining: no titles to read, no Knowledge Pack stands in, not asked.
    page, count = seen["own, declined"]
    assert "Search is unavailable right now." in page and "Download search model" in page and count == 3
    assert "Read now" not in page and "Everyday" not in page and "Ayuda" not in page
    # Cancelled there, nothing is declined: the page stays with the question and it is asked again.
    kept = ["secret", ["all", "own"]]
    page, left, offer, refused = seen["own, cancel"]
    assert "Installed Knowledge Packs" in page and "Search is unavailable" not in page
    assert left == kept and offer == [85, False, False] and refused == []
    page, left, count, refused = seen["own, cancel again"]
    assert "Search is unavailable" not in page and left == kept and count == 5 and refused == []
    # A download that fails says so, and reading and trying again are there.
    page, status, pulled = seen["failed download"]
    assert "The download failed. You can still read the topics." in page and status == "no network"
    assert page.index("Read now") < page.index("Try again") and "Download search model" not in page
    assert pulled == ["nomic-embed-text-v1.5"]
    assert found in seen["failed download, read"] and "Download search model" in seen["failed download, read"]
    page, pulled = seen["retried"]
    assert "Abre Actualizaciones" in page and pulled == ["nomic-embed-text-v1.5", "nomic-embed-text-v2-moe"]
    # One search model of two: what can be searched is, and what was left out is named.
    for page in (seen["partial"][0], seen["partial again"][0]):
        assert "The capital of Spain is Madrid." in page and "Not searched this time: Ayuda de AI-2" in page
        assert "Read now" in page and "Download search model" in page and "Try again" not in page
    assert seen["partial"][1] == [345, True, True] and seen["partial again"][1] == 7       # asked once, not again
    assert "No matching titles or search terms." in seen["partial, read"]
    # An engine that does not answer: one neutral line, since it does not say why.
    page = seen["failed start"]
    assert "Search is unavailable right now." in page and "Read now" in page and "Try again" in page
    assert "Download search model" not in page and "The capital of Spain is Madrid." in seen["failed start, again"]
    # A search that does not come back: Read now is there from the start, outside the waiting page.
    assert seen["waiting"] == ["Searching…", False, 1]
    assert seen["waiting longer"] == "Search is still running. You can read now."
    page, usable, button, at_work = seen["reading"]
    assert found in page and usable and not button and at_work == 1
    assert seen["second"] == [True, 2, 1]                   # the second waits behind it and starts no search model
    # What comes late changes nothing, and the search that nobody waited for never ran.
    page, title, status, started = seen["late"]
    assert page == seen["reading topic"] and title == "Actualizar el sistema" and status == "" and started == 1
    assert "The capital of Spain is Madrid." in seen["works"] and "Search is unavailable" not in seen["works"]
    assert seen["closing"] == [] and seen["closed"] == [1]


def test_a_search_model_on_its_way_is_seen_and_can_be_stopped_on_every_page(tmp_path):
    """Review of the four pull requests together, 2026-12-31: after Read now a download went on
    unseen, could not be stopped, started the next search model and held the window open."""
    seen = drive("download", tmp_path)
    found = "Actualizar el sistema\nAyuda de AI-2  ·  Español"
    coming = ["Downloading the search model…  12 MB    3%", True, False]
    nothing = [False, False, False]
    # Read now before anything is looked at, and not where there is nothing to read by title.
    assert seen["at once"] == [True, True, 0] and seen["at once, own"] == [False, True]
    # While it comes: the line and its Cancel, Read now beside it, and reading leaves both.
    assert seen["waiting"] == [True, False, "", coming]
    assert found in seen["reading"] and seen["reading, row"] == [coming, True]
    page, row, running = seen["other search"]               # a search that needs another search model
    assert "The capital of Spain is Madrid." in page and row == coming and running
    assert seen["asked again"] == [0, ["nomic-embed-text-v2-moe"], True, coming]
    # Canceled on the waiting page: the page as it was, and nothing left as a search model.
    page, left, row, ended, here, status = seen["canceled waiting"]
    assert "The capital of Spain is Madrid." in page and left == ["Actualizar el sistema", ["es", "all"]]
    assert row == nothing and ended and here == ["nomic-embed-text-v1.5"] and status == ""
    # Canceled while reading: the first transfer is ended and the second search model never starts.
    assert seen["waiting, two"][3] == coming
    assert seen["canceled reading"] == [True, nothing, True, ["nomic-embed-text-v1.5"], []]
    pulled, here, row, page, left = seen["canceled between"]
    assert pulled == ["nomic-embed-text-v1.5"] and here == ["nomic-embed-text-v1.5"] and row == nothing
    assert found in page and left[0] == "Actualizar el sistema"         # the page it was asked from
    # Ended or failed while reading: said under the page, which stays.
    both = ["nomic-embed-text-v1.5", "nomic-embed-text-v2-moe"]
    assert seen["done reading"] == [True, ["The search model is downloaded.", False, False], both, ""]
    assert seen["done, next page"] == [True, nothing]
    failed = ["The download failed.", False, True]
    assert seen["failed reading"] == [True, failed, ""] and seen["failed, next page"] == failed
    assert seen["retried"] == [["The search model is downloaded.", False, False], both]
    # Declined in the question and then asked for by its button: the download counts, and the same
    # question waits for it unasked. The other search model stays declined. (Review of PR 283.)
    assert seen["declined both"] == both
    moe = ["nomic-embed-text-v2-moe"]
    assert seen["declined, then asked for"] == [True, coming, 0, moe, both]
    assert seen["the other one"] == [True, True, 0, moe]
    # Install from a file and Create do not fetch the search model that is coming a second time.
    busy = "The search model that this needs is being downloaded. Try again when the download has ended."
    assert seen["same search model"] == [False, busy]
    answer, text, usable, running = seen["another search model"]
    assert answer and "one-time download of 85 MB" in text and usable and running
    # Canceled: the earlier answer stands again, and nothing is fetched.
    assert seen["canceled, declined again"] == [True, True, 0, moe, both, nothing]
    answer, text = seen["same search model, later"]
    assert answer and "one-time download of 345 MB" in text
    # Closed: the transfer is ended first, no process is left and no search model was kept.
    assert seen["closed"] == [[1], True, [], True]


def test_nothing_is_wider_than_the_window(tmp_path):
    seen = drive("width", tmp_path)
    assert len(seen) == 1 + 3 * 3 + 7 * 3 + 4 * 3 and not {k: v for k, v in seen.items() if v}


def test_closing_while_it_starts_shares_nothing(tmp_path):
    assert drive("close", tmp_path) == {"before": False, "while closing": False, "after": False}


def test_a_code_that_cannot_be_read_leaves_the_address_and_the_button(tmp_path):
    seen = drive("bad-code", tmp_path)
    assert seen["sharing"] and seen["stop"]
    assert "http://127.0.0.1:" in seen["words"] and "without a password" in seen["words"]


def test_many_changes_keep_the_window_on_the_screen(tmp_path):
    seen = drive("changes", tmp_path)
    assert all(f"Knowledge Pack number {n}" in seen["words"] for n in range(8))
    assert "No longer shared" in seen["words"] and len(seen["status"]) < 100
    assert max(*seen["height"], seen["height after"]) <= 560
    assert not seen["after"] and not seen["stop after"] and seen["page after stop"] == 0


def test_losing_the_address_ends_sharing_and_it_does_not_come_back_by_itself(tmp_path):
    seen = drive("network", tmp_path)
    assert seen["sharing"] and seen["unknown"]
    assert not seen["after"] and "no longer has the address 127.0.0.1" in seen["status"]
    assert seen["again"] and seen["status again"] == "" and not seen["closed"]


def test_when_every_pack_is_left_out_it_says_why(tmp_path):
    seen = drive("all-held", tmp_path)
    assert not seen["sharing"] and not seen["stop"]
    assert "There is no Knowledge Pack to share." in seen["words"]
    assert seen["words"].count("it also holds documents of your own") == 8


UP_DOWN_BACK = ["add", "DeactivateConnection", "ActivateConnection"]


@pytest.mark.parametrize("case", ["own-wifi", "own-wifi-close"])
def test_a_wifi_network_of_its_own_starts_on_the_button_and_ends_with_sharing(tmp_path, case):
    seen = drive(case, tmp_path)
    assert "leaves the Wi-Fi network “Home”" in seen["offer"] and seen["calls before"] == []
    assert seen["sharing"] and seen["stop"] and seen["calls sharing"] == ["add"]
    assert "AI-2 Knowledge Packs " in seen["words"] and "Password:" in seen["words"]
    assert "http://127.0.0.1:" in seen["words"] and "without a password" not in seen["words"]
    assert max(seen["height"]) <= 640
    assert not seen["after"] and not seen["up"] and seen["calls"] == UP_DOWN_BACK


def test_the_network_is_taken_down_when_sharing_cannot_start(tmp_path):
    seen = drive("own-wifi-taken", tmp_path)
    assert "already shared" in seen["message"] and seen["calls"] == UP_DOWN_BACK and not seen["stop"]


def test_a_network_that_does_not_end_is_not_called_ended(tmp_path):
    seen = drive("own-wifi-deaf", tmp_path)
    text, button, answers, up = seen["still on"]
    assert "may still be on" in text and "Nothing is shared" not in text and button and up and not answers
    assert not seen["up"] and "Nothing is shared now." in seen["words after"]


def test_neither_after_a_start_that_failed(tmp_path):
    seen = drive("own-wifi-open", tmp_path)
    assert not seen["sharing"] and seen["stop"] and "keep it apart" in seen["words"] and "may still be on" in seen["words"]
    assert not seen["up"] and "Nothing is shared now." in seen["words after"]


def test_closing_while_it_loads_never_touches_the_wifi(tmp_path):
    assert drive("own-wifi-loading", tmp_path) == {"calls": [], "after": False}


def test_a_network_chosen_meanwhile_is_shown_before_it_is_left(tmp_path):
    seen = drive("own-wifi-changed", tmp_path)
    assert seen["calls"] == [] and not seen["sharing"] and not seen["stop"]
    assert "leaves the Wi-Fi network “School”" in seen["words"] and "has changed meanwhile" in seen["words"]


def test_the_earlier_network_that_does_not_come_back_is_said(tmp_path):
    seen = drive("own-wifi-no-way-back", tmp_path)
    assert seen["calls"] == UP_DOWN_BACK and not seen["up"] and not seen["after"]
    assert "Nothing is shared now." in seen["words after"] and "could not go back to the Wi-Fi" in seen["words after"]


def test_a_network_that_is_no_longer_kept_apart_ends_with_the_right_reason(tmp_path):
    seen = drive("own-wifi-apart", tmp_path)
    assert not seen["up"] and not seen["after"]
    assert "no longer keep the Wi-Fi network apart" in seen["words after"] and "the address" not in seen["words after"]
