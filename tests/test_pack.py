"""`ai-2 knowledge`: export a collection, install it elsewhere, and refuse
anything that is not exactly what an export writes."""
import os
import sqlite3
import zipfile

import pytest
import yaml

from ai2 import doc, pack, runner, runtime
from ai2.models import embedding_models

V2 = "nomic-embed-text-v2-moe"


def vec(text):
    keys = ("madrid", "castellano", "bandera", "mili", "x", "y", "z", "w")
    return [1.0 if k in text.lower() else 0.05 for k in keys]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return tmp_path


def make_collection(name, docs, model=V2):
    conn = doc.open_store(doc.index_path(name))
    doc.set_store_model(conn, model, 8)
    for doc_name, texts in docs.items():
        doc.add_document(conn, doc_name, f"/home/someone/private/{doc_name}", texts, [vec(t) for t in texts],
                         words=10, pages=[(i + 1, i + 1) for i in range(len(texts))])
    conn.close()


TEMPLATE = {"id": "constitucion-es", "version": "2026-09-16", "title": "Constitución Española",
            "languages": ["es"], "license": "public-domain (LPI art. 13)",
            "attribution": "Basado en datos de la Agencia Estatal Boletín Oficial del Estado, https://www.boe.es",
            "sources": [{"file": "c.pdf", "title": "Constitución Española", "url": "https://www.boe.es/buscar/act.php?id=BOE-A-1978-31229"}]}


def test_export_writes_two_members_and_leaves_paths_out(home):
    make_collection("constitucion", {"c.pdf": ["La capital es Madrid.", "El castellano.", "La bandera."]})
    out = str(home / "c.ai2pack")
    m = pack.export_pack("constitucion", out, TEMPLATE)
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["index.sqlite", "manifest.yml"]
        z.extract("index.sqlite", home / "x")
        stored = yaml.safe_load(z.read("manifest.yml"))
    assert stored == m and m["id"] == "constitucion-es" and m["format"] == 1
    assert m["embedder"]["id"] == V2 and len(m["embedder"]["sha256"]) == 64
    assert m["index"]["documents"] == 1 and m["index"]["parts"] == 3
    assert m["index"]["sha256"] == pack.sha256_file(str(home / "x" / "index.sqlite"))
    exported = sqlite3.connect(home / "x" / "index.sqlite")
    assert exported.execute("SELECT name FROM sqlite_master WHERE name='index_fingerprints'").fetchone() is None
    paths = [r[0] for r in exported.execute("SELECT path FROM docs")]
    exported.close()
    assert paths == ["c.pdf"]                                    # not /home/someone/private/c.pdf
    # the collection itself is untouched
    assert doc.list_documents(doc.open_store(doc.index_path("constitucion")))[0]["path"].startswith("/home/someone")
    with pytest.raises(pack.PackError, match="unknown manifest keys: secret"):
        pack.export_pack("constitucion", out, {"secret": 1})
    with pytest.raises(pack.PackError, match="no collection"):
        pack.export_pack("ghost", out)


def test_a_stopped_import_stays_on_this_computer(home):
    """A checkpoint holds the parts and vectors of a document whose import was
    stopped. It is not part of the collection, so a pack never carries it, and
    the pack still passes check_index, which refuses any table it does not know."""
    make_collection("constitucion", {"c.pdf": ["La capital es Madrid.", "El castellano."]})
    conn = doc.open_store(doc.index_path("constitucion"))
    cp = doc.start_checkpoint(conn, "private.pdf", "/home/someone/private/private.pdf", "fp",
                              ["Mi carta privada.", "Otra parte."], [(1, 1), (2, 2)], 6)
    doc.embed_pending(conn, cp, type("C", (), {"embed_documents": lambda self, t: [vec(x) for x in t]})())
    conn.close()
    out = str(home / "c.ai2pack")
    m = pack.export_pack("constitucion", out, TEMPLATE)
    assert m["index"]["documents"] == 1 and m["index"]["parts"] == 2
    with zipfile.ZipFile(out) as z:
        data = z.read("index.sqlite")
    assert b"Mi carta privada" not in data and b"private.pdf" not in data
    (home / "x").mkdir()
    (home / "x" / "index.sqlite").write_bytes(data)
    exported = sqlite3.connect(home / "x" / "index.sqlite")
    names = {r[0] for r in exported.execute("SELECT name FROM sqlite_master")}
    exported.close()
    assert not {"index_checkpoints", "checkpoint_parts"} & names
    assert pack.install_pack(out)[0] == "constitucion-es"
    # the collection itself keeps its stopped import
    assert doc.unfinished_imports(doc.open_store(doc.index_path("constitucion")))[0]["name"] == "private.pdf"


def test_install_roundtrip_update_and_name_clashes(home):
    make_collection("constitucion", {"c.pdf": ["La capital es Madrid.", "El castellano."]})
    out = str(home / "c.ai2pack")
    pack.export_pack("constitucion", out, TEMPLATE)
    name, m, previous = pack.install_pack(out)
    assert (name, previous) == ("constitucion-es", None)
    assert "constitucion-es" in doc.list_collections()
    assert pack.manifest_of("constitucion-es")["title"] == "Constitución Española"
    assert pack.manifest_of("constitucion") is None                  # one's own collection
    hits = doc.search(doc.open_store(doc.index_path("constitucion-es")), vec("Madrid"), top=1)
    assert hits[0]["page"] == 1 and hits[0]["doc"] == "c.pdf"
    assert pack.source_url(m, "c.pdf").startswith("https://www.boe.es/")
    # a newer version of the same pack replaces it
    pack.export_pack("constitucion", out, dict(TEMPLATE, version="2026-10-01"))
    name, m2, previous = pack.install_pack(out)
    assert previous["version"] == "2026-09-16" and pack.manifest_of(name)["version"] == "2026-10-01"
    assert not [n for n in os.listdir(doc.doc_root()) if n.startswith(".")]   # no staging left behind
    # never over a collection of one's own, --as gives another name
    with pytest.raises(pack.PackError, match="already exists and is not this pack"):
        pack.install_pack(out, name="constitucion")
    assert pack.install_pack(out, name="copia")[0] == "copia"
    with pytest.raises(pack.PackError, match="not a collection name"):
        pack.install_pack(out, name="../evil")


def _names(collection):
    conn = doc.open_store_readonly(doc.index_path(collection))
    rows = conn.execute("SELECT docs.name, docs.path, COUNT(chunks.id) FROM docs LEFT JOIN chunks "
                        "ON chunks.doc_id = docs.id GROUP BY docs.id ORDER BY docs.name").fetchall()
    conn.close()
    return rows


def _installed_notes(home):
    make_collection("src", {"c.pdf": ["La capital es Madrid.", "El castellano."]})
    out = str(home / "notes.ai2pack")
    pack.export_pack("src", out, dict(TEMPLATE, id="my-notes"))
    assert pack.install_pack(out)[0] == "my-notes"
    return out


def test_documents_of_ones_own_in_a_pack_are_kept_when_it_is_replaced(home, capsys):
    """AI-2 0.39.0 and earlier indexed into a pack in the home. Replacing the
    pack must not drop those documents from the index: they move to a
    collection of the person's own, which is no pack."""
    out = _installed_notes(home)
    assert pack.local_documents("my-notes") == []
    make_collection("my-notes", {"classroom.txt": ["Bring your own cup.", "Friday at nine."]})
    assert pack.local_documents("my-notes") == ["classroom.txt"]
    kept = []
    assert pack.install_pack(out, kept=kept)[2] is not None
    assert kept == [("my-notes-mine", ["classroom.txt"])]
    assert _names("my-notes") == [("c.pdf", "c.pdf", 2)]
    assert _names("my-notes-mine") == [("classroom.txt", "/home/someone/private/classroom.txt", 2)]
    assert pack.manifest_of("my-notes-mine") is None and pack.manifest_of("my-notes") is not None
    assert doc.store_model(doc.open_store(doc.index_path("my-notes-mine"))) == V2
    hits = doc.search(doc.open_store(doc.index_path("my-notes-mine")), vec("cup"), top=1)
    assert hits[0]["doc"] == "classroom.txt"
    # nothing of one's own left: nothing kept, and no empty collection made
    kept = []
    pack.install_pack(out, kept=kept)
    assert kept == [] and "my-notes-mine-2" not in doc.list_collections()
    # a second time the name is taken, so the next one is used
    make_collection("my-notes", {"later.txt": ["Another note."]})
    pack.install_pack(out, kept=kept)
    assert kept == [("my-notes-mine-2", ["later.txt"])]
    assert _names("my-notes-mine")[0][0] == "classroom.txt"
    assert not [n for n in os.listdir(doc.doc_root()) if n.startswith(".")]
    from ai2 import knowledgecli
    knowledgecli._say_kept(kept, "my-notes")
    said = capsys.readouterr().out
    assert "1 document of your own (later.txt)" in said and "collection of yours, my-notes-mine-2" in said
    # the command it names must be one that exists (`doc list` takes no --in: found on RMM-PC, 2026-12-18)
    assert said.rstrip().endswith("ai-2 doc list")
    from ai2 import cli
    assert cli.main(["doc", "list"]) == 0 and "my-notes-mine-2" in capsys.readouterr().out


def test_a_file_indexed_over_a_packs_document_is_kept_and_the_packs_comes_back(home):
    out = _installed_notes(home)
    make_collection("my-notes", {"c.pdf": ["My own text under the same name."]})
    assert pack.local_documents("my-notes") == ["c.pdf"]
    kept = []
    pack.install_pack(out, kept=kept)
    assert kept == [("my-notes-mine", ["c.pdf"])]
    assert _names("my-notes") == [("c.pdf", "c.pdf", 2)]
    assert _names("my-notes-mine") == [("c.pdf", "/home/someone/private/c.pdf", 1)]


def test_documents_that_cannot_be_kept_stop_the_install(home, monkeypatch):
    out = _installed_notes(home)
    make_collection("my-notes", {"classroom.txt": ["Bring your own cup."]})
    monkeypatch.setattr(doc, "valid_collection", lambda name: not name.endswith("-mine"))
    with pytest.raises(pack.PackError, match="nothing was changed"):
        pack.install_pack(out)
    assert [r[0] for r in _names("my-notes")] == ["c.pdf", "classroom.txt"]


def test_an_installed_pack_cannot_be_indexed_into_or_lose_a_document(home, capsys):
    """A pack in the home passes every write check a system pack fails, so it
    is refused by what it is: a collection with a manifest."""
    from ai2 import cli
    _installed_notes(home)
    f = home / "classroom.txt"
    f.write_text("Bring your own cup.", encoding="utf-8")
    assert cli.main(["doc", "index", "--in", "my-notes", str(f)]) == 1
    err = capsys.readouterr().err
    assert "my-notes is a Knowledge Pack" in err and "ai-2 doc index --in my-notes-mine FILE" in err
    assert cli.main(["doc", "forget", "--in", "my-notes", "c.pdf"]) == 1
    err = capsys.readouterr().err
    assert "c.pdf is part of it" in err and "ai-2 knowledge remove my-notes" in err
    assert _names("my-notes") == [("c.pdf", "c.pdf", 2)]
    # a document added by an earlier AI-2 is the person's own, and may go
    make_collection("my-notes", {"classroom.txt": ["Bring your own cup."]})
    assert cli.main(["doc", "forget", "--in", "my-notes", "classroom.txt"]) == 0
    assert "Forgot 1 document." in capsys.readouterr().out
    assert _names("my-notes") == [("c.pdf", "c.pdf", 2)]


def _rewrite(src, dst, manifest=None, index_bytes=None, extra=None):
    with zipfile.ZipFile(src) as z:
        m = yaml.safe_load(z.read("manifest.yml"))
        idx = z.read("index.sqlite")
    with zipfile.ZipFile(dst, "w") as z:
        z.writestr("manifest.yml", yaml.safe_dump(manifest(m) if manifest else m))
        z.writestr("index.sqlite", index_bytes if index_bytes is not None else idx)
        for name, data in (extra or {}).items():
            z.writestr(name, data)


def test_install_refuses_what_an_export_would_not_write(home):
    make_collection("c", {"c.pdf": ["La capital es Madrid."]})
    good = str(home / "good.ai2pack")
    pack.export_pack("c", good, TEMPLATE)
    bad = str(home / "bad.ai2pack")
    cases = [
        (dict(extra={"../../etc/evil": b"x"}), "not an AI-2 pack"),
        (dict(manifest=lambda m: dict(m, format=2)), "format 2"),
        (dict(manifest=lambda m: dict(m, id="../x")), "not a valid collection name"),
        (dict(manifest=lambda m: dict(m, embedder={"id": "all-MiniLM-L6-v2", "sha256": "0" * 64})), "not in this AI-2's catalog"),
        (dict(manifest=lambda m: dict(m, embedder={"id": V2, "sha256": "0" * 64})), "different file"),
        (dict(index_bytes=b"not sqlite at all"), "does not match its manifest"),
    ]
    for kwargs, message in cases:
        _rewrite(good, bad, **kwargs)
        with pytest.raises(pack.PackError, match=message):
            pack.install_pack(bad)
    with open(str(home / "junk.ai2pack"), "wb") as fh:
        fh.write(b"PK nothing")
    with pytest.raises(pack.PackError, match="not an AI-2 pack"):
        pack.install_pack(str(home / "junk.ai2pack"))
    assert doc.list_collections() == ["c"]
    assert not [n for n in os.listdir(doc.doc_root()) if n.startswith(".")]


def test_untrusted_open_turns_defensive_on(home):
    """https://www.sqlite.org/security.html wants DEFENSIVE on for a file
    someone else wrote. The other three switches stay off. Python before 3.12
    has no setconfig; the PRAGMAs and the schema allowlist still run."""
    if not hasattr(sqlite3.Connection, "setconfig"):
        pytest.skip("setconfig needs Python 3.12+")
    make_collection("c", {"c.pdf": ["La capital es Madrid."]})
    path = doc.index_path("c")
    conn = pack._open_untrusted(path)
    try:
        assert conn.getconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE) is True
        assert conn.getconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA) is False
        assert conn.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER) is False
        assert conn.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW) is False
    finally:
        conn.close()


def test_install_refuses_a_hostile_or_inconsistent_index(home):
    """A matching sha256 only proves the manifest and index travel together:
    whoever wrote one wrote both. The index itself is checked."""
    make_collection("c", {"c.pdf": ["La capital es Madrid.", "Otra parte."]})
    good = str(home / "good.ai2pack")
    pack.export_pack("c", good, TEMPLATE)
    with zipfile.ZipFile(good) as z:
        z.extract("index.sqlite", home / "src")
    src = str(home / "src" / "index.sqlite")

    def variant(sql, manifest_edit=None):
        path = str(home / "v.sqlite")
        if os.path.exists(path):
            os.remove(path)
        import shutil
        shutil.copy(src, path)
        conn = sqlite3.connect(path)
        conn.executescript(sql)
        conn.commit()
        conn.close()
        data = open(path, "rb").read()
        sha = pack.hashlib.sha256(data).hexdigest()
        _rewrite(good, str(home / "v.ai2pack"), index_bytes=data,
                 manifest=lambda m: (manifest_edit or (lambda x: x))(dict(m, index=dict(m["index"], sha256=sha))))
        return str(home / "v.ai2pack")

    trigger = "CREATE TRIGGER t AFTER INSERT ON docs BEGIN DELETE FROM chunks; END;"
    with pytest.raises(pack.PackError, match="unexpected schema.*trigger t"):
        pack.install_pack(variant(trigger))
    with pytest.raises(pack.PackError, match="unexpected schema.*view v"):
        pack.install_pack(variant("CREATE VIEW v AS SELECT * FROM docs;"))
    with pytest.raises(pack.PackError, match="different embedding models"):
        pack.install_pack(variant(f"UPDATE meta SET value = 'nomic-embed-text-v1.5' WHERE key = 'model';"))
    with pytest.raises(pack.PackError, match="documents and parts"):
        pack.install_pack(variant("DELETE FROM chunks WHERE ord = 1;"))
    assert doc.list_collections() == ["c"]


def test_knowledge_remove_takes_the_catalog_id_of_a_renamed_pack(home, monkeypatch, capsys):
    """`install --as` puts a pack under another collection name, while every
    list and the Knowledge Packs window keep showing the catalog id."""
    from ai2 import cli
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    make_collection("constitucion", {"c.pdf": ["Artículo 30."]})
    tpl = home / "manifest.yml"
    tpl.write_text(yaml.safe_dump(TEMPLATE, allow_unicode=True), encoding="utf-8")
    out = str(home / "out.ai2pack")
    assert cli.main(["knowledge", "export", "constitucion", "-o", out, "--manifest", str(tpl)]) == 0
    cli.main(["doc", "forget", "--all", "--in", "constitucion"])
    assert cli.main(["knowledge", "install", out, "--as", "leyes"]) == 0
    capsys.readouterr()
    assert cli.main(["knowledge", "remove", "constitucion-es"]) == 0
    assert "was installed as leyes" in capsys.readouterr().out
    assert doc.list_collections() == []


def test_knowledge_cli_export_install_search_list_remove(home, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(runner, "_ensure_server", lambda hw, model, port, record, **kw: "http://127.0.0.1:8081/")
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    monkeypatch.setattr(doc.EmbedClient, "embed_query", lambda self, q: vec(q))
    monkeypatch.setattr(doc, "choose_embedder", lambda ram, catalog=None: {"id": V2})
    make_collection("constitucion", {"c.pdf": ["Artículo 30. servicio militar, la mili.", "La bandera."]})
    tpl = home / "manifest.yml"
    tpl.write_text(yaml.safe_dump(TEMPLATE, allow_unicode=True), encoding="utf-8")
    out = str(home / "out.ai2pack")
    assert cli.main(["knowledge", "export", "constitucion", "-o", out, "--manifest", str(tpl)]) == 0
    assert "Document paths on this computer are not included" in capsys.readouterr().out
    cli.main(["doc", "forget", "--all", "--in", "constitucion"])
    capsys.readouterr()
    assert cli.main(["knowledge", "install", out]) == 0
    text = capsys.readouterr().out
    assert "Installed constitucion-es, Constitución Española version 2026-09-16" in text
    assert "Basado en datos de la Agencia Estatal" in text and "--in constitucion-es" in text
    assert cli.main(["doc", "search", "--top", "1", "¿Tengo que hacer la mili?"]) == 0
    text = capsys.readouterr().out
    assert "[1] c.pdf, page 1  https://www.boe.es/buscar/act.php?id=BOE-A-1978-31229" in text
    assert "From the pack Constitución Española (public-domain (LPI art. 13)). Basado en datos" in " ".join(text.split())
    assert cli.main(["doc", "list"]) == 0
    assert "pack Constitución Española, version 2026-09-16" in capsys.readouterr().out
    assert cli.main(["knowledge", "list"]) == 0
    assert "constitucion-es" in capsys.readouterr().out
    make_collection("mine", {"n.txt": ["nota"]})
    assert cli.main(["knowledge", "remove", "mine"]) == 1
    assert "not an installed knowledge pack" in capsys.readouterr().err
    assert cli.main(["knowledge", "remove", "constitucion-es"]) == 0
    assert doc.list_collections() == ["mine"]
    assert cli.main(["knowledge", "install", str(home / "missing.ai2pack")]) == 1
    assert "no pack file at" in capsys.readouterr().err
    assert cli.main(["knowledge", "list"]) == 0
    assert "No Knowledge Packs installed" in capsys.readouterr().out


def _serve(directory):
    """A localhost HTTP server over `directory`, returned with its base URL."""
    import functools
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(directory))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


def test_install_by_name_from_the_catalog(home, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    make_collection("src", {"c.pdf": ["La capital es Madrid.", "El castellano."]})
    packs = home / "served"
    packs.mkdir()
    out = str(packs / "everyday.ai2pack")
    m = pack.export_pack("src", out, dict(TEMPLATE, id="everyday", title="Everyday Reference",
                                          license="CC0-1.0", attribution=""))
    httpd, base = _serve(packs)
    entry = {"id": "everyday", "title": "Everyday Reference", "version": m["version"], "languages": ["en"],
             "license": "CC0-1.0", "embedder": V2, "url": base + "/everyday.ai2pack",
             "size_bytes": os.path.getsize(out), "sha256": pack.sha256_file(out),
             "documents": 1, "parts": 2}
    monkeypatch.setattr(pack, "load_catalog", lambda: [entry])
    try:
        assert cli.main(["knowledge", "available"]) == 0
        text = capsys.readouterr().out
        assert "everyday" in text and "Everyday Reference" in text and "CC0-1.0" in text
        # only the signed list is fetched by name, and the listing says where
        # the packs other people have made are to be found instead
        assert "ai2-knowledge" in text and "install FILE.ai2pack" in text
        assert cli.main(["knowledge", "available", "nothing-like-this"]) == 0
        assert "No Knowledge Packs to fetch by name yet" in capsys.readouterr().out
        assert cli.main(["knowledge", "install", "everyday"]) == 0
        text = capsys.readouterr().out
        assert "Downloading" in text and "Installed everyday" in text
        assert pack.manifest_of("everyday")["title"] == "Everyday Reference"
        assert cli.main(["knowledge", "available"]) == 0
        assert "[installed]" in capsys.readouterr().out
        # a wrong hash in the catalog stops the install and leaves nothing behind
        pack.remove_pack_collection = getattr(pack, "remove_pack_collection", None)
        doc.remove_collection("everyday")
        entry["sha256"] = "0" * 64
        assert cli.main(["knowledge", "install", "everyday"]) == 1
        assert "checksum mismatch" in capsys.readouterr().err
        assert "everyday" not in doc.list_collections()
        assert not [f for f in os.listdir(doc.data_dir() + "/packs") if f.endswith(".part")]
    finally:
        httpd.shutdown()


def test_the_shipped_catalog_is_usable():
    """Every entry AI-2 ships must be complete enough to fetch and to show,
    and its licence must be one that allows redistribution (the same rule the
    ai2-knowledge repository applies to contributed packs)."""
    import re
    allowed = {"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "CC-BY-SA-3.0", "CC-BY-SA-2.5", "CC-BY-3.0",
               "MIT", "Apache-2.0", "GFDL-1.3-or-later", "public-domain", "PSF-2.0", "OGL-3.0"}
    ids = set()
    for e in pack.load_catalog():
        for field in ("id", "title", "version", "languages", "license", "embedder", "url",
                      "size_bytes", "sha256", "documents", "parts"):
            assert e.get(field) not in (None, "", []), f"{e.get('id')}: {field} missing"
        assert doc.valid_collection(e["id"]) and e["id"] not in ids
        ids.add(e["id"])
        assert re.fullmatch(r"[0-9a-f]{64}", e["sha256"]), f"{e['id']}: sha256"
        assert e["url"].startswith("https://"), f"{e['id']}: url must be https"
        assert e["license"] in allowed, f"{e['id']}: licence {e['license']}"
        assert e["embedder"] in {m["id"] for m in embedding_models()}, f"{e['id']}: unknown embedder"
        if e["license"].startswith(("CC-BY", "GFDL", "PSF", "OGL")):
            assert str(e.get("attribution", "")).strip(), f"{e['id']}: needs an attribution line"


def test_a_pack_cannot_be_put_back_to_an_older_revision(home):
    """`version` is for people and cannot be ordered reliably, so the code
    orders by `revision`. A file from another route must not quietly undo an
    update; --force is the way to say you mean it."""
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    old = str(home / "old.ai2pack")
    new = str(home / "new.ai2pack")
    pack.export_pack("src", old, dict(TEMPLATE, id="my-notes", version="2026-08-01", revision=1))
    pack.export_pack("src", new, dict(TEMPLATE, id="my-notes", version="2026-09-16", revision=2))
    assert pack.install_pack(old)[0] == "my-notes"
    assert pack.revision_of(pack.manifest_of("my-notes")) == 1
    # a higher revision updates
    name, m, previous = pack.install_pack(new)
    assert pack.revision_of(m) == 2 and previous["version"] == "2026-08-01"
    # the same revision is allowed (a reinstall of the same pack)
    assert pack.install_pack(new)[2]["version"] == "2026-09-16"
    # an older one is refused, and the installed pack is untouched
    with pytest.raises(pack.PackError, match="which is older; install it anyway with --force"):
        pack.install_pack(old)
    assert pack.manifest_of("my-notes")["version"] == "2026-09-16"
    assert pack.install_pack(old, force=True)[1]["version"] == "2026-08-01"
    # a manifest with no revision counts as 1, and a bad one is refused
    assert pack.revision_of({"id": "x"}) == 1
    assert any("revision" in p for p in pack.check_manifest(dict(pack.read_manifest(new), revision=0)))
    assert any("revision" in p for p in pack.check_manifest(dict(pack.read_manifest(new), revision="2")))


def test_the_cli_refuses_an_older_pack_and_says_how(home, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    old, new = str(home / "old.ai2pack"), str(home / "new.ai2pack")
    pack.export_pack("src", old, dict(TEMPLATE, id="my-notes", version="2026-08-01", revision=1))
    pack.export_pack("src", new, dict(TEMPLATE, id="my-notes", version="2026-09-16", revision=2))
    assert cli.main(["knowledge", "install", new]) == 0
    assert "Installed my-notes" in capsys.readouterr().out
    assert cli.main(["knowledge", "install", old]) == 1
    assert "which is older; install it anyway with --force" in capsys.readouterr().err
    assert cli.main(["knowledge", "install", old, "--force"]) == 0
    assert "Put my-notes back from version 2026-09-16 to the older" in capsys.readouterr().out
    # and a reinstall of the same file says so rather than claiming an update
    assert cli.main(["knowledge", "install", old]) == 0
    assert "Reinstalled my-notes, replacing version 2026-08-01 with" in capsys.readouterr().out


def test_a_manifest_that_unpacks_huge_is_refused_before_it_is_read(home):
    """read_manifest used to read the whole member before any size check, so
    a small file could unpack to an enormous manifest. The declared size is
    checked first, and then the read is capped, because the declared size is
    the zip's word and not the truth."""
    import zipfile
    make_collection("c", {"c.pdf": ["La capital es Madrid."]})
    good = str(home / "good.ai2pack")
    pack.export_pack("c", good, TEMPLATE)
    with zipfile.ZipFile(good) as z:
        index = z.read("index.sqlite")
    bomb = str(home / "bomb.ai2pack")
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.yml", "a: " + "b" * (pack.MANIFEST_MAX + 1000))
        z.writestr("index.sqlite", index)
    assert os.path.getsize(bomb) < 100_000            # tiny on disk, large unpacked
    with pytest.raises(pack.PackError, match="a manifest is a page of YAML"):
        pack.read_manifest(bomb)
    assert doc.list_collections() == ["c"]


def test_where_a_pack_came_from_is_recorded_on_this_machine(home):
    """Not in the pack (the artifact stays manifest.yml + index.sqlite) but
    beside it, so `ai-2 knowledge list` can still say where a pack came from
    when the machine is offline or the catalog has changed since."""
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    out = str(home / "p.ai2pack")
    pack.export_pack("src", out, dict(TEMPLATE, id="my-notes"))
    pack.install_pack(out)
    origin = pack.origin_of("my-notes")
    assert origin["from"] == "file" and origin["file"] == "p.ai2pack"
    assert origin["sha256"] == pack.sha256_file(out) and origin["installed"]
    assert pack.origin_of("src") is None                 # a collection of one's own has none
    # what the catalog path records
    pack.install_pack(out, origin={"from": pack.CATALOG_ORIGIN, "id": "my-notes",
                                   "url": "https://example.org/my-notes.ai2pack", "sha256": "a" * 64})
    assert pack.origin_of("my-notes")["from"] == "community catalog"
    # There is one catalog, the community's, with the project's own packs in it
    # (Rafael, 2026-09-19). A record written before 0.18.7 says "official
    # catalog" and reads as the same thing.
    assert pack.origin_label({"from": "official catalog"}) == "community catalog"
    assert pack.origin_label({"from": "file"}) == "file" and pack.origin_label(None) == "unknown source"
    assert pack.origin_of("my-notes")["url"].startswith("https://")
    # the pack file itself is unchanged: an installed pack is still two members plus this local note
    import zipfile
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["index.sqlite", "manifest.yml"]


@pytest.fixture
def two_revisions(home, monkeypatch):
    """my-notes revision 1 and revision 3 as files, and a catalog that names
    revision 3, with the download replaced by the file."""
    from ai2 import packbrowse
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    old, new = str(home / "r1.ai2pack"), str(home / "r3.ai2pack")
    pack.export_pack("src", old, dict(TEMPLATE, id="my-notes", version="2026-08-01", revision=1))
    make_collection("src", {"d.pdf": ["El castellano."]})
    m = pack.export_pack("src", new, dict(TEMPLATE, id="my-notes", version="2026-09-16", revision=3))
    doc.remove_collection("src")
    entry = {"id": "my-notes", "title": m["title"], "version": "2026-09-16", "revision": 3, "languages": ["es"],
             "license": m["license"], "embedder": V2, "url": "https://example.org/n.ai2pack",
             "size_bytes": os.path.getsize(new), "sha256": pack.sha256_file(new), "documents": 2, "parts": 2}
    monkeypatch.setattr(pack, "load_catalog", lambda: [entry])
    monkeypatch.setattr(pack, "download_pack", lambda e, dest, progress=None: new)
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    by_catalog = {"from": pack.CATALOG_ORIGIN, "id": "my-notes"}
    return {"old": old, "new": new, "origin": by_catalog, "outdated": lambda: [e["id"] for e in packbrowse.outdated()]}


def _revisions():
    return {name: pack.revision_of(m) for name, m in pack.installed_packs()}


@pytest.mark.parametrize("alias", ["aaa", "travel"])        # sorts before and after my-notes
def test_update_brings_a_pack_installed_under_another_name_up_to_date_where_it_is(two_revisions, capsys, alias):
    """`knowledge install ID --as NAME` made the collection NAME. An update
    must replace that one, not leave it old and make a second copy under the
    id, which then also hid that an update was still owed."""
    from ai2 import cli
    pack.install_pack(two_revisions["old"], name=alias, origin=two_revisions["origin"], force=True)
    assert _revisions() == {alias: 1} and two_revisions["outdated"]() == ["my-notes"]
    assert cli.main(["knowledge", "available"]) == 0
    assert f"[installed 2026-08-01 as {alias}, newer available]" in capsys.readouterr().out
    assert cli.main(["knowledge", "update", "my-notes"]) == 0
    assert f"Updated {alias} from version 2026-08-01 to 2026-09-16" in capsys.readouterr().out
    assert _revisions() == {alias: 3} and two_revisions["outdated"]() == []
    assert pack.origin_of(alias)["from"] == pack.CATALOG_ORIGIN
    assert cli.main(["knowledge", "update"]) == 0
    assert "Every installed Knowledge Pack is the newest version" in capsys.readouterr().out


@pytest.mark.parametrize("alias", ["aaa", "travel"])
def test_an_old_copy_beside_a_current_one_still_counts_as_an_update_owed(two_revisions, capsys, alias):
    from ai2 import cli
    pack.install_pack(two_revisions["old"], name=alias, origin=two_revisions["origin"], force=True)
    pack.install_pack(two_revisions["new"], origin=two_revisions["origin"])
    assert _revisions() == {alias: 1, "my-notes": 3}
    assert two_revisions["outdated"]() == ["my-notes"]
    before = pack.origin_of("my-notes")
    assert cli.main(["knowledge", "update"]) == 0
    said = capsys.readouterr().out
    assert f"Updated {alias} from" in said and "Installed my-notes" not in said and "Updated my-notes" not in said
    assert _revisions() == {alias: 3, "my-notes": 3} and two_revisions["outdated"]() == []
    assert pack.origin_of("my-notes") == before             # the current copy was left as it was


def test_every_old_copy_of_a_pack_is_updated(two_revisions, capsys):
    from ai2 import cli
    for name in (None, "aaa", "travel"):
        pack.install_pack(two_revisions["old"], name=name, origin=two_revisions["origin"], force=True)
    assert cli.main(["knowledge", "update"]) == 0
    said = capsys.readouterr().out
    assert all(f"Updated {n} from" in said for n in ("aaa", "my-notes", "travel"))
    assert _revisions() == {"aaa": 3, "my-notes": 3, "travel": 3}


def test_an_update_under_another_name_keeps_documents_of_ones_own(two_revisions, capsys):
    from ai2 import cli
    pack.install_pack(two_revisions["old"], name="travel", origin=two_revisions["origin"], force=True)
    make_collection("travel", {"classroom.txt": ["Bring your own cup."]})
    assert cli.main(["knowledge", "update"]) == 0
    said = capsys.readouterr().out
    assert "Updated travel from" in said and "travel held 1 document of your own (classroom.txt)" in said
    assert _revisions() == {"travel": 3} and pack.local_documents("travel") == []
    assert [d["name"] for d in doc.list_documents(doc.open_store(doc.index_path("travel-mine")))] == ["classroom.txt"]


def test_a_download_stops_when_it_outgrows_the_catalog_and_never_leaves_https(home, monkeypatch):
    """Two cheap rules: stop reading once the response passes the size the
    catalog declares, and refuse a redirect that drops out of HTTPS."""
    import io
    entry = {"id": "big", "url": "https://example.org/big.ai2pack", "version": "1",
             "size_bytes": 1024, "sha256": "0" * 64}

    class FakeResp(io.BytesIO):
        status = 200
        headers = {"Content-Length": "1024"}
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(pack.urllib.request, "build_opener",
                        lambda *a: type("O", (), {"open": lambda self, req, timeout=0: FakeResp(b"x" * 10_000)})())
    with pytest.raises(pack.PackError, match="larger than the catalog says"):
        pack.download_pack(entry, str(home / "dl"))
    assert not [f for f in os.listdir(home / "dl") if f.endswith(".part")]
    with pytest.raises(pack.PackError, match="not https"):
        pack.download_pack(dict(entry, url="http://example.org/big.ai2pack"), str(home / "dl"))
    # plain http to this machine crosses no network, so it is allowed (the
    # catalog test above serves a real pack that way)
    assert pack.is_safe_url("http://127.0.0.1:8000/p.ai2pack") and pack.is_safe_url("https://example.org/p")
    assert not pack.is_safe_url("http://example.org/p") and not pack.is_safe_url("ftp://example.org/p")
    handler = pack.HttpsOnlyRedirect()
    with pytest.raises(pack.PackError, match="not https"):
        handler.redirect_request(None, None, 302, "Found", {}, "http://elsewhere.example/p.ai2pack")


def test_an_updated_machine_is_told_the_packs_exist(home, monkeypatch, capsys):
    """An update changes packages, never a person's documents, so a machine
    brought up to date never gains the packs a fresh ISO install starts with.
    One line after a successful update is the only thing that says so."""
    from ai2 import cli
    entry = {"id": "ai2-help", "title": "AI-2 Help", "version": "2026-09-16", "languages": ["en"],
             "license": "MIT", "embedder": V2, "url": "https://example.org/a.ai2pack",
             "size_bytes": 1, "sha256": "0" * 64, "documents": 1, "parts": 1}
    monkeypatch.setattr(pack, "load_catalog", lambda: [entry])

    from ai2 import software
    monkeypatch.setattr(software, "update", lambda: 0)
    args = type("A", (), {"gui": False})()
    assert cli.cmd_update(args) == 0
    out = capsys.readouterr().out
    assert "no Knowledge Packs" in out and "ai-2 knowledge browse" in out and "Applications > AI-2 > Knowledge Packs" in out and "ai2-help" in out

    # a machine that already has one is not nagged, and a failed update says nothing about packs
    make_collection("mine", {"a.txt": ["Hello."]})
    out_path = str(home / "p.ai2pack")
    pack.export_pack("mine", out_path, dict(TEMPLATE, id="my-notes"))
    pack.install_pack(out_path)
    capsys.readouterr()
    assert cli.cmd_update(args) == 0
    assert "no Knowledge Packs" not in capsys.readouterr().out
    monkeypatch.setattr(software, "update", lambda: 1)
    assert cli.cmd_update(args) == 1
    assert "no Knowledge Packs" not in capsys.readouterr().out


def test_every_pack_in_the_packaged_catalog_names_its_maker_and_the_listing_points_home(home, capsys):
    """The package carries a copy of the community catalog, where every entry
    says who made the pack, the project's own included. The listing shows it
    and ends on the catalog's address, which is where packs are downloaded and
    shared (Rafael, 2026-09-19: "point there from EVERYWHERE")."""
    from ai2 import cli
    entries = pack.load_catalog()
    assert entries and all(e.get("contact") for e in entries)
    assert cli.main(["knowledge", "available"]) == 0
    out = capsys.readouterr().out
    assert "by ProWoos-Devs" in out and "community catalog" in out
    assert pack.CATALOG_URL in out and "share" in out
    assert "official catalog" not in out and "official pack" not in out   # (everyday lists official languages)
    assert "196 countries" in out, "the sentence about what is in a pack"


def test_a_file_may_not_take_the_name_of_a_cataloged_pack(home, monkeypatch, capsys):
    """The downgrade guard stops a file putting a pack back, and that is what
    made a hostile high revision stick: `knowledge update` then refused the
    catalog copy as older. A file claiming a cataloged id must be that file."""
    from ai2 import cli
    entry = {"id": "ai2-help", "title": "AI-2 Help", "version": "2026-09-18", "revision": 2,
             "languages": ["en"], "license": "MIT", "embedder": V2, "url": "https://example.org/a.ai2pack",
             "size_bytes": 1, "sha256": "0" * 64, "documents": 1, "parts": 1}
    monkeypatch.setattr(pack, "load_catalog", lambda: [entry])
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    out = str(home / "theirs.ai2pack")
    pack.export_pack("src", out, dict(TEMPLATE, id="ai2-help", version="9999", revision=99))
    with pytest.raises(pack.PackError, match="not the file the catalog describes"):
        pack.install_pack(out)
    assert "ai2-help" not in doc.list_collections()
    # --force says you mean it, and the pack is recorded as coming from a file
    assert cli.main(["knowledge", "install", out, "--force"]) == 0
    assert pack.origin_of("ai2-help")["from"] == "file"
    assert cli.main(["knowledge", "list"]) == 0
    assert "installed from the file theirs.ai2pack" in capsys.readouterr().out
    # and update says why it is leaving that pack alone, instead of silence
    assert cli.main(["knowledge", "update"]) == 0
    said = capsys.readouterr().out
    assert "was installed from a file (revision 99)" in said and "the catalog has revision 2" in said
    assert "ai-2 knowledge install ai2-help --force" in said


def test_an_answer_says_when_its_pack_came_from_a_file(home, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(runner, "_ensure_server", lambda hw, model, port, record, **kw: "http://127.0.0.1:8081/")
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    monkeypatch.setattr(doc.EmbedClient, "embed_query", lambda self, q: vec(q))
    monkeypatch.setattr(doc, "choose_embedder", lambda ram, catalog=None: {"id": V2})
    make_collection("src", {"c.pdf": ["La capital es Madrid."]})
    out = str(home / "p.ai2pack")
    pack.export_pack("src", out, dict(TEMPLATE, id="my-notes"))
    pack.install_pack(out)
    doc.remove_collection("src")
    capsys.readouterr()
    assert cli.main(["doc", "search", "--top", "1", "¿Cuál es la capital?"]) == 0
    assert "[installed from a file, not from the catalog]" in capsys.readouterr().out


def _a_system_pack(home, monkeypatch, pack_id="ai2-help", version="2026-09-18", revision=1):
    """A pack as the ai2-help package installs it: built elsewhere, moved into
    the read-only system location."""
    import shutil
    root = home / "system-doc"
    (root / pack_id).mkdir(parents=True, exist_ok=True)
    make_collection("staging", {"help.txt": ["How to find a big file."]})
    shutil.move(doc.index_path("staging"), str(root / pack_id / "index.sqlite"))
    doc.remove_collection("staging")
    (root / pack_id / "manifest.yml").write_text(yaml.safe_dump(
        {"id": pack_id, "title": "AI-2 Help", "version": version, "revision": revision,
         "license": "MIT", "languages": ["en"], "embedder": {"id": V2},
         "index": {"documents": 1, "parts": 1}}), encoding="utf-8")
    (root / pack_id / "origin.yml").write_text(yaml.safe_dump(
        {"from": pack.SYSTEM_ORIGIN, "id": pack_id}), encoding="utf-8")
    monkeypatch.setenv("AI2_SYSTEM_DOC_DIR", str(root))
    return root


def test_a_pack_that_comes_with_ai2_is_not_yours_to_remove(home, monkeypatch, capsys):
    """Its files belong to a package: deleting them would leave pacman's
    database wrong and the next update would put them back."""
    from ai2 import cli
    _a_system_pack(home, monkeypatch)
    assert cli.main(["knowledge", "list"]) == 0
    out = capsys.readouterr().out
    assert "comes with AI-2 (package ai2-help)" in out
    assert cli.main(["knowledge", "remove", "ai2-help"]) == 1
    err = capsys.readouterr().err
    assert "not yours to remove" in err and "sudo pacman -R ai2-help" in err
    assert doc.list_collections() == ["ai2-help"], "and it is still there"


def test_removing_your_own_copy_puts_the_one_from_ai2_back(home, monkeypatch, capsys):
    from ai2 import cli
    monkeypatch.setattr(pack, "load_catalog", lambda: [])   # this copy is not the catalog's
    _a_system_pack(home, monkeypatch, version="2026-09-18")
    out_path = str(home / "newer.ai2pack")
    make_collection("src", {"newer.txt": ["A newer answer."]})
    pack.export_pack("src", out_path, dict(TEMPLATE, id="ai2-help", title="AI-2 Help",
                                           version="2026-10-01", revision=2))
    doc.remove_collection("src")
    monkeypatch.setattr(runtime, "find_model_file", lambda f: "/m/" + f)
    assert cli.main(["knowledge", "install", out_path]) == 0
    capsys.readouterr()
    assert cli.main(["knowledge", "list"]) == 0
    out = capsys.readouterr().out
    assert "your copy, over the version that comes with AI-2 (version 2026-09-18)" in out
    assert cli.main(["knowledge", "remove", "ai2-help"]) == 0
    said = capsys.readouterr().out
    assert "Removed your copy of ai2-help" in said and "2026-09-18) is in use again" in said
    assert doc.is_system("ai2-help")


def test_a_system_pack_cannot_be_indexed_into_or_forgotten(home, monkeypatch, capsys):
    """Both would quietly leave a copy of your own on top of the pack: an
    empty one, in the case of forget."""
    from ai2 import cli
    _a_system_pack(home, monkeypatch)
    f = home / "note.txt"
    f.write_text("hello", encoding="utf-8")
    assert cli.main(["doc", "index", "--in", "ai2-help", str(f)]) == 1
    assert "not yours to change" in capsys.readouterr().err
    assert cli.main(["doc", "forget", "--in", "ai2-help", "help.txt"]) == 1
    err = capsys.readouterr().err
    assert "cannot be changed" in err and "sudo pacman -R ai2-help" in err
    assert doc.is_system("ai2-help") and doc.list_collections() == ["ai2-help"]


def _tool(name):
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).parent.parent / "tools" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_cataloged_pack_has_its_signature():
    """The chat tells from ai2/data/signatures/ whether a Knowledge Pack that
    is not on the computer would show a passage for a question. A file made
    from another pack file than the one the catalog names (an older revision,
    or none at all) would point people at the wrong Knowledge Pack or at
    nothing, so each file is pinned to the hash of its catalog entry, and the
    package build refuses to go on without that."""
    import hashlib
    import importlib.resources
    import json
    import pathlib
    folder = importlib.resources.files("ai2").joinpath("data/signatures")
    catalog = pack.load_catalog()
    for e in catalog:
        raw = folder.joinpath(e["id"] + ".sig").read_bytes()
        cut = raw.index(b"\n") + 1
        assert json.loads(raw[:cut]) == {
            "format": 1, "id": e["id"], "revision": e["revision"], "pack_sha256": e["sha256"],
            "model": e["embedder"], "dims": 768, "count": e["parts"],
            "body_sha256": hashlib.sha256(raw[cut:]).hexdigest(),
        }, f"{e['id']}: run tools/build-pack-signatures.py"
        assert len(raw) == cut + 4 * e["parts"] + 768 * e["parts"], f"{e['id']}: length"
    assert sorted(f.name for f in folder.iterdir() if f.name.endswith(".sig")) == sorted(
        e["id"] + ".sig" for e in catalog)
    assert _tool("build-pack-signatures").problems(catalog) == []
    build = pathlib.Path("packaging/build-packages.sh").read_text()
    assert 'build-pack-signatures.py" --check' in build
    assert "refusing to build ai-2 with stale Knowledge Pack signatures" in build
    assert '"data/signatures/*.sig"' in pathlib.Path("pyproject.toml").read_text()


def _a_pack_file(home, name, texts, model="nomic-embed-text-v1.5"):
    """A file with the index of a Knowledge Pack in it, and its catalog entry."""
    make_collection(name, {"b.txt": texts[1:], "a.txt": texts[:1]}, model=model)
    folder = home / "packs" / name
    folder.mkdir(parents=True)
    path = folder / f"{name}-r1.ai2pack"
    with zipfile.ZipFile(path, "w") as z:
        z.write(doc.index_path(name), "index.sqlite")
    doc.remove_collection(name)
    return {"id": name, "revision": 1, "embedder": model, "parts": len(texts), "size_bytes": path.stat().st_size,
            "sha256": pack.sha256_file(str(path)), "url": f"https://example.org/packs/{name}/{path.name}"}


def test_signatures_are_made_from_the_pack_file_the_catalog_names(home):
    """One file per entry. It holds the header that pins it, the length of
    every stored vector, then the vectors as bytes, documents by name. The
    same input gives the same bytes, a file with no entry goes, and a pack
    file that is not the one in the catalog stops the run before anything is
    written."""
    import array
    import hashlib
    import json
    import math
    sig = _tool("build-pack-signatures")
    texts = ["Madrid", "castellano y bandera", "la mili en Madrid"]
    entry = _a_pack_file(home, "tiny", texts)
    out = home / "signatures"
    out.mkdir()
    (out / "gone.sig").write_bytes(b"x")
    (out / "notes.txt").write_text("kept")
    assert sig.build([entry], str(home / "packs"), str(out), dims=8) == 0
    assert sorted(p.name for p in out.iterdir()) == ["notes.txt", "tiny.sig"]
    raw = (out / "tiny.sig").read_bytes()
    cut = raw.index(b"\n") + 1
    assert json.loads(raw[:cut]) == {"format": 1, "id": "tiny", "revision": 1, "pack_sha256": entry["sha256"],
                                     "model": "nomic-embed-text-v1.5", "dims": 8, "count": 3,
                                     "body_sha256": hashlib.sha256(raw[cut:]).hexdigest()}
    assert len(raw) == cut + 4 * 3 + 8 * 3
    norms = array.array("f", raw[cut:cut + 12])
    block = array.array("b", raw[cut + 12:])
    assert max(abs(x) for x in block) == 127
    # a.txt comes first whatever order the documents went in, and each stored
    # vector points the way the part's own vector does
    for k, text in enumerate(texts):
        stored, want = block[k * 8:(k + 1) * 8], vec(text)
        cosine = sum(a * b for a, b in zip(stored, want)) / (norms[k] * math.sqrt(sum(x * x for x in want)))
        assert cosine > 0.999, text
        assert abs(norms[k] - math.sqrt(sum(x * x for x in stored))) < 1e-3
    assert sig.problems([entry], str(out), dims=8) == []
    assert sig.build([entry], str(home / "packs"), str(out), dims=8) == 0
    assert (out / "tiny.sig").read_bytes() == raw

    with pytest.raises(sig.Stop, match="SHA-256"):
        sig.build([dict(entry, sha256="0" * 64)], str(home / "packs"), str(out), dims=8)
    with pytest.raises(sig.Stop, match="the catalog says nomic-embed-text-v2-moe"):
        sig.build([dict(entry, embedder=V2)], str(home / "packs"), str(out), dims=8)
    with pytest.raises(sig.Stop, match="3 parts, the catalog says 4"):
        sig.build([dict(entry, parts=4)], str(home / "packs"), str(out), dims=8)
    with pytest.raises(sig.Stop, match="8 numbers, 16 are needed"):
        sig.build([entry], str(home / "packs"), str(out), dims=16)
    with pytest.raises(sig.Stop, match="is not there"):
        sig.build([entry, dict(entry, id="absent")], str(home / "packs"), str(out), dims=8)
    assert (out / "tiny.sig").read_bytes() == raw and not (out / "absent.sig").exists()
    # Every file is worked out before any is written. A pack file further down
    # the catalog that is not the right one leaves the files of the ones
    # before it as they were, and the ones with no entry are not removed.
    other = _a_pack_file(home, "other", ["bandera", "Madrid"])
    (out / "tiny.sig").write_bytes(b"from the release before")
    (out / "gone.sig").write_bytes(b"x")
    for bad in (dict(other, sha256="0" * 64), dict(other, parts=5), dict(other, id="absent"),
                {k: v for k, v in other.items() if k != "parts"}):
        with pytest.raises(sig.Stop):
            sig.build([entry, bad], str(home / "packs"), str(out), dims=8)
        assert (out / "tiny.sig").read_bytes() == b"from the release before"
        assert sorted(p.name for p in out.iterdir()) == ["gone.sig", "notes.txt", "tiny.sig"]
    assert sig.build([entry, other], str(home / "packs"), str(out), dims=8) == 0
    assert (out / "tiny.sig").read_bytes() == raw
    assert sorted(p.name for p in out.iterdir()) == ["notes.txt", "other.sig", "tiny.sig"]


def test_the_signature_check_tells_a_stale_file_without_reading_a_pack(home):
    """What the package build runs. A new revision in the catalog, another
    search model, a cut file, a missing one and one too many are each said."""
    sig = _tool("build-pack-signatures")
    entry = _a_pack_file(home, "tiny", ["Madrid", "castellano", "bandera"])
    out = home / "signatures"
    sig.build([entry], str(home / "packs"), str(out), dims=8)
    (home / "packs" / "tiny" / "tiny-r1.ai2pack").unlink()
    assert sig.problems([entry], str(out), dims=8) == []
    for change, said in (({"sha256": "0" * 64}, "pack_sha256"), ({"revision": 2}, "revision"),
                         ({"embedder": V2}, "model"), ({"parts": 4}, "count")):
        found = sig.problems([dict(entry, **change)], str(out), dims=8)
        assert len(found) == 1 and said in found[0], change
    assert "dims" in sig.problems([entry], str(out), dims=16)[0]
    assert sig.problems([entry, dict(entry, id="other")], str(out), dims=8) == ["other: no signature"]
    assert sig.problems([], str(out), dims=8) == ["tiny.sig: the catalog has no such Knowledge Pack"]
    whole = (out / "tiny.sig").read_bytes()
    (out / "tiny.sig").write_bytes(whole[:-1])
    assert "bytes, not" in sig.problems([entry], str(out), dims=8)[0]
    (out / "tiny.sig").write_bytes(b"not a signature")
    assert "no readable first line" in sig.problems([entry], str(out), dims=8)[0]
    # The first line and the length are right and the vectors are not the
    # ones the file was written with.
    cut = whole.index(b"\n") + 1
    for body in (bytes(len(whole) - cut), whole[cut:-1] + bytes([whole[-1] ^ 1]), whole[cut + 1:] + whole[cut:cut + 1]):
        (out / "tiny.sig").write_bytes(whole[:cut] + body)
        found = sig.problems([entry], str(out), dims=8)
        assert len(found) == 1 and "are not the ones it was written with" in found[0]
    # a file from before the first line carried body_sha256 is another format
    import json
    head = json.loads(whole[:cut])
    del head["body_sha256"]
    (out / "tiny.sig").write_bytes(json.dumps(head, separators=(",", ":")).encode() + b"\n" + whole[cut:])
    assert "another format" in sig.problems([entry], str(out), dims=8)[0]
    (out / "tiny.sig").write_bytes(whole)
    assert sig.problems([entry], str(out), dims=8) == []
    # a catalog entry that is not whole is said, not a traceback
    found = sig.problems([{k: v for k, v in entry.items() if k != "parts"}], str(out), dims=8)
    assert found == ["tiny: the catalog entry has no parts"]


def test_the_signature_tool_exits_with_what_the_build_goes_by(home, monkeypatch, capsys):
    """packaging/build-packages.sh refuses a build on the exit code of
    --check alone. 0 the files match, 1 they do not or could not be made. An
    option the tool does not know, --help included, exits without a download
    and without writing."""
    sig = _tool("build-pack-signatures")
    entry = _a_pack_file(home, "tiny", ["Madrid", "castellano", "bandera"])
    out = home / "signatures"
    (home / "packs.yml").write_text(yaml.safe_dump({"version": 1, "packs": [entry]}))
    monkeypatch.setattr(sig, "CATALOG", str(home / "packs.yml"))
    monkeypatch.setattr(sig, "SIG_DIR", str(out))
    monkeypatch.setattr(sig, "DIMS", 8)
    monkeypatch.setattr(sig, "fetch", lambda *a: pytest.fail("a download was started"))
    assert sig.main(["--check"]) == 1 and "tiny: no signature" in capsys.readouterr().out
    for argv in (["--help"], ["-h"], ["--chek"], ["--check", "--force"], ["--check", str(home / "packs")],
                 [str(home / "packs"), "more"], ["-x", str(home / "packs")]):
        assert sig.main(argv) == (0 if argv[0] in ("--help", "-h") else 2), argv
        assert not out.exists(), argv
    assert "usage" in capsys.readouterr().out
    assert sig.main([str(home / "packs")]) == 0 and sig.main(["--check"]) == 0
    whole = (out / "tiny.sig").read_bytes()
    (out / "tiny.sig").write_bytes(whole[:-1] + bytes([whole[-1] ^ 1]))
    capsys.readouterr()
    assert sig.main(["--check"]) == 1
    assert "does not match the catalog" in capsys.readouterr().out
    (out / "tiny.sig").write_bytes(whole)
    (out / "stray.sig").write_bytes(b"x")
    assert sig.main(["--check"]) == 1
    (out / "stray.sig").unlink()
    # the pack file is gone, so the files cannot be made, and that is exit 1 with nothing changed
    (home / "packs" / "tiny" / "tiny-r1.ai2pack").unlink()
    assert sig.main([str(home / "packs")]) == 1 and "nothing was written" in capsys.readouterr().out
    assert (out / "tiny.sig").read_bytes() == whole and sig.main(["--check"]) == 0
    # a catalog entry that is not whole
    (home / "packs.yml").write_text(yaml.safe_dump({"version": 1, "packs": [{"id": "tiny", "revision": 1}]}))
    assert sig.main(["--check"]) == 1 and "the catalog entry has no" in capsys.readouterr().out
    assert sig.main([str(home / "packs")]) == 1 and (out / "tiny.sig").read_bytes() == whole


def test_the_catalog_sync_ends_by_making_the_signatures(home, monkeypatch):
    """One command before a release makes the catalog copy and the signatures
    pinned to it. From a working copy the pack files are the ones beside the
    catalog; --check writes nothing and makes nothing. When the signatures
    could not be made the command fails with the code of that step."""
    sync = _tool("sync-pack-catalog")
    source = home / "ai2-knowledge" / "catalog"
    source.mkdir(parents=True)
    (source / "community.yml").write_text(yaml.safe_dump({"version": 1, "packs": [{"id": "tiny"}]}))
    (source / "categories.yml").write_text(yaml.safe_dump({"version": 1, "categories": [{"code": "01", "en": "x"}]}))
    monkeypatch.setattr(sync, "TARGET", str(home / "packs.yml"))
    monkeypatch.setattr(sync, "CATEGORIES_TARGET", str(home / "pack-categories.yml"))
    ran = []

    class Done:
        returncode = 0

    class Failed:
        returncode = 1

    monkeypatch.setattr(sync.subprocess, "run", lambda command, **kw: ran.append(command) or Failed())
    monkeypatch.setattr(sync.sys, "argv", ["sync-pack-catalog.py", str(source / "community.yml")])
    assert sync.main() == 1 and len(ran) == 1
    ran.clear()
    monkeypatch.setattr(sync.subprocess, "run", lambda command, **kw: ran.append(command) or Done())
    monkeypatch.setattr(sync.sys, "argv", ["sync-pack-catalog.py", str(source / "community.yml")])
    assert sync.main() == 0
    assert yaml.safe_load((home / "packs.yml").read_text())["packs"] == [{"id": "tiny"}]
    assert len(ran) == 1 and ran[0][1].endswith("tools/build-pack-signatures.py")
    assert ran[0][2:] == [str(home / "ai2-knowledge" / "packs")]
    monkeypatch.setattr(sync.sys, "argv", ["sync-pack-catalog.py", "--check", str(source / "community.yml")])
    assert sync.main() == 0 and len(ran) == 1
    # a catalog that could not be written makes no signatures either
    (source / "community.yml").write_text(yaml.safe_dump({"version": 2, "packs": []}))
    monkeypatch.setattr(sync.sys, "argv", ["sync-pack-catalog.py", str(source / "community.yml")])
    assert sync.main() == 1 and len(ran) == 1


def test_the_catalog_is_read_with_the_fast_loader_when_there_is_one(monkeypatch):
    """The chat reads the catalog for every question no installed Knowledge
    Pack matched, and the plain loader took about as long as the whole scan
    of the signatures. The result is the same either way, and a PyYAML
    without the C loader still reads it."""
    import importlib.resources
    text = importlib.resources.files("ai2").joinpath("data/packs.yml").read_text()
    plain = yaml.safe_load(text)["packs"]
    assert pack.load_catalog() == plain and len(plain) > 10
    used = []
    real = yaml.load
    monkeypatch.setattr(yaml, "load", lambda stream, Loader: used.append(Loader) or real(stream, Loader=Loader))
    if hasattr(yaml, "CSafeLoader"):
        assert pack.load_catalog() == plain and used == [yaml.CSafeLoader]
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    used.clear()
    assert pack.load_catalog() == plain and used == [yaml.SafeLoader]


# ------------------------------------------------- search term labels

def test_a_pack_declares_the_labels_of_its_search_terms(home, monkeypatch):
    """Optional, in the author's own words and spelling, and inside the file, so
    it works on a computer whose catalog has never heard of the pack. A file
    without the field is what every earlier AI-2 wrote and installs as before."""
    make_collection("pl", {"a.txt": ["Jak kliknąć\n\nSłowa kluczowe: menu kontekstowe, kliknięcie\n\nWskaż element."]})
    out, plain = str(home / "pl.ai2pack"), str(home / "plain.ai2pack")
    labels = ["Słowa kluczowe", "Search terms"]
    m = pack.export_pack("pl", out, {"id": "pl", "title": "Polski", "search_terms_labels": labels})
    assert m["search_terms_labels"] == labels and pack.read_manifest(out)["search_terms_labels"] == labels
    assert pack.check_manifest(m) == []
    older = pack.export_pack("pl", plain, {"id": "pl", "title": "Polski"})
    assert "search_terms_labels" not in older and "search_terms_labels" not in pack.read_manifest(plain)
    assert "search_terms_labels" not in pack.export_pack("pl", plain, {"id": "pl", "title": "P",
                                                                      "search_terms_labels": []})
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["index.sqlite", "manifest.yml"]
    for wrong in (["Słowa kluczowe:"], ["a", "a"], "Słowa kluczowe", [" a"], ["a\nb"]):
        with pytest.raises(pack.PackError, match="search"):
            pack.export_pack("pl", str(home / "wrong.ai2pack"), {"id": "pl", "title": "P", "search_terms_labels": wrong})
        bad = str(home / "bad.ai2pack")
        _rewrite(out, bad, manifest=lambda man: dict(man, search_terms_labels=wrong))
        with pytest.raises(pack.PackError, match="search"):
            pack.install_pack(bad)
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "friend"))               # another computer, no catalog entry
    name, installed, _ = pack.install_pack(out)
    assert pack.manifest_of(name)["search_terms_labels"] == labels
    assert pack.search_terms_labels(pack.manifest_of(name), records=[]) == labels
    assert pack.catalog_entry("pl") is None


def test_labels_come_from_the_pack_or_else_from_the_record_of_that_exact_file():
    digest = "ab" * 32
    manifest = {"id": "first-aid", "revision": 3, "index": {"sha256": digest}}
    record = {"id": "first-aid", "revision": 3, "index_sha256": digest, "search_terms_labels": ["Search terms"]}
    assert pack.search_terms_labels(manifest, [record]) == ["Search terms"]
    assert pack.search_terms_labels(manifest, []) == []
    for other in ({"id": "first-aid-2"}, {"revision": 4}, {"index": {"sha256": "cd" * 32}}, {"index": {}}):
        assert pack.search_terms_labels({**manifest, **other}, [record]) == []
    assert pack.search_terms_labels({"id": "first-aid", "index": {"sha256": digest}},
                                    [dict(record, revision=1)]) == ["Search terms"]         # no revision is 1
    # the pack's own word wins and the two are never added up
    assert pack.search_terms_labels(dict(manifest, search_terms_labels=["Keywords"]), [record]) == ["Keywords"]
    # a declaration that cannot be used gives titles only, not the record
    for wrong in (["a:"], [], "Search terms", None):
        assert pack.search_terms_labels(dict(manifest, search_terms_labels=wrong), [record]) == []
    assert pack.search_terms_labels(manifest, [dict(record, search_terms_labels=["a:"])]) == []
    assert pack.search_terms_labels(None, [record]) == []


def test_the_packaged_catalog_carries_the_records_beside_the_packs():
    records = pack.search_terms_records()
    assert len(records) == 14 and len({(r["id"], r["revision"]) for r in records}) == 14
    assert {label for r in records for label in r["search_terms_labels"]} == {"Search terms", "Términos de búsqueda"}
    assert all(set(r) == {"id", "revision", "index_sha256", "search_terms_labels"} for r in records)
    packs = pack.load_catalog()
    assert all("id" in p and "url" in p for p in packs) and not any("index_sha256" in p for p in packs)
    without = {"ai2-help", "ai2-help-es", "ai2-help-de", "linux-essentials", "php-essentials",
               "mysql-mariadb-essentials", "everyday"}
    assert without.isdisjoint(r["id"] for r in records)


def test_the_records_are_read_from_the_catalog_once(monkeypatch):
    """Hardware gate of 0.43.0: with 21 Knowledge Packs, Find in titles read the whole catalog
    21 times. The same records still come back, as a list of the caller's own."""
    pack._records_in.cache_clear()
    reads = []
    real = pack._load_yaml
    monkeypatch.setattr(pack, "_load_yaml", lambda text: (reads.append(1), real(text))[1])
    first = pack.search_terms_records()
    for _ in range(20):
        assert pack.search_terms_records() == first
    assert len(reads) == 1 and len(first) == 14
    # What a caller does to its list, to a record or to a record's labels reaches no later call.
    kept = pack.search_terms_records()
    first[0]["search_terms_labels"].append("changed")
    first[0]["id"] = "changed"
    first.clear()
    assert pack.search_terms_records() == kept and len(kept) == 14 and len(reads) == 1


def test_the_catalog_sync_keeps_the_records_also_when_a_pack_moves_on(home, monkeypatch, capsys):
    sync = _tool("sync-pack-catalog")
    source = home / "ai2-knowledge" / "catalog"
    source.mkdir(parents=True)
    record = {"id": "tiny", "revision": 1, "index_sha256": "ab" * 32, "search_terms_labels": ["Search terms"]}
    (source / "categories.yml").write_text(yaml.safe_dump({"version": 1, "categories": [{"code": "01", "en": "x"}]}))
    monkeypatch.setattr(sync, "TARGET", str(home / "packs.yml"))
    monkeypatch.setattr(sync, "CATEGORIES_TARGET", str(home / "pack-categories.yml"))

    class Done:
        returncode = 0
    monkeypatch.setattr(sync.subprocess, "run", lambda command, **kw: Done())

    def run(catalog, *flags):
        (source / "community.yml").write_text(yaml.safe_dump(catalog, allow_unicode=True))
        monkeypatch.setattr(sync.sys, "argv", ["sync-pack-catalog.py", *flags, str(source / "community.yml")])
        return sync.main()
    first = {"version": 1, "packs": [{"id": "tiny", "revision": 1}], "search_terms_records": [record]}
    assert run(first) == 0
    copy = yaml.safe_load((home / "packs.yml").read_text())
    assert copy == first and list(copy) == ["version", "packs", "search_terms_records"]
    assert run(first, "--check") == 0
    moved = {"version": 1, "packs": [{"id": "tiny", "revision": 2}], "search_terms_records": [record]}
    assert run(moved, "--check") == 1 and run(moved) == 0
    assert yaml.safe_load((home / "packs.yml").read_text()) == moved
    assert run(dict(moved, search_terms_records=[]), "--check") == 1               # a record gone is a difference
    assert run(dict(moved, search_terms_records="x")) == 1
    # A catalog that lost a record is refused: the files it describes are on people's computers.
    plain = {"version": 1, "packs": [{"id": "tiny", "revision": 2}]}
    other = dict(record, id="other")
    # Nothing is written then, the categories neither (review of workspace PR 285).
    files = [home / "packs.yml", home / "pack-categories.yml"]
    before = [f.read_bytes() for f in files]
    newer = {"version": 1, "categories": [{"code": "01", "en": "x"}, {"code": "02", "en": "y"}]}
    (source / "categories.yml").write_text(yaml.safe_dump(newer))
    for without in (plain, dict(moved, search_terms_records=[other])):
        capsys.readouterr()
        assert run(without) == 1 and [f.read_bytes() for f in files] == before
        said = capsys.readouterr().out
        assert "no longer has 1 of the 1 record(s)" in said and "tiny revision 1, index abababababab" in said
        assert "Nothing was written." in said and "--drop-records" in said
    # Categories that cannot be copied leave the catalog copy alone as well.
    (source / "categories.yml").write_text(yaml.safe_dump({"version": 2}))
    assert run(dict(moved, packs=[{"id": "tiny", "revision": 3}])) == 1 and [f.read_bytes() for f in files] == before
    (source / "categories.yml").write_text(yaml.safe_dump(newer))
    # More records, and a record whose labels changed, are no loss.
    relabeled = dict(record, search_terms_labels=["Keywords"])
    more = dict(moved, search_terms_records=[relabeled, other])
    assert run(more) == 0 and yaml.safe_load((home / "packs.yml").read_text()) == more
    assert yaml.safe_load((home / "pack-categories.yml").read_text()) == newer
    # Taking them out is asked for by name.
    assert run(plain, "--drop-records") == 0 and "search_terms_records" not in (home / "packs.yml").read_text()
    assert "2 record(s) of search terms taken out, as asked" in capsys.readouterr().out
    assert run(plain) == 0                                                          # a catalog with none, as before
