"""Routes in the chat: which questions go to `ai-2 route`, what a follow-up
keeps, and that the chat shows the route without asking the model."""
import os

import pytest

from ai2 import chatroute, gopher, maps
from test_maps import REAL, region  # noqa: F401  (the fixture)


def calls():
    seen = []

    def runner(origin, destination, mode, lang=None):
        seen.append((origin, destination, mode))
        return {"from": origin, "to": destination, "mode": mode, "km": 10.1, "seconds": 7380,
                "notes": [], "turns": [{"instruction": "Walk south.", "km": 10.1}],
                "region": "Castilla y León", "map_date": "2026-12-01", "credit": "Map data (c) OSM.",
                "gpx": "/tmp/x.gpx"}
    return seen, runner


@pytest.mark.parametrize("question, want", [
    ("How far is it from Vivar del Cid to Burgos on foot?", ("Vivar del Cid", "Burgos", "foot")),
    ("¿Cómo llego de Vivar del Cid a Burgos en bici?", ("Vivar del Cid", "Burgos", "bike")),
    ("Wie weit ist es von Bivar nach León mit dem Auto?", ("Bivar", "León", "car")),
    ("Jak dojść z Burgos do Vivar del Cid?", ("Burgos", "Vivar del Cid", None)),
    ("route from Treviño, Burgos to León", ("Treviño, Burgos", "León", None)),
])
def test_route_questions_in_four_languages_are_found(region, question, want):  # noqa: F811
    assert chatroute.parse(question, region) == want


@pytest.mark.parametrize("question", [
    "From 9 to 5, what is a good schedule?",               # no places
    "Vivar del Cid to Burgos",                             # no word about going there
    "Tell me the history from Burgos to León",             # no word about going there
    "how far is it from home to work?",                    # world towns count only with a capital
    "Encomienda era esclavitud?",
])
def test_other_questions_are_left_to_the_knowledge_packs_and_the_model(region, question):  # noqa: F811
    assert chatroute.parse(question, region) is None


def test_towns_of_the_world_list_make_a_route_question_without_any_region():
    assert chatroute.parse("How far is it from Madrid to Paris?", []) == ("Madrid", "Paris", None)
    assert chatroute.parse("How far is it from Helsinki to Espoo on foot?", []) == ("Helsinki", "Espoo", "foot")
    assert chatroute.parse("how far is it from helsinki to espoo?", []) is None, "a world town needs its capital"


def test_the_first_words_of_a_place_name_make_a_route_question(region):  # noqa: F811
    """"Vivar" is how people say Vivar del Cid; `ai-2 route` resolves it or
    lists the places it could be, instead of the model making one up."""
    assert chatroute.parse("¿Cómo llego de Vivar a Burgos?", region) == ("Vivar", "Burgos", None)
    assert chatroute.parse("How far from Burgos to Vivar?", region) == ("Burgos", "Vivar", None)
    assert chatroute.parse("How far from Viv to Burgos?", region) is None, "only whole words"
    assert chatroute.parse("How far from Vivar del to Burgos?", region) is None, "not ending in an article"
    assert chatroute.parse("How far from Burgos to Vivar Grande?", region) is None, "part of another name"
    assert chatroute.parse("How far from Burgos to Vivar by car?", region) == ("Burgos", "Vivar", "car")
    assert chatroute.parse("How far from vivar to Burgos?", region) is None, "the start of a name needs a capital"
    assert chatroute.parse("How far from Provincia to Burgos?", region) is None, "towns and villages only"


def test_a_name_that_starts_a_place_name_is_a_follow_up(region):  # noqa: F811
    seen, runner = calls()
    history = [{"role": "assistant", "content": "route", "from": "route",
                "route": {"origin": "Burgos", "destination": "León", "mode": "foot"}}]
    assert chatroute.answer("And from Vivar?", history, region, runner)
    assert seen == [("Vivar", "León", "foot")]


def test_after_the_choices_naming_one_of_them_goes_on_with_the_route(region):  # noqa: F811
    seen = []

    def runner(origin, destination, mode, lang=None):
        seen.append((origin, destination, mode))
        if origin == "Treviño":
            return {"error": '"Treviño" could be more than one place.\n  "Treviño, Burgos"\n  "Treviño, Cantabria"'}
        return calls()[1](origin, destination, mode)

    got = chatroute.answer("How far from Treviño to León by car?", [], region, runner)
    assert "could be more than one place" in got["text"]
    assert got["route"] == {"origin": "Treviño", "destination": "León", "mode": "car", "lang": "en"}
    history = [{"role": "assistant", "content": got["text"], "from": "route", "route": got["route"]}]
    assert chatroute.answer("And from Treviño, Burgos?", history, region, runner)
    assert seen[-1] == ("Treviño, Burgos", "León", "car")


def test_a_follow_up_keeps_the_places_and_another_subject_lets_go(region):  # noqa: F811
    seen, runner = calls()
    history = []

    def ask(question):
        got = chatroute.answer(question, history, region, runner)
        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": got["text"] if got else "model",
                        **({"from": "route", "route": got["route"]} if got else {})})
        return got

    assert ask("How far is it from Vivar del Cid to Burgos?")
    assert ask("What if I go by bike instead?")
    assert ask("and back by car?")
    assert ask("And from León?")
    assert ask("How do I bake sourdough bread?") is None
    assert ask("What if I cycle?") is None, "after another subject the route is let go"
    assert seen == [("Vivar del Cid", "Burgos", "foot"), ("Vivar del Cid", "Burgos", "bike"),
                    ("Burgos", "Vivar del Cid", "car"), ("León", "Vivar del Cid", "car")]


def test_no_region_installed_means_no_route_answer():
    assert chatroute.answer("How far from Vivar del Cid to Burgos?", [], [], lambda *a: 1 / 0) is None


def test_an_error_from_the_route_is_the_answer_and_keeps_no_route(region):  # noqa: F811
    got = chatroute.answer("How far from Vivar del Cid to Burgos?", [], region,
                           lambda *a: {"error": "the routing engine is not installed: ai-2 install ai2-valhalla"})
    assert got["route"] is None and got["text"].endswith("The routing engine is not installed: ai-2 install ai2-valhalla")


def test_the_chat_shows_the_route_saves_it_and_never_asks_the_model(region, tmp_path):  # noqa: F811
    seen, runner = calls()
    asked_model = []
    chat = gopher.Chat(lambda h: asked_model.append(h) or iter(["Invented."]),
                       lookup=lambda q: 1 / 0,
                       route=lambda q, h: chatroute.answer(q, h, region, runner))
    out = []
    chat.answer(None, "How far is it from Vivar del Cid to Burgos?", out.append, 7071)
    page = "".join(out)
    key = next(iter(chat.sessions))
    shown = chat.sessions[key][-1]
    assert "Walk south." in page and "Walk south." in shown["content"] and not asked_model
    assert shown["from"] == "route" and "The AI model wrote none of this." in shown["content"]
    out.clear()
    chat.answer(key, "What if I cycle?", out.append, 7071)
    assert seen[-1] == ("Vivar del Cid", "Burgos", "bike") and not asked_model
    chat.answer(key, "Thanks! Who was El Cid?", [].append, 7071)
    assert asked_model
    assert [m["role"] for m in asked_model[0]] == ["user"], "the model does not reread the routes"


@pytest.mark.skipif(not (REAL and os.path.isdir(os.path.join(REAL or "", "castilla-y-leon"))
                         and maps.valhalla_available()),
                    reason="needs AI2_TEST_MAP_DIR with castilla-y-leon installed and the ai2-valhalla engine")
def test_real_route_through_ai2_route_json(monkeypatch, tmp_path):
    monkeypatch.setenv("AI2_MAP_DIR", REAL)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    got = chatroute.answer("¿Cuánto hay de Vivar del Cid a Burgos andando?", [])
    assert got["route"] == {"origin": "Vivar del Cid", "destination": "Burgos", "mode": "foot", "lang": "es"}
    assert "10.1 km" in got["text"] and "data of 2026-12-01" in got["text"]


@pytest.mark.parametrize("lang, first, last", [
    ("es", "A pie de Vivar del Cid a Burgos: 10.1 km, unos 2 h 3 min.", "Calculado con el mapa de Castilla y León"),
    ("de", "Zu Fuß von Vivar del Cid nach Burgos: 10.1 km, etwa 2 h 3 min.", "Berechnet mit der Karte von Castilla y León"),
])
def test_the_route_reads_in_the_language_of_the_desktop(monkeypatch, lang, first, last):
    from ai2 import i18n
    monkeypatch.setattr(i18n, "_catalog", i18n.load_catalog(lang))
    _, runner = calls()
    text = chatroute.text_of(runner("Vivar del Cid", "Burgos", "foot"))
    assert first in text and last in text and "The AI model" not in text


@pytest.mark.parametrize("question, lang", [
    ("How far is it from Vivar del Cid to Burgos on foot?", "en"),
    ("¿Cómo llego de Vivar del Cid a Burgos en bici?", "es"),
    ("Wie weit ist es von Bivar nach León mit dem Auto?", "de"),
    ("¿Y en coche?", "es"),
    ("Und mit dem Fahrrad?", "de"),
    ("Burgos?", None),                                 # no sign: the route before decides
    ("Jak dojść z Burgos do Vivar del Cid?", None),    # no text in Polish yet: the desktop's
])
def test_the_language_of_the_question(question, lang):
    assert chatroute.language_of(question) == lang


def test_place_names_do_not_tell_the_language():
    q = "How far from La Línea de la Concepción to Ronda?"
    assert chatroute.language_of(q, ("La Línea de la Concepción", "Ronda")) == "en"
    assert chatroute.language_of("de la Concepción a Ronda", ("de la Concepción", "Ronda")) is None


def test_the_route_answers_in_the_language_of_the_question(region, monkeypatch):  # noqa: F811
    """A German question on a Spanish desktop: German directions and German
    text around them; a follow-up with no words of its own stays German."""
    from ai2 import i18n
    monkeypatch.setattr(i18n, "_catalog", i18n.load_catalog("es"))
    langs = []

    def runner(origin, destination, mode, lang=None):
        langs.append(lang)
        return calls()[1](origin, destination, mode)

    got = chatroute.answer("Wie weit ist es von Vivar del Cid nach Burgos zu Fuß?", [], region, runner)
    assert "Zu Fuß von Vivar del Cid nach Burgos" in got["text"] and "Berechnet mit der Karte" in got["text"]
    assert "Calculado" not in got["text"] and got["route"]["lang"] == "de"
    history = [{"role": "assistant", "content": got["text"], "from": "route", "route": got["route"]}]
    assert chatroute.language_of("a León?") is None
    got = chatroute.answer("a León?", history, region, runner)
    assert "nach León" in got["text"] and langs[-1] == "de", "a follow-up that tells nothing keeps German"
    got = chatroute.answer("How far from Vivar del Cid to Burgos?", [], region, runner)
    assert "On foot from Vivar del Cid to Burgos" in got["text"]
    assert langs[0] == "de" and langs[-1] == "en"
    assert i18n.tr("Calculated from the map of {region}, data of {date}.").startswith("Calculado"), \
        "the desktop's language is back after the answer"


def test_run_sets_the_language_of_the_words_only(monkeypatch):
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, "{}", ""

    def fake(cmd, **kw):
        seen.update(kw["env"])
        return Done()

    monkeypatch.setattr(chatroute.subprocess, "run", fake)
    monkeypatch.setenv("LC_ALL", "es_ES.UTF-8")
    monkeypatch.delenv("LANG", raising=False)
    chatroute.run("A", "B", "foot", "de")
    assert seen["LC_MESSAGES"] == "de_DE.UTF-8" and "LC_ALL" not in seen and seen["LANG"] == "es_ES.UTF-8"
    seen.clear()
    chatroute.run("A", "B", "foot")
    assert seen["LC_ALL"] == "es_ES.UTF-8" and seen.get("LC_MESSAGES") != "de_DE.UTF-8"


@pytest.mark.parametrize("error, ends", [
    ("Toledo is outside every map region AI-2 has. Its region can be built on this computer: "
     "ai-2 maps build europe/spain/castilla-la-mancha", "castilla-la-mancha"),
    ("The routing engine is not installed: ai-2 install ai2-valhalla", "install ai2-valhalla"),
    ("no route between these places", "places."),
])
def test_chat_adds_no_period_after_a_command_to_copy(region, error, ends):  # noqa: F811
    got = chatroute.answer("How far is it from Burgos to Vivar del Cid on foot?", [], region,
                           lambda o, d, m, lang=None: {"error": error})
    assert got["text"].endswith(ends)


# ------------------------------------------------ a question about the maps

@pytest.mark.parametrize("question", [
    "What routes are available?", "which maps do I have?", "What maps are installed on this computer?",
    "list the maps", "Show me the routes", "¿Qué mapas hay?", "¿Qué rutas están disponibles?",
    "Welche Karten sind installiert?", "Welche Routen gibt es?", "Jakie mapy są dostępne?",
])
def test_a_question_about_the_maps_is_known(question):
    assert chatroute.maps_question(question)


@pytest.mark.parametrize("question", [
    "what maps are there of Middle Earth?",                # a word that is not about AI-2's maps
    "which route do nerve signals take?",
    "what are the available routes in a network router?",
    "What is the best route to learn Python?",
    "do you have a map of the human genome?",
    "¿Qué mapas hay de la Tierra Media?",
    "Welche Karten spielt man beim Skat?",
    "what is a map?",                                      # asks what one is, not which there are
    "what is available?",                                  # names neither maps nor routes
    "routes", "hello", "",
    "what maps and routes are available on this computer here for me to use now please",   # too long
])
def test_other_questions_are_left_to_the_packs_and_the_model(question):
    assert not chatroute.maps_question(question)


def test_chat_lists_the_maps_with_a_question_it_can_answer(region):  # noqa: F811
    seen, runner = calls()
    got = chatroute.answer("What routes are available?", [], region, runner)
    assert seen == [] and got["route"] is None, "no route is worked out, and no follow-up is kept"
    lines = got["text"].splitlines()
    assert lines[0] == "This is what AI-2 has on this computer. The AI model wrote none of this."
    assert "Map regions on this computer:" in lines and "  Castilla y León, data of 2026-12-01" in lines
    example = "How far is it from Burgos to León by car?"
    assert lines[-2].endswith("For example: " + example)
    assert chatroute.parse(example, region) == ("Burgos", "León", "car"), "the example is a route question"
    assert "ai-2 maps available <name>" in lines[-1]


def test_with_no_map_chat_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("AI2_MAP_DIR", str(tmp_path / "maps"))
    text = chatroute.answer("which maps do I have?", [])["text"]
    assert "No map region is installed" in text and "ai-2 maps available" in text


@pytest.mark.parametrize("question, start", [
    ("¿Qué mapas hay?", "Esto es lo que AI-2 tiene en este ordenador."),
    ("Welche Karten sind installiert?", "Das hat AI-2 auf diesem Computer."),
    ("What maps are installed?", "This is what AI-2 has on this computer."),
])
def test_the_maps_answer_is_in_the_language_of_the_question(region, monkeypatch, question, start):  # noqa: F811
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    assert chatroute.answer(question, [], region)["text"].startswith(start)


def test_a_route_question_still_wins_over_the_maps_question(region):  # noqa: F811
    seen, runner = calls()
    chatroute.answer("Which route from Vivar del Cid to Burgos?", [], region, runner)
    assert seen == [("Vivar del Cid", "Burgos", "foot")]
