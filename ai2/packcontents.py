"""Find in titles: which topics of some Knowledge Packs a few typed words name,
with no search model. It compares text and nothing else. The caller says which
topics may be looked at and hands them over as rows; nothing here opens a file,
lists a collection or knows what is installed.

A topic is found by its title, or by a search term its author wrote in a
paragraph right after the title ("Search terms: burn, scald, hot oil"). Which
label opens that paragraph is for the Knowledge Pack to say, in its manifest
(`search_terms_labels`): AI-2 keeps no list of labels or of languages.
"""

from __future__ import annotations

from typing import NamedTuple
import unicodedata

LABELS_MAX = 16             # labels one Knowledge Pack may declare
LABEL_MAX = 80              # characters of one label
TERMS_MAX = 64              # terms read from one topic
TERM_MAX = 120              # characters of one term
QUERY_MAX = 200             # characters of what was typed that are looked at

EXACT, WORDS, TERM = 0, 1, 2            # how a topic was found, best first


def labels_problem(labels: object) -> str | None:
    """What is wrong with a declaration of search term labels, None when it
    can be used: a list of distinct labels, each one line with no colon,
    spelled as in the topics."""
    if not isinstance(labels, list) or not labels:
        return "search_terms_labels is not a list with at least one label"
    if len(labels) > LABELS_MAX:
        return f"search_terms_labels has more than {LABELS_MAX} labels"
    for label in labels:
        if not isinstance(label, str) or not label.strip() or label != label.strip():
            return f"search term label {label!r} is empty or has spaces around it"
        if len(label) > LABEL_MAX or ":" in label or any(unicodedata.category(c)[0] == "C" or c in "\u2028\u2029"
                                                         for c in label):
            return f"search term label {label!r} must be one short line without a colon"
    if len(set(labels)) != len(labels):
        return "a search term label is listed twice"
    return None


def clean(text: str) -> str:
    """Text as it is compared: composed, without case, spaces single. Accents
    and letters such as ñ stay what they are."""
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", " ".join(str(text).split())).casefold())
    return " ".join(folded.split())


def words(text: str) -> list[str]:
    """The whole words of cleaned text: runs of letters, marks and digits.
    Everything else stands between words. A script written without spaces
    gives one long word, so it is found whole or not at all."""
    out, word = [], []
    for char in clean(text):
        if unicodedata.category(char)[0] in "LMN":
            word.append(char)
        elif word:
            out.append("".join(word))
            word = []
    if word:
        out.append("".join(word))
    return out


def terms(paragraphs: list[str], labels: list[str], finished: bool = True) -> list[str]:
    """The author's search terms of one topic, from its paragraphs with the
    title first. Only the paragraph right after the title counts, and only
    when it opens with one of the labels, spelled exactly, and a colon.
    `finished` is False when that paragraph may go on beyond what was read:
    its last term is then left out, because half a term is another term."""
    if len(paragraphs) < 2 or not labels:
        return []
    paragraph = paragraphs[1]
    label = next((x for x in labels if paragraph.startswith(x + ":")), None)
    if label is None:
        return []
    pieces = paragraph[len(label) + 1:].split(",")
    if not finished:
        pieces = pieces[:-1]
    elif pieces and pieces[-1].rstrip().endswith("."):
        pieces[-1] = pieces[-1].rstrip()[:-1]
    found = []
    for piece in pieces:
        term = " ".join(piece.split())
        if term and len(term) <= TERM_MAX and term not in found:
            found.append(term)
    return found[:TERMS_MAX]


class Row(NamedTuple):
    """One topic that may be looked at. `key` and `document` say which one it
    is and are never compared with what was typed."""
    key: str                # which Knowledge Pack, as the caller tells them apart
    pack: str               # its title
    document: str
    title: str              # as shown
    first: str              # its whole first line, where the title shown is a shortened one
    terms: tuple = ()


class Match(NamedTuple):
    rank: int
    row: Row
    term: str | None = None             # the author's term that found it, for a TERM match


def find(query: str, rows: list[Row]) -> list[Match]:
    """The topics that the typed words name, best first, each once: the whole
    title, then every typed word as a whole word of the title, then every
    typed word as a whole word of ONE search term. Never part of a word, and
    never words gathered from two terms."""
    asked = clean(query[:QUERY_MAX])
    wanted = words(asked)
    if not wanted:
        return []
    need = set(wanted)
    found = []
    for row in rows:
        titles = {clean(row.title), clean(row.first)} - {""}
        if asked in titles or any(words(title) == wanted for title in titles):
            found.append(Match(EXACT, row))
        elif any(need <= set(words(title)) for title in titles):
            found.append(Match(WORDS, row))
        else:
            term = next((t for t in row.terms if clean(t) == asked or need <= set(words(t))), None)
            if term is not None:
                found.append(Match(TERM, row, term))
    return sorted(found, key=lambda m: (m.rank, clean(m.row.title), clean(m.row.pack), m.row.key, m.row.document))
