"""One question across several Knowledge Packs, and the title of a topic.
Shared by `ai-2 gopher` and `ai-2 share`, so both find the same passages. It
knows nothing of the chat, of a protocol, or of what may be shown to whom:
the caller chooses the stores and opens them."""

from __future__ import annotations

import os

from . import doc, pack

KNOWLEDGE_HITS = 3          # distinct topics from a search across the Knowledge Packs
TOPIC_TITLE = 60            # characters of a topic's first line shown as its title


def closest(embed_query, query: str, titles: dict, stores: dict, resident=None
            ) -> tuple[list[list[dict]], list[str], str, dict[str, tuple]] | None:
    """The closest topics of each group of Knowledge Packs (one group per
    embedding model), the titles of the ones that could not be searched,
    why, and what was asked. That last one holds, for every search model a
    question vector was computed with, (the vector, the sum of the scores
    of the parts read, how many parts). None when no Knowledge Pack here has
    anything in it. One that is not in `stores`, because its file cannot be
    opened, or that has a damaged part is among those that could not be
    searched, and the others are searched all the same. `resident()` names
    the embedding model loaded now."""
    # By collection name, whatever order the caller lists them in: where two
    # groups cannot be weighed against each other the first one goes first, and
    # the same question has to find the same topics everywhere.
    usable, damaged = {}, {name: "it cannot be read" for name in titles if name not in stores}
    for name in sorted(stores):
        try:
            model = doc.store_model(stores[name])
            if model and doc.list_documents(stores[name]):
                doc.check_parts(stores[name])
                usable[name] = model
        except doc.DAMAGED as exc:
            damaged[name] = exc
    if not usable and not damaged:
        return None
    groups = doc.group_by_model(usable)
    # The model already loaded goes first, which saves loading it again.
    # What is shown does not depend on it: see per_group below.
    loaded = resident() if resident else None
    found, reason, asked = {}, "", {}
    for model_id in sorted(groups, key=lambda model: model != loaded):
        try:
            vector = embed_query(model_id, query)
        except Exception as exc:               # the embedding server, not the client
            reason = str(exc)
            continue
        # A topic that cannot be read to its end shows only here, and its Knowledge
        # Pack must not keep the place of a healthy one.
        before = None
        while before != len(damaged):
            before, tally = len(damaged), [0.0, 0]
            hits = doc.closest_documents({name: stores[name] for name in groups[model_id] if name not in damaged},
                                         vector, top=KNOWLEDGE_HITS, tally=tally, failed=damaged)
            for hit in hits:
                try:
                    doc.read_parts(stores[hit["collection"]], hit["doc"])
                except doc.DAMAGED as exc:
                    damaged[hit["collection"]] = exc
        if all(name in damaged for name in groups[model_id]):
            continue
        found[model_id] = hits
        asked[model_id] = (vector, tally[0], tally[1])
    per_group = [found[model_id] for model_id in groups if model_id in found]
    omitted = [titles[name] for model_id in groups for name in groups[model_id]
               if model_id not in found or name in damaged]
    omitted += [titles[name] for name in damaged if name not in usable]
    return per_group, omitted, reason or next(map(str, damaged.values()), ""), asked


def topic_title(first_part: str | None, doc_name: str, limit: int = TOPIC_TITLE) -> str:
    """The topic's first line, which is its title in every Knowledge Pack of
    the catalog; the name of the file stands in for a document that begins
    with none."""
    first = next((" ".join(text.split()) for text in str(first_part or "").split("\n") if text.strip()), "")
    if not first:
        return os.path.splitext(doc_name)[0].replace("-", " ")
    return first if len(first) <= limit else first[:limit - 1].rstrip() + "…"


def excerpt(conn, manifest: dict | None, hit: dict) -> tuple[str, str, str | None]:
    """What a result shows of its topic: the matched passage from the start of
    its first sentence to the end of its last, where it stands ("burns.txt,
    part 2 of 5"), and the topic's own source address when the manifest names
    one."""
    return doc.whole_sentences(conn, hit), doc.cite(hit), pack.source_url(manifest, hit["doc"])
