"""The search of the Knowledge Packs window: everything this computer can
search, the person's own documents too, with the filters and the results of the
shared web pages (webshare.py). Nothing here is shared with anybody, so nothing
is left out for holding documents of one's own."""
from __future__ import annotations

from contextlib import closing
import functools
import sqlite3

from . import doc, knowledgesearch, pack, packcreator, runtime, webshare
from .i18n import tr

OWN = "own"                 # the category of the collections that are not Knowledge Packs
MODELS = 180                # seconds a search model gets to start


class Source:
    """A Knowledge Pack or a collection of one's own, with the names that a
    Knowledge Pack has on the shared pages. Its topics are read when a result
    or a topic asks for them."""

    def __init__(self, name: str, manifest: dict, title: str, speaks: set[str], category: str):
        self.name, self.manifest, self.title = name, manifest, title
        self.speaks, self.category = speaks, category
        self.path = doc.read_index_path(name)

    @functools.cached_property
    def titles(self) -> dict[str, str]:
        with closing(doc.open_store_readonly(self.path)) as conn:
            rows = conn.execute("SELECT docs.name, docs.path, chunks.text FROM docs LEFT JOIN chunks "
                                "ON chunks.doc_id = docs.id AND chunks.ord = 0").fetchall()
        # A file of one's own is known by its name; its first line can be anything.
        return {d: knowledgesearch.topic_title(text, d, webshare.TITLE) if self.manifest and where == d else d
                for d, where, text in rows}


class Sources:
    """What a search reads, as webshare.look_up() asks for it."""

    def __init__(self):
        details = packcreator.private_collections()
        self._all = []
        for name in doc.list_collections():
            manifest = pack.manifest_of(name)
            if manifest:
                self._all.append(Source(name, manifest, str(manifest.get("title") or name),
                                        webshare.speaks(manifest), webshare.category_of(name, manifest)))
            else:
                known = details.get(name, {})
                title = known.get("title") or (tr("My documents") if name == doc.DEFAULT_COLLECTION else name)
                self._all.append(Source(name, {}, title, webshare.speaks(known), OWN))
        self._all.sort(key=lambda s: (s.title.casefold(), s.name))

    def packs(self) -> list[Source]:
        return self._all

    def without(self, left_out: list[Source]) -> Sources:
        some = object.__new__(Sources)
        some._all = [s for s in self._all if s not in left_out]
        return some


def category_name(code: str, lang: str) -> str:
    return tr("My documents") if code == OWN else webshare.category_name(code, lang)


def missing_models(sources: list[Source]) -> list[dict]:
    """The search models these need that are not on this computer."""
    needed = set()
    for source in sources:
        try:
            with closing(doc.open_store_readonly(source.path)) as conn:
                needed.add(doc.store_model(conn))
        except sqlite3.Error:
            continue
    return [m for m in pack.embedding_models() if m["id"] in needed and runtime.find_model_file(m["file"]) is None]


def search(sources: Sources, question: str, choice: webshare.Choice) -> webshare.Answer:
    from . import cli
    from .detect import detect
    broken = [s for s in sources.packs() if not _readable(s)]       # one bad index must not end the search
    answer = webshare.look_up(sources.without(broken),
                              cli._question_embedder(detect(), MODELS, None),
                              cli._resident_embedder, question[:webshare.MAX_QUESTION], choice)
    answer.omitted.extend(s.title for s in choice.of(broken))
    return answer


def _readable(source: Source) -> bool:
    try:
        doc.open_store(source.path).close()             # gives an index of an older AI-2 the columns of today
        with closing(doc.open_store_readonly(source.path)) as conn:
            doc.store_model(conn), doc.list_documents(conn)
    except sqlite3.Error:
        return False
    return True


def read(source: Source, document: str) -> list[str]:
    """The paragraphs of a document, without the title it begins with."""
    with closing(doc.open_store_readonly(source.path)) as conn:
        rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                            "WHERE docs.name = ? ORDER BY chunks.ord", (document,)).fetchall()
    paragraphs = doc.join_paragraphs([r[0] for r in rows])
    return paragraphs[1:] if paragraphs and paragraphs[0] == source.titles.get(document) else paragraphs
