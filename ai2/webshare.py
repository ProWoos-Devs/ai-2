"""`ai-2 share`: the Knowledge Packs of this computer as plain web pages, for
any phone, tablet or computer on the same network.

Gopher is AI-2's own way of reading and asking. This is for the devices that
have only a browser: the pages are read-only HTML with no script, nothing in
them is fetched from anywhere else, and no internet is needed.

What can be reached. Only the Knowledge Packs that were there when sharing
began, with the content they had then. This module does not import the chat, the saved conversations or the
Gopher server, and there is no option to add documents of one's own. A
Knowledge Pack that also holds documents added on this computer (AI-2 up to
0.39.0 allowed that) is left out whole, and so is one that cannot be read:
see Library. Indexes are opened read-only.

What it costs. Reading a topic is cheap. A search turns the question into
numbers with the search model, which on an old computer is seconds of its
processor, so searches wait in one line of limited length (Searches) while
everybody else goes on reading, and the same question asked twice is looked
up once. Finding a topic by its title compares text and nothing else, so it
does not wait in that line and works while the search model is busy, missing
or broken."""

from __future__ import annotations

import base64
import collections
from contextlib import closing
import functools
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import sqlite3
import subprocess
import threading
import time
from typing import NamedTuple
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import doc, i18n, knowledgesearch, pack, packbrowse, packcontents
from .i18n import tr

PORT = 7080                 # beside Gopher's 7071
MAX_QUESTION = 300          # characters; longer ones are cut
MAX_CHOICE = 40             # and of a language or a category in a form
MAX_FORM = 8192             # bytes of a sent form
CONNECTIONS = 64            # answered at the same time; the next ones wait to be accepted
TIMEOUT = 10.0              # a browser that opens a connection and says nothing
QUEUE = 32                  # different questions waiting for the search model
PER_READER = 3              # of those, from one device
ANSWER_WAIT = 2.5           # how long a request waits for its search before the page says so
RELOAD = 3                  # seconds after which that page asks again
ABANDONED = 60.0            # a waiting question nobody has asked about for this long is dropped
KEPT = 200                  # answers kept for the next person who asks the same
KEPT_INCOMPLETE = 15.0      # seconds an answer is kept when a search model was not available
SEARCH_IDLE = 1800          # seconds the search model stays loaded after the last search
RESULT_PAGES = 2000         # addresses of result pages remembered at a time
RESULT_IDLE = 600.0         # seconds until one that nobody opens is forgotten
LOOK_EVERY = 3.0            # seconds between looks at whether what is shared is still the same
TITLE = 100                 # characters of a topic's title in a list
TERM_PARTS = 8              # parts of a topic read at most for its search terms paragraph


# ------------------------------------------------------------- the network

def _cards() -> list[dict] | None:
    """The network cards that are up, with their addresses; None when that
    cannot be found out."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show", "up"], capture_output=True, text=True, timeout=10)
        return json.loads(out.stdout or "[]") if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def has_address(address: str) -> bool | None:
    """Whether this computer has the address now; None when that cannot be
    found out, which is not the same as no."""
    cards = _cards()
    if cards is None:
        return None
    return any(a.get("local") == address for card in cards for a in card.get("addr_info", []))


def page_address(host: str, port: int) -> str:
    return f"http://{host}:{port}/"


def addresses() -> list[tuple[str, str]]:
    """The addresses another device on the local network can use, with the
    name of the network card: [("wlan0", "192.168.1.20")]. Only real cards
    (Wi-Fi, cable, USB), so not those of containers, virtual machines or a
    VPN, and only private addresses."""
    found = []
    for card in _cards() or []:
        name = str(card.get("ifname", ""))
        if not name or not os.path.exists(f"/sys/class/net/{name}/device"):
            continue
        for a in card.get("addr_info", []):
            address = str(a.get("local", ""))
            if a.get("scope") == "global" and address_problem(address) is None:
                found.append((name, address))
    return found


def is_wireless(card: str) -> bool:
    return os.path.exists(f"/sys/class/net/{card}/wireless")


def qr_png(text: str, dot: int = 6) -> bytes | None:
    """`text` as a QR code for a phone's camera, a PNG with its white margin.
    `dot` is the size of one
    square in pixels. None when the program for it is missing: the address is there to type."""
    try:
        out = subprocess.run(["qrencode", "-t", "PNG", "-l", "M", "-s", str(dot), "-m", "4", "-o", "-"],
                             input=text.encode(), capture_output=True, timeout=10)      # not an argument: others can see those
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 and out.stdout else None


def address_problem(address: str) -> str | None:
    """Why AI-2 does not share on this address, or None when it can. One
    address is named, never "all of them", so that a second network this
    computer is on does not get the pages too."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return f"{address!r} is not an address like 192.168.1.20"
    if ip.is_unspecified:
        return "0.0.0.0 means every network this computer is on; name the address of one"
    if not ip.is_private or ip.is_multicast or ip.is_reserved:
        return f"{address} is not an address of a local network"
    return None


# ---------------------------------------------------------- what is shared

class Shared:
    """One Knowledge Pack as the pages need it, read once."""

    def __init__(self, name: str, manifest: dict, path: str, topics: list[tuple[str, str]], content: str):
        self.name = name
        self.manifest = manifest
        self.path = path
        self.content = content                  # a fingerprint of everything a reader can get from it
        self.title = str(manifest.get("title") or name)
        self.topics = topics                    # (document, title), in the order they are listed
        self.titles = dict(topics)
        known = manifest.get("languages")
        self.languages = [str(lang) for lang in known] if isinstance(known, list) else []
        self.speaks = speaks(manifest)
        self.category = category_of(name, manifest)
        self._rows: list[packcontents.Row] | None = None
        self._reading = threading.Lock()

    def open(self) -> sqlite3.Connection:
        return doc.open_store_readonly(self.path)

    def rows(self) -> list[packcontents.Row]:
        """Its topics as Find in titles looks at them, read once for as long
        as it is shared: only the topics of its list, and of each only what
        the Knowledge Pack itself published."""
        with self._reading:
            if self._rows is None:
                with closing(self.open()) as conn:
                    found = title_rows(conn, pack.search_terms_labels(self.manifest), self.name, self.title,
                                       self.titles, "WHERE docs.path = docs.name")
                self._rows = [row for row in found if row.document in self.titles]
            return self._rows


class Entry(NamedTuple):
    """An installed Knowledge Pack in the list of the window, which reads nothing but its manifest."""
    name: str
    manifest: dict
    title: str
    speaks: set[str]
    category: str


def installed() -> list[Entry]:
    return sorted((Entry(name, m, str(m.get("title") or name), speaks(m), category_of(name, m))
                   for name, m in pack.installed_packs()), key=lambda e: e.title.casefold())


def speaks(manifest: dict) -> set[str]:
    """The languages of a Knowledge Pack without their region, "en" for "en-US" too."""
    known = manifest.get("languages")
    return {str(lang).split("-")[0].lower() for lang in known} if isinstance(known, list) else set()


def category_of(name: str, manifest: dict) -> str:
    return catalog_classes().get(str(manifest.get("id") or name), OTHER)


OTHER = "other"             # the category of a Knowledge Pack that the catalog does not know


@functools.lru_cache(maxsize=1)
def catalog_classes() -> dict[str, str]:
    """The class (01 to 18) each Knowledge Pack of the catalog is listed in.
    An installed Knowledge Pack does not say it itself."""
    return {str(e.get("id")): packbrowse.main_code(e).split(".")[0] or OTHER for e in pack.load_catalog()}


@functools.lru_cache(maxsize=16)
def _class_names(lang: str) -> dict[str, str]:
    return pack.load_categories(lang)["categories"]


def category_name(code: str, lang: str) -> str:
    return _class_names(lang).get(code) or tr("Other Knowledge Packs")


def language_name(code: str) -> str:
    """In that language itself, which is how its readers look for it."""
    return i18n.LANGUAGE_INFO.get(code, {}).get("name") or code


class Choice(NamedTuple):
    """What a reader narrowed the list or a search to; "" is everything."""
    language: str = ""
    category: str = ""

    def of(self, packs: list[Shared]) -> list[Shared]:
        return [p for p in packs if (not self.language or self.language in p.speaks)
                and (not self.category or self.category == p.category)]


def languages_of(packs: list[Shared]) -> list[str]:
    return sorted({lang for p in packs for lang in p.speaks}, key=lambda lang: language_name(lang).casefold())


def offered(choice: Choice, packs: list[Shared]) -> Choice:
    """The choice without what there is no list to choose from: a filter that
    nobody can see or take back would hide Knowledge Packs for good."""
    return Choice(choice.language if len(languages_of(packs)) > 1 else "",
                  choice.category if len(categories_of(packs)) > 1 else "")


def categories_of(packs: list[Shared]) -> list[str]:
    return sorted({p.category for p in packs}, key=lambda code: (code == OTHER, code))


def topic_order(topic: tuple[str, str]):
    stem = os.path.splitext(topic[0])[0]
    return {"start-here": 0, "about-this-pack": 2}.get(stem, 1), topic[1].casefold(), topic[0]


def title_rows(conn: sqlite3.Connection, labels: list[str], key: str, title: str, titles: dict[str, str],
               where: str = "") -> list[packcontents.Row]:
    """The topics of one open index as Find in titles looks at them: the
    title shown, the whole first line, and the search terms its author wrote
    under one of `labels`. Text only: no vector is read. The terms paragraph
    follows the title, so two parts hold it nearly always; a longer one is
    read on, up to TERM_PARTS, and what is still unfinished then loses its
    last term."""
    rows = []
    for doc_id, name, total in conn.execute(
            "SELECT docs.id, docs.name, (SELECT COUNT(*) FROM chunks WHERE chunks.doc_id = docs.id) "
            f"FROM docs {where}").fetchall():
        def parts(first, last):
            return [row[0] or "" for row in conn.execute(
                "SELECT text FROM chunks WHERE doc_id = ? AND ord >= ? AND ord < ? ORDER BY ord",
                (doc_id, first, last))]
        read = parts(0, 2 if labels else 1)
        first = next((" ".join(line.split()) for line in "".join(read[:1]).split("\n") if line.strip()), "")
        terms = []
        while labels and read:
            paragraphs = doc.join_paragraphs(read)
            finished = len(paragraphs) > 2 or len(read) >= total
            terms = packcontents.terms(paragraphs, labels, finished)
            labeled = len(paragraphs) < 2 or any(paragraphs[1].startswith(x + ":") for x in labels)
            more = parts(len(read), len(read) + 1) if labeled and not finished and len(read) < TERM_PARTS else []
            if not more:
                break
            read += more
        rows.append(packcontents.Row(key, title, name, titles.get(name, name), first, tuple(terms)))
    return rows


def read_pack(name: str) -> Shared | str:
    """The Knowledge Pack, or in a few words why it is not shared. Anything
    that cannot be read is not shared."""
    manifest = pack.manifest_of(name)
    if manifest is None:
        return "it is not a Knowledge Pack"
    path = doc.read_index_path(name)
    try:
        with closing(doc.open_store_readonly(path)) as conn:
            rows = conn.execute("SELECT docs.name, docs.path, chunks.text FROM docs LEFT JOIN chunks "
                                "ON chunks.doc_id = docs.id AND chunks.ord = 0").fetchall()
            content = hashlib.sha256(repr((sorted(manifest.items(), key=repr), doc.store_model(conn))).encode())
            for row in conn.execute("SELECT docs.name, docs.path, docs.chunks, chunks.ord, chunks.text, "
                                    "chunks.vec, chunks.page, chunks.page_end FROM docs "
                                    "LEFT JOIN chunks ON chunks.doc_id = docs.id ORDER BY docs.name, chunks.ord"):
                content.update(repr(row).encode())
    except sqlite3.Error as exc:
        return f"its index cannot be read ({exc})"
    # A document of a Knowledge Pack has its own name as its path; one that was
    # indexed on this computer has the path of its file (pack.local_documents).
    own = sorted(d for d, where, _ in rows if where != d)
    if own:
        return "it also holds documents added on this computer: " + ", ".join(own)
    if not rows:
        return "it is empty"
    topics = [(d, knowledgesearch.topic_title(text, d, TITLE)) for d, _, text in rows]
    return Shared(name, manifest, path, sorted(topics, key=topic_order), content.hexdigest())


def stamp(name: str) -> tuple | None:
    """Which files a Knowledge Pack is read from now; another stamp means they
    were changed or replaced. None when they are not there."""
    folder = doc.collection_dir(name)
    try:
        files = [os.stat(os.path.join(folder, f)) for f in (pack.INDEX, pack.MANIFEST)]
    except OSError:
        return None
    return (folder, *((s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in files))


class Library:
    """The Knowledge Packs being shared: the ones there when sharing began,
    with the content they had then. One that is removed, replaced, updated or
    given a document of one's own stops being shared, and stays so until
    sharing is started again, because whoever started it agreed to what was
    there (review of 2026-12-26: another Knowledge Pack installed under the
    same name was shared without anybody saying so).

    It is the content that counts, not the file: AI-2 itself adds empty tables
    to the index of a new Knowledge Pack the first time the chat opens it."""

    def __init__(self, on_stop=None):
        self.on_stop = on_stop                  # told the title of one that stops being shared
        self._lock = threading.Lock()
        self._shared: dict[str, Shared] = {}
        self._stamps: dict[str, tuple] = {}     # the files last seen with that content
        self.held: dict[str, str] = {}          # Knowledge Packs left out, and why
        self.stopped: list[str] = []            # titles of those no longer shared
        for name in doc.list_collections(migrate=False):
            if pack.manifest_of(name) is None:
                continue
            stamp, found = self._read(name)
            if isinstance(found, Shared):
                self._shared[name], self._stamps[name] = found, stamp
            else:
                self.held[name] = found

    _stamp = staticmethod(stamp)

    def _read(self, name: str) -> tuple[tuple | None, Shared | str]:
        """The Knowledge Pack with the stamp of the files it was read from; a
        change while it is read means reading it again."""
        for _ in range(3):
            stamp = self._stamp(name)
            if stamp is None:
                return None, "it is gone"
            found = read_pack(name)
            if self._stamp(name) == stamp:
                return stamp, found
        return None, "it is being changed"

    def packs(self) -> list[Shared]:
        """What is shared at this moment."""
        stopped = []
        with self._lock:
            for name, shared in list(self._shared.items()):
                if self._stamp(name) == self._stamps[name]:
                    continue
                stamp, found = self._read(name)
                if (isinstance(found, Shared) and found.content == shared.content and found.path == shared.path):
                    self._stamps[name] = stamp
                else:
                    del self._shared[name]
                    stopped.append(shared.title)
            self.stopped += stopped
            now = list(self._shared.values())
        for title in stopped:
            if self.on_stop:
                self.on_stop(title)
        return sorted(now, key=lambda p: (p.title.casefold(), p.name))

    def get(self, name: str) -> Shared | None:
        return next((p for p in self.packs() if p.name == name), None)

    def state(self) -> tuple[str, ...]:
        """What is shared, by name. A name never comes back once it is gone,
        so the same state before and after some work means that all of it
        was done on what is shared."""
        return tuple(p.name for p in self.packs())


def read_topic(shared: Shared, document: str) -> list[str] | None:
    """The paragraphs of a topic, None when this Knowledge Pack has none by
    that name."""
    if document not in shared.titles:
        return None
    try:
        with closing(doc.open_store_readonly(shared.path)) as conn:
            rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                                "WHERE docs.name = ? AND docs.path = docs.name ORDER BY chunks.ord",
                                (document,)).fetchall()
    except sqlite3.Error:
        return None
    return doc.join_paragraphs([r[0] for r in rows]) or None


class Titles(NamedTuple):
    """What Find in titles found in what is shared."""
    matches: list                       # packcontents.Match, best first
    packs: dict                         # the Knowledge Pack of each, by its name
    unread: list                        # titles of those that could not be read
    scope: Shared | None                # the one Knowledge Pack that was looked in, None for the list


def find_titles(library: Library, query: str, choice: Choice = Choice(), name: str | None = None) -> Titles | None:
    """The topics that the typed words name, by title or by a search term of
    their author: in the Knowledge Pack `name`, or in the shared ones of the
    choice. No search model has a part in it and nothing waits in the line.
    None when that Knowledge Pack is not shared: a name that is not there
    never becomes all of them. Only topics of the lists the pages show are
    looked at, and what stopped being shared meanwhile is looked up again."""
    while True:
        packs = library.packs()
        state = tuple(p.name for p in packs)
        scope = next((p for p in packs if p.name == name), None) if name is not None else None
        if name is not None and scope is None:
            return None
        rows, usable, unread = [], {}, []
        for p in [scope] if scope is not None else choice.of(packs):
            try:
                rows += p.rows()
            except doc.DAMAGED:
                unread.append(p.title)
                continue
            usable[p.name] = p
        found = Titles(packcontents.find(query, rows), usable, unread, scope)
        if library.state() == state:
            return found
        # What is shared only gets less, so this ends.


# --------------------------------------------------------------- searching

class Answer:
    def __init__(self, hits: list[dict], omitted: list[str], failed: bool = False, state: tuple | None = None):
        self.hits = hits            # pack (Shared), title, document, cited, url, partway, paragraphs
        self.omitted = omitted      # titles of the Knowledge Packs not searched this time
        self.failed = failed
        self.state = state          # Library.state() when the search began; None when nothing was read


def look_up(library: Library, embed_query, resident, question: str, choice: Choice = Choice()) -> Answer:
    """The passages closest to the question in the Knowledge Packs of the
    choice; in all of them the same ones as over Gopher. No chat model has a part in it. Every hit
    carries its Knowledge Pack, so that its source, license and links cannot
    come from another one; whether the answer still holds is for the caller to
    see from its state."""
    packs = library.packs()
    state = tuple(p.name for p in packs)
    shared = {p.name: p for p in choice.of(packs)}
    stores, titles, gone = {}, {}, []
    try:
        for name, p in shared.items():
            try:
                titles[name] = p.titles
                stores[name] = p.open()
            except doc.DAMAGED:
                continue                        # closest() names it
        closest = knowledgesearch.closest(embed_query, question, {n: p.title for n, p in shared.items()},
                                          stores, resident)
        if closest is None:
            return Answer([], [], state=state)
        per_group, omitted, _, _ = closest
        hits = []
        for hit in doc.interleave(per_group)[:knowledgesearch.KNOWLEDGE_HITS]:
            p, document = shared[hit["collection"]], hit["doc"]
            try:
                if document not in titles[p.name]:  # replaced since; the state shows it
                    continue
                text, cited, url = knowledgesearch.excerpt(stores[p.name], p.manifest, hit)
            except doc.DAMAGED:
                gone.append(p.title)
                continue
            hits.append({"pack": p, "title": titles[p.name][document], "document": document, "cited": cited,
                         "url": url, "partway": hit["ord"] > 0, "paragraphs": doc.paragraphs(text)})
        return Answer(hits, list(dict.fromkeys(omitted + gone)), failed=not per_group, state=state)
    finally:
        for conn in stores.values():
            conn.close()


class Full(Exception):
    """No more questions are taken right now."""


class _Question:
    def __init__(self, key, text: str, choice: Choice, reader: str):
        self.key, self.text, self.choice, self.reader = key, text, choice, reader
        self.seen = time.monotonic()
        self.done = threading.Event()
        self.answer: Answer | None = None
        self.until: float | None = None         # an incomplete answer is kept until then


class Searches:
    """One line for every search, worked off by one thread. The same question
    is in it once however many people ask it, and its answer stays for the
    next one. A question whose page was closed is dropped when its turn comes."""

    def __init__(self, find, limit: int = QUEUE, per_reader: int = PER_READER):
        self.find = find                        # question, choice -> Answer
        self.limit, self.per_reader = limit, per_reader
        self._changed = threading.Condition()
        self._line: collections.OrderedDict = collections.OrderedDict()
        self._now: _Question | None = None
        self._kept: collections.OrderedDict = collections.OrderedDict()
        self._closed = False
        threading.Thread(target=self._work, daemon=True).start()

    def ask(self, text: str, state, reader: str, choice: Choice = Choice()) -> _Question:
        key = (state, text.casefold(), choice)
        with self._changed:
            kept = self._kept.get(key)
            if kept is not None and (kept.until is None or time.monotonic() < kept.until):
                self._kept.move_to_end(key)
                return kept
            waiting = self._now if self._now is not None and self._now.key == key else self._line.get(key)
            if waiting is not None:
                waiting.seen = time.monotonic()
                return waiting
            self._drop_abandoned()
            if (len(self._line) >= self.limit
                    or sum(q.reader == reader for q in self._line.values()) >= self.per_reader):
                raise Full
            question = self._line[key] = _Question(key, text, choice, reader)
            self._changed.notify()
            return question

    def before(self, question: _Question) -> int:
        """How many searches come first, the one being done included."""
        with self._changed:
            if question.key not in self._line:
                return 0
            return list(self._line).index(question.key) + (self._now is not None)

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._line.clear()
            self._changed.notify()

    def _drop_abandoned(self) -> None:
        old = time.monotonic() - ABANDONED
        for key in [k for k, q in self._line.items() if q.seen < old]:
            del self._line[key]

    def _work(self) -> None:
        while True:
            with self._changed:
                self._drop_abandoned()
                while not self._line and not self._closed:
                    self._changed.wait()
                    self._drop_abandoned()
                if self._closed:
                    return
                _, question = self._line.popitem(last=False)
                self._now = question
            try:
                answer = self.find(question.text, question.choice)
            except Exception:                   # one search that breaks does not end the others
                answer = Answer([], [], failed=True)
            with self._changed:
                question.answer = answer
                if answer.failed or answer.omitted:
                    question.until = time.monotonic() + KEPT_INCOMPLETE
                self._kept[question.key] = question
                while len(self._kept) > KEPT:
                    self._kept.popitem(last=False)
                self._now = None
            question.done.set()


class ResultPages:
    """The address of a result page is a random word that stands for the
    question and what it was asked of. With the question itself in the address, a browser keeps it in
    its history, and on a tablet used by a whole class the next pupil reads
    it there."""

    def __init__(self):
        self._lock = threading.Lock()
        self._asked: collections.OrderedDict = collections.OrderedDict()

    def add(self, kind: str, question: str, choice: Choice = Choice(), name: str | None = None) -> str:
        """`kind` is the page the address is for: "found" a search, "titles"
        Find in titles (in the Knowledge Pack `name`, or in those of the
        choice), "asking" the question box. It is kept here with the
        question, so an address opens the kind of page it was made for and
        no other, whatever it is opened as."""
        word = secrets.token_urlsafe(9)
        with self._lock:
            self._forget()
            self._asked[word] = ((kind, question, choice, name), time.monotonic())
        return word

    def asked(self, word: str) -> tuple | None:
        with self._lock:
            self._forget()
            if word not in self._asked:
                return None
            asked = self._asked[word][0]
            self._asked[word] = (asked, time.monotonic())
            self._asked.move_to_end(word)
            return asked

    def _forget(self) -> None:
        old = time.monotonic() - RESULT_IDLE
        while self._asked and (len(self._asked) >= RESULT_PAGES or next(iter(self._asked.values()))[1] < old):
            self._asked.popitem(last=False)


# --------------------------------------------------------------- the pages

CSS = """
body{font:18px/1.5 sans-serif;color:#1b1f1c;background:#fff;max-width:42em;margin:0 auto;padding:16px}
a{color:#0b5c2e}
h1{font-size:1.5em;line-height:1.25}
h2{font-size:1.15em;margin-top:1.6em}
h3{font-size:1em;margin:1.8em 0 0;color:#4a534d}
ul.list{list-style:none;margin:0;padding:0}
ul.list a{display:block;padding:12px 4px;border-bottom:1px solid #ccd3ce}
input,select,button{font:inherit;padding:10px;border:1px solid #6b756e;border-radius:4px;box-sizing:border-box}
input{width:100%;margin:6px 0}
.half{display:inline-block;width:48%;margin-right:1%;vertical-align:bottom}
select{width:100%;margin:6px 0;background:#fff;color:inherit}
.show a,.show strong{display:inline-block;padding:10px 12px 10px 0}
button{background:#0b5c2e;color:#fff;border-color:#0b5c2e;min-width:8em;margin:6px 6px 0 0}
button.other{background:#fff;color:#0b5c2e}
p,li,h1,h2,h3{overflow-wrap:break-word;word-wrap:break-word}
.hit{border-left:4px solid #0b5c2e;padding:0 0 0 14px;margin:24px 0}
.small{font-size:.85em;color:#4a534d}
footer{margin-top:40px;border-top:1px solid #ccd3ce}
"""
POLICY = ("default-src 'none'; style-src 'sha256-"
          + base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
          + "'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def _p(text: str, kind: str = "") -> str:
    return f'<p class="{kind}">{escape(text)}</p>\n' if kind else f"<p>{escape(text)}</p>\n"


def _pack_url(name: str) -> str:
    return f"/pack/{quote(name, safe='')}"


def _topic_url(name: str, document: str) -> str:
    return f"{_pack_url(name)}/{quote(document, safe='')}"


def _link(url: str, text: str) -> str:
    return f'<a href="{escape(url)}">{escape(text)}</a>'


def _lang(shared: Shared) -> str:
    """The language of a Knowledge Pack's text, for screen readers and hyphens."""
    return f' lang="{escape(shared.languages[0])}"' if len(shared.languages) == 1 else ""


def page(title: str, body: str, lang: str, reload: int | None = None, home: bool = True) -> str:
    again = f'<meta http-equiv="refresh" content="{reload}">\n' if reload else ""
    back = f"<p>{_link('/', tr('All Knowledge Packs'))}</p>\n" if home else ""
    return (f'<!DOCTYPE html>\n<html lang="{escape(lang)}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"{again}<title>{escape(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n{back}{body}"
            f"<footer>{_p(tr('These pages come from a computer with AI-2 on this network.'), 'small')}"
            "</footer>\n</body>\n</html>\n")


def _select(name: str, label: str, everything: str, options: list[tuple[str, str]], chosen: str) -> str:
    """A list to narrow the search with, left out where there is nothing to choose."""
    if len(options) < 2:
        return ""
    rows = "".join(f'<option value="{escape(value)}"{" selected" if value == chosen else ""}>{escape(text)}</option>\n'
                   for value, text in [("", everything), *options])
    return (f'<div class="half">\n<label for="{name}">{escape(label)}</label>\n'
            f'<select id="{name}" name="{name}">\n{rows}</select>\n</div>\n')


def _search_form(packs: list[Shared], lang: str, choice: Choice = Choice(), question: str = "") -> str:
    """The question box. Search comes first, so it is what Enter does; Find
    in titles sends the same text and the same choice to the titles."""
    languages = [(code, language_name(code)) for code in languages_of(packs)]
    categories = [(code, category_name(code, lang)) for code in categories_of(packs)]
    return ('<form action="/search" method="post" autocomplete="off">\n'
            f'<label for="q">{escape(tr("Search Knowledge Packs"))}</label>\n'
            f'<input id="q" name="q" type="search" maxlength="{MAX_QUESTION}" value="{escape(question)}">\n'
            + _select("language", tr("Language"), tr("All languages"), languages, choice.language)
            + _select("category", tr("Category"), tr("All categories"), categories, choice.category) +
            f'<div><button type="submit">{escape(tr("Search"))}</button>\n'
            f'<button type="submit" class="other" formaction="/find">{escape(tr("Find in titles"))}</button></div>\n'
            '</form>\n')


def _find_url(name: str) -> str:
    return _pack_url(name) + "/find"


def _pack_form(shared: Shared, query: str = "", ask: bool = False) -> str:
    """Find in titles within one Knowledge Pack, which is what Enter does
    there. `ask` adds the way to the question box with the same text."""
    question = (f'<button type="submit" class="other" formaction="/question">{escape(tr("Ask a question"))}</button>'
                if ask else "")
    return (f'<form action="{escape(_find_url(shared.name))}" method="post" autocomplete="off">\n'
            f'<label for="q">{escape(tr("Find in titles"))}</label>\n'
            f'<input id="q" name="q" type="search" maxlength="{MAX_QUESTION}" value="{escape(query)}">\n'
            f'<div><button type="submit">{escape(tr("Find in titles"))}</button>\n{question}</div>\n</form>\n'
            + _p(tr("Also searches terms supplied by the author."), "small"))


def _read_now(question: str, choice: Choice) -> str:
    """The same text and choice sent to the titles with one button, for a
    page that has no box to type in."""
    hidden = "".join(f'<input type="hidden" name="{name}" value="{escape(value)}">\n'
                     for name, value in (("q", question), *zip(Choice._fields, choice)) if value)
    return (f'<form action="/find" method="post">\n{hidden}'
            f'<div><button type="submit" class="other">{escape(tr("Find in titles"))}</button></div>\n</form>\n')


def _list_url(choice: Choice) -> str:
    """The list of Knowledge Packs narrowed to a choice."""
    chosen = [f"{part}={quote(value, safe='')}" for part, value in zip(choice._fields, choice) if value]
    return "/" + ("?" + "&".join(chosen) if chosen else "")


def _language_links(languages: list[str], choice: Choice, lang: str = "en") -> str:
    """One link per language, the chosen one in bold. A category that the
    list is narrowed to stays with them, and is named with the way out of it."""
    out = ""
    if len(languages) > 1:
        out = (f"<strong>{escape(tr('All languages'))}</strong>\n" if not choice.language else
               _link(_list_url(choice._replace(language="")), tr("All languages")) + "\n")
        for code in languages:
            name = f'<span lang="{escape(code)}">{escape(language_name(code))}</span>'
            out += (f"<strong>{name}</strong>\n" if code == choice.language else
                    f'<a href="{escape(_list_url(choice._replace(language=code)))}">{name}</a>\n')
        out = f'<p class="show">{out}</p>\n'
    if choice.category:
        out += (f'<p class="show"><strong>{escape(category_name(choice.category, lang))}</strong>\n'
                + _link(_list_url(choice._replace(category="")), tr("All categories")) + "\n</p>\n")
    return out


def home_page(library: Library, lang: str, language: str = "", category: str = "") -> str:
    """The Knowledge Packs under their categories: all of them, or the ones in
    one language, in one category, or both."""
    packs = library.packs()
    languages = languages_of(packs)
    choice = offered(Choice(language if language in languages else "",
                            category if category in categories_of(packs) else ""), packs)
    body = (f"<h1>{escape(tr('Knowledge Packs'))}</h1>\n{_search_form(packs, lang, choice)}"
            f"<h2>{escape(tr('Browse Knowledge Packs'))}</h2>\n{_language_links(languages, choice, lang)}")
    if packs:
        listed = choice.of(packs)
        if not listed:
            body += _p(tr("No Knowledge Packs match this language and category."))
        for code in categories_of(listed):
            body += f'<h3>{escape(category_name(code, lang))}</h3>\n<ul class="list">\n'
            for p in Choice(category=code).of(listed):
                told = len(languages) < 2 or p.speaks == {choice.language}      # the reader knows it already
                names = "" if told else ", ".join(language_name(x) for x in sorted(p.speaks))
                body += f"<li>{_link(_pack_url(p.name), p.title + (f' ({names})' if names else ''))}</li>\n"
            body += "</ul>\n"
    else:
        body += _p(tr("No Knowledge Packs are shared here now."))
    return page(tr("Knowledge Packs"), body, lang, home=False)


def pack_page(shared: Shared, lang: str) -> str:
    body = (f'<h1{_lang(shared)}>{escape(shared.title)}</h1>\n{_pack_form(shared)}'
            f'<h2>{escape(tr("Contents"))}</h2>\n<ul class="list"{_lang(shared)}>\n')
    for document, title in shared.topics:
        body += f"<li>{_link(_topic_url(shared.name, document), title)}</li>\n"
    return page(shared.title, body + "</ul>\n" + terms(shared), lang)


def terms_lines(shared) -> list[str]:
    """What the license asks to be said with the text."""
    m = shared.manifest
    out = [tr("From the Knowledge Pack {title} ({license}), version {version}.").format(
        title=shared.title, license=m.get("license") or tr("license not stated"), version=m.get("version", ""))]
    return out + ([str(m["attribution"])] if m.get("attribution") else [])


def terms(shared: Shared) -> str:
    return "".join(_p(line, "small") for line in terms_lines(shared))


def topic_page(shared: Shared, document: str, paragraphs: list[str], lang: str) -> str:
    title = shared.titles[document]
    body = f"<p>{_link(_pack_url(shared.name), shared.title)}</p>\n<div{_lang(shared)}>\n<h1>{escape(title)}</h1>\n"
    if paragraphs[0] == title:
        paragraphs = paragraphs[1:]
    for text in paragraphs:
        body += f"<h2>{escape(text)}</h2>\n" if doc.is_heading(text) else _p(text)
    body += "</div>\n"
    url = pack.source_url(shared.manifest, document)
    if url:
        body += _p(tr("Source: {url}").format(url=url), "small")
    return page(title, body + terms(shared), lang)


def results_page(question: str, answer: Answer, lang: str, form: str) -> str:
    body = f"<h1>{escape(tr('Closest passages'))}</h1>\n{form}"
    if answer.failed:
        body += _p(tr("Search is not available right now. You can still browse the Knowledge Packs."))
    elif not answer.hits:
        body += _p(tr("No passages were returned."))
    else:
        body += _p(tr("These are the passages closest to your question. A passage may not answer it."))
    if answer.omitted and not answer.failed:
        body += _p(tr("Not searched this time: {names}").format(names=", ".join(answer.omitted)))
    used = {}
    for hit in answer.hits:
        p = hit["pack"]
        used[p.name] = p
        url = _topic_url(p.name, hit["document"])
        whole = f"<p>{_link(url, tr('Read the complete topic'))}</p>\n"
        paragraphs = hit["paragraphs"]
        body += f'<div class="hit">\n<h2{_lang(p)}>{_link(url, hit["title"])}</h2>\n'
        if hit["partway"] and paragraphs:           # the steps before it may be the ones that matter most
            body += _p(tr("This passage starts partway through the topic.")) + whole
            paragraphs = ["… " + paragraphs[0], *paragraphs[1:]]
        body += f"<div{_lang(p)}>\n" + "".join(_p(text) for text in paragraphs) + "</div>\n"
        body += _p(f"{p.title}: {hit['cited']}", "small")
        if hit["url"]:
            body += _p(tr("Source: {url}").format(url=hit["url"]), "small")
        body += ("" if hit["partway"] else whole) + "</div>\n"
    return page(tr("Closest passages"), body + "".join(terms(p) for p in used.values()), lang)


def titles_page(query: str, found: Titles, lang: str, form: str) -> str:
    """The topics found, each a link that opens it and nothing else: no
    excerpt, and nothing opens by itself. The words that were typed are in
    the box and nowhere else."""
    body = f"<h1>{escape(tr('Find in titles'))}</h1>\n{form}"
    scope = found.scope
    if scope is None:
        body += _p(tr("Also searches terms supplied by the author."), "small")
    if found.unread:
        body += _p(tr("Not searched this time: {names}").format(names=", ".join(found.unread)))
    if not found.matches:
        body += _p(tr("No matching titles or search terms."))
    shown = [(m.row.title, m.row.pack) for m in found.matches]
    same = [(m.row.title, m.row.key) for m in found.matches]
    if found.matches:
        body += '<ul class="list">\n'
    for match in found.matches:
        row, p = match.row, found.packs[match.row.key]
        about = [row.pack]          # the Knowledge Pack and its language beside each, in one Knowledge Pack too
        if p.speaks:
            about.append(", ".join(language_name(code) for code in sorted(p.speaks)))
        if scope is None and shown.count((row.title, row.pack)) > 1:        # two topics that read the same
            about.append(p.name)
        if same.count((row.title, row.key)) > 1:
            about.append(row.document)
        if match.term:
            about.append(tr("Search term: {term}").format(term=match.term))
        small = f'<br><span class="small">{escape(" · ".join(about))}</span>'
        body += (f'<li><a href="{escape(_topic_url(p.name, row.document))}">'
                 f'<span{_lang(p)}>{escape(row.title)}</span>{small}</a></li>\n')
    if found.matches:
        body += "</ul>\n"
    if scope is not None:           # its terms as under its list; a list of titles from many has the terms in each topic
        body += f"<p>{_link(_pack_url(scope.name), tr('Show all topics'))}</p>\n" + terms(scope)
    return page(tr("Find in titles"), body, lang)


def waiting_page(question: str, before: int, lang: str, choice: Choice = Choice()) -> str:
    body = f"<h1>{escape(tr('Searching...'))}</h1>\n{_p(question)}"
    if before:
        body += _p(tr("Searches before yours: {count}").format(count=before))
    body += _p(tr("The result appears by itself. You can browse the Knowledge Packs meanwhile."))
    body += _p(tr("Search is still running. You can read now.")) + _read_now(question, choice)
    return page(tr("Searching..."), body, lang, reload=RELOAD)


def note_page(title: str, text: str, lang: str, form: str = "") -> str:
    return page(title, f"<h1>{escape(title)}</h1>\n{_p(text)}{form}", lang)


def _asked(form: str) -> tuple[str, Choice]:
    """The question in a sent form, on one line, and what it is asked of."""
    try:
        sent = parse_qs(form, max_num_fields=5)
    except ValueError:
        return "", Choice()
    asked = sent.get("q", [""])[0]
    return (" ".join("".join(c if c.isprintable() else " " for c in asked).split())[:MAX_QUESTION].strip(),
            Choice(*(sent.get(name, [""])[0][:MAX_CHOICE] for name in Choice._fields)))


def language(header: str | None) -> str | None:
    """The first language of the reader's browser that AI-2 speaks, None when
    there is none (the pages are then in the language of this computer)."""
    wanted = []
    for n, item in enumerate((header or "")[:500].split(",")):
        tag, _, rest = item.partition(";")
        try:
            weight = float(rest.split("=")[1]) if "=" in rest else 1.0
        except ValueError:
            weight = 0.0
        wanted.append((-weight, n, tag.strip().lower().split("-")[0]))
    return next((tag for weight, _, tag in sorted(wanted) if weight < 0 and tag in i18n.LANGUAGE_INFO), None)


# -------------------------------------------------------------- the server

class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "AI-2", ""
    timeout = TIMEOUT

    def do_GET(self):
        wanted = language(self.headers.get("Accept-Language"))
        with i18n.speaking(wanted):
            lang = wanted or (i18n._lang() if i18n._lang() in i18n.LANGUAGE_INFO else "en")
            status, text = self._answer(lang)
        self._send(status, text)

    do_HEAD = do_GET

    def do_POST(self):
        """A form: a search, Find in titles in everything or in one Knowledge
        Pack, or the way back to the question box. Each leads on to a page
        with an address of its own, so that going back or reloading does not
        ask to send the form again, and what was typed is in no address."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        try:
            parts = [unquote(part) for part in urlsplit(self.path).path.split("/")[1:]]
        except ValueError:
            parts = []
        scoped = len(parts) == 3 and parts[0] == "pack" and parts[2] == "find"
        if not (parts in (["search"], ["find"], ["question"]) or scoped) or not 0 <= length <= MAX_FORM:
            return self.send_error(400)
        question, choice = _asked(self.rfile.read(length).decode("utf-8", "replace"))
        results = self.server.results
        if scoped:              # in that Knowledge Pack whatever else the form says; no words is its list
            # Only the name of a Knowledge Pack that is shared is kept: anything else in its place,
            # however long, is kept as no name at all, which finds the missing page.
            name = parts[1] if self.server.library.get(parts[1]) is not None else ""
            where = "/titles/" + results.add("titles", question, Choice(), name) if question else _pack_url(parts[1])
        elif parts == ["find"]:     # no words is the list, in the language and the category of the form
            where = "/titles/" + results.add("titles", question, choice) if question else _list_url(choice)
        elif question:
            where = ("/asking/" if parts == ["question"] else "/found/") + results.add(
                "asking" if parts == ["question"] else "found", question, choice)
        else:                       # no words is the question box, with the same language and category
            where = "/asking/" + results.add("asking", "", choice) if any(choice) else "/search"
        self.close_connection = True
        self._send(303, "", where)

    def _answer(self, lang: str) -> tuple[int, str]:
        library = self.server.library
        missing = 404, tr("Not found"), tr("There is no such page here.")
        try:
            url = urlsplit(self.path)
        except ValueError:
            return missing[0], note_page(*missing[1:], lang)
        if url.path == "/":
            try:
                asked = parse_qs(url.query, max_num_fields=5)
            except ValueError:
                asked = {}
            return 200, home_page(library, lang, *(asked.get(part, [""])[0][:MAX_CHOICE] for part in Choice._fields))
        if url.path == "/search":
            return 200, note_page(tr("Search"), tr("Type a question"), lang, _search_form(library.packs(), lang))
        parts = [unquote(part) for part in url.path.split("/")[1:]]
        if parts[0] in ("found", "titles", "asking") and len(parts) == 2:
            asked = self.server.results.asked(parts[1])
            # An address stands for one kind of page, kept here with it: a search, titles, or the question box.
            if asked is None or asked[0] != parts[0]:
                return 404, note_page(tr("Search"), tr("This result is no longer kept. Type the question again."),
                                      lang, _search_form(library.packs(), lang))
            kind, question, choice, name = asked
            if kind == "found":
                return self._found(question, choice, lang)
            if kind == "asking":            # the text and the choice back in the box; nothing is searched yet
                packs = library.packs()
                return 200, note_page(tr("Search"), tr("Type a question"), lang,
                                      _search_form(packs, lang, offered(choice, packs), question))
            return self._titles(question, choice, name, lang) or (missing[0], note_page(*missing[1:], lang))
        if parts[0] == "pack" and len(parts) in (2, 3):
            shared = library.get(parts[1])
            if shared is not None and len(parts) == 2:
                return 200, pack_page(shared, lang)
            paragraphs = read_topic(shared, parts[2]) if shared is not None else None
            if paragraphs and library.get(parts[1]) is shared:      # still that one after reading
                return 200, topic_page(shared, parts[2], paragraphs, lang)
        return missing[0], note_page(*missing[1:], lang)

    def _titles(self, query: str, requested: Choice, name: str | None, lang: str) -> tuple[int, str] | None:
        """Looked up again from what is shared now each time the page is
        opened. None when its Knowledge Pack is not shared."""
        library = self.server.library
        found = find_titles(library, query, requested, name)
        if found is None:
            return None
        if found.scope is not None:
            return 200, titles_page(query, found, lang, _pack_form(found.scope, query, ask=True))
        packs = library.packs()
        form = _search_form(packs, lang, offered(requested, packs), query)
        if packs and not requested.of(packs):
            return 200, note_page(tr("Find in titles"), tr("No Knowledge Pack here is in that language and category. "
                                                           "Choose others and search again."), lang, form)
        return 200, titles_page(query, found, lang, form)

    def _found(self, question: str, requested: Choice, lang: str) -> tuple[int, str]:
        library, searches = self.server.library, self.server.searches
        until = time.monotonic() + ANSWER_WAIT
        while True:
            packs = library.packs()
            choice = offered(requested, packs)
            form = _search_form(packs, lang, choice, question)
            if packs and not requested.of(packs):
                return 200, note_page(tr("Search"), tr("No Knowledge Pack here is in that language and category. "
                                                       "Choose others and search again."), lang, form)
            try:
                found = searches.ask(question, tuple(p.name for p in packs), self.client_address[0], choice)
            except Full:
                return 503, note_page(tr("Many people are searching"),
                                      tr("Try again in a moment. You can still browse the Knowledge Packs."),
                                      lang, form)
            if not found.done.wait(max(0.0, until - time.monotonic())):
                return 200, waiting_page(question, searches.before(found), lang, choice)
            answer = found.answer
            if answer.state is None or answer.state == library.state():
                return 200, results_page(question, answer, lang, form)
            # A Knowledge Pack stopped being shared while this was looked up.
            # What is shared only gets less, so this ends.

    def _send(self, status: int, text: str, location: str | None = None) -> None:
        data = text.encode("utf-8", "replace")
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        """What http.server answers by itself: a bad request, or a method
        other than GET, HEAD and POST."""
        self.close_connection = True
        self._send(code, "<!DOCTYPE html>\n<title>AI-2</title>\n<p>Not possible here.</p>\n")

    def log_message(self, *args):
        """Nobody's questions are written down."""


class Server(socketserver.ThreadingTCPServer):
    """Each page in a thread of its own, so reading goes on during a search.
    Not http.server's own class, which looks up the computer's name when it
    starts and can wait long for that without an internet connection."""
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], library: Library, embed_query, resident=None):
        self.library = library
        self._free = threading.BoundedSemaphore(CONNECTIONS)
        self._ended = False
        self._connected: set = set()            # every connection taken and not closed yet
        self._connections = threading.Lock()
        super().__init__(address, Handler)
        self.results = ResultPages()
        self._looked = time.monotonic()
        self.searches = Searches(
            lambda question, choice: look_up(library, embed_query, resident, question, choice))

    def service_actions(self):
        """Called twice a second or so: the person at the computer hears that
        a Knowledge Pack is no longer shared without anybody opening a page."""
        if time.monotonic() - self._looked >= LOOK_EVERY:
            self.library.packs()
            self._looked = time.monotonic()

    def end(self) -> None:
        """Cuts off everybody who is connected. A browser keeps connections
        open that it has not used yet, and without this one of them could
        still ask for a page after sharing was stopped."""
        with self._connections:
            self._ended = True
            for request in self._connected:
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:                 # the reader was gone first
                    pass

    def shutdown_request(self, request):
        with self._connections:
            self._connected.discard(request)
        super().shutdown_request(request)

    def process_request(self, request, client_address):
        with self._connections:
            self._connected.add(request)
        while not self._ended and not self._free.acquire(timeout=0.2):
            pass
        if self._ended:                         # the place, if it got one, is not needed any more
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._free.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()

    def handle_error(self, request, client_address):
        """A reader who closes the page early is no error worth a report."""

    def server_close(self):
        self.end()
        searches = getattr(self, "searches", None)
        if searches is not None:
            searches.close()
        super().server_close()


def serve(address: str, port: int, library: Library, embed_query, resident=None) -> Server:
    """A server ready for serve_forever(). `embed_query(model_id, text)` gives
    the vector of a question, `resident()` the search model loaded now."""
    problem = address_problem(address)
    if problem:
        raise ValueError(problem)
    return Server((address, port), library, embed_query, resident)


class Sharing:
    """A server beside a window, from start() until stop(). It is a thread of
    the window's own process, so it cannot go on after the window is gone."""

    def __init__(self, server: Server):
        self.server, self.library = server, server.library
        self.host, port = server.server_address[:2]
        self.url = page_address(self.host, port)
        self._loop: threading.Thread | None = None

    def start(self) -> None:
        self._loop = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._loop.start()

    def stop(self) -> None:
        """Nobody gets another page from here on, whoever is connected
        already included. Also right for one that was never started."""
        self.server.end()
        if self._loop is not None:
            ending = threading.Thread(target=self.server.shutdown, daemon=True)
            ending.start()
            ending.join(2.0)
        self.server.server_close()
