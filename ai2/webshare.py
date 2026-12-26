"""`ai-2 share`: the Knowledge Packs of this computer as plain web pages, for
any phone, tablet or computer on the same network.

Gopher is AI-2's own way of reading and asking. This is for the devices that
have only a browser: the pages are read-only HTML with no script, nothing in
them is fetched from anywhere else, and no internet is needed.

What can be reached. Only the Knowledge Packs that were there when sharing
began. This module does not import the chat, the saved conversations or the
Gopher server, and there is no option to add documents of one's own. A
Knowledge Pack that also holds documents added on this computer (AI-2 up to
0.39.0 allowed that) is left out whole, and so is one that cannot be read:
see Library. Indexes are opened read-only.

What it costs. Reading a topic is cheap. A search turns the question into
numbers with the search model, which on an old computer is seconds of its
processor, so searches wait in one line of limited length (Searches) while
everybody else goes on reading, and the same question asked twice is looked
up once."""

from __future__ import annotations

import base64
import collections
from contextlib import closing
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import os
import socketserver
import sqlite3
import subprocess
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import doc, i18n, knowledgesearch, pack
from .i18n import tr

PORT = 7080                 # beside Gopher's 7071
MAX_QUESTION = 300          # characters; longer ones are cut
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
TITLE = 100                 # characters of a topic's title in a list


# ------------------------------------------------------------- the network

def addresses() -> list[tuple[str, str]]:
    """The addresses another device on the local network can use, with the
    name of the network card: [("wlan0", "192.168.1.20")]. Only real cards
    (Wi-Fi, cable, USB), so not those of containers, virtual machines or a
    VPN, and only private addresses."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show", "up"], capture_output=True, text=True, timeout=10)
        cards = json.loads(out.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = []
    for card in cards:
        name = str(card.get("ifname", ""))
        if not name or not os.path.exists(f"/sys/class/net/{name}/device"):
            continue
        for a in card.get("addr_info", []):
            address = str(a.get("local", ""))
            if a.get("scope") == "global" and address_problem(address) is None:
                found.append((name, address))
    return found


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
    """One Knowledge Pack as the pages need it: read once, kept until its
    files change."""

    def __init__(self, name: str, manifest: dict, path: str, topics: list[tuple[str, str]]):
        self.name = name
        self.manifest = manifest
        self.path = path
        self.title = str(manifest.get("title") or name)
        self.topics = topics                    # (document, title), in the order they are listed
        self.titles = dict(topics)
        known = manifest.get("languages")
        self.languages = [str(lang) for lang in known] if isinstance(known, list) else []


def _order(topic: tuple[str, str]):
    stem = os.path.splitext(topic[0])[0]
    return {"start-here": 0, "about-this-pack": 2}.get(stem, 1), topic[1].casefold(), topic[0]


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
    return Shared(name, manifest, path, sorted(topics, key=_order))


class Library:
    """The Knowledge Packs being shared. Which ones is settled when sharing
    begins, so that installing another does not share it without anybody
    saying so; each is looked at again whenever its files change, and one that
    is removed, or gets a document of one's own, is gone from the next page."""

    def __init__(self):
        self._lock = threading.Lock()
        self._kept: dict[str, tuple] = {}
        self.held: dict[str, str] = {}          # Knowledge Packs left out, and why
        self.names: list[str] = []
        for name in doc.list_collections():
            if pack.manifest_of(name) is None:
                continue
            found = self._look(name)
            if isinstance(found, Shared):
                self.names.append(name)
            else:
                self.held[name] = found

    @staticmethod
    def _stamp(name: str) -> tuple | None:
        folder = doc.collection_dir(name)
        try:
            files = [os.stat(os.path.join(folder, f)) for f in (pack.INDEX, pack.MANIFEST)]
        except OSError:
            return None
        return (folder, *((s.st_ino, s.st_size, s.st_mtime_ns) for s in files))

    def _look(self, name: str) -> Shared | str:
        stamp = self._stamp(name)
        if stamp is None:
            return "it is gone"
        with self._lock:
            before = self._kept.get(name)
        if before and before[0] == stamp:
            return before[1]
        found = read_pack(name)
        with self._lock:
            self._kept[name] = (stamp, found)
        return found

    def get(self, name: str) -> Shared | None:
        found = self._look(name) if name in self.names else None
        return found if isinstance(found, Shared) else None

    def packs(self) -> list[Shared]:
        found = [p for p in map(self.get, self.names) if p is not None]
        return sorted(found, key=lambda p: (p.title.casefold(), p.name))

    def state(self) -> tuple:
        """Changes whenever what is shared changes, so an answer kept from
        before is not shown after."""
        return tuple((name, self._stamp(name)) for name in self.names)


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


# --------------------------------------------------------------- searching

class Answer:
    def __init__(self, hits: list[dict], omitted: list[str], failed: bool = False):
        self.hits = hits            # pack, title, document, paragraphs
        self.omitted = omitted      # titles of the Knowledge Packs not searched this time
        self.failed = failed


def look_up(library: Library, embed_query, resident, question: str) -> Answer:
    """The passages closest to the question, the same ones as in a search of
    all Knowledge Packs over Gopher. No chat model has a part in it."""
    shared = {p.name: p for p in library.packs()}
    stores = {}
    try:
        for name, p in shared.items():
            stores[name] = doc.open_store_readonly(p.path)
        closest = knowledgesearch.closest(embed_query, question, {n: p.title for n, p in shared.items()},
                                          stores, resident)
        if closest is None:
            return Answer([], [])
        per_group, omitted, _, _ = closest
        hits = []
        for hit in doc.interleave(per_group)[:knowledgesearch.KNOWLEDGE_HITS]:
            p, document = shared[hit["collection"]], hit["doc"]
            if document not in p.titles:            # not there when this Knowledge Pack was checked
                continue
            short = doc.short_answer(stores[p.name], document)
            if short is not None and hit["ord"] <= short["last"]:
                paragraphs = short["text"].split(doc.PARAGRAPH)
            else:
                paragraphs = doc.paragraphs(doc.finish_sentence(stores[p.name], hit))
                if hit["ord"] and paragraphs:           # steps 1 and 2 may be in the part before this one
                    paragraphs[0] = "… " + paragraphs[0]
            hits.append({"pack": p.name, "title": p.titles[document], "document": document,
                         "paragraphs": paragraphs})
        return Answer(hits, omitted, failed=not per_group)
    finally:
        for conn in stores.values():
            conn.close()


class Full(Exception):
    """No more questions are taken right now."""


class _Question:
    def __init__(self, key, text: str, reader: str):
        self.key, self.text, self.reader = key, text, reader
        self.seen = time.monotonic()
        self.done = threading.Event()
        self.answer: Answer | None = None
        self.until: float | None = None         # an incomplete answer is kept until then


class Searches:
    """One line for every search, worked off by one thread. The same question
    is in it once however many people ask it, and its answer stays for the
    next one. A question whose page was closed is dropped when its turn comes."""

    def __init__(self, find, limit: int = QUEUE, per_reader: int = PER_READER):
        self.find = find                        # question -> Answer
        self.limit, self.per_reader = limit, per_reader
        self._changed = threading.Condition()
        self._line: collections.OrderedDict = collections.OrderedDict()
        self._now: _Question | None = None
        self._kept: collections.OrderedDict = collections.OrderedDict()
        self._closed = False
        threading.Thread(target=self._work, daemon=True).start()

    def ask(self, text: str, state, reader: str) -> _Question:
        key = (state, text.casefold())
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
            question = self._line[key] = _Question(key, text, reader)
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
                answer = self.find(question.text)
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


# --------------------------------------------------------------- the pages

CSS = """
body{font:18px/1.5 sans-serif;color:#1b1f1c;background:#fff;max-width:42em;margin:0 auto;padding:16px}
a{color:#0b5c2e}
h1{font-size:1.5em;line-height:1.25}
h2{font-size:1.15em;margin-top:1.6em}
ul.list{list-style:none;margin:0;padding:0}
ul.list a{display:block;padding:12px 4px;border-bottom:1px solid #ccd3ce}
input,button{font:inherit;padding:10px;border:1px solid #6b756e;border-radius:4px;box-sizing:border-box}
input{width:100%;margin:6px 0}
button{background:#0b5c2e;color:#fff;border-color:#0b5c2e;min-width:8em}
p,li,h1,h2{overflow-wrap:break-word;word-wrap:break-word}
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


def _search_form(question: str = "") -> str:
    return ('<form action="/search" method="get">\n'
            f'<label for="q">{escape(tr("Search all Knowledge Packs"))}</label>\n'
            f'<input id="q" name="q" type="search" maxlength="{MAX_QUESTION}" value="{escape(question)}">\n'
            f'<button type="submit">{escape(tr("Search"))}</button>\n</form>\n')


def home_page(library: Library, lang: str) -> str:
    body = f"<h1>{escape(tr('Knowledge Packs'))}</h1>\n{_search_form()}<h2>{escape(tr('Browse Knowledge Packs'))}</h2>\n"
    packs = library.packs()
    if packs:
        body += '<ul class="list">\n'
        for p in packs:
            known = f" ({', '.join(p.languages)})" if p.languages else ""
            body += f"<li>{_link(_pack_url(p.name), p.title + known)}</li>\n"
        body += "</ul>\n"
    else:
        body += _p(tr("No Knowledge Packs are shared here now."))
    return page(tr("Knowledge Packs"), body, lang, home=False)


def pack_page(shared: Shared, lang: str) -> str:
    body = f'<h1{_lang(shared)}>{escape(shared.title)}</h1>\n<ul class="list"{_lang(shared)}>\n'
    for document, title in shared.topics:
        body += f"<li>{_link(_topic_url(shared.name, document), title)}</li>\n"
    return page(shared.title, body + "</ul>\n" + terms(shared), lang)


def terms(shared: Shared) -> str:
    """What the license asks to be said with the text."""
    m = shared.manifest
    out = _p(tr("From the Knowledge Pack {title} ({license}), version {version}.").format(
        title=shared.title, license=m.get("license") or tr("license not stated"), version=m.get("version", "")), "small")
    return out + (_p(str(m["attribution"]), "small") if m.get("attribution") else "")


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


def results_page(library: Library, question: str, answer: Answer, lang: str) -> str:
    body = f"<h1>{escape(tr('Closest passages'))}</h1>\n{_search_form(question)}"
    used = {}
    hits = [(p, hit) for hit in answer.hits if (p := library.get(hit["pack"])) is not None]
    if answer.failed:
        body += _p(tr("Search is not available right now. You can still browse the Knowledge Packs."))
    elif not hits:
        body += _p(tr("No passages were returned."))
    else:
        body += _p(tr("These are the passages closest to your question. A passage may not answer it."))
    if answer.omitted and not answer.failed:
        body += _p(tr("Not searched this time: {names}").format(names=", ".join(answer.omitted)))
    for p, hit in hits:
        used[p.name] = p
        url = _topic_url(p.name, hit["document"])
        body += f'<div class="hit">\n<h2{_lang(p)}>{_link(url, hit["title"])}</h2>\n<div{_lang(p)}>\n'
        body += "".join(_p(text) for text in hit["paragraphs"])
        body += f"</div>\n{_p(p.title, 'small')}<p>{_link(url, tr('Read the complete topic'))}</p>\n</div>\n"
    return page(question, body + "".join(terms(p) for p in used.values()), lang)


def waiting_page(question: str, before: int, lang: str) -> str:
    body = f"<h1>{escape(tr('Searching...'))}</h1>\n{_p(question)}"
    if before:
        body += _p(tr("Searches before yours: {count}").format(count=before))
    body += _p(tr("This page shows the result by itself. You can also browse the Knowledge Packs meanwhile."))
    return page(tr("Searching..."), body, lang, reload=RELOAD)


def note_page(title: str, text: str, lang: str, question: str | None = None) -> str:
    body = f"<h1>{escape(title)}</h1>\n{_p(text)}"
    return page(title, body + (_search_form(question) if question is not None else ""), lang)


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

    def _answer(self, lang: str) -> tuple[int, str]:
        library = self.server.library
        missing = 404, tr("Not found"), tr("There is no such page here.")
        try:
            url = urlsplit(self.path)
        except ValueError:
            return missing[0], note_page(*missing[1:], lang)
        if url.path == "/":
            return 200, home_page(library, lang)
        if url.path == "/search":
            return self._search(url.query, lang)
        parts = [unquote(part) for part in url.path.split("/")[1:]]
        if parts[0] == "pack" and len(parts) in (2, 3):
            shared = library.get(parts[1])
            if shared is not None and len(parts) == 2:
                return 200, pack_page(shared, lang)
            paragraphs = read_topic(shared, parts[2]) if shared is not None else None
            if paragraphs:
                return 200, topic_page(shared, parts[2], paragraphs, lang)
        return missing[0], note_page(*missing[1:], lang)

    def _search(self, query: str, lang: str) -> tuple[int, str]:
        try:
            asked = parse_qs(query, max_num_fields=5).get("q", [""])[0]
        except ValueError:
            asked = ""
        question = " ".join("".join(c if c.isprintable() else " " for c in asked).split())[:MAX_QUESTION].strip()
        if not question:
            return 200, note_page(tr("Search"), tr("Type a question"), lang, question="")
        searches = self.server.searches
        try:
            found = searches.ask(question, self.server.library.state(), self.client_address[0])
        except Full:
            return 503, note_page(tr("Many people are searching"),
                                  tr("Try again in a moment. You can still browse the Knowledge Packs."),
                                  lang, question=question)
        if found.done.wait(ANSWER_WAIT):
            return 200, results_page(self.server.library, question, found.answer, lang)
        return 200, waiting_page(question, searches.before(found), lang)

    def _send(self, status: int, text: str) -> None:
        data = text.encode("utf-8", "replace")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")       # what one pupil asked is not for the next on the same tablet
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        """What http.server answers by itself: a bad request, or a method
        other than GET and HEAD."""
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
        super().__init__(address, Handler)
        self.searches = Searches(lambda question: look_up(library, embed_query, resident, question))

    def process_request(self, request, client_address):
        self._free.acquire()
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
