"""Routes in the chat: a question such as "how far is it from Vivar del Cid
to Burgos on foot?" is answered by `ai-2 route`, not by the AI model, and a
follow-up such as "what if I cycle?" keeps the two places of the route just
shown.

A question counts as a route question only when it names two places of the
installed map regions in a "from ... to ..." shape and has a word about
going somewhere (route, far, walk, ruta, cómo llego, Weg, trasa...). Both
checks are needed: "from 9 to 5" names no places, and a hamlet called like
a common word should not turn a question about something else into a route.
A follow-up is looked at only while the last answer of the conversation is
a route, so a question on another subject releases it.

The route itself is worked out by `ai-2 route --json` in a process of its
own: the routing engine's memory goes back to the system when it ends, and
a crash in the engine cannot take the chat server down with it.

The answer is in the language of the question, not of the desktop: a
German question on a Spanish desktop gets German directions. The language
is told by the small words of the question; a follow-up that has none of
them ("Burgos?") keeps the language of the route before it, and a question
that gives no sign at all gets the desktop's language."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys

from . import i18n, maps
from .i18n import tr

ROUTE_TIMEOUT = 180   # seconds; Ponferrada to Soria by car took 0.33 s on the laptop
FOLLOW_UP_WORDS = 12  # a follow-up is a short question; a long one is about something else
MAX_NAME_WORDS = 8

# Words are compared folded (maps.fold): no accents, lower case.
FROM_WORDS = {"from", "de", "desde", "von", "ab", "z", "ze", "od"}
TO_WORDS = {"to", "a", "hasta", "hacia", "nach", "bis", "zu", "zum", "zur", "do"}
MODE_WORDS = {
    "foot": {"walk", "walking", "walks", "foot", "hike", "hiking", "andando", "caminando", "andar",
             "caminar", "pie", "fuss", "gehen", "laufen", "wandern", "pieszo", "piechota", "spacerem"},
    "bike": {"bike", "biking", "bicycle", "cycle", "cycling", "bici", "bicicleta", "fahrrad", "rad",
             "radfahren", "rower", "rowerem"},
    "car": {"car", "drive", "driving", "coche", "carro", "auto", "conduciendo", "conducir",
            "samochod", "samochodem", "autem"},
}
BACK_WORDS = {"back", "return", "vuelta", "volver", "regreso", "zuruck", "ruckweg", "powrot", "wrocic"}
CUE_WORDS = {
    # en
    "route", "way", "directions", "get", "go", "going", "far", "distance", "km", "kilometres",
    "kilometers", "miles", "long", "travel", "trip", "journey", "path",
    # es
    "ruta", "camino", "llego", "llegar", "ir", "voy", "vamos", "distancia", "cuanto", "cuantos",
    "lejos", "kilometros", "trayecto", "viaje", "recorrido",
    # de
    "weg", "komme", "kommen", "fahren", "fahrt", "weit", "entfernung", "strecke", "reise",
    "kilometer",
    # pl
    "trasa", "trase", "droga", "droge", "dojsc", "dojechac", "dojade", "isc", "jechac", "daleko",
    "odleglosc", "podroz", "kilometrow",
}
# The words that tell the language of a question, folded. A word listed
# under two languages tells neither ("de", "a", "do" are counted nowhere).
LANGUAGE_WORDS = {
    "en": {"the", "how", "what", "is", "it", "from", "to", "far", "way", "by", "on", "foot", "walk",
           "walking", "bike", "cycle", "cycling", "drive", "driving", "car", "and", "if", "go", "get",
           "route", "back", "instead", "there", "long", "much", "take", "can", "do"},
    "es": {"el", "la", "los", "las", "como", "cuanto", "cuantos", "que", "hay", "es", "desde", "hasta",
           "llego", "llegar", "ir", "voy", "ruta", "camino", "pie", "andando", "caminando", "bici",
           "bicicleta", "coche", "y", "si", "en", "vuelta", "volver", "regreso", "lejos", "distancia",
           "tarda", "se", "por", "mejor", "puedo", "con", "de", "a"},
    "de": {"wie", "weit", "ist", "es", "von", "nach", "bis", "der", "die", "das", "dem", "den", "mit",
           "zu", "fuss", "fahrrad", "rad", "und", "wenn", "komme", "kommen", "fahren", "weg",
           "strecke", "zuruck", "ruckweg", "lange", "dauert", "ich", "laufen", "gehen"},
    "pl": {"jak", "z", "ze", "do", "dojsc", "dojechac", "dojade", "isc", "jechac", "daleko", "trasa",
           "trase", "droga", "pieszo", "rowerem", "samochodem", "autem", "i", "a", "powrot", "ile",
           "czy", "sie"},
}
_WORD_LANGUAGES: dict[str, set] = {}
for _lang, _words in LANGUAGE_WORDS.items():
    for _w in _words:
        _WORD_LANGUAGES.setdefault(_w, set()).add(_lang)
ALL_MODE_WORDS = set().union(*MODE_WORDS.values())
VOCABULARY = FROM_WORDS | TO_WORDS | ALL_MODE_WORDS | BACK_WORDS | CUE_WORDS
EDGE = "?¿!¡.;:\"'«»“”()"
# The first words of a place name count as a name ("Alhaurín" for Alhaurín
# el Grande), but not when they start or end with one of these: "la" starts
# La Línea, "San" a hundred places, and "de la Tierra a la Luna" is no route
# even with La Tierra del Trigo in the lists.
NOT_A_NAME_EDGE = {
    "la", "el", "lo", "los", "las", "del", "de", "y", "e", "al", "a", "en",
    "san", "santa", "santo", "sant", "sankt", "st",
    "the", "of", "der", "die", "das", "den", "dem", "des", "le", "les",
}


# "What routes are available?", "¿Qué mapas hay?", "Welche Karten sind
# installiert?": a question about the maps themselves. It counts only when
# every word of it is one of these, so that "what maps are there of Middle
# Earth?" or "which route do nerve signals take?" stay with the Knowledge
# Packs and the AI model.
MAPS_SUBJECT = {"route", "routes", "map", "maps", "region", "regions", "ruta", "rutas", "mapa", "mapas",
                "region", "regiones", "routen", "karte", "karten", "regionen", "trasy", "mapy", "regiony"}
MAPS_ASKING = {"what", "which", "available", "installed", "have", "got", "list", "show", "any",
               "que", "cuales", "disponible", "disponibles", "instalado", "instalada", "instalados",
               "instaladas", "tengo", "tienes", "hay", "lista", "muestra",
               "welche", "verfugbar", "installiert", "habe", "hast", "gibt", "vorhanden", "zeig", "liste",
               "jakie", "dostepne", "zainstalowane", "mam", "masz", "pokaz"}
MAPS_FILLER = {"are", "is", "the", "do", "does", "you", "i", "we", "can", "could", "use", "ask", "for", "on",
               "in", "of", "this", "computer", "here", "there", "me", "my", "your", "ai", "2", "offline",
               "now", "currently", "please",
               "estan", "esta", "son", "el", "la", "los", "las", "en", "este", "ordenador", "aqui", "puedo",
               "usar", "pedir", "tiene", "tienen", "me", "mis", "tus", "sin", "conexion", "ahora", "por", "favor",
               "sind", "ist", "es", "die", "der", "das", "auf", "diesem", "computer", "hier", "kann", "ich",
               "du", "nutzen", "mir", "meine", "deine", "bitte", "jetzt",
               "sa", "jest", "na", "tym", "komputerze", "tu", "moge", "prosze"}
MAPS_QUESTION_WORDS = 10
# The words of such a question that tell its language, where the small
# words language_of counts do not ("Welche Karten sind installiert?").
MAPS_LANGUAGE = {
    "en": {"what", "which", "maps", "map", "routes", "available", "installed", "have", "show", "list", "are"},
    "es": {"que", "cuales", "mapas", "rutas", "hay", "estan", "disponibles", "instalados", "instaladas",
           "tengo", "tienes", "ordenador", "muestra"},
    "de": {"welche", "karten", "karte", "routen", "sind", "gibt", "installiert", "verfugbar", "vorhanden",
           "habe", "diesem", "zeig"},
}


def _maps_language(question: str) -> str | None:
    lang = language_of(question)
    if lang is None:
        words = {w for t in _tokens(question) for w in maps.fold(t).split()}
        counts = {code: len(words & known) for code, known in MAPS_LANGUAGE.items()}
        best = max(counts.values())
        if best and list(counts.values()).count(best) == 1:
            lang = max(counts, key=counts.get)
    return lang if lang in ("en",) + i18n.LANGUAGES else None


def maps_question(question: str) -> bool:
    """Whether the question asks which maps or routes there are."""
    words = [w for t in _tokens(question) for w in maps.fold(t).split()]
    if not words or len(words) > MAPS_QUESTION_WORDS:
        return False
    if not (set(words) & MAPS_SUBJECT and set(words) & MAPS_ASKING):
        return False
    return all(w in MAPS_SUBJECT or w in MAPS_ASKING or w in MAPS_FILLER for w in words)


def _example(regions: list[dict]) -> str | None:
    """A route question that this computer can answer: between the two
    largest towns of its first region, in the words Chat itself takes as a
    route question. None when the region's list gives no such pair."""
    for region in regions:
        try:
            # Seats of government first (PPLC, PPLA...), which are towns of their
            # own; the plain list also holds the districts of a city, and "from
            # Madrid to Ciudad Lineal" is no trip worth an example.
            towns = maps._query(region, "SELECT * FROM places WHERE class = 'P' AND code != 'PPLX' "
                                        "AND in_region = 1 AND population > 0 "
                                        "ORDER BY (code = 'PPLC' OR code LIKE 'PPLA%') DESC, "
                                        "population DESC, name LIMIT 2", ())
        except (sqlite3.Error, OSError):
            continue
        if len(towns) < 2 or maps.fold(towns[0]["name"]) == maps.fold(towns[1]["name"]):
            continue
        asked = tr("How far is it from {origin} to {destination} by car?").format(
            origin=towns[0]["name"], destination=towns[1]["name"])
        if parse(asked, regions):
            return asked
    return None


def about_maps(regions: list[dict]) -> str:
    """The answer to a question about the maps: the regions on this
    computer, a question to try, and how to add a region."""
    out = [tr("This is what AI-2 has on this computer. The AI model wrote none of this."), ""]
    if not regions:
        out.append(tr("No map region is installed, so places cannot be looked up by name (ai-2 maps "
                      "available shows the regions that can be built)."))
        return "\n".join(out)
    out.append(tr("Map regions on this computer:"))
    for r in regions:
        out.append("  " + tr("{name}, data of {date}").format(
            name=r["manifest"].get("name", r["id"]), date=r["manifest"].get("osm_data_current_to", "?")[:10]))
    example = _example(regions)
    out.append("")
    if example:
        out.append(tr("Ask for a route between two places of one region, on foot, by bicycle or by car. "
                      "For example: {example}").format(example=example))
    else:
        out.append(tr("Ask for a route between two places of one region, on foot, by bicycle or by car."))
    out.append(tr("To add one, find it with ai-2 maps available <name> and build it with ai-2 maps build <path>."))
    return "\n".join(out)


def _tokens(question: str) -> list[str]:
    """The words as typed, with the punctuation around them gone; a comma
    inside a name ("Treviño, Burgos") is kept by the join of the words."""
    out = []
    for raw in question.split():
        word = raw.strip(EDGE)
        if word.strip(","):
            out.append(word)
    return out


def _folded(tokens: list[str]) -> list[str]:
    return [maps.fold(t) for t in tokens]


def language_of(question: str, names: tuple = ()) -> str | None:
    """The language the question is written in, when its words tell it and
    AI-2 has its text in that language; else None. `names` are the places
    as typed, left out: "La Línea de la Concepción" says nothing about the
    language of the question around it."""
    for name in names:
        question = question.replace(name, " ")
    counts: dict[str, int] = {}
    for word in _folded(_tokens(question)):
        for w in word.split():
            langs = _WORD_LANGUAGES.get(w, ())
            if len(langs) == 1:
                lang = next(iter(langs))
                counts[lang] = counts.get(lang, 0) + 1
    if not counts:
        return None
    best = max(counts.values())
    found = [lang for lang, n in counts.items() if n == best]
    if len(found) != 1 or found[0] not in ("en",) + i18n.LANGUAGES:
        return None
    return found[0]


def mode_of(question: str) -> str | None:
    words = set(" ".join(_folded(_tokens(question))).split())
    found = [mode for mode, names in MODE_WORDS.items() if words & names]
    return found[0] if len(found) == 1 else None


def _name(tokens: list[str]) -> str:
    return " ".join(tokens).strip(" ,")


class _Names:
    """Which names are in the place lists of the installed regions, looked
    up once per question: a question gives many candidate names.

    A name counts when it is a place name, or the first whole words of the
    name of a town or village inside an installed region, typed with a
    capital: "Alhaurín" stands for Alhaurín de la Torre and Alhaurín el
    Grande, and `ai-2 route` then lists them to choose from. Without that
    the question went to the model, which made up an answer. Towns only,
    because the lists also hold hotels and sites ("Hotel ...", "Berlin
    ..."), and a capital, because "casa" starts names too.

    A town of the world list (ai2/data/maps/world-places.sqlite) counts
    too, typed with a capital, so a route question is known as one when no
    installed region has the place, or no region is installed at all; the
    answer then names the region to build instead of the model making up a
    way. The capital keeps everyday words that are also some town's name out."""

    def __init__(self, regions: list[dict]):
        self.regions = regions
        self.known: dict[str, bool] = {}

    @staticmethod
    def key(text: str) -> str:
        return maps.fold(text.partition(",")[0])

    def check(self, texts: list[str]) -> None:
        keys = {self.key(t) for t in texts} - set(self.known)
        keys = {k for k in keys if k}
        for k in keys:
            self.known[k] = False
        if not keys:
            return
        for region in self.regions:
            path = os.path.join(region["path"], "places.sqlite")
            try:
                db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            except sqlite3.Error:
                continue
            try:
                ordered = sorted(keys)
                marks = ",".join("?" * len(ordered))
                for (k,) in db.execute(f"SELECT DISTINCT key FROM names WHERE key IN ({marks})", ordered):
                    self.known[k] = True
                for k in ordered:
                    words = k.split()
                    if self.known[k] or len(k) < 3 or {words[0], words[-1]} & NOT_A_NAME_EDGE:
                        continue
                    if db.execute("SELECT 1 FROM names n JOIN places p USING(id) WHERE n.key >= ? "
                                  "AND n.key < ? AND p.class = 'P' AND p.in_region = 1 LIMIT 1",
                                  (k + " ", k + " \U0010ffff")).fetchone():
                        self.known[k] = "start"
            except sqlite3.Error:
                pass
            finally:
                db.close()
        unknown = [k for k in keys if not self.known[k]]
        for k in maps.world_known(unknown):
            self.known[k] = "world"

    def place(self, text: str, then: str = "") -> bool:
        """Whether `text` names a place. `then` is the word after it in the
        question: the start of a name followed by a capital ("São" in "São
        Paulo") is part of a longer name the lists do not have."""
        words = maps.fold(text).split()
        if not words or set(words) <= VOCABULARY or len(maps.fold(text)) < 2:
            return False
        known = self.known.get(self.key(text), False)
        if known == "start" and (not text[:1].isupper() or then[:1].isupper()):
            return False
        if known == "world" and not text[:1].isupper():
            return False
        return bool(known)


def _spans(tokens, folded, start: int, words: set, limit: int = MAX_NAME_WORDS):
    """Candidate names starting at `start`, each with the word after it: the
    longest first, up to `limit` words, never running into one of `words`."""
    end = start
    while end < len(tokens) and end - start < limit and folded[end] not in words:
        end += 1
    return [(_name(tokens[start:stop]), tokens[stop] if stop < len(tokens) else "")
            for stop in range(end, start, -1)]


def parse(question: str, regions: list[dict]) -> tuple[str, str, str | None] | None:
    """(origin, destination, mode or None) when `question` asks for a route
    between two places of the installed regions, else None."""
    tokens = _tokens(question)
    folded = _folded(tokens)
    flat = set(" ".join(folded).split())
    if not (flat & (CUE_WORDS | ALL_MODE_WORDS)):
        return None
    pairs = []
    for i, f in enumerate(folded):
        if f not in FROM_WORDS:
            continue
        for j in range(i + 2, min(len(tokens), i + 2 + MAX_NAME_WORDS)):
            if folded[j] in TO_WORDS:
                pairs.append((_name(tokens[i + 1:j]), _spans(tokens, folded, j + 1, set())))
    if not pairs:
        return None
    names = _Names(regions)
    names.check([o for o, _ in pairs] + [d for _, ds in pairs for d, _ in ds])
    for origin, destinations in pairs:
        if not names.place(origin):
            continue
        for destination, then in destinations:
            if names.place(destination, then):
                return origin, destination, mode_of(question)
    return None


def follow_up(question: str, last: dict, regions: list[dict]) -> tuple[str, str, str] | None:
    """The route asked for by a short follow-up to the route `last` ({"origin",
    "destination", "mode"} as typed): another way of going, the way back, or
    a new start or end ("from León instead", "and to Soria?"). None when the
    question changes none of these, which ends the route's turn."""
    tokens = _tokens(question)
    if not tokens or len(tokens) > FOLLOW_UP_WORDS:
        return None
    folded = _folded(tokens)
    flat = set(" ".join(folded).split())
    origin, destination, mode = last["origin"], last["destination"], last["mode"]
    changed = False
    new_mode = mode_of(question)
    if new_mode and new_mode != mode:
        mode, changed = new_mode, True
    if flat & BACK_WORDS:
        origin, destination, changed = destination, origin, True
    names = _Names(regions)
    found = {}
    for i, f in enumerate(folded):
        if f in FROM_WORDS | TO_WORDS:
            spans = _spans(tokens, folded, i + 1, FROM_WORDS | TO_WORDS)
            names.check([span for span, _ in spans])
            for span, then in spans:
                if names.place(span, then):
                    found.setdefault("origin" if f in FROM_WORDS else "destination", span)
                    break
    if "origin" in found:
        origin, changed = found["origin"], True
    if "destination" in found:
        destination, changed = found["destination"], True
    return (origin, destination, mode) if changed else None


def run(origin: str, destination: str, mode: str, lang: str | None = None) -> dict:
    """`ai-2 route --json` in its own process: the route as data, or
    {"error": the sentence it gave}. With `lang` its text and the turn by
    turn directions are in that language, whatever the desktop's."""
    import ai2
    here = os.path.dirname(os.path.dirname(os.path.abspath(ai2.__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = here + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if lang:
        # LC_MESSAGES, not LC_ALL: the language of the words only, so the
        # character set stays the desktop's.
        everything = env.pop("LC_ALL", None)
        if everything and not env.get("LANG"):
            env["LANG"] = everything
        env["LC_MESSAGES"] = maps.NARRATIVE.get(lang, "en-US").replace("-", "_") + ".UTF-8"
    cmd = [sys.executable, "-m", "ai2.cli", "route", "--json", f"--{mode}", "--", origin, destination]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=ROUTE_TIMEOUT, env=env,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"error": tr("The route took longer than {minutes} minutes and was stopped.").format(
            minutes=ROUTE_TIMEOUT // 60)}
    if done.returncode == 0:
        try:
            return json.loads(done.stdout)
        except ValueError:
            pass
    message = done.stderr.strip().removeprefix("error: ").strip()
    return {"error": message or tr("The route could not be worked out (exit {code}).").format(code=done.returncode)}


def header() -> str:
    return tr("From the map on this computer, worked out by the route engine. The AI model wrote none of this.")


def text_of(route: dict) -> str:
    out = [header(), "", maps.render(route)]
    if route.get("gpx"):
        out.append(tr("Saved as GPX (for a GPS or a map app): {path}").format(path=route["gpx"]))
    if route.get("picture"):
        out.append(tr("Picture of the route: {path}").format(path=route["picture"]))
    return "\n".join(out)


def answer(question: str, history: list[dict], regions: list[dict] | None = None, runner=run) -> dict | None:
    """For Chat: {"text", "route"} when `question` is a route question or a
    follow-up to the route that is the last answer of `history`, else None.
    "route" is what a follow-up needs ({"origin", "destination", "mode"} as
    typed), or None when no route came of it. A place that could be several
    keeps it: the answer lists them, and "and from Alhaurín el Grande?"
    names one."""
    regions = maps.installed() if regions is None else regions
    last = _last_route(history)
    asked = parse(question, regions)
    if asked:
        origin, destination, mode = asked
        if mode is None:
            mode = last["mode"] if last else "foot"
    else:
        asked = follow_up(question, last, regions) if last else None
        if not asked:
            if maps_question(question):
                with i18n.speaking(_maps_language(question)):
                    return {"text": about_maps(regions), "route": None}
            return None
        origin, destination, mode = asked
    lang = language_of(question, (origin, destination)) or (last or {}).get("lang")
    if lang not in ("en",) + i18n.LANGUAGES:
        lang = None
    got = runner(origin, destination, mode, lang)
    kept = {"origin": origin, "destination": destination, "mode": mode, **({"lang": lang} if lang else {})}
    with i18n.speaking(lang):
        if "error" in got:
            error = got["error"][:1].upper() + got["error"][1:]
            # no period after a command to copy ("... ai-2 maps build europe/spain/madrid")
            if "\n" not in error and not error.endswith((".", "?", "!")) \
                    and not re.search(r"ai-2 [^.?!]*$", error):
                error += "."
            return {"text": f"{header()}\n\n{error}",
                    "route": kept if _unclear(origin, regions) or _unclear(destination, regions) else None}
        return {"text": text_of(got), "route": kept}


def _unclear(name: str, regions: list[dict]) -> bool:
    """Whether `ai-2 route` lists choices for `name` instead of taking one."""
    places, exact = maps.find_places(name, regions)
    return bool(places) and maps.pick(places, exact) is None \
        and not maps.town_elsewhere(name, places, exact, regions)


def _last_route(history: list[dict]) -> dict | None:
    """The route of the last answer, when the last answer is a route."""
    if not history or history[-1].get("role") != "assistant":
        return None
    r = history[-1].get("route")
    if isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("origin", "destination", "mode")) \
            and r["mode"] in maps.MODES:
        return r
    return None
