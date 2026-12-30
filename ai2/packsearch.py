"""The search of the Knowledge Packs window: everything this computer can
search, the person's own documents too, with the filters and the results of the
shared web pages (webshare.py). Nothing here is shared with anybody, so nothing
is left out for holding documents of one's own. Nothing is written or created
either: the indexes are only read."""
from __future__ import annotations

from contextlib import closing
import functools
import sqlite3
from typing import NamedTuple

from . import doc, knowledgesearch, pack, packcontents, packcreator, runtime, webshare
from .i18n import tr

OWN = "own"                 # the category of what does not come from a Knowledge Pack
MODELS = 180                # seconds a search model gets to start
TRIES = 3                   # searches when a Knowledge Pack is replaced during one
PUBLISHED, ADDED = "IS", "IS NOT"       # how the path of a document compares with its name
TERM_PARTS = 8              # parts of a topic read at most for its search terms paragraph


class Source:
    """A Knowledge Pack or documents of one's own, with the names that a
    Knowledge Pack has on the shared pages. An older AI-2 let a person index
    documents into a Knowledge Pack, over its topics too. Such a one is two
    sources, by `only`: what was PUBLISHED, and what was ADDED here, which has
    no author, license or address but the person's own."""

    def __init__(self, collection: str, manifest: dict, title: str, speaks: set[str], category: str,
                 stamp: tuple | None, only: str = ""):
        self.collection, self.manifest, self.title = collection, manifest, title
        self.speaks, self.category = speaks, category
        self.stamp, self.only = stamp, only
        self.name = collection + " (own)" * (only == ADDED)         # no collection can be called that
        self.path = doc.read_index_path(collection)

    def open(self) -> sqlite3.Connection:
        """Its index for reading, with its own documents alone in it, and
        with the page columns that an index of an older AI-2 does not have."""
        conn = doc.open_store_readonly(self.path)
        try:
            if self.only:
                conn.execute(f"CREATE TEMP VIEW docs AS SELECT * FROM main.docs WHERE path {self.only} name")
            has = {row[1] for row in conn.execute("PRAGMA main.table_info(chunks)")}
            lacks = [column for column in ("page", "page_end") if has and column not in has]
            if lacks:
                conn.execute("CREATE TEMP VIEW chunks AS SELECT *, "
                             + ", ".join(f"NULL AS {column}" for column in lacks) + " FROM main.chunks")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    @functools.cached_property
    def titles(self) -> dict[str, str]:
        with closing(self.open()) as conn:
            rows = conn.execute("SELECT docs.name, chunks.text FROM docs LEFT JOIN chunks "
                                "ON chunks.doc_id = docs.id AND chunks.ord = 0").fetchall()
        # A file of one's own is known by its name; its first line can be anything.
        return {d: knowledgesearch.topic_title(text, d, webshare.TITLE) if self.manifest else d for d, text in rows}

    @functools.cached_property
    def rows(self) -> list[packcontents.Row]:
        """Its topics as Find in titles looks at them: the title shown, the
        whole first line, and the search terms its author wrote, under the
        labels this Knowledge Pack declares (pack.search_terms_labels). Text
        only: no vector is read. The terms paragraph follows the title, so two
        parts hold it nearly always; a longer one is read on, up to
        TERM_PARTS, and what is still unfinished then loses its last term."""
        labels = pack.search_terms_labels(self.manifest)
        rows = []
        with closing(self.open()) as conn:
            for doc_id, name, total in conn.execute(
                    "SELECT docs.id, docs.name, (SELECT COUNT(*) FROM chunks WHERE chunks.doc_id = docs.id) "
                    "FROM docs").fetchall():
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
                    more = parts(len(read), len(read) + 1) if labeled and not finished and len(read) < TERM_PARTS \
                        else []
                    if not more:
                        break
                    read += more
                rows.append(packcontents.Row(self.name, self.title, name, self.titles.get(name, name), first,
                                             tuple(terms)))
        return rows

    def read(self, document: str) -> list[str]:
        """The paragraphs of a document, without the title it begins with."""
        with closing(self.open()) as conn:
            parts = doc.read_parts(conn, document)
        if not parts:
            raise ValueError(f"{document} is not there any more")
        paragraphs = doc.join_paragraphs(parts)
        return paragraphs[1:] if paragraphs and paragraphs[0] == self.titles.get(document) else paragraphs

    def changed(self) -> bool:
        """Whether what is there now may be something else than what was read."""
        if self.stamp:
            return webshare.stamp(self.collection) != self.stamp
        # Documents being indexed change their file all the time and stay the person's own.
        return pack.manifest_of(self.collection) is not None or doc.read_index_path(self.collection) != self.path


def contents(entry: webshare.Entry, stamp: tuple | None) -> Source | None:
    """Load titles of this installed edition only. A stale row cannot open its replacement."""
    if not stamp or webshare.stamp(entry.name) != stamp:
        return None
    manifest = pack.manifest_of(entry.name)
    if not manifest or manifest != entry.manifest:
        return None
    # Always filter here, including when a legacy pack has a private document over a topic.
    source = Source(entry.name, manifest, entry.title, entry.speaks, entry.category, stamp, PUBLISHED)
    try:
        if not all(isinstance(name, str) for name in source.titles) or source.changed():
            return None
    except doc.DAMAGED:
        return None
    return source


def topic(source: Source, document: str) -> dict | None:
    """Read one complete topic, with the same source and license as the list."""
    if source.only != PUBLISHED or not source.manifest or source.changed() or document not in source.titles:
        return None
    try:
        paragraphs = source.read(document)
    except doc.DAMAGED:
        return None
    if source.changed():
        return None
    return {"pack": source, "title": source.titles[document], "document": document, "topic": paragraphs,
            "url": pack.source_url(source.manifest, document)}


class Found:
    """What Find in titles found: the topics, best first, each with the
    Knowledge Pack it is read from, and the titles of the Knowledge Packs
    that could not be read or were replaced meanwhile."""

    def __init__(self, matches: list[packcontents.Match], sources: dict[str, Source], unread: list[str]):
        self.matches, self.sources, self.unread = matches, sources, unread


def find_titles(query: str, choice: webshare.Choice) -> Found:
    """Find in titles across the installed Knowledge Packs of this language
    and category: their published topics, never documents of one's own. No
    search model, no server, nothing written and nothing fetched. A choice
    that leaves no Knowledge Pack finds nothing; it is never widened."""
    sources, unread = [], []
    for entry in choice.of(webshare.installed()):
        source = contents(entry, webshare.stamp(entry.name))
        if source is None:
            unread.append(entry.title)
        else:
            sources.append(source)
    return find_in(query, sources, unread)


def find_in(query: str, sources: list[Source], unread: list[str] | None = None) -> Found:
    """The same in the Knowledge Packs already open, such as the one whose
    contents are on the screen."""
    rows, usable, unread = [], {}, list(unread or [])
    for source in sources:
        try:
            found = source.rows
            if source.changed():
                raise ValueError("replaced")
        except doc.DAMAGED:
            unread.append(source.title)
            continue
        rows += found
        usable[source.name] = source
    return Found(packcontents.find(query, rows), usable, unread)


class Sources:
    """What a search reads, as webshare.look_up() asks for it: what is
    installed at this moment."""

    def __init__(self):
        details = packcreator.private_collections()
        self._all = []
        for name in doc.list_collections():
            stamp = webshare.stamp(name)                # before the manifest, see changed()
            manifest = pack.manifest_of(name)
            if manifest:
                added = pack.local_documents(name)
                self._all.append(Source(name, manifest, str(manifest.get("title") or name), webshare.speaks(manifest),
                                        webshare.category_of(name, manifest), stamp, PUBLISHED if added else ""))
                if added:
                    self._all.append(Source(name, {}, tr("My documents"), set(), OWN, stamp, ADDED))
            else:
                known = details.get(name, {})
                title = known.get("title") or (tr("My documents") if name == doc.DEFAULT_COLLECTION else name)
                self._all.append(Source(name, {}, title, webshare.speaks(known), OWN, None))
        self._all.sort(key=lambda s: (s.title.casefold(), s.name))

    def packs(self) -> list[Source]:
        return self._all


def category_name(code: str, lang: str) -> str:
    return tr("My documents") if code == OWN else webshare.category_name(code, lang)


class Ready(NamedTuple):
    """What a question can count on before it is searched."""
    missing: list[dict]         # the search models that it needs and that are not on this computer
    searchable: bool            # something of the choice can be searched as things are
    readable: bool              # a Knowledge Pack of the choice has topics to read by their titles


def before_search(choice: webshare.Choice) -> Ready:
    """Looks at what is installed now and starts nothing: no search model, no
    download. Documents of one's own are searched, but they have no list of
    topics, so a choice of them alone is not readable."""
    needed = set()
    for source in choice.of(Sources().packs()):
        try:
            with closing(source.open()) as conn:
                needed.add(doc.store_model(conn))
        except sqlite3.Error:
            continue
    missing = [m for m in pack.embedding_models() if m["id"] in needed and runtime.find_model_file(m["file"]) is None]
    return Ready(missing, bool(needed - {m["id"] for m in missing}), bool(choice.of(webshare.installed())))


def missing_models(choice: webshare.Choice) -> list[dict]:
    """The search models that a search with this choice needs and that are not
    on this computer."""
    return before_search(choice).missing


def search(question: str, choice: webshare.Choice) -> webshare.Answer:
    """The closest passages, each with its complete topic, read with the
    author and the license of the same Knowledge Pack. One that is replaced
    meanwhile is searched again, and left out when that does not end."""
    from . import cli
    from .detect import detect
    embed = functools.cache(cli._question_embedder(detect(), MODELS, None))
    for _ in range(TRIES):
        sources = Sources()
        answer = webshare.look_up(sources, embed, cli._resident_embedder, question[:webshare.MAX_QUESTION], choice)
        # Every source that was asked, not only those with a passage: the topic
        # that was found may have another name in the new version, or be new in it.
        left_out = [hit["pack"] for hit in answer.hits if not _read_topic(hit)]
        left_out += [source for source in choice.of(sources.packs()) if source.changed()]
        if not left_out:
            break
    answer.hits = [hit for hit in answer.hits if hit["pack"] not in left_out]
    answer.omitted = list(dict.fromkeys(answer.omitted + [source.title for source in left_out]))
    return answer


def _read_topic(hit: dict) -> bool:
    try:
        hit["topic"] = hit["pack"].read(hit["document"])
    except doc.DAMAGED:
        return False
    return True
