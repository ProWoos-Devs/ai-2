"""Ask the AI about your own documents (`ai-2 doc`), the rag block the tier
files have declared since the first release, finally with something behind it.

How it works, on the runtime AI-2 already ships. `ai-2 doc index FILE` turns
the file into text (pdftotext, tesseract for scans, plain text as is), cuts it
into chunks of about a hundred words, embeds every chunk with an embedding
model through llama-server's /v1/embeddings (a second, small on-demand server,
see serverstate.EMBED) and keeps text and vector in a SQLite file. `ai-2 doc
ask QUESTION` embeds the question the same way, takes the closest chunks by
cosine, and hands them to the chat model together with the question, locally
or through the remote AI. Nothing but Python's standard library is involved.

The embedders are nomic's: they need the `search_document: ` / `search_query: `
prefixes (prefix_document / prefix_query in the catalog) or retrieval degrades
silently, and their context is the chunk ceiling (512 tokens for the MoE), so
every chunk is tokenized by the server and split when it is too long.

Honesty rule for these machines: on the validated laptops prompt processing
runs at generation speed (about 2 tok/s on the 2011 one), so the excerpts we
prepend to the question cost minutes before the first word. prefill_seconds()
estimates that from the stored AI Score; `ai-2 doc ask` sends the question to
the remote AI when it is configured and the local answer would be a starter
model or a long wait, and says so, because the excerpts leave the computer.
"""

from __future__ import annotations

import array
import heapq
import json
import math
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import urllib.request
import zipfile

from .models import RAM_HEADROOM_MIB, embedding_models, fit_for_ram

EMBED_PORT = 8081          # the chat server has 8080
EMBED_PORT2 = 8082         # the second search model, when both stay loaded
EMBED_PORTS = (EMBED_PORT, EMBED_PORT2)   # in the order of serverstate.EMBED_SLOTS
# A second search model is started beside the first only when this much memory
# would still be free after its own peak: room for the chat model and the
# desktop. A 2 GB computer never has it, so there the two keep taking turns.
EMBED_SECOND_RESERVE_MIB = 1024
EMBED_IDLE_S = 600         # the embedding server never stays resident, even on persistent tiers
CHUNK_WORDS = 110
OVERLAP_WORDS = 20
TOP_K = 3
SLOW_PREFILL_S = 60        # above this the local answer is "minutes", say so and name --remote if there is one
ANSWER_MIN_TG = 1.0        # the answering model may be slower than the chat floor (1.5); the user accepted a wait
ANSWER_TEMPERATURE = 0.2   # extraction, not creativity; at the server default (0.8) the 0.5B wandered

# Measured 2026-09-14 on Qwen2.5 0.5B with the excerpts rafaminu-pc retrieved
# (laptop trials, 3 runs per question): this short system prompt plus the
# question first and the instruction last gave complete, correct sentences 12
# times out of 12 on four answerable questions, in the question's language,
# about 50 prompt tokens fewer than the persona-based prompt. The model still
# invents an answer when the excerpts do not contain one (0 of 6 refusals);
# that is the 0.5B's limit and why the starter note stays.
SYSTEM_PROMPT = ("You answer questions about the user's own documents. Use only the numbered excerpts, "
                 "answer in one or two complete sentences in the language of the question, cite the excerpt "
                 "you used as [1] or [2], and say plainly when the excerpts do not contain the answer.")
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".log", ".rst", ".text"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


# ---------------------------------------------------------------- the store

def data_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ai2")


DEFAULT_COLLECTION = "documents"
_COLLECTION_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def doc_root() -> str:
    return os.path.join(data_dir(), "doc")


# Packs that come with AI-2 itself, installed by a package. AI-2's own
# documentation has to be there the moment it is needed, which is when the
# machine has no network (Rafael, 2026-09-18). They are read-only: a package
# owns those files, so nothing here may write into them, and a person's own
# copy of the same pack (a newer revision from the catalog) lives in their
# home and takes precedence.
SYSTEM_DOC_ROOT = "/usr/share/ai2/doc"


def system_doc_root() -> str:
    return os.environ.get("AI2_SYSTEM_DOC_DIR") or SYSTEM_DOC_ROOT


def valid_collection(name: str) -> bool:
    """A collection name is a directory name: lower-case letters, digits, dot,
    dash and underscore, starting with a letter or digit."""
    return bool(name) and bool(_COLLECTION_NAME.match(name))


def collection_dir(collection: str = DEFAULT_COLLECTION) -> str:
    """Where this collection is read from: the person's own copy when there
    is one, else the one that came with AI-2."""
    home = os.path.join(doc_root(), collection)
    if os.path.isfile(os.path.join(home, "index.sqlite")):
        return home
    system = os.path.join(system_doc_root(), collection)
    return system if os.path.isfile(os.path.join(system, "index.sqlite")) else home


def index_path(collection: str = DEFAULT_COLLECTION) -> str:
    """This collection's index in the person's home, which is the only place
    anything may write. Unchanged meaning since 0.14: a caller that has not
    been taught about the Knowledge Packs that come with AI-2 keeps working on the
    home copy, rather than silently writing into a package's files."""
    return os.path.join(doc_root(), collection, "index.sqlite")


def read_index_path(collection: str = DEFAULT_COLLECTION) -> str:
    """The index to READ: the person's own copy when there is one, else the
    one that came with AI-2."""
    return os.path.join(collection_dir(collection), "index.sqlite")


def is_system(collection: str) -> bool:
    """True when this collection is read from the system location, which is
    to say the person has no copy of their own."""
    return collection_dir(collection).startswith(system_doc_root() + os.sep)


def system_collections() -> list[str]:
    """The collections that came with AI-2, by name, whether or not a copy in
    the home shadows them."""
    try:
        names = os.listdir(system_doc_root())
    except OSError:
        return []
    return sorted(n for n in names if valid_collection(n)
                  and os.path.isfile(os.path.join(system_doc_root(), n, "index.sqlite")))


def migrate_legacy_index() -> None:
    """0.14 and 0.15 kept one index at doc/index.sqlite; it becomes the
    default collection, moved in place (same filesystem, so a rename)."""
    old = os.path.join(doc_root(), "index.sqlite")
    new = index_path()
    if os.path.isfile(old) and not os.path.exists(new):
        os.makedirs(os.path.dirname(new), exist_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):     # only there after a crash mid-write
            if os.path.exists(old + suffix):
                os.replace(old + suffix, new + suffix)
        os.replace(old, new)


def list_collections(migrate: bool = True) -> list[str]:
    """The collections that have an index, by name: the person's own and the
    ones that came with AI-2, each named once (a home copy shadows the
    system one of the same name). `migrate=False` for code that only reads
    and must not move the index of 0.14 and 0.15 to its new place."""
    if migrate:
        migrate_legacy_index()
    try:
        names = [n for n in os.listdir(doc_root())
                 if valid_collection(n) and os.path.isfile(index_path(n))]
    except FileNotFoundError:
        names = []
    return sorted(set(names) | set(system_collections()))


def remove_collection(name: str) -> None:
    """Remove the person's own copy. The system one is a package's file and
    is never touched here; when a home copy shadowed it, removing the copy
    puts the version that came with AI-2 back in use."""
    shutil.rmtree(os.path.join(doc_root(), name), ignore_errors=True)


# What reading a damaged index raises: its tables or its text are not readable,
# or a vector in it is not one.
DAMAGED = (sqlite3.Error, ValueError, TypeError)


def open_store_readonly(path: str) -> sqlite3.Connection:
    """The store at path as it is, for reading only: SQLite's mode=ro, so
    no schema is added and no byte of the file changes. For code that only
    looks, such as `ai-2 doctor`; open_store brings an older store up to
    the current schema on a writable open."""
    return sqlite3.connect(pathlib.Path(path).as_uri() + "?mode=ro", uri=True)


def open_store(path: str | None = None) -> sqlite3.Connection:
    if path is None:
        migrate_legacy_index()
        path = index_path()
    if os.path.abspath(path).startswith(system_doc_root() + os.sep):
        # a package owns this file: open it read-only and touch no schema
        return open_store_readonly(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        _ensure_schema(conn)
    except sqlite3.OperationalError as exc:
        if "readonly" not in str(exc):
            raise
        # a store the person made read-only, perhaps from before a table was
        # added: read it as it is (a missing table reads as empty)
        conn.close()
        return open_store_readonly(path)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY, name TEXT UNIQUE, path TEXT, added TEXT,
            words INTEGER, chunks INTEGER);
        CREATE TABLE IF NOT EXISTS index_fingerprints (
            doc_id INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY, doc_id INTEGER REFERENCES docs(id) ON DELETE CASCADE,
            ord INTEGER, text TEXT, vec BLOB, page INTEGER, page_end INTEGER);
        CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
        CREATE TABLE IF NOT EXISTS index_checkpoints (
            id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, path TEXT NOT NULL,
            fingerprint TEXT NOT NULL, words INTEGER NOT NULL, paged INTEGER NOT NULL, started TEXT,
            token TEXT);
        CREATE TABLE IF NOT EXISTS checkpoint_parts (
            checkpoint_id INTEGER NOT NULL REFERENCES index_checkpoints(id) ON DELETE CASCADE,
            ord INTEGER NOT NULL, text TEXT NOT NULL, vec BLOB, page INTEGER, page_end INTEGER,
            PRIMARY KEY (checkpoint_id, ord));
    """)
    # stores made by 0.14/0.15 have no page columns; NULL reads as "no pages"
    have = {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}
    for col in ("page", "page_end"):
        if col not in have:
            conn.execute(f"ALTER TABLE chunks ADD COLUMN {col} INTEGER")
    # stores made before import tokens have none; a stopped import in one gets its own here
    if "token" not in {row[1] for row in conn.execute("PRAGMA table_info(index_checkpoints)")}:
        conn.execute("ALTER TABLE index_checkpoints ADD COLUMN token TEXT")
    conn.execute("UPDATE index_checkpoints SET token = lower(hex(randomblob(16))) WHERE token IS NULL")
    conn.commit()


def store_model(conn: sqlite3.Connection) -> str | None:
    """The embedding model every vector in this store came from (one store,
    one model: vectors of different models do not compare)."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    return row[0] if row else None


def open_stores(names) -> dict[str, sqlite3.Connection]:
    """The stores of these collections. One whose file cannot be read is not
    among them, so that a search can go on with the others."""
    stores = {}
    for name in names:
        try:
            stores[name] = open_store(read_index_path(name))
        except DAMAGED:
            continue
    return stores


def check_parts(conn: sqlite3.Connection) -> None:
    """Raises ValueError when a part has no text, or a vector that is missing or
    not of the length this store declares. SQLite knows the type and the length
    of a value without reading it, so this costs next to nothing."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'dims'").fetchone()
    size = 4 * int(row[0]) if row else None
    bad = conn.execute("SELECT docs.name, chunks.ord FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                       "WHERE typeof(chunks.text) != 'text' OR typeof(chunks.ord) != 'integer' "
                       "OR typeof(chunks.vec) != 'blob' OR length(chunks.vec) != coalesce(?, length(chunks.vec)) "
                       "LIMIT 1", (size,)).fetchone()
    if bad:
        raise ValueError(f"damaged part in {bad[0]}")


def read_parts(conn: sqlite3.Connection, name: str) -> list[str]:
    """The text of every part of one document."""
    return [row[0] for row in conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                                           "WHERE docs.name = ? ORDER BY chunks.ord", (name,))]


def set_store_model(conn: sqlite3.Connection, model_id: str, dims: int) -> None:
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('model', ?)", (model_id,))
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('dims', ?)", (str(dims),))
    conn.commit()


def to_blob(vec) -> bytes:
    """Unit-length float32 bytes, so cosine is a plain dot product later. A
    vector that is already such bytes (from a checkpoint) is kept as it is, so
    a resumed import stores exactly what an uninterrupted one would."""
    if isinstance(vec, (bytes, memoryview)):
        return bytes(vec)
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return array.array("f", (x / norm for x in vec)).tobytes()


def from_blob(blob: bytes) -> array.array:
    a = array.array("f")
    a.frombytes(blob)
    return a


def already_indexed(conn: sqlite3.Connection, path: str, fingerprint: str) -> bool:
    row = conn.execute("SELECT 1 FROM docs JOIN index_fingerprints ON doc_id = docs.id "
                       "WHERE name = ? AND path = ? AND fingerprint = ?",
                       (os.path.basename(path), os.path.abspath(path), fingerprint)).fetchone()
    return row is not None


def add_document(conn: sqlite3.Connection, name: str, path: str, chunks: list[str],
                 vectors: list, words: int, pages: list | None = None, *,
                 fingerprint: str | None = None, model: dict | None = None,
                 checkpoint: dict | None = None) -> int:
    """Replace any document of the same name; returns its id. `pages` holds a
    (first, last) page pair per chunk, or None for a document without pages.
    `checkpoint` is the unfinished import these parts come from (as
    start_checkpoint or checkpoint_for gave it); when it is gone (forgotten,
    or finished by another run), or its place was taken by another import,
    nothing is replaced."""
    if len(chunks) != len(vectors):
        raise ValueError("the embedding server returned an incomplete batch")
    with conn:
        if model is not None:
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('model', ?)", (model["id"],))
            if store_model(conn) != model["id"]:
                raise ValueError("the collection changed embedding model while indexing")
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('dims', ?)", (str(model["dims"]),))
        # The import is complete, so its checkpoint goes in the same transaction,
        # first, so that the parts written next can take the pages it frees.
        if checkpoint is not None:
            if checkpoint["name"] != name or (fingerprint is not None and checkpoint["fingerprint"] != fingerprint):
                raise ValueError(DROPPED)
            if not conn.execute("DELETE FROM index_checkpoints WHERE id = ? AND token = ? AND name = ? "
                                "AND fingerprint = ?", (checkpoint["id"], checkpoint["token"], name,
                                                        checkpoint["fingerprint"])).rowcount:
                raise ValueError(DROPPED)
        conn.execute("DELETE FROM index_checkpoints WHERE name = ?", (name,))
        conn.execute("DELETE FROM docs WHERE name = ?", (name,))
        cur = conn.execute("INSERT INTO docs (name, path, added, words, chunks) VALUES (?, ?, ?, ?, ?)",
                           (name, path, time.strftime("%Y-%m-%d %H:%M"), words, len(chunks)))
        doc_id = cur.lastrowid
        spans = pages or [None] * len(chunks)
        conn.executemany("INSERT INTO chunks (doc_id, ord, text, vec, page, page_end) VALUES (?, ?, ?, ?, ?, ?)",
                         [(doc_id, i, text, to_blob(vec), *(span or (None, None)))
                          for i, (text, vec, span) in enumerate(zip(chunks, vectors, spans))])
        if fingerprint is not None:
            conn.execute("INSERT INTO index_fingerprints VALUES (?, ?)", (doc_id, fingerprint))
    return doc_id


# ------------------------------------------------------- unfinished imports
#
# Embedding is the slow part of an import (10 to 20 seconds a part on the
# reference laptops), and add_document writes everything at the end. So the
# parts of a document are written to the store before the first one is
# embedded, and each batch of vectors is committed as it comes back. An
# import that is stopped, whatever stops it, loses at most the batch in
# flight, and the same command carries on from there. A checkpoint belongs to
# one document name and one fingerprint (the file's contents and the indexing
# recipe, as for the skip of an unchanged document); any other fingerprint
# discards it.
#
# SQLite gives the id of a deleted checkpoint to the next one, so an id alone
# does not say whose parts they are: a run still waiting for its vectors when
# its import is forgotten would find another document's import under its own
# id. Each import therefore has a token of its own, made when it starts, and
# every write and the final read ask for it in the same statement.

EMBED_BATCH = 4     # see EmbedClient.embed_documents
DROPPED = "its stopped import was dropped or finished by another run, so nothing was changed"


def _checkpoint_row(conn: sqlite3.Connection, name: str):
    try:
        return conn.execute("SELECT id, fingerprint, words, paged, token FROM index_checkpoints WHERE name = ?",
                            (name,)).fetchone()
    except sqlite3.OperationalError:        # a read-only store from before checkpoints
        return None


def _checkpoint(conn: sqlite3.Connection, cp_id: int, words: int, paged: int, token: str,
                name: str, fingerprint: str) -> dict:
    done, total = conn.execute("SELECT COUNT(vec), COUNT(*) FROM checkpoint_parts WHERE checkpoint_id = ?",
                               (cp_id,)).fetchone()
    return {"id": cp_id, "words": words, "paged": bool(paged), "done": done, "total": total,
            "token": token, "name": name, "fingerprint": fingerprint}


OWNED = "EXISTS (SELECT 1 FROM index_checkpoints WHERE id = ? AND token = ?)"


def discard_checkpoint(conn: sqlite3.Connection, name: str) -> int:
    """Remove the unfinished import of this document name, if any; returns
    how many parts it held. SQLite reuses the space for the next writes."""
    row = _checkpoint_row(conn, name)
    if row is None:
        return 0
    with conn:
        n = conn.execute("SELECT COUNT(*) FROM checkpoint_parts WHERE checkpoint_id = ?", (row[0],)).fetchone()[0]
        conn.execute("DELETE FROM index_checkpoints WHERE id = ?", (row[0],))
    return n


def checkpoint_for(conn: sqlite3.Connection, name: str, fingerprint: str) -> tuple[dict | None, bool]:
    """(the unfinished import of this document with this fingerprint, or None;
    whether a checkpoint for another fingerprint was discarded on the way)."""
    row = _checkpoint_row(conn, name)
    if row is None:
        return None, False
    if row[1] != fingerprint:
        discard_checkpoint(conn, name)
        return None, True
    return _checkpoint(conn, row[0], row[2], row[3], row[4], name, fingerprint), False


def start_checkpoint(conn: sqlite3.Connection, name: str, path: str, fingerprint: str,
                     chunks: list[str], pages: list | None, words: int) -> dict:
    """Write the parts of a document, none of them embedded yet, in one
    transaction. The parts are stored rather than cut again on resume, so the
    vectors always belong to exactly these texts, whatever the tokenizer of a
    later run says."""
    spans = pages or [None] * len(chunks)
    with conn:
        conn.execute("DELETE FROM index_checkpoints WHERE name = ?", (name,))
        token = secrets.token_hex(16)
        cur = conn.execute("INSERT INTO index_checkpoints (name, path, fingerprint, words, paged, started, token) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (name, path, fingerprint, words, int(pages is not None), time.strftime("%Y-%m-%d %H:%M"),
                            token))
        cp_id = cur.lastrowid
        conn.executemany("INSERT INTO checkpoint_parts (checkpoint_id, ord, text, page, page_end) "
                         "VALUES (?, ?, ?, ?, ?)",
                         [(cp_id, i, text, *(span or (None, None))) for i, (text, span) in enumerate(zip(chunks, spans))])
    return _checkpoint(conn, cp_id, words, int(pages is not None), token, name, fingerprint)


def embed_pending(conn: sqlite3.Connection, cp: dict, client, progress=None) -> None:
    """Embed the parts of a checkpoint that have no vector yet, EMBED_BATCH at
    a time, committing each batch on its own. progress(done, total) counts the
    parts done before this run too."""
    owner = (cp["id"], cp["token"])
    pending = conn.execute("SELECT ord, text FROM checkpoint_parts WHERE checkpoint_id = ? AND vec IS NULL "
                           f"AND {OWNED} ORDER BY ord", (cp["id"], *owner)).fetchall()
    done = cp["total"] - len(pending)
    for i in range(0, len(pending), EMBED_BATCH):
        batch = pending[i:i + EMBED_BATCH]
        vectors = client.embed_documents([text for _, text in batch])
        if len(vectors) != len(batch):
            raise ValueError("the embedding server returned an incomplete batch")
        with conn:
            cur = conn.executemany("UPDATE checkpoint_parts SET vec = ? WHERE checkpoint_id = ? AND ord = ? "
                                   f"AND {OWNED}",
                                   [(to_blob(vec), cp["id"], ord_, *owner) for (ord_, _), vec in zip(batch, vectors)])
            if cur.rowcount != len(batch):
                raise ValueError(DROPPED)
        done += len(batch)
        cp["done"] = done
        if progress:
            progress(done, cp["total"])


def checkpoint_parts(conn: sqlite3.Connection, cp: dict) -> tuple[list[str], list | None, list[bytes]]:
    """The texts, page spans (None for a document without pages) and vectors
    of a finished checkpoint, ready for add_document."""
    rows = conn.execute("SELECT text, vec, page, page_end FROM checkpoint_parts WHERE checkpoint_id = ? "
                        f"AND {OWNED} ORDER BY ord", (cp["id"], cp["id"], cp["token"])).fetchall()
    if len(rows) != cp["total"]:
        raise ValueError(DROPPED)
    if any(vec is None for _, vec, _, _ in rows):
        raise ValueError("some parts have not been embedded yet")
    spans = [(page, end) for _, _, page, end in rows] if cp["paged"] else None
    return [r[0] for r in rows], spans, [r[1] for r in rows]


def unfinished_imports(conn: sqlite3.Connection) -> list[dict]:
    """The imports that were stopped before the end: name, parts done, parts."""
    try:
        rows = conn.execute("SELECT name, COUNT(vec), COUNT(checkpoint_parts.ord), path FROM index_checkpoints "
                            "LEFT JOIN checkpoint_parts ON checkpoint_id = index_checkpoints.id "
                            "GROUP BY index_checkpoints.id ORDER BY name").fetchall()
    except sqlite3.OperationalError:        # a read-only store from before checkpoints
        return []
    return [{"name": n, "done": d, "total": t, "path": p} for n, d, t, p in rows]


def list_documents(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT name, path, added, words, chunks FROM docs ORDER BY added, name").fetchall()
    return [dict(zip(("name", "path", "added", "words", "chunks"), r)) for r in rows]


def forget(conn: sqlite3.Connection, name: str | None = None, everything: bool = False) -> int:
    """Remove one document (by name) or all of them; returns how many."""
    if everything:
        n = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        conn.execute("DELETE FROM docs")
        conn.execute("DELETE FROM meta")
        conn.execute("DELETE FROM index_checkpoints")
    else:
        n = conn.execute("DELETE FROM docs WHERE name = ?", (name,)).rowcount
        conn.execute("DELETE FROM index_checkpoints WHERE name = ?", (name,))
    conn.commit()
    return n


# math.sumprod came with Python 3.12 and computes a dot product in C. The
# chat scans every part of every Knowledge Pack for each question: with four
# Knowledge Packs installed it took the scan on a development laptop from
# 128 to 93 ms, with the same results (270 questions, both search models).
_sumprod = getattr(math, "sumprod", None)


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _scored(conn: sqlite3.Connection, qvec, doc: str | None = None):
    """Every part's cosine score and where it is, one at a time and without its
    text, so a search holds only what it keeps."""
    dot = _sumprod or _dot
    q = array.array("f", qvec)
    qn = math.sqrt(sum(x * x for x in q)) or 1.0
    sql = ("SELECT chunks.id, chunks.ord, docs.name, docs.chunks, chunks.vec, chunks.page, chunks.page_end "
           "FROM chunks JOIN docs ON docs.id = chunks.doc_id")
    params: tuple = ()
    if doc:
        sql += " WHERE docs.name = ?"
        params = (doc,)
    for chunk_id, ord_, name, total, blob, page, page_end in conn.execute(sql, params):
        v = from_blob(blob)
        if len(v) == len(q):
            yield dot(q, v) / qn, chunk_id, ord_, name, total, page, page_end


def _hit(conn: sqlite3.Connection, row: tuple) -> dict:
    score, chunk_id, ord_, name, total, page, page_end = row
    text = conn.execute("SELECT text FROM chunks WHERE id = ?", (chunk_id,)).fetchone()[0]
    return {"text": text, "ord": ord_, "doc": name, "of": total, "score": score,
            "page": page, "page_end": page_end}


def _tallied(rows, tally: list | None):
    """The rows as they come, adding each score to tally ([sum, count]): what
    an ordinary part scores against this question, for free, since a search
    reads every part anyway. See stand()."""
    if tally is None:
        yield from rows
        return
    for row in rows:
        tally[0] += row[0]
        tally[1] += 1
        yield row


def search(conn: sqlite3.Connection, qvec, top: int = TOP_K, doc: str | None = None,
           tally: list | None = None) -> list[dict]:
    """The `top` chunks closest to qvec (cosine), each with its document name,
    position and score. A few thousand chunks is a fraction of a second in
    plain Python; that is the whole vector store. Equal scores keep their order
    in the store."""
    best = heapq.nsmallest(top, enumerate(_tallied(_scored(conn, qvec, doc), tally)),
                           key=lambda pair: (-pair[1][0], pair[0]))
    return [_hit(conn, row) for _, row in best]


def best_per_document(conn: sqlite3.Connection, qvec, top: int = TOP_K, tally: list | None = None) -> list[dict]:
    """The closest part of each of the `top` closest documents. However many
    parts of one long document match, the others keep their places."""
    best: dict[str, tuple] = {}
    for row in _tallied(_scored(conn, qvec), tally):
        if row[3] not in best or row[0] > best[row[3]][0]:
            best[row[3]] = row
    return [_hit(conn, row) for row in sorted(best.values(), key=lambda row: -row[0])[:top]]


# ------------------------------------------------------- text and chunking

def extract_pages(path: str, lang: str = "eng") -> tuple[list[str], bool]:
    """The text of a file and whether it has real pages: PDFs through
    pdftotext, one string per page (it ends every page with a form feed),
    text files as they are, .docx through its XML, images through tesseract
    (the documents workflow installs both tools); those three are one string
    and no pages. Raises RuntimeError naming the missing tool."""
    suffix = os.path.splitext(path)[1].lower()
    if suffix in TEXT_SUFFIXES or suffix == "":
        with open(path, encoding="utf-8", errors="replace") as fh:
            return [fh.read()], False
    if suffix == ".pdf":
        if not shutil.which("pdftotext"):
            raise RuntimeError("pdftotext is not installed (package poppler); ai-2 workflow install documents")
        out = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True,
                             check=True).stdout
        pages = out.split("\f")
        if len(pages) > 1 and pages[-1] == "":
            pages.pop()             # the form feed after the last page
        return pages, True
    if suffix == ".docx":
        import re
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n\n", xml)      # a Word paragraph is a paragraph
        return [re.sub(r"<[^>]+>", "", xml)], False
    if suffix in IMAGE_SUFFIXES:
        if not shutil.which("tesseract"):
            raise RuntimeError("tesseract is not installed; ai-2 workflow install documents")
        return [subprocess.run(["tesseract", path, "-", "-l", lang], capture_output=True, text=True,
                               check=True).stdout], False
    raise RuntimeError(f"unsupported file type {suffix or '(none)'}: text, PDF, DOCX or an image (scan)")


def extract_text(path: str, lang: str = "eng") -> str:
    """Plain text of a file (extract_pages without the page split)."""
    return "\n".join(extract_pages(path, lang)[0])


def chunk_ranges(n_words: int, size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[tuple[int, int]]:
    """(start, end) word positions of windows of `size` words that overlap by
    `overlap`, so a sentence cut at a boundary still appears whole in one."""
    step = max(1, size - overlap)
    out = []
    for start in range(0, n_words, step):
        out.append((start, min(start + size, n_words)))
        if start + size >= n_words:
            break
    return out


def chunk_words(text: str, size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    words = text.split()
    return [" ".join(words[s:e]) for s, e in chunk_ranges(len(words), size, overlap)]


def fit_ranges(words: list[str], ranges: list[tuple[int, int]], count_tokens, limit: int) -> list[tuple[int, int]]:
    """Every range at or under `limit` tokens as the server counts its text
    (with the document prefix included by the caller's counter); a long one is
    split in halves until it fits. Non-causal models refuse inputs above
    n_ubatch. Order is kept."""
    out = []
    stack = list(reversed(ranges))
    while stack:
        s, e = stack.pop()
        if e - s < 2 or count_tokens(" ".join(words[s:e])) <= limit:
            out.append((s, e))      # fits, or one huge word the server will refuse anyway
            continue
        mid = (s + e) // 2
        stack.append((mid, e))
        stack.append((s, mid))
    return out


def fit_chunks(chunks: list[str], count_tokens, limit: int) -> list[str]:
    out = []
    for c in chunks:
        words = c.split()
        out += [" ".join(words[s:e]) for s, e in fit_ranges(words, [(0, len(words))], count_tokens, limit)] or [c]
    return out


def make_chunks(pages: list[str], paged: bool, count_tokens, limit: int,
                size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> tuple[list[str], list | None, int]:
    """The chunks of a document ready to embed: their texts, a (first, last)
    page pair per chunk when the document has pages (else None), and the word
    count. Windows run across page breaks, so a sentence that continues on the
    next page stays whole; its chunk then names both pages."""
    words: list[str] = []
    page_of: list[int] = []
    starts: list[bool] = []             # True where a word begins a paragraph
    for number, page in enumerate(pages, 1):
        # A page break is not a paragraph break: a sentence runs across it.
        # pdftotext's whitespace around a form feed says nothing reliable, so
        # the text decides: the new page begins a paragraph when the last word
        # before it closed a sentence, and continues one when it did not.
        begins = not words or words[-1][-1:] in _SENTENCE_END
        for para in _BLANK_LINE.split(page):
            para_words = para.split()
            if not para_words:
                continue
            words += para_words
            page_of += [number] * len(para_words)
            starts += [begins] + [False] * (len(para_words) - 1)
            begins = True
    ranges = fit_ranges(words, chunk_ranges(len(words), size, overlap), count_tokens, limit) if words else []
    texts = [_with_breaks(words, starts, s, e) for s, e in ranges]
    spans = [(page_of[s], page_of[e - 1]) for s, e in ranges] if paged else None
    return texts, spans, len(words)


_BLANK_LINE = re.compile(r"\n[ \t\r\f\v]*\n")
_SENTENCE_END = set(".!?:;\"'”’)]»")
PARAGRAPH = "\n\n"


def _with_breaks(words: list[str], starts: list[bool], s: int, e: int) -> str:
    """The words of one part, a blank line where a paragraph began. Until
    0.18.6 a part was its words joined by spaces, so a document read back as
    one unbroken block however it had been written (Rafael on the 2011 laptop,
    2026-09-18: "it looks like everything is 1 line"). The breaks live in the
    stored text and nowhere else: what is EMBEDDED is `flat(text)`, which is
    exactly the old text, so vectors, retrieval and every measured score are
    unchanged, and the pack format is still 1."""
    out = [words[s]] if s < e else []
    for i in range(s + 1, e):
        out.append((PARAGRAPH if starts[i] else " ") + words[i])
    return "".join(out)


def flat(text: str) -> str:
    """A part's text with its paragraph breaks taken out: what the embedder
    sees, what a token count is taken of, and what a chat model is handed."""
    return " ".join(text.split())


def paragraphs(text: str) -> list[str]:
    """The paragraphs of a stored part, each as one line."""
    return [flat(p) for p in _BLANK_LINE.split(text) if p.strip()]


def wrap_paragraphs(text: str, width: int, indent: str = "") -> str:
    """Stored text for the screen: every paragraph wrapped on its own, a blank
    line between them."""
    import textwrap
    return "\n\n".join(textwrap.fill(p, width=width, initial_indent=indent, subsequent_indent=indent)
                       for p in paragraphs(text))


def cite(hit: dict, with_collection: bool = False) -> str:
    """Where an excerpt comes from, the way a person looks it up: the section's
    heading when the hit names one, else the PDF page (or pages) when the
    document has them, else the part number; prefixed with the collection when
    several were searched."""
    name = f"{hit['collection']}/{hit['doc']}" if with_collection and hit.get("collection") else hit["doc"]
    if hit.get("section"):          # what is shown is a section of the topic, under its own heading
        return f"{name}, {hit['section']}"
    page, end = hit.get("page"), hit.get("page_end")
    if page:
        return f"{name}, page {page}" if not end or end == page else f"{name}, pages {page}-{end}"
    return f"{name}, part {hit['ord'] + 1} of {hit['of']}"


def search_collections(stores: dict[str, sqlite3.Connection], qvec, top: int = TOP_K,
                       doc: str | None = None) -> list[dict]:
    """search() over several stores built with the same embedding model (so
    their scores compare), merged; each hit names its collection."""
    hits, tally = [], [0.0, 0]
    for name, conn in stores.items():
        for h in search(conn, qvec, top=top, doc=doc, tally=tally):
            h["collection"] = name
            hits.append(h)
    hits.sort(key=lambda h: -h["score"])
    return stand(hits[:top], tally)


def group_by_model(models: dict[str, str]) -> dict[str, list[str]]:
    """Collections by the embedding model that built them, from {name: model}.
    Only collections in one group can share a question vector."""
    groups: dict[str, list[str]] = {}
    for name, model_id in models.items():
        groups.setdefault(model_id, []).append(name)
    return groups


# A group's results can only be weighed against another group's when enough
# parts were read to know what an ordinary part scores.
STANDING_MIN_PARTS = 50
# A group whose best result stands below this share of the best group's waits
# until that group has shown everything it found. In the measurement stand()
# describes, a group with nothing on the subject reached at most 0.81 of the
# other, and two groups that both held the answer were at 0.88 or closer.
STANDING_KEEPS_PACE = 0.85


def stand(hits: list[dict], tally: list) -> list[dict]:
    """Gives each hit its `standing`: how far its score rises above what an
    ordinary part of these collections scores against the same question
    (tally, from _tallied), as a share of the room there was to rise. Raw
    scores of two embedding models do not compare, this does well enough to
    tell a group that found the answer from one that found nothing. Measured
    on the 4 GB reference laptop on 2026-11-22 with 27 questions in Spanish
    and English over 2,600 parts: the right document stood at 0.40 to 0.68,
    the best part of a group with nothing on the subject at 0.13 to 0.40,
    and in every question the group holding the answer stood highest. With
    few parts there is no ordinary score to speak of, and the hits get none."""
    total, count = tally
    if count < STANDING_MIN_PARTS:
        return hits
    ordinary = total / count
    if ordinary >= 1.0:
        return hits
    for h in hits:
        h["standing"] = (h["score"] - ordinary) / (1.0 - ordinary)
    return hits


def _in_turn(groups: list[list[dict]]) -> list[dict]:
    merged = []
    for i in range(max((len(g) for g in groups), default=0)):
        merged.extend(g[i] for g in groups if i < len(g))
    return merged


def interleave(groups: list[list[dict]]) -> list[dict]:
    """One from each group in turn. Scores from two embedding models do not
    compare, so neither group may crowd the other out of the top results.
    The exception is a group that plainly found nothing: a question in
    Spanish put to the packs of the English model used to take the first
    place, and every other one, with whatever stood nearest (the secret key
    of a wallet, for a question about the encomienda, 2026-11-22). When the
    hits carry a standing (see stand()), the group standing highest goes
    first, and a group whose best stands well below it comes after all of
    the others' results. A group with no standing takes its turn as before."""
    groups = [g for g in groups if g]
    leads = [g[0].get("standing") for g in groups]
    known = [s for s in leads if s is not None]
    best = max(known, default=0.0)
    if best <= 0.0:
        return _in_turn(groups)
    front, back = [], []
    for g, s in zip(groups, leads):
        if s is None or s >= STANDING_KEEPS_PACE * best:
            front.append((best if s is None else s, g))
        else:
            back.append((s, g))
    front.sort(key=lambda pair: -pair[0])        # stable: equal standings keep their order
    back.sort(key=lambda pair: -pair[0])
    return _in_turn([g for _, g in front]) + _in_turn([g for _, g in back])


def closest_documents(stores: dict[str, sqlite3.Connection], qvec, top: int = TOP_K,
                      tally: list | None = None, failed: dict | None = None) -> list[dict]:
    """best_per_document() over several stores built with the same embedding
    model, merged: for a person reading results, because the rest of a document
    is one step away and its parts would fill every slot. A caller that wants
    to know what every part scored passes `tally`, a list [0.0, 0], and finds
    in it the sum of the scores and how many parts were read. With `failed`, a
    dict, a damaged store is named there with what was wrong and counts for
    nothing, instead of ending the search of the others."""
    hits = []
    tally = [0.0, 0] if tally is None else tally
    for name, conn in stores.items():
        so_far = list(tally)
        try:
            found = best_per_document(conn, qvec, top=top, tally=so_far)
        except DAMAGED as exc:
            if failed is None:
                raise
            failed[name] = exc
            continue
        tally[:] = so_far
        for h in found:
            h["collection"] = name
            hits.append(h)
    hits.sort(key=lambda h: -h["score"])
    return stand(hits[:top], tally)


def pick_embedder_group(models: dict[str, list[str]], preferred: str | None,
                        chunks: dict[str, int]) -> str:
    """Which embedding model a search across collections uses when they were
    built with different ones (a question is embedded once): the one this
    computer would index with, when some collection has it, else the model
    behind the most parts."""
    if preferred in models:
        return preferred
    return max(models, key=lambda m: (sum(chunks[n] for n in models[m]), m))


# ------------------------------------------------------- the servers' side

class EmbedClient:
    """Talks to a llama-server started with --embeddings."""

    def __init__(self, url: str, model: dict):
        self.url = url.rstrip("/")
        self.model = model

    def _post(self, path: str, payload: dict, timeout: float = 3600):
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def ntokens(self, text: str) -> int:
        return len(self._post("/tokenize", {"content": text}, timeout=120)["tokens"])

    def embed(self, texts: list[str], batch: int = 8, progress=None) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), batch):
            r = self._post("/v1/embeddings", {"input": texts[i:i + batch]})
            out += [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]
            if progress:
                progress(len(out), len(texts))
        return out

    def embed_documents(self, chunks: list[str], progress=None) -> list[list[float]]:
        # batches of 4: on the reference laptops a part takes 10-20 s, and the
        # progress line should move more often than every two minutes
        p = self.model.get("prefix_document", "")
        # flat(): paragraph breaks are for people. The model gets the same
        # string it always got, so a rebuilt pack has the same vectors.
        return self.embed([p + flat(c) for c in chunks], batch=EMBED_BATCH, progress=progress)

    def embed_query(self, question: str) -> list[float]:
        return self.embed([self.model.get("prefix_query", "") + question])[0]

    def token_limit(self) -> int:
        return int(self.model.get("ctx", 512)) - 8


def _tokens(text: str) -> list[list]:
    """[word, begins_a_paragraph] for every word of a stored part."""
    out: list[list] = []
    first = True
    for para in _BLANK_LINE.split(text):
        para_words = para.split()
        if not para_words:
            continue
        out += [[w, (not first) and j == 0] for j, w in enumerate(para_words)]
        first = False
    return out


_ENDS_SENTENCE = re.compile(r"[.!?…:][\"'”’»)\]]*$")
FINISH_WORDS = 60
# Where a sentence begins, looking back: a colon introduces what follows it, so it is not one.
_ENDS_STATEMENT = re.compile(r"[.!?…][\"'”’»)\]]*$")
BEGIN_WORDS = 60
_LIST_NUMBER = re.compile(r"\(?\d{1,3}[.)]$")


def _source_name(item: str) -> bool:
    """One name in a source note: a single word with a digit, a dot inside it
    or two capitals (S1, USDA, FoodSafety.gov), which a word of a sentence
    does not have."""
    return (bool(item) and not any(c.isspace() for c in item)
            and (any(c.isdigit() for c in item) or "." in item[1:-1] or sum(c.isupper() for c in item) >= 2))


# The heading a topic of a Knowledge Pack may put over its short answer. All
# of them are tried on every Knowledge Pack, whatever its language, because
# one may hold topics in more than one.
SHORT_ANSWER_HEADINGS = {"en": "SHORT ANSWER", "es": "RESPUESTA CORTA", "de": "KURZE ANTWORT"}
SHORT_ANSWER_WORDS = 150   # above this it is not a short answer; the longest published one has 124
HEADING_WORDS = 12


def is_heading(paragraph: str) -> bool:
    """A heading the way the Knowledge Packs write one: a paragraph of its
    own, in capitals, a few words, with no full stop at the end."""
    letters = paragraph.replace("ß", "")    # German capitals may keep it, and its upper() is "SS"
    return (any(c.isalpha() for c in paragraph) and letters == letters.upper()
            and len(paragraph.split()) <= HEADING_WORDS
            and not paragraph.rstrip().endswith((".", ":", ";", ",")))


def _joined(parts: list[str], max_overlap: int = 40
            ) -> tuple[list[str], list[tuple[int, int]], list[tuple[int, int]], list[int]]:
    """join_paragraphs(), keeping where everything lies: the paragraphs, the
    (first, last) word of each paragraph, the (first, last) word of each part,
    and the first word of each part that shares no words with the part before
    it, words counted over the joined text. At such a word nothing says
    whether a paragraph began there, and it is joined to the one before."""
    toks: list[list] = []
    part_spans: list[tuple[int, int]] = []
    blind: list[int] = []
    for part in parts:
        new = _tokens(part)
        start = len(toks)
        if toks:
            if new:
                blind.append(start)
            for n in range(min(max_overlap, len(toks), len(new)), 0, -1):
                if [t[0] for t in toks[-n:]] == [t[0] for t in new[:n]]:
                    for i in range(n):
                        toks[-n + i][1] = toks[-n + i][1] or new[i][1]
                    new = new[n:]
                    start = len(toks) - n
                    blind.pop()
                    break
        toks += new
        part_spans.append((start, len(toks) - 1))
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    current: list[str] = []
    begin = 0
    for i, (word, begins) in enumerate(toks):
        if begins and current:
            out.append(" ".join(current))
            spans.append((begin, i - 1))
            current, begin = [], i
        current.append(word)
    if current:
        out.append(" ".join(current))
        spans.append((begin, len(toks) - 1))
    return out, spans, part_spans, blind


def join_paragraphs(parts: list[str], max_overlap: int = 40) -> list[str]:
    """A run of consecutive parts as the paragraphs they came from, each one
    line. Consecutive parts overlap by about twenty words (that is what keeps a
    sentence whole in at least one part), so the repeated words are dropped at
    the seam rather than printed twice. Whether the first word of a part began
    a paragraph is not stored with that part, but the part before it holds the
    same word mid-text with its break, so the two are merged."""
    return _joined(parts, max_overlap)[0]


def join_parts(parts: list[str], max_overlap: int = 40, width: int = 70) -> str:
    """The same, wrapped for a screen of `width` columns with a blank line
    between paragraphs."""
    import textwrap
    return "\n\n".join(textwrap.fill(p, width=width) for p in join_paragraphs(parts, max_overlap))


def parts_around(conn: sqlite3.Connection, doc_name: str, ord_: int, radius: int,
                 whole_up_to: int = 12) -> tuple[list[str], int, int, int]:
    """The parts of a document around one of them: (texts, first, last, total),
    positions counted from 0. A short document comes back whole, because a
    window onto five parts is just the document with pieces missing."""
    rows = conn.execute("SELECT chunks.ord, chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                        "WHERE docs.name = ? ORDER BY chunks.ord", (doc_name,)).fetchall()
    total = len(rows)
    if total == 0:
        return [], 0, 0, 0
    if total <= whole_up_to:
        first, last = 0, total - 1
    else:
        first, last = max(0, ord_ - radius), min(total - 1, ord_ + radius)
    return [text for o, text in rows if first <= o <= last], first, last, total


def short_answer(conn: sqlite3.Connection, doc_name: str, max_words: int = SHORT_ANSWER_WORDS) -> dict | None:
    """The short answer a topic carries under its own heading (see
    SHORT_ANSWER_HEADINGS), or None: {"heading", "text" (its paragraphs, a
    blank line between them), "first", "last" (the parts the heading and its
    text lie in, counted from 0)}. It runs to the next heading or to the end
    of the topic. Parts are cut by word count, so the section is found in the
    topic joined back together, not in any one part. None when the topic has
    no such heading, has it more than once, has nothing under it, what is
    under it is longer than max_words, or a part that shares no words with the
    part before it begins inside it (the next heading may be hidden there).
    Nothing can then be said to be the short answer, and the caller shows what
    it showed before."""
    rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                        "WHERE docs.name = ? ORDER BY chunks.ord", (doc_name,)).fetchall()
    paras, spans, part_spans, blind = _joined([r[0] for r in rows])
    at = [i for i, p in enumerate(paras) if p in SHORT_ANSWER_HEADINGS.values()]
    if len(at) != 1:
        return None
    start = at[0]
    end = start + 1
    while end < len(paras) and not is_heading(paras[end]):
        end += 1
    body = paras[start + 1:end]
    if not body or sum(len(p.split()) for p in body) > max_words:
        return None
    first_word, last_word = spans[start][0], spans[end - 1][1]
    if any(first_word < word <= last_word for word in blind):
        return None
    touched = [k for k, (a, b) in enumerate(part_spans) if a <= last_word and b >= first_word]
    return {"heading": paras[start], "text": PARAGRAPH.join(body), "first": touched[0], "last": touched[-1]}


def finish_sentence(conn: sqlite3.Connection, hit: dict) -> str:
    """A result's text for a person, ending where its sentence ends. Parts are
    cut by word count, so one can stop at "Do not try". The rest comes from the
    next part, here and not in the pack: stored parts are what was embedded, and
    the model's excerpts stay as they are. A sentence that does not end within
    FINISH_WORDS, or a part with no next one, stays as stored."""
    text = hit["text"]
    words = text.split()
    if not words or _ENDS_SENTENCE.search(words[-1]):
        return text
    row = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                       "WHERE docs.name = ? AND chunks.ord = ?", (hit["doc"], hit["ord"] + 1)).fetchone()
    if row is None:
        return text
    new = _tokens(row[0])
    for n in range(min(40, len(words), len(new)), 0, -1):       # the overlap, see join_paragraphs
        if words[-n:] == [t[0] for t in new[:n]]:
            new = new[n:]
            break
    added: list[str] = []
    for word, begins in new[:FINISH_WORDS]:
        if begins:                  # the paragraph ended with no full stop, a heading or a list line
            return " ".join([text, *added]) if added else text
        added.append(word)
        if _ENDS_SENTENCE.search(word):
            return " ".join([text, *added])
    return text


def begin_sentence(conn: sqlite3.Connection, hit: dict) -> str:
    """The words to put before a result's text so that it begins where its
    first sentence begins, or "". Parts are cut by word count, so one can begin
    at "cheeses must be thrown out" with "Soft" left in the part before it,
    and the word that went missing is the one that says which food, how long
    or whether at all. The words come from the part before, here and not in
    the pack, as in finish_sentence(). They never cross a paragraph, so a
    heading or another list line is never pulled in, and a colon does not
    begin a sentence: "Throw out: a, b, c" is shown from "Throw out". A number
    that opens a list line ("3.") comes with its line, and a source note that
    closes the sentence before is left with it (_after_source_note). A sentence
    that began more than BEGIN_WORDS before, or a part that shares no words with the one
    before it, stays as stored."""
    words = hit["text"].split()
    if not words or hit["ord"] <= 0:
        return ""
    row = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                       "WHERE docs.name = ? AND chunks.ord = ?", (hit["doc"], hit["ord"] - 1)).fetchone()
    if row is None:
        return ""
    before = _tokens(row[0])
    at = None
    for n in range(min(40, len(words), len(before)), 0, -1):    # the overlap, see join_paragraphs
        if [t[0] for t in before[-n:]] == words[:n]:
            at = len(before) - n
            break
    if at is None or before[at][1]:         # nothing shared, or the part begins a paragraph
        return ""
    added: list[str] = []
    while at > 0:
        word, begins = before[at - 1]
        if _ENDS_STATEMENT.search(word):
            if begins and _LIST_NUMBER.match(word):     # "3." opens the list line the sentence is in
                return " ".join([word, *added])
            return " ".join(_after_source_note(conn, hit["doc"], added))
        if len(added) >= BEGIN_WORDS:
            return ""
        added.insert(0, word)
        at -= 1
        if begins:
            return " ".join(added)
    # the first word of the part before: only that of the first part is known to begin anything
    return " ".join(added) if hit["ord"] == 1 else ""


def _after_source_note(conn: sqlite3.Connection, doc_name: str, words: list[str]) -> list[str]:
    """The words without a source note that opens them. After a full stop
    ("... or colder. [USDA, CDC] Small packages") such a note names the source
    of the sentence it follows, and before the next one it would name the
    wrong one. Anything else in square brackets is kept, because it may be
    what limits the sentence ("[For adults only] Use the blue form."), and
    so is a note that cannot be told apart. A source note is taken to be one
    that has the shape of names and not of words (every item between commas
    is one word with a digit, a dot inside it or two capitals: S1, USDA,
    FoodSafety.gov) and that the topic uses more than once, as written. A
    note that is not closed within these words runs into the stored part,
    which is then shown with its note whole."""
    if not words or not words[0].startswith("["):
        return words
    end = next((i for i, word in enumerate(words) if "]" in word), None)
    if end is None:
        return words
    note = " ".join(words[:end + 1])
    items = [item.strip() for item in note[1:-1].split(",")]
    if not note.endswith("]") or not all(_source_name(item) for item in items):
        return words
    rows = conn.execute("SELECT chunks.text FROM chunks JOIN docs ON docs.id = chunks.doc_id "
                        "WHERE docs.name = ? ORDER BY chunks.ord", (doc_name,)).fetchall()
    topic = " ".join(join_paragraphs([r[0] for r in rows]))
    return words[end + 1:] if topic.count(note) > 1 else words


def whole_sentences(conn: sqlite3.Connection, hit: dict) -> str:
    """A result's text for a person: from where its first sentence begins
    (begin_sentence) to where its last one ends (finish_sentence). What is
    stored, embedded and given to a model stays as it is."""
    text = finish_sentence(conn, hit)
    first = begin_sentence(conn, hit)
    return f"{first} {text}" if first else text


def choose_embedder(ram_mib: int, catalog: list[dict] | None = None) -> dict | None:
    """The embedder for a new index on this machine: the multilingual one when
    its measured peak fits next to the OS headroom, else the largest that
    fits, else None."""
    budget = max(0, ram_mib - RAM_HEADROOM_MIB)
    fits = [m for m in (catalog or embedding_models()) if m["ram_peak_mb"] <= budget]
    if not fits:
        return None
    multi = [m for m in fits if m.get("multilingual")]
    return max(multi or fits, key=lambda m: m["params_b"])


def choose_answer_model(present: list[dict], ram_mib: int, score: dict | None) -> dict | None:
    """The chat model `ai-2 doc ask` answers with. Not the speed recommendation:
    on rafaminu-pc that is the 270M starter, which cannot read excerpts at all
    (it answered a question about the Constitution with "I am programmed to be
    a safe and helpful AI assistant", 2026-09-14) while Qwen2.5 0.5B on the
    same disk can. So, the largest model on disk that may start on this RAM
    (models.fit_for_ram) and is estimated from the AI Score to generate at least
    ANSWER_MIN_TG tok/s; failing that the largest of those; without a score the
    same; None when none may start. `present` is the chat catalog filtered to
    files on disk."""
    from .models import estimate_tps
    fits = fit_for_ram(present, ram_mib)
    if not fits:
        return None
    if score and score.get("tg_tps"):
        fast = [m for m in fits
                if estimate_tps(float(score["tg_tps"]), float(score.get("bench_params_b") or 0.5),
                                float(m["params_b"])) >= ANSWER_MIN_TG]
        if fast:
            return max(fast, key=lambda m: m["params_b"])
    return max(fits, key=lambda m: m["params_b"])


def estimate_tokens(text: str) -> int:
    """Rough token count for the prefill gate (about 3 characters per token in
    Spanish and German, more in English); only the order of magnitude matters."""
    return len(text) // 3 + 1


def prefill_seconds(n_tokens: int, score: dict | None, model: dict | None) -> float | None:
    """How long the local chat model needs to read a prompt of n_tokens, from
    the stored AI Score's measured prompt speed scaled by the linear rule the
    recommender uses (speed falls with parameter count). None when unknown."""
    if not score or not model:
        return None
    pp = float(score.get("pp_tps") or 0)
    if pp <= 0:
        return None
    est = pp * float(score.get("bench_params_b") or 0.5) / float(model["params_b"])
    return n_tokens / est if est > 0 else None


def build_messages(question: str, hits: list[dict], system: str = SYSTEM_PROMPT) -> list[dict]:
    """Question first, excerpts, then the instruction last (small models attend
    to the end): the shape measured above."""
    excerpts = "\n\n".join(f"[{i}] ({cite(h)})\n{flat(h['text'])}" for i, h in enumerate(hits, 1))
    user = (f"Question: {question}\n\nExcerpts from my documents:\n\n{excerpts}\n\n"
            f"Answer the question \"{question}\" in one or two complete sentences, in the language of the "
            "question, citing the excerpt you used as [1] or [2]. If the excerpts do not contain the answer, say so.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
