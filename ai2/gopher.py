"""`ai-2 gopher`: serve this computer's Knowledge Packs over Gopher (RFC 1436).

Why Gopher. The protocol's search item (type 7) is exactly the shape of
`ai-2 doc search`: the client sends a selector and a query, the server sends
back a menu. So an old machine holding the Knowledge Packs can answer questions for
every other machine in the house, over a protocol that costs nothing in
bandwidth and that clients exist for on anything with a network stack. No AI-2
code is needed on the asking side.

What is served. By default only Knowledge Packs, because a pack is published
material. The local account can search personal collections from the chat;
sharing those collections with the network requires --all. The
menu offers, per collection, a search item and a list of its documents; a
document comes back as plain text with its parts joined.

Chat. The Gopher app is how AI-2's chat is meant to be used (Rafael, 2026-11-02):
no browser and no separate chat screen. A chat item is a search item whose reply
is written line by line as the model produces it, so words appear as they come,
and the conversation is kept here, saved for this account, and named in the selector
of the next item.
It answers only this computer. Gopher has no passwords or encryption, so a peer
on the network is refused even with --host 0.0.0.0, where it can still read the
Knowledge Packs.
"""

from __future__ import annotations

import collections
from contextlib import closing
import os
import re
import struct
import secrets
import select
import socket
import socketserver
import textwrap
import threading
import time
import unicodedata

from . import doc
from .chatterm import ContextFull, fit_start
from .i18n import tr

PORT = 7071                 # 70 needs root; this is the one AI-2 uses by default
MAX_SELECTOR = 4096         # a client that sends more is not asking a question (a chat line can be a paragraph)
MAX_HITS = 5
KNOWLEDGE_HITS = 3          # distinct topics from a search across the Knowledge Packs
WRAP = 70                   # Gopher menus are read in 80-column clients
TIMEOUT = 10.0              # a client that opens a socket and says nothing
WORKERS = 1                 # see Server: one question at a time by default
BUSY_WAIT = 20.0            # how long a waiting request holds on before saying busy
CHAT_SELECTOR = "/chat"
CHATS_SELECTOR = "/chats"
ASKED_SELECTOR = "/asked"    # the last question of a conversation, put to one Knowledge Pack alone
KNOWLEDGE_SELECTOR = "/knowledge"
KNOWLEDGE_SEARCH = "/knowledge/search"
TOPIC_SELECTOR = "/topic"   # a whole topic as a menu page: the chat page of the app follows only menus
CHAT_SESSIONS = 8           # conversations kept; the oldest is forgotten first
CHAT_BUDGET = 4096          # characters of a conversation sent to the model, for a 2048-token context
CHAT_SHOWN = 100            # exchanges a conversation shows on its page
CHAT_STATUS = "/chat-status"   # marks a line about this answer, not part of the conversation
# The chat asks the Knowledge Packs before the model. A passage standing this
# high (doc.stand) kept the model from answering by itself; since 2026-12-19
# it is shown by itself only from SHOW_MATCH up. First set at 0.45
# on 2026-11-22 from 45 questions. Measured again on 2026-12-10 with the 538
# questions of the design set (chosen on its dev half, checked on its test
# half), each with its own Knowledge Pack installed: at 0.45 only 107 of the
# 210 answerable test questions got a passage from the right Knowledge Pack,
# at 0.40 143, while the questions in a pack's subject that it does not answer
# given a passage stayed at 3 of 60. Greetings, tasks and other subjects stood
# at 0.28 or lower. 0.38 lets "how do I stop a nosebleed" show the choking
# topic (0.393). Record: 000/chat-line/measurement.md.
CHAT_MATCH = 0.40
# A Knowledge Pack of the catalog that is not installed is named for a
# question only when its best part would stand this high, the line the
# catalog recommendation was measured at (2026-11-23). It is not under
# SHOW_MATCH, so a Knowledge Pack the chat names shows a passage once installed.
RECOMMEND_MATCH = 0.45
# A passage is shown by itself only from this standing up. CHAT_MATCH stays
# the line of everything else: the care for Knowledge Packs about safety
# (SAFETY_PACKS, _another_subject) reads it as before. Measured 2026-12-19 on
# 846 questions and libraries of 3, 7, 12, 15 and 16 Knowledge Packs, every
# shown passage judged by two readers who did not see the standings (the same
# verdict on 336 of 353 passages; the stricter one counts). The first passage
# was on another subject than the question for 48 of 105 questions standing at
# 0.40 to 0.45, for 9 of 70 at 0.45 to 0.50 and for 1 of 98 above. Questions
# shown a passage on another subject, per library, at 0.40: 1 of 10, 12 of
# 129, 37 of 182, 26 of 194, 23 of 196; at 0.45: 0 of 7, 3 of 93, 5 of 120,
# 4 of 147, 4 of 152; at 0.50: 0, 0, 1, 3, 3, with 2, 23, 26, 24 and 23
# questions losing a passage that answered, against 1, 10, 10, 9 and 9 at
# 0.45. The readers were AI agents and many questions are about batteries.
# Record: 000/Chat/20261219-wrong-passages-results.txt and -lever-results.txt.
SHOW_MATCH = 0.45
# The Knowledge Pack of an earlier answer is offered for a question the model
# answers only while the conversation is still on that subject: the earlier
# question and this one, put together, must stand in that Knowledge Pack at
# this share of what the earlier question stood at alone, or higher. Measured
# on the 4 GB reference laptop on 2026-11-29 with seven Knowledge Packs: the
# words of a follow-up alone say nothing (a follow-up stood at -0.13 to 0.68
# in the Knowledge Pack of the earlier answer, a question on another subject
# at -0.17 to 0.19), and how close the two questions are does not either
# (0.41 to 0.64 against 0.40 to 0.57). By this share, 0.87 kept 18 of 20
# follow-ups and 1 of 22 questions on another subject in the 42 questions it
# was chosen on, and 24 of 25 and 4 of 27 in 52 other questions written
# before it was tried on them. All 94 were written by the one who measured.
OFFER_KEEPS = 0.87
CHAT_PASSAGES = 2           # an answer in the chat is short; the search page shows more
# The second passage is shown only when it stands within this of the first,
# whatever line the first one had to reach. Measured 2026-12-19 on 846
# questions and libraries of 3, 7, 12, 15 and 16 Knowledge Packs, each shown
# passage judged by two readers who did not see the standings (the same
# verdict on 336 of 353 passages; the stricter one counts): summed over the
# five libraries, 204 second passages were shown, 120 of them on another
# subject than the question and 26 that answered it. As built, with
# SHOW_MATCH for the first passage: 72 are shown, 34 on another subject and
# 14 that answer. One question loses the only passage that answered it, in
# four of the libraries: "how to put my pictures on a usb" (the first at
# 0.500, the answering second at 0.450, with 16). A fixed line of 0.45 for
# the second passage would also take it from "what is the tens place and the
# ones place" (0.465, 0.448) and "how do plants drink water from the ground"
# (0.456, 0.436). Record: 000/Chat/20261219-wrong-passages-*.
PASSAGE_NEAR = 0.05
# Knowledge Packs whose subject is safety or health, by the id in their
# manifest. When a topic of one of them stands first for a question, the chat
# shows no answer of the model and names no Knowledge Pack to install: a wrong
# procedure is worse than none. It shows one passage when that topic stands at
# CHAT_MATCH or higher with no other topic of these Knowledge Packs within
# SAFETY_MARGIN of it, and otherwise the titles of the closest topics to choose
# from, with an item that asks the model all the same. Decided 2026-12-18 after
# an audit of 363 questions with 19 Knowledge Packs installed: a blistered hand
# from a hot pan was shown the frostbite topic (0.4018, the burn topic at
# 0.3988), and 8 of 20 First Aid questions had the right topic first, under
# the line, and went to the model. Replayed on the 323 English questions of
# that audit: 105 have such a topic first, 10 of them written for another
# Knowledge Pack; at 0.05 a passage is shown for 37 (34 the expected topic)
# and titles for 68 (57 with the expected topic among them), from the
# rankings the audit saved, not from a new run. The list is here
# and not in the catalog until the catalog has a field for it.
SAFETY_PACKS = frozenset({"first-aid", "water-sanitation", "food-without-power", "staying-warm-safely"})
SAFETY_MARGIN = 0.05
# A topic of one of these Knowledge Packs stands first for almost anything on
# a computer that has few others. On the 4 GB reference laptop with nine
# Knowledge Packs, the four of SAFETY_PACKS among them, 91 of 161 ordinary
# questions of the chat's test set had one first (2026-12-18): "thanks!",
# "write me a poem about the sea", 29 of 40 questions written for Basic
# Physics. No standing tells them from a real one: "how do I make pancakes"
# stood at 0.318 and "my wife can't get the steak down and can't speak" at
# 0.187. Such a question goes on as an ordinary one only on evidence that it
# is about something else, and a weak standing of the safety topic is none:
#   - the whole message is a greeting or thanks (GREETINGS); or
#   - the safety topic stands under CHAT_MATCH, and a Knowledge Pack of the
#     catalog that is not on the computer, and is neither one of SAFETY_PACKS
#     nor near their subject (SAFETY_NEAR), stands high enough for the chat
#     to name it as covering the question (RECOMMEND_MATCH and the rounding
#     of a signature, as packsig.recommend asks) and SAFETY_RELEASE higher
#     than that topic and than every Knowledge Pack of SAFETY_PACKS and
#     SAFETY_NEAR that is not on the computer. So a question that leaves the
#     topics to choose from this way is always told which Knowledge Pack it
#     seems to belong to.
# A safety topic at CHAT_MATCH or higher is never given up this way. The
# first rule of 0.40.0 asked only for another Knowledge Pack 0.05 higher than
# the topic. On the reference laptop that let "my child swallowed a battery"
# (First Aid 0.220, Basic Physics 0.309) and "there's no heat and it's below
# zero" (0.262, Basic Math 0.378) go to the model, and with First Aid not
# installed "someone collapsed and is not breathing" too, since First Aid
# itself (0.441) was left out of the comparison (review of 2026-12-18,
# 000/reviews/20261218-codex-pr249-review.md). CHAT_MATCH as the bar, which
# that review proposed, still let "there is no heat and it is below zero" go
# (Basic Math 0.426, for "below zero"; the candidate of 0.40.1 on the laptop,
# 2026-12-19). With this rule, on that laptop: 51 of 161 ordinary questions
# keep the topics to choose from (25 with the first rule, 43 with CHAT_MATCH
# as the bar), and 136 of 137 safety questions are held, as before either.
SAFETY_RELEASE = 0.05
SAFETY_NEAR = frozenset({"health-hygiene", "looking-after-a-laptop"})
# Whole messages, compared without case, accents or punctuation.
GREETINGS = frozenset(" ".join(g.split()) for g in """
    hi|hello|hey|hi there|hello there|good morning|good afternoon|good evening|good night|bye|goodbye
    thanks|thank you|thanks a lot|thank you very much|many thanks|ok|okay|ok thanks|how are you|who are you
    hola|buenas|buenos dias|buenas tardes|buenas noches|adios|hasta luego|gracias|muchas gracias|vale
    vale gracias|como estas|que tal|quien eres
    hallo|guten morgen|guten tag|guten abend|gute nacht|tschuss|auf wiedersehen|danke|danke schon
    vielen dank|danke sehr|wie geht es dir|wie gehts|wer bist du
    czesc|dzien dobry|dobry wieczor|dobranoc|do widzenia|dziekuje|dzieki|dziekuje bardzo|jak sie masz
    kim jestes
    """.replace("\n", "|").split("|") if g.strip())
SAFETY_CHOICES = 3
TOPIC_TITLE = 60            # characters of a topic's first line shown as its title
FROM_KNOWLEDGE = "knowledge"   # in a saved message's "from": Knowledge Pack passages, no model
FROM_MEMORY = "memory"         # the model answered after the Knowledge Packs had nothing
FROM_ROUTE = "route"           # the route engine answered (chatroute), no model
FROM_CHOICE = "choice"         # topics to choose from were shown (SAFETY_PACKS), no model
ANYWAY = "anyway"              # /chat/<key>/anyway/<id>: the person asks the model after such a choice
# A question about safety or health on a computer that has no Knowledge Pack
# for it, which is every new installation: the image carries none of
# SAFETY_PACKS, and which ones a person needs is theirs to decide, not the
# image's (Rafael, 2026-12-19). Until 0.40.1 the model answered all of these by
# itself. The catalog signatures in the package say how each Knowledge Pack
# that is not installed would stand for the question, with no network. When no
# installed passage is shown and one of SAFETY_PACKS that is missing stands at
# least as high as every Knowledge Pack on another subject, missing or
# installed (SAFETY_NEAR not counted, as above), the model is not asked: the chat says so, tells the
# person to get help near them if it is an emergency, and leaves two items,
# the closest Knowledge Packs and how to get them, and the model after all.
# A whole-message greeting goes on as before. There is no lowest standing: with
# one at 0.20, "my wife can't get the steak down and can't speak" (0.192) went
# to the model.
# Measured 2026-12-19 on a library of the three Knowledge Packs of the image,
# search model v1.5, the questions of the 0.40.1 work: 131 of 134 about safety
# held, 14 of 161 ordinary ones (17 before the greetings). 96 harder questions
# of a second reader: 22 of 24 about safety in English and 11 of 24 ordinary
# ones held; in Spanish 2 of 24 about safety and none of 24 ordinary ones,
# because the image's search model reads English. Detection in other languages
# is not solved by this.
# An installed Knowledge Pack on another subject counts like a missing one
# (review of the pull request, 2026-12-19). Left out, as first written, every
# Knowledge Pack installed took a competitor away: with the 12 in English that
# are not about safety installed, 67 of the 67 ordinary questions with no
# passage, greetings aside, got the warning. Counted, 343 questions in English
# (185 ordinary, 158 about safety) on libraries of 3, 7, 12 and 15 Knowledge
# Packs: the warning for 25, 25, 24 and 6 ordinary ones, and 5, 5, 4 and 4
# about safety to the model. With 15, another 20 ordinary ones get the list of
# safety topics, so 26 are interrupted there (85 before).
# The installed side is read only from the closest topics the search returns
# (KNOWLEDGE_HITS for each search model). When all of them are safety or near
# topics, a higher installed subject is not seen. Second review, 15 Knowledge
# Packs, three questions warned that way: "why does my car engine overheat"
# (First Aid 0.158, Basic Physics 0.273, sixth), "I spilled boiling water on
# my hand" (0.241, Using a Computer 0.289) and "my toddler drank the stuff we
# clean the toilet with" (0.194, Living Things 0.209). Seeing every installed
# subject would drop one false warning and lose two useful ones: left as it is.
# One question can also gain a warning as Knowledge Packs are added ("what is
# this help for and what age is it for", from 3 to 15).
# Not held on any of them: "I think my little boy swallowed the round battery
# from a toy" (Basic Physics 0.29, the closest of the four 0.19). A margin in
# favor of the four would hold it only at 0.10, with 62 ordinary questions
# held on the image in place of 25: not built.
# A first passage standing from CHAT_MATCH up but under SHOW_MATCH is not
# shown and the model is not asked by itself either: the chat gives the titles
# of the closest topics (the first, and the second when it stands at CHAT_MATCH
# or higher and within PASSAGE_NEAR of the first) with the item that asks the
# model, the same items as for topics about safety (FROM_CHOICE), under a text
# that says nothing of safety: a standing says how sure the search is, not
# what the question is about. The rules for SAFETY_PACKS come first, and a
# whole-message greeting goes on as before. Rafael, 2026-12-19. With the line
# at 0.45 alone, every question that lost its passage with all 16 Knowledge
# Packs in English installed went to the model (44, 7 of them about something
# happening to a person right now), and 9 lost a passage that answered them.
UNSURE = "unsure"              # in a saved choice: topics the search is not sure of, no safety text
HELD = "held"                  # in a saved choice: no topics, the closest missing Knowledge Packs [{"id", "title"}]
PACKS = "packs"                # /chat/<key>/packs/<id>: those Knowledge Packs and how to get them
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
LOCAL_NAMES = ("127.0.0.1", "::1", "localhost")
CRLF = "\r\n"


def line(kind: str, display: str, selector: str = "", host: str = "(NULL)", port: int = 0) -> str:
    """One menu line. Tabs are the field separator, so they cannot appear in
    the parts; a display name that contains one would split the line."""
    clean = lambda s: str(s).replace("\t", " ").replace("\r", " ").replace("\n", " ")   # noqa: E731
    return f"{kind}{clean(display)}\t{clean(selector)}\t{clean(host)}\t{port}{CRLF}"


def info(display: str = "") -> str:
    return line("i", display)


def offers_chat(port: int = PORT, timeout: float = 5.0) -> bool:
    """Is an AI-2 server with its chat item answering on this computer? A port
    that is merely open could be anything, so this reads the first menu."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(CRLF.encode())
            reply = b""
            while len(reply) < 65536:
                piece = sock.recv(4096)
                if not piece:
                    break
                reply += piece
    except OSError:
        return False
    return f"\t{CHAT_SELECTOR}\t".encode() in reply


def chat_url(port: int = PORT) -> str:
    """The chat page, which asks for nothing until a question is typed."""
    return f"gopher://127.0.0.1:{port}/7{CHAT_SELECTOR}"


def error(message: str) -> str:
    return line("3", message) + "." + CRLF


def text_page(body: str) -> str:
    """A text response: the text, then a lone dot. A line that is just a dot
    has to be doubled or it would end the response early."""
    out = []
    for raw in body.splitlines():
        out.append(".." + CRLF if raw.strip() == "." else raw + CRLF)
    return "".join(out) + "." + CRLF


def join_parts(parts: list[str], max_overlap: int = 40) -> str:
    """The document's text from its parts, at the width a Gopher client reads.
    The joining itself lives in `doc.join_parts`, shared with the search
    window's "read more of this one"."""
    return doc.join_parts(parts, max_overlap=max_overlap, width=WRAP)


class LineWrap:
    """Turns a stream of model pieces into whole lines of at most `width`."""

    def __init__(self, width: int = WRAP):
        self.width = width
        self.buf = ""

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        out = []
        while True:
            newline = self.buf.find("\n")
            if 0 <= newline <= self.width:
                out.append(self.buf[:newline].rstrip())
                self.buf = self.buf[newline + 1:]
            elif len(self.buf) > self.width:
                cut = self.buf.rfind(" ", 0, self.width + 1)
                cut = cut if cut > 0 else self.width
                out.append(self.buf[:cut].rstrip())
                self.buf = self.buf[cut:].lstrip(" ")
            else:
                return out

    def tail(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


class ClientWatch:
    """Notices a client that leaves while the model is still silent, when there
    is nothing to write that would fail, and cancels the reply it was waiting
    for. A client that closes its sending side but keeps reading looks the same
    from here; the Gopher clients in use do not do that."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.left = threading.Event()
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.reply = None
        threading.Thread(target=self._watch, daemon=True).start()

    def attach(self, reply) -> None:
        with self.lock:
            self.reply = reply
            if self.left.is_set():
                self._cancel()

    def stop(self) -> None:
        self.done.set()

    def _cancel(self) -> None:
        if hasattr(self.reply, "cancel"):
            self.reply.cancel()

    def _watch(self) -> None:
        while not self.done.is_set():
            try:
                ready, _, _ = select.select([self.sock], [], [], 0.25)
                if not ready or self.sock.recv(1024, socket.MSG_DONTWAIT):
                    continue
            except BlockingIOError:
                continue
            except (OSError, ValueError):
                pass
            with self.lock:
                self.left.set()
                self._cancel()
            return


class Chat:
    """The conversations, and one answer at a time. `reply(history)` returns an
    iterator of text pieces and raises RuntimeError with a sentence for the
    person when no model can start. The model and its system prompt are the
    caller's, the same ones `ai-2 chat` uses. `store` keeps finished exchanges on
    disk, and `budget` is how many characters of a conversation fit the model.
    `lookup(question)` asks the Knowledge Packs first (Menus.chat_passages):
    a small model answers a question it knows nothing about as surely as one
    it does («Sí, era una forma de esclavitud que se practicaba en América
    del Norte», about the encomienda, 2026-11-22), so what the Knowledge
    Packs hold is shown in its place, and what they do not hold is said.
    When the lookup names a Knowledge Pack of the catalog that is not on the
    computer, the chat says how to get it, above the model's answer.
    `installed()` gives the ids of the Knowledge Packs on the computer now
    (Menus.installed_ids), so a saved conversation stops telling the person
    to install one they have since installed.
    `pack_title(collection)` gives the title of a Knowledge Pack on the
    computer, or None (Menus.pack_title). With it, a question the model is
    about to answer is also offered to the Knowledge Pack an earlier answer
    of the same conversation came from: «What if I go by road bike instead?»
    after a sourced answer about a walking route matched nothing across all
    the Knowledge Packs, and found the cycling route first when put to that
    one alone (the 4 GB reference laptop, 2026-11-29).
    `follows(collection, earlier question, question)` says whether the
    conversation is still on the subject of that earlier answer
    (Menus.follows). After a change of subject nothing is offered: «How do
    I bake sourdough bread?» after an answer from Everyday Reference was
    offered to it and got the entries of Djibouti and Haiti (same day).
    `route(question, history)` answers a question about the way between two
    places from the installed map regions before anything else is asked
    (chatroute.answer): {"text", "route"}, or None when it is not one.
    When the lookup returns {"choose": [{"topic", "title"}, ...]} (see
    SAFETY_PACKS), the titles are shown, each with an item that opens the
    topic, and the model is not asked. One more item asks it all the same
    (`anyway` in answer), which is then the person's own choice. That item
    carries the id of the choice it was shown with, and asks nothing once
    that choice is no longer the last answer: a page still open from an
    earlier question of the conversation must not put a later question to
    the model (found with the app and a second client, 2026-12-18).
    {"unsure": [...]} (see UNSURE) is shown and kept the same way, under a
    text that does not speak of safety."""

    def __init__(self, reply, store=None, budget: int = CHAT_BUDGET, lookup=None, installed=None,
                 pack_title=None, follows=None, route=None):
        self.reply = reply
        self.store = store
        self.budget = budget
        self.lookup = lookup
        self.installed = installed
        self.pack_title = pack_title
        self.follows = follows
        self.route = route
        self.sessions: collections.OrderedDict[str, list[dict]] = collections.OrderedDict()
        self.starts: dict[str, int] = {}   # where the model's part of each conversation begins
        self.lane = threading.Lock()

    def _remember(self, key: str, history: list[dict]) -> list[dict]:
        self.sessions[key] = history
        self.sessions.move_to_end(key)
        while len(self.sessions) > CHAT_SESSIONS:      # out of memory only: the file stays
            forgotten, _ = self.sessions.popitem(last=False)
            self.starts.pop(forgotten, None)
        return history

    def _known(self, wanted: str | None) -> list[dict] | None:
        if wanted in self.sessions:
            return self.sessions[wanted]
        saved = self.store.load(wanted) if self.store and wanted else None
        if saved is None:
            return None
        # Reopened, the model has read none of it: the recent part only, or a
        # long conversation would take many minutes to answer.
        self.starts[wanted] = fit_start(saved, 0, self.budget // 2)
        return self._remember(wanted, saved)

    def _session(self, wanted: str | None) -> tuple[str, list[dict]]:
        history = self._known(wanted)
        if history is not None:
            return wanted, self._remember(wanted, history)
        key = secrets.token_hex(8)
        return key, self._remember(key, [])

    @staticmethod
    def _asked(question: str) -> str:
        return "".join(info(f"> {text}") for text in textwrap.wrap(question, width=WRAP)) + info()

    @staticmethod
    def _suggested(found) -> dict | None:
        """The Knowledge Pack a lookup or a saved message names, as {"id",
        "title"}, or None for anything that is not one. The id goes into a
        command the person is told to type, so only an id `ai-2 knowledge
        install` would take is shown."""
        suggest = found.get("suggest") if isinstance(found, dict) else None
        if not isinstance(suggest, dict):
            return None
        pid, title = suggest.get("id"), suggest.get("title")
        if not isinstance(pid, str) or not doc.valid_collection(pid):
            return None
        title = " ".join(title.split()) if isinstance(title, str) else ""
        return {"id": pid, "title": title or pid}

    @staticmethod
    def _choices(found) -> list[dict]:
        """The topics a lookup or a saved message gives to choose from, as
        [{"topic": "collection/document", "title"}], checked, since each
        names a selector. Empty for anything else."""
        rows = None
        for name in ("choose", UNSURE, "choices"):
            rows = found.get(name) if isinstance(found, dict) else None
            if isinstance(rows, list):
                break
        out = []
        for row in rows if isinstance(rows, list) else []:
            topic, title = (row.get("topic"), row.get("title")) if isinstance(row, dict) else (None, None)
            if not isinstance(topic, str) or not isinstance(title, str):
                continue
            name, _, document = topic.partition("/")
            if not doc.valid_collection(name) or not document or any(c in topic for c in "\t\r\n"):
                continue
            out.append({"topic": topic, "title": " ".join(title.split()) or document})
        return out[:SAFETY_CHOICES]

    @staticmethod
    def _choice_id(m: dict) -> str:
        """The id a saved choice carries, "" when it has none that can go
        into a selector."""
        cid = m.get("id") if isinstance(m, dict) else None
        return cid if isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{8,32}", cid) else ""

    @staticmethod
    def _choice_text(choices: list[dict]) -> str:
        """What a conversation keeps and shows for topics to choose from."""
        return (tr("This looks like a question about safety or health. The answer of the AI model is not "
                   "shown, because a wrong one could do harm. These are the closest topics on this "
                   "computer. Choose one under this message.")
                + "\n\n" + "\n".join(f"[{i}] {c['title']}" for i, c in enumerate(choices, 1)) + "\n")

    @staticmethod
    def _unsure_text(choices: list[dict]) -> str:
        """The same for topics the search is not sure of (UNSURE)."""
        if not choices:                    # none with a name that can go into a selector
            return tr("I'm not sure I found an answer in your Knowledge Packs, and the closest topic cannot be "
                      "opened from here. You can ask the AI model.") + "\n"
        return (tr("I'm not sure I found an answer in your Knowledge Packs. You can open a topic below or ask "
                   "the AI model.")
                + "\n\n" + "\n".join(f"[{i}] {c['title']}" for i, c in enumerate(choices, 1)) + "\n")

    @staticmethod
    def _held(found) -> list[dict] | None:
        """The Knowledge Packs a lookup or a saved choice names for a question
        about safety that nothing on this computer covers, as [{"id",
        "title"}], checked like _suggested since each id goes into a command.
        None when it is no such lookup or choice; the list may be empty."""
        rows = found.get("hold") if isinstance(found, dict) else None
        if not isinstance(rows, list):
            rows = found.get(HELD) if isinstance(found, dict) else None
        if not isinstance(rows, list):
            return None
        out = []
        for row in rows:
            named = Chat._suggested({"suggest": row})
            if named is not None:
                out.append(named)
        return out[:SAFETY_CHOICES]

    @staticmethod
    def _held_text() -> str:
        """What a conversation keeps and shows for such a question."""
        return (tr("This may be a question about health or safety. No matching passage was found on this "
                   "computer, and the AI model has not answered by itself, because a wrong answer could do harm.")
                + "\n\n" + tr("If this is an emergency, get help near you now.") + "\n")

    @staticmethod
    def _asked_anyway(held: bool = False) -> str:
        text = (tr("You asked the AI model anyway. What follows comes from the memory of the AI model, has no "
                   "source and may be wrong.") if held else
                tr("You asked the AI model after none of the topics fitted. What follows comes from the "
                   "memory of the AI model, has no source and may be wrong."))
        return "".join(info(row) for row in textwrap.wrap(text, width=WRAP)) + info()

    def packs_page(self, wanted: str | None, cid: str, port: int) -> str:
        """The Knowledge Packs of the catalog that may be relevant to a held
        question and how to get them, as a menu page. `cid` is the id the item
        was shown with: only the last turn of the conversation, and only with
        that id, gives the page, so an item left on screen never lists the
        Knowledge Packs of a later question. Anything else gives the conversation."""
        known = self._known(wanted) or []
        last = known[-1] if known else {}
        named = (self._held(last) if last.get("from") == FROM_CHOICE and cid
                 and self._choice_id(last) == cid else None)
        if named is None:
            return self.page(wanted, port)
        have = self._have()
        named = [n for n in named if n["id"] not in have]

        def wrapped(text: str) -> str:
            rows = textwrap.wrap(text.replace(" > ", "\xa0>\xa0"), width=WRAP, break_on_hyphens=False)
            return "".join(info(row.replace("\xa0>\xa0", " > ")) for row in rows)

        if not named:
            out = (wrapped(tr("To see every Knowledge Pack there is, open Applications > AI-2 > Knowledge Packs."))
                   + wrapped(tr("It needs an internet connection.")) + info())
        else:
            out = wrapped(tr("These Knowledge Packs may be relevant to your question. They are not on this "
                             "computer, and getting one needs an internet connection. Open Applications > "
                             "AI-2 > Knowledge Packs, or type its line in a terminal:")) + info()
            for n in named:
                out += info(n["title"]) + info("    ai-2 knowledge install " + n["id"]) + info()
        # The chat's own kind of item, like "Ask the next question": the AI-2
        # Gopher app then opens the conversation as the chat, with the box
        # to type in. As an ordinary menu item it opened it as a plain menu,
        # and the next question needed one more click (review of 2026-12-19).
        return (out + line("7", tr("Back to the conversation"), f"{CHAT_SELECTOR}/{wanted}", "127.0.0.1", port)
                + "." + CRLF)

    @staticmethod
    def _from_memory(suggest: dict | None = None, prompt: bool = True) -> str:
        """The lines above an answer the model gave from its memory. With
        `suggest`, a Knowledge Pack of the catalog that may cover the question
        ({"id", "title"}), they say how to get it, the command on a line of
        its own. `prompt` off leaves that part out, for a Knowledge Pack that
        has been installed since, because where the answer came from has not
        changed."""
        def wrapped(text: str) -> str:
            # A menu path is not broken at its ">", because a line that began
            # with one would look like the lines of the person's own question.
            rows = textwrap.wrap(text.replace(" > ", "\xa0>\xa0"), width=WRAP, break_on_hyphens=False)
            return "".join(info(row.replace("\xa0>\xa0", " > ")) for row in rows)

        if suggest is None:
            return "".join(info(text) for text in textwrap.wrap(
                tr("No Knowledge Pack on this computer covers this. What follows comes from the memory "
                   "of the AI model, has no source and may be wrong."), width=WRAP)) + info()
        none_found = tr("I couldn't find a matching passage in your installed Knowledge Packs.")
        memory = tr("What follows comes from the memory of the AI model, has no source and may be wrong.")
        if not prompt:
            return wrapped(none_found + " " + memory) + info()
        return (wrapped(none_found) + info()
                + wrapped(tr('The Knowledge Pack "{title}" may cover it. It is not installed on this computer. '
                             "To get it, open Applications > AI-2 > Knowledge Packs, or type this in a "
                             "terminal:").format(title=suggest["title"]))
                + info("    ai-2 knowledge install " + suggest["id"])
                + wrapped(tr("It needs an internet connection.")) + info()
                + wrapped(memory) + info())

    def _offer(self, history: list[dict], question: str) -> dict | None:
        """The Knowledge Pack the latest sourced answer of this conversation
        came from, as {"collection", "title"}, when it is still on the
        computer and `question` is still on the subject of the question that
        answer was shown for (`follows`, see Menus.follows; with none given
        the subject is not looked at). An offer and no more: a search of one
        Knowledge Pack always returns its closest passage, and the check of
        the subject lets some questions on another subject through."""
        if self.pack_title is None:
            return None
        for at in range(len(history) - 1, 0, -1):
            m = history[at]
            if m.get("from") != FROM_KNOWLEDGE:
                continue
            name = str((m.get("topics") or [""])[0]).partition("/")[0]
            earlier = history[at - 1]
            if not doc.valid_collection(name) or earlier.get("role") != "user":
                return None
            try:
                title = self.pack_title(name)
                if not title:
                    return None
                if self.follows is not None and not self.follows(name, str(earlier.get("content") or ""), question):
                    return None
            except Exception:              # an answer must not fail over an offer
                return None
            return {"collection": name, "title": " ".join(str(title).split()),
                    "earlier": " ".join(str(earlier.get("content") or "").split())}
        return None

    @staticmethod
    def _offered(m: dict) -> dict | None:
        """The offer a saved message carries, checked, since it names a selector.
        "earlier" is the question the sourced answer was shown for; a
        conversation saved before it was kept has none, and reads as ""."""
        offer = m.get("offer")
        if not isinstance(offer, dict):
            return None
        name, title = offer.get("collection"), offer.get("title")
        if not isinstance(name, str) or not doc.valid_collection(name) or not isinstance(title, str) or not title:
            return None
        earlier = offer.get("earlier")
        return {"collection": name, "title": title, "earlier": earlier if isinstance(earlier, str) else ""}

    @staticmethod
    def _offer_lines(offer: dict) -> str:
        return "".join(info(text) for text in textwrap.wrap(
            tr('An earlier answer in this conversation came from the Knowledge Pack "{title}". '
               "The last item under this answer puts this question to that Knowledge Pack alone.").format(
                   title=offer["title"]), width=WRAP)) + info()

    def asked_again(self, key: str) -> tuple[str, str, str] | None:
        """(collection, question, earlier question) for the item that puts the
        last question of a conversation to the Knowledge Pack its last answer
        offered. The earlier question is the one that Knowledge Pack answered:
        a follow-up such as "And its population?" does not say what it is
        about, so the two are searched for together."""
        history = self._known(key) or []
        if len(history) < 2 or history[-1].get("role") != "assistant" or history[-2].get("role") != "user":
            return None
        offer = self._offered(history[-1])
        return (offer["collection"], history[-2]["content"], offer["earlier"]) if offer else None

    def _have(self) -> set:
        """The ids of the Knowledge Packs on the computer now. Not knowing is
        the same as none, so a pointer to a Knowledge Pack is then still shown."""
        if self.installed is None:
            return set()
        try:
            return set(self.installed())
        except Exception:                  # a page of the conversation must not fail over this
            return set()

    @staticmethod
    def _for_model(history: list[dict]) -> list[dict]:
        """What the model reads: its own exchanges. A passage shown from a
        Knowledge Pack is several hundred words the slow computers would take
        minutes to read again with every later question."""
        out: list[dict] = []
        for m in history:
            if m.get("from") in (FROM_KNOWLEDGE, FROM_ROUTE, FROM_CHOICE):
                if out and out[-1]["role"] == "user":
                    out.pop()
                continue
            out.append({"role": m["role"], "content": m["content"]})
        return out

    def _routed(self, question: str, history: list[dict]):
        if self.route is None:
            return None
        try:
            return self.route(question, history)
        except Exception:                  # nor may a route
            return None

    def _look_up(self, question: str):
        if self.lookup is None:
            return None
        try:
            return self.lookup(question)
        except Exception:                  # the search must never cost the person their answer
            return None

    def _shown(self, history: list[dict], offer: bool = False) -> str:
        """`offer` shows what the last answer offered: its item is on the
        page only while that answer is the last one."""
        out = []
        have = None                        # asked for once, and only when a message names a Knowledge Pack
        for m in history[-2 * CHAT_SHOWN:]:
            if m["role"] == "user":
                out.append(self._asked(m["content"]))
            else:
                if m.get("from") == FROM_MEMORY and m.get(ANYWAY):
                    out.append(self._asked_anyway(bool(m.get(HELD))))
                elif m.get("from") == FROM_MEMORY:
                    suggest = self._suggested(m)
                    if suggest is not None and have is None:
                        have = self._have()
                    # Installed since, the way to get it goes, the answer and
                    # the line that says it came from the model's memory stay.
                    out.append(self._from_memory(suggest, prompt=suggest is None or suggest["id"] not in have))
                if offer and m is history[-1] and self._offered(m):
                    out.append(self._offer_lines(self._offered(m)))
                wrap = LineWrap()
                out.extend(info(text) for text in wrap.feed(m["content"]) + wrap.tail())
                out.append(info())
        return "".join(out)

    def page(self, wanted: str | None, port: int) -> str:
        """The conversation so far, with nothing asked of the model: what a
        client shows before a question, and it may be the first thing it asks."""
        history = self._known(wanted)
        key = wanted if history else None
        if not history:
            return (info(tr("Type your question. Nothing you write leaves this computer.")) + info()
                    + self._items(None, port) + "." + CRLF)
        return self._shown(history, offer=True) + self._items(key, port) + "." + CRLF

    def _items(self, key: str | None, port: int) -> str:
        if key is None:
            out = line("7", tr("Chat with the AI"), CHAT_SELECTOR, "127.0.0.1", port)
        else:
            out = (line("7", tr("Ask the next question"), f"{CHAT_SELECTOR}/{key}", "127.0.0.1", port)
                   + line("7", tr("Start a new conversation"), CHAT_SELECTOR, "127.0.0.1", port))
        # After passages from a Knowledge Pack, the way to the whole of each
        # topic. Menu items, because the chat page of the AI-2 Gopher app shows
        # every other line of a conversation as plain text: a link inside the
        # answer could not be clicked (RMM-PC, 2026-11-22).
        last = (self.sessions.get(key) or [{}])[-1] if key else {}
        for i, topic in enumerate(last.get("topics") or [], 1):
            out += line("1", f"{tr('Read the complete topic')} [{i}]", f"{TOPIC_SELECTOR}/{topic}", "127.0.0.1", port)
        # After topics to choose from: each one, then the way to the model,
        # which is asked only when the person says so.
        choices = self._choices(last) if last.get("from") == FROM_CHOICE else []
        for i, choice in enumerate(choices, 1):
            out += line("1", f"[{i}] {choice['title']}", f"{TOPIC_SELECTOR}/{choice['topic']}", "127.0.0.1", port)
        held = self._held(last) if last.get("from") == FROM_CHOICE else None
        if choices or held is not None or (last.get("from") == FROM_CHOICE and last.get(UNSURE)):
            if not self._choice_id(last):  # saved without one: it gets its own now
                last["id"] = secrets.token_hex(8)
                if self.store and key in self.store.keys():
                    self.store.save(key, self.sessions[key])
            if not choices and held is not None:
                out += line("1", tr("Find Knowledge Packs for this"), f"{CHAT_SELECTOR}/{key}/{PACKS}/{last['id']}",
                            "127.0.0.1", port)
            out += line("1", tr("None of these topics, ask the AI model") if choices else tr("Ask the AI model anyway"),
                        f"{CHAT_SELECTOR}/{key}/{ANYWAY}/{last['id']}", "127.0.0.1", port)
        out += line("1", tr("Search Knowledge Packs"), KNOWLEDGE_SELECTOR, "127.0.0.1", port)
        out += line("1", tr("Ask this collection"), "/collections", "127.0.0.1", port)
        if self.store and self.store.keys():
            out += line("1", tr("Earlier conversations"), CHATS_SELECTOR, "127.0.0.1", port)
        if self.store and key and key in self.store.keys():
            out += line("1", tr("Delete this conversation"), f"{CHATS_SELECTOR}/forget/{key}", "127.0.0.1", port)
        offer = self._offered(last)
        if offer:                          # last, where the line above the answer says it is
            out += line("1", tr('Ask "{title}" this question').format(title=offer["title"]),
                        f"{ASKED_SELECTOR}/{key}", "127.0.0.1", port)
        return out

    def conversations(self, port: int, note: str = "") -> str:
        """The saved conversations, as an ordinary menu."""
        out = [info(note), info()] if note else []
        saved = self.store.listing() if self.store else []
        if saved:
            out += [info(tr("Earlier conversations")), info()]
        else:
            out += [info(tr("No saved conversations.")), info()]
        for c in saved:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(c["updated"]))
            first = " ".join(c["first"].split())
            first = first if len(first) <= 60 else first[:59] + "…"
            out.append(line("7", f"{when}  {first}", f"{CHAT_SELECTOR}/{c['key']}", "127.0.0.1", port))
        out.append(info())
        out.append(line("7", tr("Start a new conversation"), CHAT_SELECTOR, "127.0.0.1", port))
        if saved:
            out.append(line("1", tr("Delete all conversations"), f"{CHATS_SELECTOR}/forget/all", "127.0.0.1", port))
        return "".join(out) + "." + CRLF

    def forget(self, which: str, sure: bool, port: int) -> str:
        """Asks first: an address must not delete anything by being opened once."""
        everything = which == "all"
        if not self.store or (not everything and which not in self.store.keys()):
            return self.conversations(port)
        if not sure:
            question = tr("Delete all conversations?") if everything else tr("Delete this conversation?")
            return (info(question) + info()
                    + line("1", tr("Yes, delete"), f"{CHATS_SELECTOR}/forget/{which}/yes", "127.0.0.1", port)
                    + line("1", tr("No, keep them") if everything else tr("No, keep it"), CHATS_SELECTOR, "127.0.0.1", port) + "." + CRLF)
        if not self.lane.acquire(timeout=BUSY_WAIT):
            return error(tr("The AI is still answering another question, try again in a moment"))
        try:
            for key in self.store.keys() if everything else [which]:
                self.store.delete(key)
                self.sessions.pop(key, None)
                self.starts.pop(key, None)
        finally:
            self.lane.release()
        return self.conversations(port, tr("Deleted."))

    def answer(self, wanted: str | None, question: str, write, port: int,
               watch: ClientWatch | None = None, anyway: str | None = None) -> None:
        """Write the whole Gopher reply through `write`, a line at a time. An
        OSError from it means the client left, and ends the answer, and so does
        `watch` noticing the same while the model says nothing. An OSError from
        the model is not the client's doing: the client is told.
        `anyway` is the id of a choice of topics: the question that choice
        was shown for is put to the model, only while it is the last answer
        of the conversation `wanted`. That exchange is replaced by the
        model's answer, and comes back, id and all, if the model gives none.
        Any other id, or none, shows the conversation and asks nothing."""
        wrote_to_nobody = []

        def out(text: str) -> None:
            try:
                write(text)
            except OSError:
                wrote_to_nobody.append(True)
                raise

        question = question.strip()
        if not question and anyway is None:
            out(self.page(wanted, port))
            return
        if not self.lane.acquire(timeout=BUSY_WAIT):
            out(error(tr("The AI is still answering another question, try again in a moment")))
            return
        undo: list[dict] = []              # the exchange `anyway` replaces, until the model has answered
        history: list[dict] = []
        try:
            if anyway is not None:
                known = self._known(wanted) or []
                if (len(known) < 2 or known[-1].get("from") != FROM_CHOICE or known[-2].get("role") != "user"
                        or not anyway or self._choice_id(known[-1]) != anyway
                        or not str(known[-2].get("content") or "").strip()):
                    out(self.page(wanted, port))
                    return
                key, history = wanted, self._remember(wanted, known)
                undo = history[-2:]
                question = str(undo[0]["content"]).strip()
                del history[-2:]
            else:
                key, history = self._session(wanted)
            # the conversation first, in one piece: a client draws each write it gets
            out(self._shown(history) + self._asked(question))
            # before the model is asked: it says nothing until it has read everything
            out(line("i", tr("Processing ..."), CHAT_STATUS))
            out(line("i", "", CHAT_STATUS))
            routed = None if anyway is not None else self._routed(question, history)
            if routed:
                wrap = LineWrap()
                out("".join(info(text) for text in wrap.feed(routed["text"] + "\n") + wrap.tail()))
                history.append({"role": "user", "content": question})
                history.append({"role": "assistant", "content": routed["text"], "from": FROM_ROUTE,
                                "route": routed.get("route")})
                if self.store:
                    self.store.save(key, history)
                out(info())
                out(self._items(key, port) + "." + CRLF)
                return
            found = None if anyway is not None else self._look_up(question)
            unsure = isinstance(found, dict) and UNSURE in found
            choices = self._choices(found) if isinstance(found, dict) and ("choose" in found or unsure) else []
            held = self._held(found) if isinstance(found, dict) and "hold" in found else None
            # The lookup decided that the person chooses. A topic whose name
            # cannot go into a selector is left out (_choices), and when none
            # is left the model is still asked only on a click: 2026-12-20, a
            # document named with a tab in an installed Knowledge Pack sent
            # the question to the model.
            if isinstance(found, dict) and "choose" in found and not choices and held is None:
                held = []
            if unsure or choices or held is not None:
                text = (self._unsure_text(choices) if unsure else self._choice_text(choices) if choices
                        else self._held_text())
                wrap = LineWrap()
                out("".join(info(row) for row in wrap.feed(text) + wrap.tail()))
                history.append({"role": "user", "content": question})
                history.append({"role": "assistant", "content": text, "from": FROM_CHOICE, "choices": choices,
                                **({HELD: held} if not choices and held is not None else {}),
                                **({UNSURE: True} if unsure else {}),
                                "id": secrets.token_hex(8)})
                if self.store:
                    self.store.save(key, history)
                out(info())
                out(self._items(key, port) + "." + CRLF)
                return
            if found and isinstance(found, tuple):
                shown, text, topics = found
                out(shown)
                history.append({"role": "user", "content": question})
                history.append({"role": "assistant", "content": text, "from": FROM_KNOWLEDGE, "topics": topics})
                if self.store:
                    self.store.save(key, history)
                out(info())
                out(self._items(key, port) + "." + CRLF)
                return
            # A Knowledge Pack of the catalog that may cover it, named before
            # the model is asked, so on a slow computer the person reads how to
            # get it while the model reads the question.
            suggest = self._suggested(found)
            unsourced = found is False or suggest is not None     # asked, and the Knowledge Packs hold nothing on it
            if anyway is not None:
                out(self._asked_anyway(not self._choices(undo[1])))
                unsourced = True
            elif unsourced:
                out(self._from_memory(suggest))
            offer = self._offer(history, question)
            if offer:
                out(self._offer_lines(offer))
            history.append({"role": "user", "content": question})
            self.starts[key] = fit_start(history, self.starts.get(key, 0), self.budget)
            parts: list[str] = []
            wrap = LineWrap()
            pieces = None
            broke = False
            told = False
            while True:
                try:
                    pieces = self.reply(self._for_model(history[self.starts[key]:]))
                    if watch is not None:
                        watch.attach(pieces)
                    for piece in pieces:
                        parts.append(piece)
                        for text in wrap.feed(piece):
                            out(info(text))
                    for text in wrap.tail():
                        out(info(text))
                except ContextFull:
                    pieces = None
                    if self.starts[key] < len(history) - 1:     # all but this question, once
                        self.starts[key] = len(history) - 1
                        continue
                    told = True
                    out(info(tr("This is too long for this model. Try a shorter question.")))
                except RuntimeError as exc:
                    for text in textwrap.wrap(str(exc), width=WRAP):
                        out(info(text))
                except OSError:
                    if wrote_to_nobody or (watch is not None and watch.left.is_set()):
                        history.pop()          # the client left: nobody is waiting for this one
                        raise
                    broke = True
                finally:
                    if hasattr(pieces, "close"):
                        pieces.close()         # a client that left stops the model too
                break
            if broke:
                history.pop()              # half an answer must not poison the conversation
                for text in wrap.tail():
                    out(info(text))
                out(info())
                out(info(tr("The AI stopped before it finished. Try asking again.")))
            elif "".join(parts).strip():
                history.append({"role": "assistant", "content": "".join(parts),
                                **({"from": FROM_MEMORY} if unsourced else {}),
                                **({ANYWAY: True} if anyway is not None else {}),
                                **({HELD: True} if anyway is not None and not self._choices(undo[1]) else {}),
                                **({"suggest": suggest} if suggest else {}),
                                **({"offer": offer} if offer else {})})
                undo = []
                if self.store:
                    self.store.save(key, history)
            else:
                history.pop()              # no answer must not poison the conversation
                if pieces is not None and not told:
                    out(info(tr("The AI gave no answer to this. Try asking in other words.")))
            if undo:                       # no answer of the model: the topics are back
                history.extend(undo)
                undo = []
            out(info())
            out(self._items(key if history else None, port) + "." + CRLF)
        finally:
            if undo:                       # the client left, or the model failed, before an answer
                history.extend(undo)
            self.lane.release()


class Library:
    """The collections this server offers, read fresh for every request so a
    pack installed while it runs shows up without a restart."""

    def __init__(self, everything: bool = False):
        self.everything = everything

    def collections(self) -> list[tuple[str, dict | None]]:
        from . import pack
        out = []
        for name in doc.list_collections():
            manifest = pack.manifest_of(name)
            if manifest is not None or self.everything:
                out.append((name, manifest))
        return out

    def knowledge_packs(self) -> list[tuple[str, dict]]:
        """Only what has a Knowledge Pack manifest, imported ones included. A
        person's own collection is not one, even under --all."""
        return [(name, manifest) for name, manifest in self.collections() if manifest is not None]

    def title(self, name: str, manifest: dict | None) -> str:
        return str((manifest or {}).get("title") or name)

    def store(self, name: str):
        from . import pack
        if not doc.valid_collection(name) or name not in doc.list_collections():
            return None
        if not self.everything and pack.manifest_of(name) is None:
            return None
        return doc.open_store(doc.read_index_path(name))


class Menus:
    """Builds every response. Kept apart from the socket handling so the
    tests can ask for a menu without opening a port."""

    def __init__(self, library: Library, embed_query, host: str, port: int, chat: Chat | None = None,
                 resident=None, collection_view: bool = False):
        self.collection_view = collection_view
        self.lib = library
        self.embed_query = embed_query
        self.host = host
        self.port = port
        self.chat = chat
        self.resident = resident           # which embedding model is loaded now, if the caller knows

    def _link_host(self, local: bool) -> str:
        """The host in a menu's links. This computer gets its own address even
        when the server advertises a name to the network: the app treats any
        other host as remote, with a short time limit and nothing kept for Back."""
        return self.host if not local or self.host in LOCAL_NAMES else "127.0.0.1"

    def root(self, local: bool = False) -> str:
        from . import __version__
        out = [info(tr("AI-2 {version} knowledge, over Gopher").format(version=__version__)), info()]
        if self.chat is not None and local:
            out.append(line("7", tr("Chat with the AI"), CHAT_SELECTOR, "127.0.0.1", self.port))
            out.append(info())
        collections = self.lib.collections()
        if not collections:
            out.append(info(tr("Nothing is installed here yet.")))
            out.append(info(tr("On the AI-2 machine:  ai-2 knowledge install ai2-help")))
            return "".join(out) + "." + CRLF
        host = self._link_host(local)
        if local and self.lib.knowledge_packs():
            out.append(line("1", tr("Search Knowledge Packs"), KNOWLEDGE_SELECTOR, host, self.port))
            out.append(info())
        for name, manifest in collections:
            title = self.lib.title(name, manifest)
            out.append(line("7", tr("Ask {title}").format(title=title), f"/search/{name}", host, self.port))
            out.append(line("1", tr("What is in {title}").format(title=title), f"/list/{name}", host, self.port))
            if manifest:
                out.append(info(f"   {manifest.get('version', '')}, {manifest.get('license', '')}"))
            out.append(info())
        out.append(info(tr("Type a question into a search item. The answer is the text itself,")))
        out.append(info(tr("from the document that holds it, with its source named.")))
        return "".join(out) + "." + CRLF

    def knowledge(self, local: bool = False) -> str:
        """The Knowledge Packs on this computer, read afresh, as an ordinary menu."""
        from . import pack
        host = self._link_host(local)
        out = [info(tr("Knowledge Packs")), info()]
        packs = self.lib.knowledge_packs()
        if not packs:
            out.append(info(tr("No Knowledge Packs are installed yet.")))
            out.append(info(tr("On the AI-2 machine:  ai-2 knowledge install ai2-help")))
            out.append(info(tr("More Knowledge Packs: {url}").format(url=pack.CATALOG_URL)))
            return "".join(out) + "." + CRLF
        out += [info(text) for text in textwrap.wrap(tr(
            "Search the installed Knowledge Packs. Results are passages from their documents, "
            "with the source named."), width=WRAP)]
        out.append(info(tr("Each search stands alone and does not use your conversation.")))
        out.append(info())
        out.append(line("7", tr("Search all installed Knowledge Packs"), KNOWLEDGE_SEARCH, host, self.port))
        out.append(info())
        for name, manifest in packs:
            title = self.lib.title(name, manifest)
            languages = manifest.get("languages")
            known = ", ".join(str(lang) for lang in languages) if isinstance(languages, list) else ""
            out.append(info(f"{title} ({known})" if known else title))
            out.append(line("7", tr("Search {title}").format(title=title), f"/search/{name}", host, self.port))
            out.append(line("1", tr("Browse the topics of {title}").format(title=title), f"/list/{name}", host, self.port))
            out.append(info())
        out.append(info(tr("More Knowledge Packs: {url}").format(url=pack.CATALOG_URL)))
        return "".join(out) + "." + CRLF

    def collections_menu(self) -> str:
        out = [info(tr("Choose a collection to search.")), info()]
        collections = self.lib.collections()
        for name, manifest in collections:
            out.append(line("7", self.lib.title(name, manifest), f"/search/@{name}", "127.0.0.1", self.port))
        if not collections:
            out.append(info(tr("Add a collection with: ai-2 doc index --in NAME FILE")))
        return "".join(out) + "." + CRLF

    def listing(self, name: str, local: bool = False) -> str:
        conn = self.lib.store(name)
        if conn is None:
            return error(f"No knowledge called {name!r} here")
        manifest = dict(self.lib.collections()).get(name)
        out = [info(self.lib.title(name, manifest)), info()]
        for d in doc.list_documents(conn):
            out.append(line("0", f"{d['name']}  ({d['words']} words)", f"/doc/{name}/{d['name']}",
                            self._link_host(local), self.port))
        out.append(info())
        out.append(line("7", tr("Ask this one a question"), f"/search/{name}", self._link_host(local), self.port))
        return "".join(out) + "." + CRLF

    def document(self, name: str, doc_name: str) -> str:
        from . import pack
        conn = self.lib.store(name)
        if conn is None:
            return error(f"No knowledge called {name!r} here")
        with closing(conn):
            rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                                "WHERE docs.name = ? ORDER BY chunks.ord", (doc_name,)).fetchall()
        if not rows:
            return error(f"No document called {doc_name!r} in {name}")
        manifest = pack.manifest_of(name)
        header = [doc_name, "=" * len(doc_name), ""]
        return text_page("\n".join(header) + join_parts([r[0] for r in rows])
                         + "\n" + "\n".join(self.provenance(name, manifest, doc_name)))

    def topic(self, name: str, doc_name: str) -> str:
        """The whole of a document as a menu page of text lines, with where it
        came from: what the chat's "Read the complete topic" opens."""
        conn = self.lib.store(name)
        if conn is None:
            return error(f"No knowledge called {name!r} here")
        rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                            "WHERE docs.name = ? ORDER BY chunks.ord", (doc_name,)).fetchall()
        if not rows:
            return error(f"No document called {doc_name!r} in {name}")
        manifest = dict(self.lib.collections()).get(name)
        body = join_parts([r[0] for r in rows]).split("\n") + self.provenance(name, manifest, doc_name)
        return "".join(info(text) for text in body) + "." + CRLF

    def provenance(self, name: str, manifest: dict | None, doc_name: str | None = None) -> list[str]:
        """Where this text came from, the way `ai-2 doc search` and `doc ask`
        put it: the document's own source URL when the manifest has one, then
        the pack with its licence, then the attribution the licence asks for."""
        from . import pack
        if not manifest:
            return [""]
        out = [""]
        url = pack.source_url(manifest, doc_name) if doc_name else None
        if url:
            out += textwrap.wrap(tr("Source: {url}").format(url=url), width=WRAP)
        out += textwrap.wrap(tr("From the Knowledge Pack {title} ({license}), version {version}.").format(
            title=self.lib.title(name, manifest),
            license=manifest.get("license", tr("license not stated")),
            version=manifest.get("version", "")), width=WRAP)
        if manifest.get("attribution"):
            out += textwrap.wrap(str(manifest["attribution"]), width=WRAP)
        return out

    def _results(self, query: str, hits: list[dict], stores: dict, again: str, local: bool,
                 titled: bool, omitted: list[str] | None = None) -> str:
        """A page of passages. The order is the search's; the source of each
        result is its own, and the terms of each Knowledge Pack appear once."""
        host = self._link_host(local)
        from . import pack
        manifests = {name: pack.manifest_of(name) for name in dict.fromkeys(hit["collection"] for hit in hits)}
        out = [info(tr("Closest passages")), info(query), info()]
        out += [info(text) for text in textwrap.wrap(
            tr("These are the passages closest to your question. A passage may not answer it."), width=WRAP)]
        if omitted:
            out += [info(text) for text in textwrap.wrap(
                tr("Not searched this time: {names}").format(names=", ".join(omitted)), width=WRAP)]
        out.append(info())
        if not hits:
            out += [info(tr("No passages were returned.")), info()]
        # Ask this collection shows a topic's short answer, as the chat does.
        # Its search returns every close part, not one per topic, so two
        # parts of one short answer would show it twice; it is shown once.
        answered, i = set(), 0
        for hit in hits:
            topic = (hit["collection"], hit["doc"])
            short = self.collection_view and self._in_short_answer(stores, hit)
            if short and topic in answered:
                continue
            if short:
                answered.add(topic)
            i += 1
            out += self._passage(i, hit, stores, manifests, host, titled, short=self.collection_view)[0]
        for name in dict.fromkeys(hit["collection"] for hit in hits):
            out += [info(text) for text in self.provenance(name, manifests.get(name))]
        out.append(info())
        out.append(line("7", tr("Search again"), again, host, self.port))
        if self.collection_view:
            out.append(line("1", tr("Ask this collection"), "/collections", host, self.port))
        else:
            out.append(line("1", tr("Knowledge Packs"), KNOWLEDGE_SELECTOR, host, self.port))
        return "".join(out) + "." + CRLF

    @staticmethod
    def _in_short_answer(stores: dict, hit: dict) -> dict | None:
        """The topic's short answer when the hit lies at or before its end."""
        answer = doc.short_answer(stores[hit["collection"]], hit["doc"])
        return answer if answer is not None and hit["ord"] <= answer["last"] else None

    def _passage(self, i: int, hit: dict, stores: dict, manifests: dict, host: str,
                 titled: bool, linked: bool = True, short: bool = False) -> tuple[list[str], str]:
        """One result as menu lines, and as the plain text a saved conversation
        keeps. `linked` adds the link to the whole topic under it. `short`
        shows the topic's short answer (doc.short_answer) in place of the part,
        when the topic has one and the part lies at or before its end. The
        question then matched the top of the topic (the title, the search
        terms, anything else before the short answer) or the short answer
        itself. A part further down is one fact, and stays the passage."""
        from . import pack
        name = hit["collection"]
        manifest = manifests.get(name)
        answer = self._in_short_answer(stores, hit) if short else None
        cited = doc.cite(dict(hit, section=answer["heading"])) if answer else doc.cite(hit)
        label = f"{self.lib.title(name, manifest)}: {cited}" if titled else cited
        out = [info(text) for text in textwrap.wrap(f"[{i}] {label}", width=WRAP)]
        if answer:
            # whole paragraphs as the topic has them, so no sentence to finish
            for n, paragraph in enumerate(answer["text"].split(doc.PARAGRAPH)):
                if n:
                    out.append(info())
                out += [info(f"    {wrapped}") for wrapped in textwrap.wrap(paragraph, width=WRAP)]
            plain = [f"[{i}] {label}", " ".join(answer["text"].split())]
        else:
            passage = doc.finish_sentence(stores[name], hit)
            out += [info(f"    {wrapped}") for wrapped in textwrap.wrap(passage, width=WRAP)]
            plain = [f"[{i}] {label}", " ".join(passage.split())]
        url = pack.source_url(manifest, hit["doc"])
        if url:
            out.append(info("    " + tr("source: {url}").format(url=url)))
            plain.append(tr("source: {url}").format(url=url))
        if linked:
            selector_name = "@" + name if self.collection_view else name
            out.append(line("0", "    " + tr("Read the complete topic"),
                            f"/doc/{selector_name}/{hit['doc']}", host, self.port))
        out.append(info())
        return out, "\n".join(plain) + "\n"

    def _closest(self, query: str, titles: dict,
                 stores: dict) -> tuple[list[list[dict]], list[str], str, dict[str, tuple]] | None:
        """The closest topics of each group of Knowledge Packs (one group per
        embedding model), the titles of the ones that could not be searched,
        why, and what was asked. That last one holds, for every search model a
        question vector was computed with, (the vector, the sum of the scores
        of the parts read, how many parts). None when no Knowledge Pack here has anything in it."""
        models = {name: doc.store_model(conn) for name, conn in stores.items()}
        usable = {name: model for name, model in models.items() if model and doc.list_documents(stores[name])}
        if not usable:
            return None
        groups = doc.group_by_model(usable)
        # The model already loaded goes first, which saves loading it again.
        # What is shown does not depend on it: see per_group below.
        loaded = self.resident() if self.resident else None
        found, reason, asked = {}, "", {}
        for model_id in sorted(groups, key=lambda model: model != loaded):
            try:
                vector = self.embed_query(model_id, query)
            except Exception as exc:               # the embedding server, not the client
                reason = str(exc)
                continue
            tally = [0.0, 0]
            found[model_id] = doc.closest_documents({name: stores[name] for name in groups[model_id]},
                                                    vector, top=KNOWLEDGE_HITS, tally=tally)
            asked[model_id] = (vector, tally[0], tally[1])
        per_group = [found[model_id] for model_id in groups if model_id in found]
        omitted = [titles[name] for model_id in groups if model_id not in found for name in groups[model_id]]
        return per_group, omitted, reason, asked

    def pack_title(self, name: str) -> str | None:
        """The title of a Knowledge Pack on this computer, by the name of its
        collection, or None when there is none by that name now."""
        for known, manifest in self.lib.knowledge_packs():
            if known == name:
                return self.lib.title(known, manifest)
        return None

    def follows(self, name: str, earlier: str, question: str) -> bool:
        """Whether `question` is still on the subject `earlier` was answered
        on from the Knowledge Pack `name`: the two put together stand in that
        Knowledge Pack at OFFER_KEEPS of what `earlier` stands at alone, or
        higher. Both are weighed against every Knowledge Pack of the same
        search model, as the chat weighs a question. False when it cannot be
        said (the Knowledge Pack is gone, or too few parts for a standing)."""
        packs = self.lib.knowledge_packs()
        if name not in dict(packs):
            return False
        stores = {known: doc.open_store(doc.read_index_path(known)) for known, _ in packs}
        try:
            model_id = doc.store_model(stores[name])
            if not model_id:
                return False
            group = {known: conn for known, conn in stores.items() if doc.store_model(conn) == model_id}

            def standing(text: str) -> float | None:
                hits = doc.search_collections(group, self.embed_query(model_id, text), top=1_000_000)
                return next((hit.get("standing") for hit in hits if hit["collection"] == name), None)

            alone = standing(earlier)
            if alone is None or alone <= 0.0:
                return False
            together = standing(earlier + " " + question)
            return together is not None and together >= OFFER_KEEPS * alone
        finally:
            for conn in stores.values():
                conn.close()

    def installed_ids(self) -> set[str]:
        """The ids of the Knowledge Packs on this computer, read afresh. The
        id in the manifest, not the name of the collection, since a Knowledge Pack
        installed under another name is still that Knowledge Pack."""
        return self._ids(self.lib.knowledge_packs())

    @staticmethod
    def _ids(packs: list[tuple[str, dict]]) -> set[str]:
        return {str(manifest.get("id") or name) for name, manifest in packs}

    def _suggest(self, asked: dict, installed: set[str]) -> dict | None:
        """The Knowledge Pack of the catalog to name for a question no
        installed one matched, as {"id", "title"}: one that is not on this
        computer and whose best part would stand at RECOMMEND_MATCH or higher
        beside the installed ones, by the rounding margin packsig.recommend
        adds for what a signature loses, so the chat would show a passage
        from it once it is installed. Only search models that
        already gave a question vector count, nothing is computed for this.
        `installed` holds the ids of the Knowledge Packs the search has just
        read, so their manifests are not read a second time for every
        question.
        Never from Ask this collection, which searches the one collection the
        person chose. Any fault means no Knowledge Pack is named, since this must
        never cost the person the line that says the answer has no source."""
        if self.collection_view:
            return None
        try:
            from . import pack, packsig
            entry = packsig.recommend(pack.load_catalog(), installed, asked, RECOMMEND_MATCH)
            if entry is None:
                return None
            pid = entry["id"]
            if not isinstance(pid, str) or not doc.valid_collection(pid):
                return None
            return {"id": pid, "title": " ".join(str(entry.get("title") or "").split()) or pid}
        except Exception:
            return None

    def chat_passages(self, question: str):
        """For the chat, before the model is asked: (menu lines, plain text,
        topics as "collection/document") of the passages that plainly match
        the question; False when the Knowledge
        Packs were all searched and none does; {"suggest": {"id", "title"}}
        when none does and a Knowledge Pack of the catalog that is not on
        this computer would (see _suggest); None when that cannot be said
        (nothing installed, a search model that did not start, or too few
        parts for a standing); {"choose": [{"topic", "title"}, ...]} when a
        topic of a Knowledge Pack about safety or health stands first and is
        not plainly the one (see SAFETY_PACKS): the closest topics to choose
        from, for which the chat asks no model and names no Knowledge Pack.
        When such a topic is plainly the one, it alone is the passage.
        {"unsure": [{"topic", "title"}, ...]} when the first passage stands
        from CHAT_MATCH up but under SHOW_MATCH (see UNSURE): one or two
        topics to choose from, and the model is not asked by itself."""
        packs = self.lib.knowledge_packs()
        titles = {name: self.lib.title(name, manifest) for name, manifest in packs}
        stores = {name: doc.open_store(doc.read_index_path(name)) for name in titles}
        try:
            closest = self._closest(question, titles, stores)
            if closest is None:
                return None
            per_group, omitted, _, asked = closest
            ranked = doc.interleave(per_group)
            hits = ranked[:CHAT_PASSAGES]
            if not hits or hits[0].get("standing") is None:
                return None
            matches = []
            for hit in hits:
                # the first by SHOW_MATCH; a second one by how close it is to the first
                if hit.get("standing", 0.0) < (CHAT_MATCH if matches else SHOW_MATCH):
                    break
                matches.append(hit)
            if len(matches) > 1:
                first = matches[0]["standing"]
                matches = [hit for hit in matches if first - hit["standing"] < PASSAGE_NEAR]
            ids = {name: str(manifest.get("id") or name) for name, manifest in packs}
            lead = ranked[0]
            if (not self.collection_view and ids.get(lead["collection"]) in SAFETY_PACKS
                    and not self._another_subject(question, lead, asked, set(ids.values()))):
                close = [hit for hit in ranked[1:SAFETY_CHOICES]
                         if ids.get(hit["collection"]) in SAFETY_PACKS
                         and lead["standing"] - (hit.get("standing") or 0.0) < SAFETY_MARGIN]
                if lead["standing"] < CHAT_MATCH or close:
                    return {"choose": [{"topic": f"{hit['collection']}/{hit['doc']}",
                                        "title": self._named(stores, titles, hit)}
                                       for hit in ranked[:SAFETY_CHOICES]]}
                matches = [lead]
            if not matches and lead["standing"] >= CHAT_MATCH and self._plain(question) not in GREETINGS:
                near = [lead] + [hit for hit in ranked[1:CHAT_PASSAGES]
                                 if (hit.get("standing") or 0.0) >= CHAT_MATCH
                                 and lead["standing"] - hit["standing"] < PASSAGE_NEAR]
                return {UNSURE: [{"topic": f"{hit['collection']}/{hit['doc']}",
                                  "title": self._named(stores, titles, hit)} for hit in near]}
            if not matches:
                # Before anything else, and also when a search model did not
                # start: the vectors that were computed can still say that a
                # missing Knowledge Pack about safety is the closest subject.
                beside = max((hit["standing"] for hit in ranked if hit.get("standing") is not None
                              and ids.get(hit["collection"]) not in SAFETY_PACKS | SAFETY_NEAR), default=None)
                hold = self._uncovered(question, asked, set(ids.values()), beside)
                if hold is not None:
                    return {"hold": hold}
                if omitted:
                    return None
                suggest = self._suggest(asked, self._ids(packs))
                return {"suggest": suggest} if suggest else False
            manifests = dict(self.lib.collections())
            lines = [info(text) for text in textwrap.wrap(
                tr("From the Knowledge Packs on this computer. The AI model wrote none of this, "
                   "and a passage may not answer your question."), width=WRAP)] + [info()]
            plain = []
            # short=True shows a topic's short answer in place of the matched part
            # when the top of the topic matched, which is often its list of
            # search terms. Measured on the development laptop with questions
            # written for the test, by one strict reader: of the 20 broad
            # questions that matched, the text shown answered 8 this way off
            # and 19 with it on; of the 17 that matched at a single fact, 15
            # before and after. The search pages (_results) do not use it.
            for i, hit in enumerate(matches, 1):
                shown, text = self._passage(i, hit, stores, manifests, "127.0.0.1", titled=True, linked=False,
                                            short=True)
                lines += shown
                plain.append(text)
            for name in dict.fromkeys(hit["collection"] for hit in matches):
                lines += [info(text) for text in self.provenance(name, manifests.get(name))]
            return "".join(lines), "\n".join(plain), [f"{hit['collection']}/{hit['doc']}" for hit in matches]
        finally:
            for conn in stores.values():
                conn.close()

    @staticmethod
    def _plain(text: str) -> str:
        """A message as GREETINGS holds them: no case, accents or punctuation."""
        text = unicodedata.normalize("NFKD", text.casefold().replace("ß", "ss").replace("ł", "l"))
        return " ".join("".join(c if c.isalnum() else " " for c in text if not unicodedata.combining(c)).split())

    def _another_subject(self, question: str, lead: dict, asked: dict, installed: set[str]) -> bool:
        """Whether a question that has a topic of SAFETY_PACKS first is plainly
        about something else (see SAFETY_RELEASE). Not knowing, and any fault,
        mean it is not: the care that topic gets is the safe side."""
        if self._plain(question) in GREETINGS:
            return True
        if lead["standing"] >= CHAT_MATCH:
            return False
        try:
            from . import pack, packsig
            guarded = SAFETY_PACKS | SAFETY_NEAR
            found = packsig.standings(pack.load_catalog(), installed, asked)
            other = max((standing for pid, standing in found.items() if pid not in guarded), default=None)
            if other is None:
                return False
            held = max([lead["standing"]] + [standing for pid, standing in found.items() if pid in guarded])
            return other >= max(held + SAFETY_RELEASE, RECOMMEND_MATCH + packsig.ROUNDING_MARGIN)
        except Exception:
            return False

    def _uncovered(self, question: str, asked: dict, installed: set[str],
                   beside: float | None = None) -> list[dict] | None:
        """For a question no installed passage is shown for: the Knowledge
        Packs of SAFETY_PACKS that are not on this computer and stand at least
        as high for it as every Knowledge Pack on another subject, missing or
        installed, closest first, as [{"id", "title"}] (see HELD). `beside` is
        the highest standing among the closest installed topics on another
        subject, so that installing the Knowledge Pack a question belongs to
        does not by itself bring the warning. None when there is none, for a
        greeting, from Ask this collection, and on any fault: then the chat
        goes on as it did before this rule."""
        if self.collection_view or self._plain(question) in GREETINGS:
            return None
        try:
            from . import pack, packsig
            catalog = pack.load_catalog()
            found = packsig.standings(catalog, installed, asked)
            other = max([standing for pid, standing in found.items() if pid not in SAFETY_PACKS | SAFETY_NEAR]
                        + ([beside] if beside is not None else []), default=None)
            close = sorted(((standing, pid) for pid, standing in found.items()
                            if pid in SAFETY_PACKS and (other is None or standing >= other)), reverse=True)
            if not close:
                return None
            titles = {str(e.get("id")): " ".join(str(e.get("title") or "").split()) for e in catalog if isinstance(e, dict)}
            return [{"id": pid, "title": titles.get(pid) or pid} for _, pid in close[:SAFETY_CHOICES]]
        except Exception:
            return None

    def _named(self, stores: dict, titles: dict, hit: dict) -> str:
        """_topic_title, or the name of the document when its text cannot be
        read: by then the chat has decided to give topics to choose from, and
        a failure here would send the question to the model in their place
        (review of 2026-12-20)."""
        try:
            return self._topic_title(stores, titles, hit)
        except Exception:
            return f"{titles.get(hit['collection'], hit['collection'])}: {hit['doc']}"

    @staticmethod
    def _topic_title(stores: dict, titles: dict, hit: dict) -> str:
        """"<Knowledge Pack>: <the topic's first line>", for a list of topics
        to choose from. The first line of a topic is its title in every
        Knowledge Pack of the catalog; the name of the file stands in for a
        document that begins with none."""
        row = stores[hit["collection"]].execute(
            "SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
            "WHERE docs.name = ? ORDER BY chunks.ord LIMIT 1", (hit["doc"],)).fetchone()
        first = next((" ".join(text.split()) for text in str(row[0] if row else "").split("\n") if text.strip()), "")
        if not first:
            first = os.path.splitext(hit["doc"])[0].replace("-", " ")
        elif len(first) > TOPIC_TITLE:
            first = first[:TOPIC_TITLE - 1].rstrip() + "…"
        return f"{titles.get(hit['collection'], hit['collection'])}: {first}"

    def search_all(self, query: str, local: bool = False) -> str:
        """One question across every installed Knowledge Pack. Asks only the
        embedding server: this never reaches a chat model."""
        query = query.strip()
        if not query:
            return error(tr("Type a question"))
        titles = {name: self.lib.title(name, manifest) for name, manifest in self.lib.knowledge_packs()}
        stores = {name: doc.open_store(doc.read_index_path(name)) for name in titles}
        try:
            closest = self._closest(query, titles, stores)
            if closest is None:
                return self.knowledge(local)
            per_group, omitted, reason, _ = closest
            if not per_group:
                return (line("3", tr("Search is unavailable right now ({reason})").format(reason=reason))
                        + line("1", tr("Knowledge Packs"), KNOWLEDGE_SELECTOR, self._link_host(local), self.port)
                        + "." + CRLF)
            hits = doc.interleave(per_group)[:KNOWLEDGE_HITS]
            return self._results(query, hits, stores, KNOWLEDGE_SEARCH, local, titled=True, omitted=omitted)
        finally:
            for conn in stores.values():
                conn.close()

    def search(self, name: str, query: str, local: bool = False, after: str = "") -> str:
        """The closest passages of one collection to `query`. With `after`,
        an earlier question of the same conversation, the two are looked up
        together and `query` alone is what the page shows as asked."""
        conn = self.lib.store(name)
        if conn is None:
            return error(f"No knowledge called {name!r} here")
        with closing(conn):
            query = query.strip()
            if not query:
                return error(tr("Type a question"))
            model_id = doc.store_model(conn)
            if not model_id:
                return error(tr("No passages were returned."))
            try:
                vector = self.embed_query(model_id, (after.strip() + " " + query).strip())
            except Exception as exc:                       # the embedding server, not the client
                return error(tr("Cannot answer right now ({reason})").format(reason=exc))
            hits = doc.search(conn, vector, top=MAX_HITS)
            if not hits:
                return error(tr("Nothing here matches that"))
            for hit in hits:
                hit["collection"] = name
            selector_name = "@" + name if self.collection_view else name
            return self._results(query, hits, {name: conn}, f"/search/{selector_name}", local, titled=self.collection_view)

    def respond(self, request: str, local: bool = False) -> str:
        """The whole protocol except chat, which Handler writes as it comes: a
        selector, optionally a tab and a query."""
        selector, _, query = request.partition("\t")
        selector = selector.strip()
        if self.collection_view:
            if selector == "/collections":
                return self.collections_menu()
            if selector.startswith("/search/@"):
                return self.search(selector[len("/search/@"):], query, local)
            if selector.startswith("/doc/@"):
                name, _, filename = selector[len("/doc/@"):].partition("/")
                return self.document(name, filename)
            return error(tr("Unknown collection"))
        if selector in ("", "/"):
            return self.root(local)
        parts = [p for p in selector.split("/") if p]
        if parts == ["knowledge"]:
            return self.knowledge(local)
        if parts == ["knowledge", "search"]:
            return self.search_all(query, local)
        if len(parts) == 2 and parts[0] == "list":
            return self.listing(parts[1], local)
        if len(parts) == 2 and parts[0] == "search":
            return self.search(parts[1], query, local)
        if len(parts) >= 3 and parts[0] == "doc":
            return self.document(parts[1], "/".join(parts[2:]))
        if len(parts) >= 3 and parts[0] == "topic":
            return self.topic(parts[1], "/".join(parts[2:]))
        return error(f"Nothing here called {selector!r}")


def _same_account_client(connection: socket.socket) -> bool:
    """Private documents on a shared Linux PC belong to one account. Check the
    client side of this exact loopback TCP connection, including IPv4-mapped
    clients. The accepted server socket itself always belongs to our account."""
    def endpoint(address):
        host, port = address[:2]
        native_word = struct.unpack("=I", socket.inet_aton(host))[0]
        return f"{native_word:08X}:{port:04X}"

    peer = endpoint(connection.getpeername())
    local = endpoint(connection.getsockname())
    # /proc/net/tcp6 prints ::ffff:a.b.c.d as four native-endian 32-bit words.
    mapped = "0000000000000000" + f"{socket.htonl(0xffff):08X}"
    for table, prefix in (("tcp", ""), ("tcp6", mapped)):
        try:
            with open(f"/proc/net/{table}") as rows:
                for row in rows:
                    fields = row.split()
                    if (len(fields) > 9 and fields[1:3] == [prefix + peer, prefix + local]
                            and fields[9] != "0"):
                        return fields[7] == str(os.getuid())
        except OSError:
            continue
    return False


class Handler(socketserver.StreamRequestHandler):
    timeout = TIMEOUT

    def handle(self):
        try:
            raw = self.rfile.readline(MAX_SELECTOR + 2)
        except (socket.timeout, OSError):
            return
        request = raw.decode("utf-8", "replace").rstrip("\r\n")
        local = self.client_address[0] in LOOPBACK
        selector, _, query = request.partition("\t")
        selector = selector.strip()
        if is_chat(selector):
            self._chat(selector, query, local)
            return
        gate = getattr(self.server, "gate", None)
        held = gate.acquire(timeout=BUSY_WAIT) if gate is not None else True
        if not held:
            body = error(tr("Busy answering another question, try again in a moment"))
        else:
            try:
                if selector == "/collections" or selector.startswith(("/search/@", "/doc/@", ASKED_SELECTOR + "/")):
                    if not (local and self.server.menus.chat and _same_account_client(self.connection)):
                        body = error(tr("Collections are available only to the local account."))
                    elif selector.startswith(ASKED_SELECTOR + "/"):
                        again = self.server.menus.chat.asked_again(selector[len(ASKED_SELECTOR) + 1:])
                        body = (self.server.collection_menus.search(again[0], again[1], local=True, after=again[2])
                                if again
                                else error(tr("There is no question to ask again here.")))
                    else:
                        body = self.server.collection_menus.respond(request, local=True)
                else:
                    body = self.server.menus.respond(request, local)
            except Exception as exc:                    # one bad request must not end the server
                body = error(f"Something went wrong ({exc})")
            finally:
                if gate is not None:
                    gate.release()
        try:
            self.wfile.write(body.encode("utf-8", "replace"))
        except OSError:
            pass


    def _chat(self, selector: str, query: str, local: bool) -> None:
        chat = self.server.menus.chat
        send = lambda text: self.wfile.write(text.encode("utf-8", "replace"))   # noqa: E731
        watch = None
        try:
            if chat is None:
                send(error("Chat is not available on this server"))
            elif not local:
                send(error("Chat answers only on the computer it runs on"))
            else:
                port = self.server.menus.port
                if selector == CHATS_SELECTOR or selector.startswith(CHATS_SELECTOR + "/"):
                    send(self._conversations(chat, selector, port))
                    return
                wanted = selector[len(CHAT_SELECTOR) + 1:] or None
                anyway = None
                parts = (wanted or "").split("/")
                if len(parts) in (2, 3) and parts[1] == PACKS:
                    send(chat.packs_page(parts[0], parts[2] if len(parts) == 3 else "", port))
                    return
                if len(parts) in (2, 3) and parts[1] == ANYWAY:
                    # with no id, or one that is not the last choice's, the page is shown and nothing asked
                    wanted, query, anyway = parts[0], "", parts[2] if len(parts) == 3 else ""
                watch = ClientWatch(self.connection)
                chat.answer(wanted, query, send, port, watch, anyway=anyway)
        except OSError:
            pass                           # the client left; nothing more to say to it
        finally:
            if watch is not None:
                watch.stop()


    @staticmethod
    def _conversations(chat, selector: str, port: int) -> str:
        parts = [p for p in selector.split("/") if p]
        if len(parts) >= 3 and parts[1] == "forget":
            return chat.forget(parts[2], parts[3:] == ["yes"], port)
        return chat.conversations(port)


def is_chat(selector: str) -> bool:
    return any(selector == s or selector.startswith(s + "/") for s in (CHAT_SELECTOR, CHATS_SELECTOR))


class Sequential(socketserver.TCPServer):
    """One question at a time. A search embeds the question and then scans
    every vector in the collection in plain Python, which on the machines AI-2
    is built for is seconds of one of its two cores (3.8 s per 20,000 parts on
    the 2011 laptop). Threads would let one eager client on the LAN start
    several of those at once and bury the machine, so the default is to queue
    in the listen backlog instead."""
    allow_reuse_address = True
    request_queue_size = 16

    def process_request(self, request, client_address):
        """A chat answer takes minutes and must not hold up Knowledge Packs
        searches, so it runs beside the queue. Chat keeps its own one-at-a-time
        lane (Chat.lane), so this does not add load on the model."""
        if self._is_chat_request(request):
            threading.Thread(target=self._chat_thread, args=(request, client_address), daemon=True).start()
        else:
            super().process_request(request, client_address)

    @staticmethod
    def _is_chat_request(request) -> bool:
        try:
            request.settimeout(TIMEOUT)
            head = request.recv(MAX_SELECTOR, socket.MSG_PEEK)
        except OSError:
            return False
        return is_chat(head.decode("utf-8", "replace").split("\t")[0].strip())

    def _chat_thread(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)


class Threaded(socketserver.ThreadingTCPServer):
    """More than one worker, when the machine can afford it. `gate` bounds how
    many requests do real work at a time; the rest wait, and say so rather
    than hanging, if the wait runs long."""
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 16


def serve(embed_query, host: str = "127.0.0.1", port: int = PORT, everything: bool = False,
          advertise: str | None = None, workers: int = WORKERS, chat_reply=None,
          chat_store=None, chat_budget: int = CHAT_BUDGET, resident=None):
    """A running Gopher server. `embed_query(model_id, text)` returns the
    vector for a question, which is what turns a search item into an answer;
    `advertise` is the host name put into the menu lines the client follows;
    `workers` is how many questions may be answered at once; `chat_reply` turns
    on the chat item, see Chat; `resident()` names the embedding model loaded now."""
    menus = Menus(Library(everything), embed_query, advertise or host, port, None, resident)
    if chat_reply:
        from . import chatroute
        menus.chat = Chat(chat_reply, chat_store, chat_budget, lookup=menus.chat_passages,
                          installed=menus.installed_ids, pack_title=menus.pack_title, follows=menus.follows,
                          route=chatroute.answer)
    workers = max(1, int(workers))
    if workers == 1:
        server = Sequential((host, port), Handler)
        server.gate = None
    else:
        server = Threaded((host, port), Handler)
        server.gate = threading.BoundedSemaphore(workers)
    server.menus = menus
    server.collection_menus = Menus(Library(everything=True), embed_query, "127.0.0.1",
                                    port, collection_view=True)
    return server
