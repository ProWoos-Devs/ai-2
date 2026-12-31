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

if case in ("find", "labels", "titles", "asked"):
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
    click("Cuts and scrapes\nFirst Aid  ·  English  ·  Search term: blood")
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

if case == "titles":
    # What the review of the four pull requests together found (2026-12-31).
    cut = "Cuts and scrapes\n\nSearch terms: cut, blood\n\nPress."
    t.add_pack("first-aid", {"cuts.txt": [cut]}, "First Aid", search_terms_labels=["Search terms"])
    for name in ("notes-a", "notes-b"):
        t.add_pack(name, {"same.txt": ["Same title\n\nText of " + name]}, "Field Notes")
    t.add_pack("dup", {"a.txt": ["Twice told\n\nOne."], "b.txt": ["Twice told\n\nTwo."]}, "Dup")
    t.add_pack("marks", {"m.txt": ["<b>Bold</b> & brave\n\nSearch terms: <i>slanted</i>\n\nText."]}, "Marks",
               search_terms_labels=["Search terms"])
    t.add_pack("ayuda", {"a.txt": ["Actualizar\n\nTexto."]}, "Ayuda", languages=["es"])
    aid = webshare.category_of("first-aid", {})

    def box():
        return find(Gtk.Entry, window.page)[0]

    def picks():
        return [pick.get_active_id() for pick in find(Gtk.ComboBoxText, window.page)]

    def titles(query):
        box().set_text(query)
        click("Find in titles")
        return words(window.page)

    def raw(label):
        return [b.get_label() for b in find(Gtk.Button, window.page) if (b.get_label() or "").startswith(label)]
    window.home()
    turn(0.2)
    language, category = find(Gtk.ComboBoxText, window.page)
    assert language.set_active_id("en") and category.set_active_id(aid)
    seen["chosen"] = picks()
    # The language and the category go back to the question box with the text.
    seen["none"] = titles("volcano")
    click("Back")
    seen["back from none"] = [box().get_text(), picks()]
    click("Open First Aid")
    box().set_text("volcano")
    click("Find in titles")
    click("Ask a question")
    seen["asked from pack"] = [box().get_text(), picks()]
    for pick in find(Gtk.ComboBoxText, window.page):
        pick.set_active_id("all")
    # Two of the same title: by the Knowledge Pack's name here, and by the document in one Knowledge Pack.
    titles("Same title")
    seen["same"] = raw("Same title")
    titles("Twice told")
    seen["twice"] = raw("Twice told")
    titles("slanted")
    seen["markup"] = raw("<b>")
    seen["markup read as text"] = [not b.get_child().get_use_markup() for b in find(Gtk.Button, window.page)
                                   if (b.get_label() or "").startswith("<b>") and isinstance(b.get_child(), Gtk.Label)]
    # A Knowledge Pack replaced while its topic is read: Back looks the titles up again.
    titles("blood")
    click("Cuts and scrapes\nFirst Aid  ·  English  ·  Search term: blood")
    t.replace("first-aid", {"new.txt": ["A topic of another pack"]}, "Another Pack")
    click("Back")
    seen["back to a changed pack"] = words(window.page)
    # And one replaced before its topic is opened: said, and its rows are gone.
    titles("Same title")
    t.replace("notes-a", {"z.txt": ["Other"]}, "Changed")
    click(seen["same"][0])
    seen["opened a changed pack"] = [window.status.get_text(), raw("Same title")]
    packsearch.topic = lambda *a: None
    click(raw("Same title")[0])
    seen["could not read"] = [window.status.get_text(), raw("Same title")]
    seen["never"] = never
    print("SEEN" + json.dumps(seen))
    sys.exit()

if case == "asked":
    # The language and the category of the question stay its own, whatever the list below shows
    # (review of 2026-12-31): from a fresh window, with no search before the Knowledge Pack is opened.
    cut = "Cuts and scrapes\n\nPress."
    t.add_pack("first-aid", {"cuts.txt": [cut]}, "First Aid")
    t.add_pack("notes", {"n.txt": ["A note\n\nText."]}, "Field Notes")
    t.add_pack("ayuda", {"a.txt": ["Actualizar\n\nTexto."]}, "Ayuda", languages=["es"])
    aid = webshare.category_of("first-aid", {})

    def state():
        return [find(Gtk.Entry, window.page)[0].get_text(),
                [pick.get_active_id() for pick in find(Gtk.ComboBoxText, window.page)],
                [b.get_label() for b in find(Gtk.RadioButton, window.page) if b.get_active()], window.language]

    def through_a_pack():
        click("Open First Aid")
        find(Gtk.Entry, window.page)[0].set_text("volcano")
        click("Find in titles")
        click("Ask a question")
        return state()
    window.home()
    turn(0.2)
    seen["fresh"] = state()
    language, category = find(Gtk.ComboBoxText, window.page)
    assert language.set_active_id("en") and category.set_active_id(aid)
    seen["category"] = aid
    seen["chosen"] = state()
    seen["list on all languages"] = through_a_pack()
    # The list in another language than the question.
    assert press("Español", window.page)
    turn(0.2)
    seen["list chosen"] = state()
    language, category = find(Gtk.ComboBoxText, window.page)
    assert language.set_active_id("en") and category.set_active_id(aid)
    click("Open Ayuda")
    click("Back")
    seen["list differs"] = state()
    # A language chosen for the list still goes to the question, as before.
    assert press("All languages", window.page)
    turn(0.2)
    seen["list back to all"] = state()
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
    asked, says, pulled = [], ["cancel"], []
    packsearch.runtime.find_model_file = lambda name: here[0]

    def embedder(hw, wait, idle):
        def embed(model, text):
            if not here[0]:
                raise RuntimeError("not downloaded here")
            return t.vec(text)
        return embed
    cli._question_embedder, cli._resident_embedder = embedder, lambda: None
    packwindow.PackWindow.model_choice = lambda self, *offer: (asked.append(offer), says[0])[1]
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
        turn(until=lambda: not window.busy and window.waiting is None)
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
    seen["no model"] = ask("capital")
    says[0] = "read"
    seen["no model, read"], seen["no model again"] = ask("capital"), ask("capital")
    seen["asked"] = list(asked)
    window.refused.clear()
    says[0] = "download"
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
    turn(0.1)
    turn(until=lambda: not window.busy and window.waiting is None)
    seen["gone"] = "\n".join(words(window.page))

    t.add_pack("first-aid", {"burns.txt": ["Burns"]}, "First Aid")
    window.home()
    pathlib.Path(doc.index_path("first-aid")).write_bytes(b"not an index " * 99)
    seen["broken"] = ask("capital of Madrid")
    print("SEEN" + json.dumps(seen))
    sys.exit()
if case in ("read-now", "download"):
    import threading
    from ai2 import cli, pack, packsearch
    t.add_pack("everyday", {"spain.txt": ["Spain\n\nThe capital of Spain is Madrid."]}, "Everyday Reference")
    t.add_pack("help-es", {"a.txt": ["Actualizar el sistema\n\nAbre Actualizaciones, capital."]}, "Ayuda de AI-2",
               languages=["es"])
    conn = doc.open_store(doc.index_path("help-es"))
    doc.set_store_model(conn, "nomic-embed-text-v2-moe", 8)
    conn.close()
    t.add_own("my-notes", "diary.txt", "My secret notes.")
    files = {m["file"]: m["id"] for m in pack.embedding_models()}
    here, asked, says, pulled, starts, embedded = set(), [], ["cancel"], [], [], []
    fails, gate = {"pull": False, "start": False}, threading.Event()
    gate.set()
    packsearch.runtime.find_model_file = lambda name: "/model" if files.get(name) in here else None

    def embedder(hw, wait, idle):
        starts.append(1)

        def embed(model, text):
            embedded.append(model)
            gate.wait(20)
            if model not in here or fails["start"]:
                raise RuntimeError("the embedding server is busy or did not start")
            return t.vec(text)
        return embed

    def pull(args, **more):
        pulled.append(args[-1])
        if fails["pull"]:
            raise ValueError("no network")
        here.add(args[-1])
    cli._question_embedder, cli._resident_embedder = embedder, lambda: None
    real_choice = packwindow.PackWindow.model_choice
    packwindow.PackWindow.model_choice = lambda self, *offer: (asked.append(offer), says[0])[1]
    packwindow.packcreator.run_cli = pull
    packwindow.SLOW = 1

    def find(kind, widget):
        if isinstance(widget, kind):
            return [widget]
        return sum((find(kind, c) for c in widget.get_children()), []) if isinstance(widget, Gtk.Container) else []

    def still():
        return not window.busy and window.waiting is None

    def page():
        turn(0.1)
        turn(until=still)
        turn(0.2)
        return "\n".join(words(window.page))

    def ask(question, category="all", wait=True, language="all"):
        find(Gtk.Entry, window.page)[0].set_text(question)
        for pick, code in zip(find(Gtk.ComboBoxText, window.page), (language, category)):
            assert pick.set_active_id(code), code
        assert press("Search", window.page)
        return page() if wait else None

    def left():
        """What a dismissed question leaves on the page: the text and the two lists."""
        return [find(Gtk.Entry, window.page)[0].get_text(),
                [pick.get_active_id() for pick in find(Gtk.ComboBoxText, window.page)]]

    def dismissed(how):
        """The real dialog, run, and taken away by `how`."""
        def act():
            shown = [w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.Dialog) and w.get_visible()]
            if not shown:
                return True
            how(shown[0])
            return False
        GLib.timeout_add(50, act)
        return real_choice(window, 85, False, False)

    def click(label):
        assert press(label, window.page), (label, words(window.page))
        return page()

    if case == "download":
        # A search model on its way belongs to the window: it is seen and can be stopped on every page.
        import subprocess
        import time
        finish, procs = threading.Event(), []
        between = []

        def transfer(args, report=None, started=None):
            """Stands in for `ai-2 model pull`: a real process that only ends when it is ended."""
            pulled.append(args[-1])
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            procs.append(process)
            started(process)
            report("12 MB    3%")
            while process.poll() is None and not finish.is_set():
                time.sleep(0.02)
            if process.poll() is not None:
                raise ValueError("ended from outside")
            process.kill()
            process.wait()
            if fails["pull"]:
                raise ValueError("no network")
            here.add(args[-1])
            if between:                                 # Cancel lands between two search models
                done = threading.Event()
                GLib.idle_add(lambda: (window.cancel_download(), done.set()) and False)
                done.wait(10)
        packwindow.packcreator.run_cli = transfer

        def row():
            return [window.download_row.get_visible() and window.download_line.get_text(),
                    window.download_cancel.get_visible(), window.download_retry.get_visible()]

        def state(to):
            turn(until=lambda: window.download.state == to)
            turn(0.2)

        def reading(question, language="all"):
            """Asks, and reads now once the download has begun."""
            count = len(pulled)
            ask(question, wait=False, language=language)
            turn(until=lambda: pulled[count:] and procs[-1].poll() is None)
            turn(0.1)
            before = [window.read_button.get_visible(), window.page.get_sensitive(), window.status.get_text(), row()]
            window.read_button.clicked()
            return before, page()

        # Read now is there before anything is looked at, and not for documents of one's own alone.
        looked, real_before = threading.Event(), packsearch.before_search
        packsearch.before_search = lambda choice: (looked.wait(20), real_before(choice))[1]
        window.home()
        ask("Actualizar el sistema", wait=False)
        turn(0.3)
        seen["at once"] = [window.read_button.get_visible(), window.waiting is not None, len(asked)]
        window.read_button.clicked()
        page()
        window.home()
        ask("secret", category="own", wait=False)
        turn(0.3)
        seen["at once, own"] = [window.read_button.get_visible(), window.waiting is not None]
        looked.set()
        page()
        packsearch.before_search = real_before

        # One search model is here. Reading goes on while the other comes, and so does another search.
        here.add("nomic-embed-text-v1.5")
        says[0] = "download"
        window.home()
        seen["waiting"], seen["reading"] = reading("Actualizar el sistema", "es")
        seen["reading, row"] = [row(), procs[-1].poll() is None]
        click("Back")
        seen["other search"] = [ask("capital of Madrid", language="en"), row(), window.downloading() is not None]
        # Asked for again while it comes: not asked twice, and no second transfer.
        count = len(asked)
        ask("Actualizar el sistema", wait=False, language="es")
        turn(0.5)
        seen["asked again"] = [len(asked) - count, list(pulled), window.waiting is not None, row()]
        # Cancel there: the page as it was, the process ended, nothing kept as a search model.
        assert press("Cancel download", window.download_row)
        state("canceled")
        seen["canceled waiting"] = [page(), left(), row(), procs[-1].poll() is not None, sorted(here), window.status.get_text()]

        # Cancel while reading: the reading page stays.
        here.clear()
        count = len(pulled)
        seen["waiting, two"], before = reading("Actualizar el sistema")
        assert press("Cancel download", window.download_row)
        state("canceled")
        seen["canceled reading"] = [page() == before, row(), procs[-1].poll() is not None, list(pulled[count:]), sorted(here)]

        # Cancel between two search models: the second one never starts.
        between.append(1)
        finish.set()
        count = len(pulled)
        ask("Actualizar el sistema", wait=False)
        turn(until=lambda: pulled[count:])              # the new download, not the one canceled before it
        state("canceled")
        between.clear()
        seen["canceled between"] = [list(pulled[count:]), sorted(here), row(), page(), left()]

        # It ends while something is read: said, and the page stays.
        here.clear()
        finish.clear()
        _, before = reading("Actualizar el sistema")
        count = len(pulled)
        finish.set()
        state("done")
        seen["done reading"] = [page() == before, row(), sorted(here), window.status.get_text()]
        seen["done, next page"] = [bool(click("Back")), row()]

        # It fails while something is read: said, with a way to try again, and the page stays.
        here.clear()
        finish.clear()
        _, before = reading("Actualizar el sistema")
        fails["pull"] = True
        finish.set()
        state("failed")
        seen["failed reading"] = [page() == before, row(), window.status.get_text()]
        click("Back")
        seen["failed, next page"] = row()
        fails["pull"] = False
        assert press("Try again", window.download_row)
        state("done")
        seen["retried"] = [row(), sorted(here)]

        # Declined first, then asked for by name: the download counts, for the search model it brings.
        here.clear()
        finish.clear()
        window.refused.clear()
        says[0] = "read"
        window.home()
        ask("capital of Madrid", language="en")
        ask("Actualizar el sistema", language="es")
        seen["declined both"] = sorted(window.refused)
        questions, count = len(asked), len(pulled)
        assert press("Download search model", window.page)
        turn(until=lambda: pulled[count:] and procs[-1].poll() is None)
        window.read_button.clicked()
        page()
        ask("Actualizar el sistema", wait=False, language="es")
        turn(0.5)
        seen["declined, then asked for"] = [window.waiting is not None, row(), len(asked) - questions,
                                            list(pulled[count:]), sorted(window.refused)]
        window.read_button.clicked()
        page()
        # The other search model is still declined: its question goes to the titles, unasked.
        seen["the other one"] = ["Find in titles" in ask("capital of Madrid", language="en"), window.waiting is None,
                                 len(asked) - questions, list(pulled[count:])]
        # Installing or creating with the search model that is coming would fetch it twice.
        said = []
        window.message = lambda text, confirm=False: (said.append(text), True)[1]
        models = {m["id"]: m for m in pack.embedding_models()}
        seen["same search model"] = [window.confirm_model(models["nomic-embed-text-v2-moe"], "Install?", True), said[-1]]
        seen["another search model"] = [window.confirm_model(models["nomic-embed-text-v1.5"], "Install?", True),
                                        said[-1], window.page.get_sensitive(), procs[-1].poll() is None]
        # Canceled: what was declined before stands again.
        assert press("Cancel download", window.download_row)
        state("canceled")
        seen["canceled, declined again"] = ["Find in titles" in ask("Actualizar el sistema", language="es"),
                                            window.waiting is None, len(asked) - questions, list(pulled[count:]),
                                            sorted(window.refused), row()]
        seen["same search model, later"] = [window.confirm_model(models["nomic-embed-text-v2-moe"], "Install?", True),
                                            said[-1]]
        del window.message
        window.refused.clear()
        says[0] = "download"

        # The window is closed while a search model comes: the transfer ends and then the window goes.
        here.clear()
        finish.clear()
        reading("Actualizar el sistema")
        gone = []
        window.connect("destroy", lambda *_: gone.append(1))
        Gtk.main_quit = lambda: None
        window.close()
        turn(until=lambda: gone)
        seen["closed"] = [list(gone), procs[-1].poll() is not None, sorted(here), all(p.poll() is not None for p in procs)]
        print("SEEN" + json.dumps(seen))
        sys.exit()

    # The question itself, in a window that is never run: what it offers and where Enter lands.
    for name, offer in (("dialog", (345, True, True)), ("dialog, own", (85, False, False))):
        dialog = window.model_dialog(*offer)
        dialog.show_all()
        seen[name] = [words(dialog), dialog.safe.get_label(), dialog.answers]
        dialog.destroy()

    seen["dismissed"] = [dismissed(lambda d: d.response(d.answers.index("cancel"))),      # Cancel
                         dismissed(lambda d: d.emit("close")), dismissed(lambda d: d.close())]    # Escape, closed

    # No search model at all. Cancel leaves the page, the question and its lists, and refuses nothing.
    window.home()
    seen["cancel"] = [ask("Actualizar el sistema", language="es"), left(), list(asked), sorted(window.refused)]
    seen["cancel again"] = [ask("Actualizar el sistema", language="es"), left(), list(asked), sorted(window.refused)]
    seen["before any download"] = [list(pulled), list(starts)]
    # Read now is an answer: the titles, and the next question goes to them without asking.
    says[0] = "read"
    seen["read"] = [ask("Actualizar el sistema"), asked[-1], sorted(window.refused)]
    seen["declined"] = [ask("Actualizar el sistema"), len(asked)]
    seen["declined topic"] = click("Actualizar el sistema\nAyuda de AI-2  ·  Español")
    seen["declined back"] = click("Back")
    seen["declined, nothing"] = ask("capital of Madrid")
    seen["declined, nothing, back"] = [click("Back"), find(Gtk.Entry, window.page)[0].get_text()]
    seen["own, declined"] = [ask("secret", category="own"), len(asked)]
    # Documents of one's own alone: download or Cancel. Cancel refuses nothing there either.
    window.refused.clear()
    window.home()
    says[0] = "cancel"
    seen["own, cancel"] = [ask("secret", category="own"), left(), asked[-1], sorted(window.refused)]
    seen["own, cancel again"] = [ask("secret", category="own"), left(), len(asked), sorted(window.refused)]
    says[0] = "read"
    window.home()
    ask("Actualizar el sistema")

    # The download that was declined can still be had, and it can fail.
    fails["pull"] = True
    seen["failed download"] = [click("Download search model"), window.status.get_text(), list(pulled)]
    seen["failed download, read"] = click("Read now")
    window.home()
    ask("Actualizar el sistema")
    click("Download search model")
    fails["pull"] = False
    seen["retried"] = [click("Try again"), list(pulled[2:])]

    # Only the English search model: the others are searched, and the one left out is named.
    here.discard("nomic-embed-text-v2-moe")
    window.refused.clear()
    window.home()
    says[0] = "available"
    seen["partial"] = [ask("capital of Madrid"), asked[-1]]
    seen["partial again"] = [ask("capital of Madrid"), len(asked)]
    seen["partial, read"] = click("Read now")

    # Both are here and the engine does not answer.
    here.add("nomic-embed-text-v2-moe")
    fails["start"] = True
    window.home()
    seen["failed start"] = ask("capital of Madrid")
    fails["start"] = False
    seen["failed start, again"] = click("Try again")

    # A search that does not come back. Reading goes on, and what comes late changes nothing.
    window.home()
    count = len(starts)
    gate.clear()
    ask("Actualizar el sistema", wait=False)
    turn(until=lambda: embedded[count:] and window.read_button.get_visible())
    seen["waiting"] = [window.status.get_text(), window.page.get_sensitive(), window.lookups]
    turn(until=lambda: window.status.get_text() != "Searching…")     # the reminder comes by itself, on a coarse timer
    seen["waiting longer"] = window.status.get_text()
    window.read_button.clicked()
    seen["reading"] = [page(), window.page.get_sensitive(), window.read_button.get_visible(), window.lookups]
    ask("capital of Madrid", wait=False)                # a second question behind the first
    turn(0.5)
    seen["second"] = [window.waiting is not None, window.lookups, len(starts) - count]
    window.read_button.clicked()
    page()
    find(Gtk.Entry, window.page)[0].set_text("Actualizar el sistema")
    click("Find in titles")
    seen["reading topic"] = click("Actualizar el sistema\nAyuda de AI-2  ·  Español")
    gate.set()
    turn(until=lambda: not window.lookups)
    turn(0.3)
    seen["late"] = ["\n".join(words(window.page)), window.get_title(), window.status.get_text(), len(starts) - count]
    click("Back")
    click("Back")
    seen["works"] = ask("capital of Madrid")

    # Closed while a search is at work: the window goes when the search ends.
    gate.clear()
    count = len(embedded)
    ask("capital of Madrid", wait=False)
    turn(until=lambda: embedded[count:])
    gone = []
    window.connect("destroy", lambda *_: gone.append(1))
    Gtk.main_quit = lambda: None
    window.close()
    turn(0.5)
    seen["closing"] = list(gone)
    gate.set()
    turn(until=lambda: gone)
    seen["closed"] = list(gone)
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
                if not n:                           # a search that failed, with every way on from it, and its titles
                    choice, model = webshare.Choice(), [{"id": "x", "file_mb": 345}]
                    window.results("question " * 30, choice, webshare.Answer([], ["A Knowledge Pack " * 5], failed=True),
                                   model, packwindow.tr("The download failed. You can still read the topics."))
                    too_wide("unavailable", language)
                    window.results("question " * 30, choice, webshare.Answer([], [], failed=True), retry=window.home)
                    too_wide("try again", language)
                    window.titles_found("question " * 30, choice, packwindow.packsearch.find_titles("long title", choice),
                                        None, packwindow.tr("You can read the topics without the search model."), True)
                    too_wide("read now", language)
                    dialog = window.model_dialog(345, True, True)
                    dialog.show_all()
                    seen[f"dialog {language}"] = max(0, dialog.get_preferred_width()[1] - 600)
                    dialog.destroy()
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
