#!/usr/bin/env python3
"""Refresh ai2/data/packs.yml from the community catalog, and
ai2/data/pack-categories.yml from the categories file beside it.

The ai-2 package carries a copy of the community catalog, and a pack is
installed by name only from that copy, because the signature on the package is
what vouches for the hashes in it. So a pack merged into the catalog reaches
`ai-2 knowledge available` when a release is cut with a fresh copy. Run this
before every ai-2 release, read the diff, and commit it.

  python3 tools/sync-pack-catalog.py                 from GitHub
  python3 tools/sync-pack-catalog.py PATH/community.yml   from a working copy
  python3 tools/sync-pack-catalog.py --check         say whether the copy is
                                                     current, write nothing
  python3 tools/sync-pack-catalog.py --drop-records  also when records of search
                                                     terms would be lost

The copy's records of search terms describe Knowledge Pack files that are
already on people's computers: without its record such a file has no search
terms in Find in titles. So a catalog that no longer has a record of the copy
is refused, with the records named, and nothing is written. `--drop-records`
is the way to take them out on purpose.

`--check` is what the package build runs: a release whose copy is behind the
catalog ships packs nobody can install by name yet, and that is invisible
until somebody tries. Exit 0 current, 1 behind, 2 could not be checked (no
network, which never fails a build).

When the copy was written, the last step runs tools/build-pack-signatures.py,
which rewrites ai2/data/signatures/ from the pack files. They are read from
the `packs` folder of the working copy when one was given and downloaded
otherwise. When that step fails this command fails with it.
The signatures are pinned to the hashes in the catalog, so the two are
committed together.
"""
import os
import subprocess
import sys
import urllib.request

import yaml

SOURCE = "https://raw.githubusercontent.com/ProWoos-Devs/ai2-knowledge/main/catalog/community.yml"
TARGET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ai2", "data", "packs.yml")
# The categories, audiences and age ranges the entries' codes refer to. Copied
# with the catalog so the list a release shows can name what it lists.
CATEGORIES_SOURCE = SOURCE.rsplit("/", 1)[0] + "/categories.yml"
CATEGORIES_TARGET = os.path.join(os.path.dirname(TARGET), "pack-categories.yml")
CATEGORIES_HEADER = """# The categories, audiences and age ranges of Knowledge Packs, a copy of
# https://github.com/ProWoos-Devs/ai2-knowledge/blob/main/catalog/categories.yml
# The entries in packs.yml name their categories by these codes.
#
# Do not edit by hand. tools/sync-pack-catalog.py writes it before a release.
"""
HEADER = """# Knowledge Packs AI-2 can install by name (`ai-2 knowledge install ID`).
#
# This is a copy of the AI-2 community catalog, which lists every pack, the
# project's own included:
# https://github.com/ProWoos-Devs/ai2-knowledge/blob/main/catalog/community.yml
# It ships inside the ai-2 package, which is signed, so the SHA-256 of every
# pack here is covered by the repository key: the file that arrives is the file
# the catalog described when this release was cut. `contact` is who made the
# pack. Getting packs, and sharing one you made:
# https://github.com/ProWoos-Devs/ai2-knowledge
#
# Do not edit by hand. tools/sync-pack-catalog.py writes it before a release.
"""


RECORDS = "search_terms_records"


def read(where: str) -> str:
    if where.startswith("https://"):
        with urllib.request.urlopen(where, timeout=30) as r:
            return r.read().decode("utf-8")
    return open(where, encoding="utf-8").read()


def categories(text: str, check: bool, write: bool = True) -> int:
    """Copy (or with --check compare) the categories file. With `write` off
    it only says whether the file could be copied."""
    data = yaml.safe_load(text) or {}
    if data.get("version") != 1 or not data.get("categories"):
        print("error: that is not a version 1 categories file")
        return 1
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120)
    if check:
        here = open(CATEGORIES_TARGET, encoding="utf-8").read() if os.path.isfile(CATEGORIES_TARGET) else ""
        if here == CATEGORIES_HEADER + body:
            print(f"{CATEGORIES_TARGET} is the categories file as it stands")
            return 0
        print(f"{CATEGORIES_TARGET} is not the categories file as it stands; run: python3 tools/sync-pack-catalog.py")
        return 1
    if write:
        open(CATEGORIES_TARGET, "w", encoding="utf-8").write(CATEGORIES_HEADER + body)
        print(f"{CATEGORIES_TARGET}: {len(data['categories'])} categories")
    return 0


def main() -> int:
    check = "--check" in sys.argv[1:]
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    source = args[0] if args else SOURCE
    cats_source = os.path.join(os.path.dirname(args[0]), "categories.yml") if args else CATEGORIES_SOURCE
    drop = "--drop-records" in sys.argv[1:]
    try:
        text, cats = read(source), read(cats_source)
    except OSError as exc:
        if check:
            print(f"could not read the catalog ({exc}); not checked")
            return 2
        raise
    if check:
        return max(categories(cats, True), packs_step(text, True))
    # Both are looked at before either is written: a catalog that is refused changes no file.
    rc = max(categories(cats, False, write=False), packs_step(text, False, drop, write=False))
    if rc:
        return rc
    rc = max(categories(cats, False), packs_step(text, False, drop))
    if rc:
        return rc
    return signatures(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(args[0]))), "packs") if args else None)


def signatures(packs_dir: str | None) -> int:
    """Rewrite the signature files for the catalog just written."""
    command = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "build-pack-signatures.py")]
    sys.stdout.flush()
    return subprocess.run(command + ([packs_dir] if packs_dir else [])).returncode


def record_key(record: dict) -> tuple:
    """The Knowledge Pack file that a record is about."""
    return record.get("id"), record.get("revision"), record.get("index_sha256")


def packs_step(text: str, check: bool, drop: bool = False, write: bool = True) -> int:
    data = yaml.safe_load(text) or {}
    packs = data.get("packs") or []
    if data.get("version") != 1 or not packs:
        print("error: that is not a version 1 catalog with packs in it")
        return 1
    # The records of search terms in files published before a manifest could declare
    # them go along as they are, in a list of their own: they describe exact files, so
    # they stay when a Knowledge Pack moves on to a newer revision.
    copy = {"version": 1, "packs": packs}
    records = data.get(RECORDS)
    if records:
        if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
            print(f"error: {RECORDS} in that catalog is not a list of records")
            return 1
        copy[RECORDS] = records
    body = yaml.safe_dump(copy, allow_unicode=True, sort_keys=False, width=120)
    if check:
        here = open(TARGET, encoding="utf-8").read()
        if here == HEADER + body:
            print(f"{TARGET} is the catalog as it stands ({len(packs)} pack(s))")
            return 0
        mine = {p["id"]: p for p in (yaml.safe_load(here) or {}).get("packs") or []}
        theirs = {p["id"]: p for p in packs}
        for pid in sorted(set(theirs) - set(mine)):
            print(f"  the catalog has {pid}, this copy does not")
        for pid in sorted(set(mine) - set(theirs)):
            print(f"  this copy has {pid}, the catalog does not")
        if ((yaml.safe_load(here) or {}).get(RECORDS) or []) != (records or []):
            print(f"  the {RECORDS} differ")
        for pid in sorted(set(mine) & set(theirs)):
            if mine[pid] != theirs[pid]:
                print(f"  {pid} differs (revision here {mine[pid].get('revision')}, "
                      f"in the catalog {theirs[pid].get('revision')})")
        print(f"{TARGET} is not the catalog as it stands; run: python3 tools/sync-pack-catalog.py")
        return 1
    kept = []
    if os.path.isfile(TARGET):
        kept = (yaml.safe_load(open(TARGET, encoding="utf-8").read()) or {}).get(RECORDS) or []
    lost = [r for r in kept if isinstance(r, dict) and record_key(r) not in {record_key(n) for n in records or []}]
    if lost and not drop:
        print(f"error: that catalog no longer has {len(lost)} of the {len(kept)} record(s) of search terms in this copy:")
        for r in lost:
            print(f"  {r.get('id')} revision {r.get('revision')}, index {str(r.get('index_sha256'))[:12]}")
        print("Each record gives the search terms of a Knowledge Pack file that is already on people's computers. "
              "Without it, Find in titles finds none of them in that file.")
        print(f"Nothing was written. Put the records back in the catalog, or run again with --drop-records "
              f"to take them out of {TARGET} on purpose.")
        return 1
    if not write:
        return 0
    open(TARGET, "w", encoding="utf-8").write(HEADER + body)
    if lost:
        print(f"{TARGET}: {len(lost)} record(s) of search terms taken out, as asked")
    print(f"{TARGET}: {len(packs)} pack(s): " + ", ".join(p["id"] for p in packs))
    print(f"{TARGET}: {len(records or [])} record(s) of search terms in published files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
