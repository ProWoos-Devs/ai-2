"""Run by test_packwindow.py on a virtual screen: the sharing page of the
Knowledge Packs window, pressed like a person would. Prints what it saw."""
import json
import pathlib
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

sys.path[:0] = [str(pathlib.Path(__file__).parent), str(pathlib.Path(__file__).parents[1])]
import test_ownwifi as o                                   # noqa: E402
import test_webshare as t                                   # noqa: E402
from ai2 import doc, ownwifi, packwindow, webshare                   # noqa: E402
from ai2.packwindow import GLib, Gtk                        # noqa: E402

case = sys.argv[1]
with socket.socket() as free:
    free.bind(("127.0.0.1", 0))
    webshare.PORT = free.getsockname()[1]
webshare.addresses = lambda: [("wlan0", "127.0.0.1")]
packwindow.LOOK_EVERY = 1
has = [True]
webshare.has_address = lambda address: has[0]
seen = {}


def turn(seconds=0.0, until=lambda: False):
    end = time.monotonic() + (seconds or 15)
    while time.monotonic() < end and not until():
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.01)
    assert seconds or until(), "did not happen in time"


def answers():
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{webshare.PORT}/", timeout=2).status == 200
    except OSError:
        return False


def words(widget):
    if not widget.get_visible():
        return []
    if isinstance(widget, Gtk.Label) or isinstance(widget, Gtk.Button) and widget.get_label():
        return [widget.get_label() or ""]
    return sum((words(c) for c in widget.get_children()), []) if isinstance(widget, Gtk.Container) else []


for n in range(8):
    t.add_pack(f"pack-{n}", {"a.txt": [f"Topic {n}"]}, f"Knowledge Pack number {n}")
if case == "all-held":
    for n in range(8):
        t.add_own(f"pack-{n}", "diary.txt", "mine")
if case == "bad-code":
    webshare.qr_png = lambda text, dot=6: b"\x89PNG\r\n\x1a\nnot really"
slow = [case == "close"]
if case == "close":
    def held(text, dot=6):
        while slow[0]:
            time.sleep(0.01)
    webshare.qr_png = held

bus = o.PaperBus(o.HOME, address="127.0.0.1")
ownwifi.Bus = lambda: bus
ownwifi.PLACE, ownwifi.STOP_WAIT = f"\0ai2-test-{webshare.PORT}", 0.5
ownwifi.BACK_WAIT = 1.0
apart = [case != "own-wifi-open"]
ownwifi.guarded = lambda card, ident: apart[0]
own = case.startswith("own-wifi")
if case == "own-wifi-taken":
    taken = socket.create_server(("127.0.0.1", webshare.PORT))
packwindow.PackWindow.message = lambda self, text, confirm=False: seen.setdefault("message", text)


def press(label, widget):
    if isinstance(widget, Gtk.Button) and label in (widget.get_label(), widget.get_accessible().get_name()):
        widget.clicked()
        return True
    return isinstance(widget, Gtk.Container) and any(press(label, c) for c in widget.get_children())


window = packwindow.PackWindow()
window.present()
turn(0.3)
seen["before"] = answers()
if case == "contents":
    def click(label):
        assert press(label, window.page), (label, words(window.page))
        turn(until=lambda: not window.busy)
        turn(0.2)

    system = pathlib.Path(doc.system_doc_root())
    system.mkdir(parents=True, exist_ok=True)
    for name in ("everyday", "linux-essentials", "ai2-help"):
        t.add_pack(name, {"a.txt": ["A topic\n\nRead me."]}, name)
        pathlib.Path(doc.index_path(name)).parent.rename(system / name)
    topics = {f"{i}.txt": [f"Capítulo {i:02}\n\nTexto {i}."] for i in range(32)}
    topics["start-here.txt"] = ["Inicio"]
    topics["about-this-pack.txt"] = ["Acerca de\n\nPrimero.\n\nÚltimo."]
    t.add_pack("help-es", topics, "Ayuda de AI-2", languages=["es"],
               sources=[{"file": "about-this-pack.txt", "url": "https://example.org/about"}])
    t.add_own("help-es", "secret.txt", "Private notes.")
    window.home()
    turn(0.2)
    seen["home"] = words(window.page)
    for name in ("everyday", "linux-essentials", "ai2-help"):
        click("Open " + name)
        assert "A topic" in words(window.page)
        click("Back")
    click("Español")
    click("Open Ayuda de AI-2")
    seen["contents"] = words(window.page)
    scroll = window.pane.get_vadjustment()
    scroll.set_value(scroll.get_upper())
    left = scroll.get_value()
    click("Acerca de")
    seen["topic"] = "\n".join(words(window.page))
    click("Back")
    seen["scroll"] = [left, scroll.get_value()]
    seen["focused topic"] = window.get_focus().get_label()
    click("Back")
    seen["focused pack"] = window.get_focus().get_accessible().get_name()
    seen["back"] = words(window.page)
    window.message = lambda text, confirm=False: seen.update(remove=text) or False
    click("Remove")
    click("Open Ayuda de AI-2")
    click("Acerca de")
    t.replace("help-es", {"a.txt": ["Replacement"]}, "New pack", languages=["es"])
    click("Back")
    seen["changed"] = words(window)
    print("SEEN" + json.dumps(seen))
    sys.exit()

if case in ("find", "labels"):
    from ai2 import cli, packsearch

    def find(kind, widget):
        if isinstance(widget, kind):
            return [widget]
        return sum((find(kind, c) for c in widget.get_children()), []) if isinstance(widget, Gtk.Container) else []

    def click(label):
        assert press(label, window.page), (label, words(window.page))
        turn(until=lambda: not window.busy)
        turn(0.2)

    def plain():
        import re
        return [re.sub(r"<[^>]+>", "", text) for text in words(window.page)]
    never = []
    cli._question_embedder = lambda *a: never.append("search model")
    packsearch.runtime.find_model_file = lambda name: never.append("model file")
    packwindow.packcreator.run_cli = lambda *a, **k: never.append("command")

if case == "find":
    burn = "Burn or scald from heat\n\nSearch terms: burn, scald, hot oil\n\nCool the burn."
    t.add_pack("first-aid", {"burn.txt": [burn], "cuts.txt": ["Cuts and scrapes\n\nSearch terms: cut, blood\n\nPress."],
                             "start-here.txt": ["Start here\n\nRead me."]},
               "First Aid", search_terms_labels=["Search terms"])
    t.add_pack("help-es", {"a.txt": ["Actualizar el sistema\n\nAbre Actualizaciones."]}, "Ayuda de AI-2", languages=["es"])
    t.add_own("my-notes", "diary.txt", "hot oil diary")
    window.home()
    turn(0.2)
    find(Gtk.Entry, window.page)[0].set_text("hot oil")
    click("Find in titles")
    seen["term"] = plain()
    found = "Burn or scald from heat\nFirst Aid  ·  English  ·  Search term: hot oil"
    click(found)
    seen["topic"] = plain()
    click("Back")
    seen["back"] = plain()
    seen["focus"] = window.get_focus().get_label()
    find(Gtk.Entry, window.page)[0].set_text("Actualizar el sistema")
    click("Find in titles")
    seen["title"] = plain()
    find(Gtk.Entry, window.page)[0].set_text("How do I cool a burn?")
    click("Find in titles")
    seen["none"] = plain()
    window.home()
    turn(0.2)
    click("Open First Aid")
    seen["contents"] = plain()
    box = find(Gtk.Entry, window.page)[0]
    box.set_text("blood")
    box.activate()                                  # Enter finds in titles here
    turn(until=lambda: not window.busy)
    turn(0.2)
    seen["in pack"] = plain()
    click("Cuts and scrapes\nSearch term: blood")
    seen["in pack topic"] = plain()
    click("Back")
    seen["in pack back"] = plain()
    click("Show all topics")
    seen["all again"] = plain()
    box = find(Gtk.Entry, window.page)[0]
    box.set_text("volcano")
    click("Find in titles")
    seen["in pack none"] = plain()
    box = find(Gtk.Entry, window.page)[0]
    box.set_text("")
    box.activate()
    turn(0.3)
    seen["cleared"] = plain()
    box = find(Gtk.Entry, window.page)[0]
    box.set_text("volcano")
    click("Find in titles")
    click("Ask a question")
    seen["question"] = find(Gtk.Entry, window.page)[0].get_text()
    seen["home"] = plain()
    seen["never"] = never
    print("SEEN" + json.dumps(seen))
    sys.exit()

if case == "labels":
    made = []
    packwindow.packcreator.create = lambda *a, **k: (made.append([a[0], a[1], a[3], k.get("labels")]),
                                                     ("pomoc", {"title": "Pomoc", "languages": ["pl"]}))[1]
    packwindow.PackWindow.confirm_model = lambda self, model, prompt, always=False: True
    packwindow.detect = lambda: type("Hardware", (), {"ram_mib": 64000})()
    window.editor()
    turn(0.2)
    seen["editor"] = plain()
    title, language = find(Gtk.Entry, window.page)[:2]
    labels, notes = find(Gtk.TextView, window.page)
    title.set_text("Pomoc")
    language.set_text("pl")
    notes.get_buffer().set_text("Jak kliknąć")

    def create(text):
        labels.get_buffer().set_text(text)
        assert press("Create", window.page)
        turn(0.1)
        turn(until=lambda: not window.busy)
        turn(0.2)
    for wrong in ("Słowa kluczowe\nSłowa kluczowe", "Słowa kluczowe:"):
        create(wrong)
        seen["wrong " + wrong[-1]] = [plain(), window.get_focus() is labels,
                                      labels.get_buffer().get_text(*labels.get_buffer().get_bounds(), True)]
    seen["made after wrong"] = list(made)
    create("  Słowa kluczowe \n\nSearch terms\n")
    seen["made"] = made
    seen["never"] = never
    print("SEEN" + json.dumps(seen))
    sys.exit()

if case == "home":
    t.add_pack("first-aid", {"a.txt": ["A"]}, "First Aid", languages=["en"])
    t.add_pack("real8-finanzas-es", {"a.txt": ["A"]}, "Finanzas", languages=["es"])
    t.add_pack("plain", {"a.txt": ["A"]}, "No language given", languages=[])
    window.home()
    turn(0.3)
    seen["all"] = "\n".join(words(window))
    for language in ("Español", "English"):
        assert press(language, window)
        turn(0.3)
        seen[language] = "\n".join(words(window))
    window.share_choice()
    window.home()                                   # the choice is still there on the way back
    seen["back"] = "\n".join(words(window))
    window.share_choice()
    seen["share, English"] = "\n".join(words(window))
    shutil.rmtree(pathlib.Path(doc.index_path("real8-finanzas-es")).parent)              # with it goes the last other language, and the buttons
    window.home()
    seen["one language"] = "\n".join(words(window))
    window.share_choice()
    seen["share, all"] = "\n".join(words(window))
    print("SEEN" + json.dumps(seen))
    sys.exit()
if case == "search":
    from ai2 import cli, packsearch
    t.add_pack("everyday", {"spain.txt": ["Spain\n\nThe capital of Spain is Madrid.\n\nMONEY\n\nThe euro is used."]},
               "Everyday Reference", sources=[{"file": "spain.txt", "url": "https://example.org/spain"}])
    t.add_pack("first-aid", {"burns.txt": ["Burns\n\nLook at the skin.", "Cool a burn under running water."]},
               "First Aid", languages=["es"])
    t.add_own("my-notes", "diary.txt", "My secret notes.")
    here = [None]
    asked, says, pulled = [], [False], []
    packsearch.runtime.find_model_file = lambda name: here[0]

    def embedder(hw, wait, idle):
        def embed(model, text):
            if not here[0]:
                raise RuntimeError("not downloaded here")
            return t.vec(text)
        return embed
    cli._question_embedder, cli._resident_embedder = embedder, lambda: None
    packwindow.PackWindow.message = lambda self, text, confirm=False: (asked.append(text), says[0])[1]
    packwindow.packcreator.run_cli = lambda args, **more: (pulled.append(args), here.__setitem__(0, "/model"))

    def find(kind, widget):
        if isinstance(widget, kind):
            return [widget]
        return sum((find(kind, c) for c in widget.get_children()), []) if isinstance(widget, Gtk.Container) else []

    def ask(question, language="all", category="all"):
        find(Gtk.Entry, window.page)[0].set_text(question)
        for pick, code in zip(find(Gtk.ComboBoxText, window.page), (language, category)):
            assert pick.set_active_id(code), code
        assert press("Search", window.page)
        turn(0.1)
        turn(until=lambda: not window.busy)
        turn(0.2)
        return "\n".join(words(window.page))

    def whole():
        press("Read the complete topic", window.page)
        turn(0.2)
        topic = "\n".join(words(window.page))
        press("Back", window.page)
        return topic

    window.home()
    seen["home"] = "\n".join(words(window.page))
    seen["no model"], seen["no model again"] = ask("capital"), ask("capital")
    seen["asked"] = list(asked)
    window.refused.clear()
    says[0] = True
    seen["capital"], seen["pulled"] = ask("capital of Madrid"), pulled
    assert press("Read the complete topic", window.page)
    turn(0.2)
    seen["topic"] = "\n".join(words(window.page))
    assert press("Back", window.page)
    turn(0.2)
    seen["back"] = "\n".join(words(window.page))
    seen["burn"] = ask("burn water")
    seen["Spanish"] = ask("capital of Madrid", language="es")
    seen["own"] = ask("secret", category="own")
    assert press("Read the complete topic", window.page)
    seen["own topic"] = "\n".join(words(window.page))

    # another Knowledge Pack takes the name of the one on the screen
    window.home()
    seen["to be replaced"] = ask("capital of Madrid")
    t.replace("everyday", {"spain.txt": ["Sums\n\nThe capital of sums."]}, "Basic Math", attribution="Made by a teacher.")
    seen["replaced, topic"] = whole()
    seen["replaced, again"] = ask("capital")
    seen["replaced, again, topic"] = whole()

    # a topic shorter than the results it is read from, at the bottom of the page
    t.add_pack("long", {"rain.txt": ["Rain\n\n" + "\n\n".join(["Water falls."] * 9)], "sea.txt": ["Sea\n\nWater."],
                        "ice.txt": ["Ice\n\nCold water."]}, "Long")
    window.resize(600, 300)
    ask("water x")
    scroll = window.pane.get_vadjustment()
    seen["places"] = []
    for n in range(20):
        turn(0.05)
        scroll.set_value(scroll.get_upper())
        place = scroll.get_value()
        [b for b in find(Gtk.Button, window.page) if b.get_label() == "Read the complete topic"][-1].clicked()
        turn(0.05)
        above = scroll.get_upper() - scroll.get_page_size()
        [b for b in find(Gtk.Button, window.page) if b.get_label() == "Back"][-1].clicked()
        turn(0.05 + n % 3 * 0.02)
        seen["places"].append([place, scroll.get_value(), above])

    # the last Knowledge Pack of a category goes while its category is chosen
    window.home()
    ask("burn", language="es")
    shutil.rmtree(pathlib.Path(doc.index_path("first-aid")).parent)
    find(Gtk.Entry, window.page)[0].set_text("burn")
    assert press("Search", window.page)
    turn(until=lambda: not window.busy)
    seen["gone"] = "\n".join(words(window.page))

    t.add_pack("first-aid", {"burns.txt": ["Burns"]}, "First Aid")
    window.home()
    pathlib.Path(doc.index_path("first-aid")).write_bytes(b"not an index " * 99)
    seen["broken"] = ask("capital of Madrid")
    print("SEEN" + json.dumps(seen))
    sys.exit()
if case == "width":
    from ai2 import i18n
    pane = window.page.get_ancestor(Gtk.ScrolledWindow)
    details = {"title": "Notes", "language": "en"}
    t.add_pack("long", {"a.txt": ["A long title " * 7 + "\n\n" + "Donaudampfschifffahrtsgesellschaft" * 5]},
               "A Knowledge Pack " * 5, sources=[{"file": "a.txt", "url": "https://example.org/" + "a" * 200}])

    def results(read=False):
        source = next(s for s in packwindow.packsearch.Sources().packs() if s.name == "long")
        hit = {"pack": source, "title": source.titles["a.txt"], "document": "a.txt", "cited": "a.txt, part 1 of 9",
               "url": "https://example.org/" + "a" * 200, "partway": True, "paragraphs": ["word" * 60, "Text " * 60],
               "topic": ["word" * 60]}
        window.results("question " * 30, webshare.Choice(),
                       webshare.Answer([hit], ["A Knowledge Pack " * 5], state=()))
        if read:
            window.topic(hit, window.home)

    def too_wide(name, language):
        turn(0.2)
        across = pane.get_hadjustment()
        seen[f"{name} {language}"] = across.get_upper() - across.get_page_size()

    for n, count in ((0, 2), (1, 4), (2, 8)):
        for code in ["en", "es", "de", "pl", "pt", "fr", "it", "nl"][:count]:
            t.add_pack(f"in-{code}-{n}", {"a.txt": ["A"]}, f"In {code}", languages=[code])
        for language in ("en", "es", "de"):
            with i18n.speaking(language):
                window.home()
                too_wide(f"home, {count} languages", language)
                for page in () if n else (results, lambda: results(True), window.share_choice, window.editor, lambda: window.ready("notes", details),
                                          lambda: window.community("notes", details),
                                          lambda: window.offer_wifi(bus, ownwifi.find_card(bus))):
                    page()
                    too_wide(window.get_title(), language)
    print("SEEN" + json.dumps(seen))
    sys.exit()
if own:
    assert press("Share Knowledge Packs", window) and press("With a Wi-Fi network of its own", window)
    turn(until=lambda: not window.busy)
    turn(0.3)
    seen["offer"], seen["calls before"] = "\n".join(words(window)), [c[0] for c in bus.calls]
    if case == "own-wifi-changed":
        bus.cards["/d/0"][4] = "School"
    if case == "own-wifi-open":
        bus.deaf = True
    if case == "own-wifi-loading":
        real = webshare.Library
        webshare.Library = lambda: (time.sleep(1), real())[1]
    assert press(packwindow.tr("Start the network"), window)
    if case == "own-wifi-loading":
        turn(0.3)
        gone = []
        window.connect("destroy", lambda *_: gone.append(1))
        Gtk.main_quit = lambda: None
        window.close()
        turn(until=lambda: gone)
        print("SEEN" + json.dumps({"calls": bus.calls, "after": answers()}))
        sys.exit()
else:
    window.share()
if case == "close":
    turn(0.5)
    window.close()
    turn(0.5)
    seen["while closing"] = answers()
    slow[0] = False
    gone = []
    window.connect("destroy", lambda *_: gone.append(1))
    Gtk.main_quit = lambda: None
    turn(until=lambda: gone)
    seen["after"] = answers()
else:
    turn(until=lambda: not window.busy)
    turn(0.3)
    seen["sharing"] = answers()
    seen["stop"] = window.stop_button.get_visible()
    seen["words"] = "\n".join(words(window))
    if own:
        seen["height"] = window.get_size()
        if len(sys.argv) > 2:                       # by hand: a picture of the page
            subprocess.run(["import", "-window", "root", sys.argv[2]])
        seen["calls sharing"] = [c[0] for c in bus.calls]
        if case == "own-wifi-deaf":
            bus.deaf = True
            window.stop_button.clicked()
            turn(until=lambda: not window.busy)
            seen["still on"] = ["\n".join(words(window)), window.stop_button.get_visible(), answers(), bool(bus.own)]
            bus.deaf = False
        if case == "own-wifi-open":
            bus.deaf = False
        if case in ("own-wifi", "own-wifi-deaf", "own-wifi-open"):
            window.stop_button.clicked()
            turn(until=lambda: not window.busy)
        elif case == "own-wifi-no-way-back":
            bus.joins = 0                                       # accepted, and then nothing comes of it
            window.stop_button.clicked()
            turn(until=lambda: not window.busy)
        elif case == "own-wifi-apart":
            apart[0] = False
            turn(until=lambda: window.sharing is None and not window.busy)
        elif case == "own-wifi-close":
            Gtk.main_quit = lambda: None
            window.close()
        turn(0.5)
        seen["after"] = answers() if case != "own-wifi-taken" else None
        seen["calls"], seen["up"] = [c[0] for c in bus.calls], bool(bus.own)
        if case != "own-wifi-close":
            seen["words after"] = "\n".join(words(window))
    if case == "changes":
        for n in range(6):
            t.replace(f"pack-{n}", {"b.txt": ["New"]}, "Another")
        turn(until=lambda: "no longer" in window.status.get_text())
        turn(0.3)
        seen["words"], seen["status"] = "\n".join(words(window)), window.status.get_text()
        seen["height"] = [window.get_size()[1], window.get_preferred_height()[0]]
        if len(sys.argv) > 2:                       # by hand: a picture of the page
            subprocess.run(["import", "-window", "root", sys.argv[2]])
        reader = socket.create_connection(("127.0.0.1", webshare.PORT), timeout=5)
        time.sleep(0.3)
        window.stop_button.clicked()
        try:
            reader.sendall(b"GET /pack/pack-7 HTTP/1.0\r\n\r\n")
            seen["page after stop"] = len(reader.recv(9999))
        except OSError:
            seen["page after stop"] = 0
        turn(0.3)
        seen["after"], seen["stop after"] = answers(), window.stop_button.get_visible()
        seen["height after"] = window.get_size()[1]
    if case == "network":
        has[0] = None
        turn(2.5)
        seen["unknown"] = answers()
        has[0] = False
        turn(until=lambda: window.sharing is None)
        has[0] = True
        turn(1.5)
        seen["after"], seen["status"] = answers(), window.status.get_text()
        window.share()
        turn(until=lambda: window.sharing is not None and answers())
        seen["again"], seen["status again"] = answers(), window.status.get_text()
        Gtk.main_quit = lambda: None
        window.close()
        turn(0.5)
        seen["closed"] = answers()
print("SEEN" + json.dumps(seen))
