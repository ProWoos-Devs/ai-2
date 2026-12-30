"""`ai-2 gopher`: the protocol itself, spoken over a real socket."""
import socket
import socketserver
import threading
import time

import pytest
import yaml

from ai2 import chatstore, doc, gopher


def vec(text):
    keys = ("madrid", "capital", "frozen", "program", "disk", "x", "y", "z")
    return [1.0 if k in text.lower() else 0.05 for k in keys]


def talk(server, request: str) -> str:
    """One Gopher exchange: send a selector (and query), read to the end."""
    host, port = server.server_address
    with socket.create_connection((host, port), timeout=10) as s:
        s.sendall(request.encode() + b"\r\n")
        out = b""
        while True:
            block = s.recv(4096)
            if not block:
                break
            out += block
    return out.decode()


@pytest.fixture
def library(tmp_path, monkeypatch):
    """One installed pack and one collection of the user's own."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    conn = doc.open_store(doc.index_path("everyday"))
    doc.set_store_model(conn, "nomic-embed-text-v1.5", 8)
    doc.add_document(conn, "spain.txt", "spain.txt",
                     ["Spain The capital of Spain is Madrid.", "The currency used in Spain is the euro."],
                     [vec("madrid capital"), vec("euro")], words=14, pages=[(1, 1), (1, 1)])
    conn.close()
    manifest = {"id": "everyday", "title": "Everyday Reference", "version": "2026-09-16",
                "license": "CC0-1.0", "attribution": "Facts from Wikidata.", "format": 1}
    (tmp_path / "data/ai2/doc/everyday/manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    mine = doc.open_store(doc.index_path("my-notes"))
    doc.set_store_model(mine, "nomic-embed-text-v1.5", 8)
    doc.add_document(mine, "private.txt", "/home/me/private.txt", ["My private disk notes."],
                     [vec("disk")], words=4)
    mine.close()
    return tmp_path


def serve(everything=False, embed=None):
    server = gopher.serve(embed or (lambda model_id, text: vec(text)), host="127.0.0.1", port=0,
                          everything=everything)
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_root_menu_offers_only_packs_until_all_is_given(library):
    server = serve()
    try:
        root = talk(server, "")
        assert "7Ask Everyday Reference\t/search/everyday\t127.0.0.1\t" in root
        assert "1What is in Everyday Reference\t/list/everyday\t" in root
        assert "my-notes" not in root                      # the user's own documents stay private
        assert root.endswith(".\r\n") and root.count("\r\n") > 3
    finally:
        server.shutdown()
    server = serve(everything=True)
    try:
        assert "/search/my-notes" in talk(server, "")
    finally:
        server.shutdown()


def test_search_returns_the_passage_and_the_pack_terms(library):
    server = serve()
    try:
        out = talk(server, "/search/everyday\twhat is the capital of Spain?")
        assert "i[1] spain.txt, page 1\t" in out
        assert "The capital of Spain is Madrid." in out
        assert "0    Read the complete topic\t/doc/everyday/spain.txt\t" in out
        assert "iClosest passages\t" in out
        assert "7Search again\t/search/everyday\t" in out and "1Knowledge Packs\t/knowledge\t" in out
        assert "Facts from Wikidata." in out
        assert talk(server, "/search/everyday\t   ").startswith("3Type a question")
        assert talk(server, "/search/my-notes\tdisk").startswith("3No knowledge called")
    finally:
        server.shutdown()


def test_document_is_text_with_the_overlap_trimmed(library):
    server = serve()
    try:
        out = talk(server, "/doc/everyday/spain.txt")
        assert out.startswith("spain.txt\r\n=========\r\n")
        assert "The capital of Spain is Madrid. The currency used in Spain is the euro." in out.replace("\r\n", " ")
        assert out.endswith(".\r\n")
        assert talk(server, "/doc/everyday/ghost.txt").startswith("3No document called")
    finally:
        server.shutdown()


def test_bad_selectors_are_refused(library):
    server = serve()
    try:
        for selector in ("/doc/../../etc/passwd", "/list/../secrets", "/search/Bad Name\tq",
                         "/nonsense", "/doc/everyday"):
            assert talk(server, selector).startswith("3"), selector
        assert talk(server, "/list/everyday").startswith("iEveryday Reference")
    finally:
        server.shutdown()


def test_an_embedding_failure_is_reported_not_crashed(library):
    def broken(model_id, text):
        raise RuntimeError("the embedding server did not start")
    server = serve(embed=broken)
    try:
        out = talk(server, "/search/everyday\tanything")
        assert out.startswith("3Cannot answer right now (the embedding server did not start)")
        assert talk(server, "").startswith("i")          # the server is still up
    finally:
        server.shutdown()


def test_join_parts_trims_the_overlap_and_text_pages_escape_a_lone_dot():
    parts = ["one two three four five", "four five six seven", "seven eight"]
    assert gopher.join_parts(parts, max_overlap=5).split() == \
        "one two three four five six seven eight".split()
    assert gopher.join_parts([]) == ""
    page = gopher.text_page("a\n.\nb")
    assert page == "a\r\n..\r\nb\r\n.\r\n"


def test_menu_lines_cannot_be_broken_by_a_tab_in_a_name():
    out = gopher.line("0", "a\tname\nwith control", "/doc/x\ty", "host", 70)
    assert out == "0a name with control\t/doc/x y\thost\t70\r\n"


def test_one_question_at_a_time_by_default(library):
    """A search embeds the question and then scans every vector in plain
    Python, seconds of a core on the machines AI-2 is built for. Threads would
    let one eager client start several at once, so the default server is
    sequential and `--workers N` bounds the rest."""
    import threading
    import time
    started, done = [], []
    gate = threading.Event()

    def slow_embed(model_id, text):
        started.append(time.monotonic())
        gate.wait(5)
        done.append(time.monotonic())
        return vec(text)

    server = serve(embed=slow_embed)
    assert isinstance(server, gopher.Sequential) and server.gate is None
    try:
        first = threading.Thread(target=talk, args=(server, "/search/everyday\tcapital"))
        first.start()
        while not started:
            time.sleep(0.02)
        # the second request cannot even begin while the first is being answered
        second = threading.Thread(target=talk, args=(server, "/search/everyday\tcapital"))
        second.start()
        time.sleep(0.3)
        assert len(started) == 1, "a second question was answered while the first was still running"
        gate.set()
        first.join(10)
        second.join(10)
        assert len(started) == 2 and len(done) == 2
    finally:
        gate.set()
        server.shutdown()


def test_workers_bounds_how_many_run_at_once(library):
    import threading
    import time
    inside = []
    peak = [0]
    gate = threading.Event()

    def slow_embed(model_id, text):
        inside.append(1)
        peak[0] = max(peak[0], len(inside))
        gate.wait(5)
        inside.pop()
        return vec(text)

    server = serve(embed=slow_embed)
    server.shutdown()
    server = gopher.serve(slow_embed, host="127.0.0.1", port=0, workers=2)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert isinstance(server, gopher.Threaded)
        threads = [threading.Thread(target=talk, args=(server, "/search/everyday\tcapital")) for _ in range(4)]
        for t in threads:
            t.start()
        time.sleep(0.5)
        assert peak[0] <= 2, f"{peak[0]} questions ran at once with --workers 2"
        gate.set()
        for t in threads:
            t.join(10)
    finally:
        gate.set()
        server.shutdown()


def test_search_and_document_name_the_source_url_and_licence(library, tmp_path):
    """Gopher says where the text came from the way the command line does:
    the document's own source URL, the pack and its licence, the attribution."""
    import yaml
    manifest = yaml.safe_load((tmp_path / "data/ai2/doc/everyday/manifest.yml").read_text())
    manifest["sources"] = [{"file": "spain.txt", "title": "Spain", "url": "https://example.org/spain"}]
    (tmp_path / "data/ai2/doc/everyday/manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    server = serve()
    try:
        out = talk(server, "/search/everyday\twhat is the capital of Spain?")
        assert "i    source: https://example.org/spain\t" in out
        assert "From the Knowledge Pack Everyday Reference (CC0-1.0), version" in out
        assert "Facts from Wikidata." in out
        page = talk(server, "/doc/everyday/spain.txt")
        assert "Source: https://example.org/spain" in page
        assert "From the Knowledge Pack Everyday Reference (CC0-1.0), version" in page
        assert "Facts from Wikidata." in page
    finally:
        server.shutdown()


# ---------------------------------------------------- chat, this computer only

def chat_server(reply, tmp_path=None):
    server = gopher.serve(lambda model_id, text: vec(text), host="127.0.0.1", port=0, chat_reply=reply)
    server.menus.port = server.server_address[1]
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def items(reply, kind="7"):
    return [l.split("\t") for l in reply.splitlines() if l.startswith(kind)]


def test_chat_item_is_offered_only_to_this_computer(library):
    server = chat_server(lambda h: iter(["hi"]))
    try:
        assert any("/chat" == i[1] for i in items(talk(server, "")))
        assert "/chat" not in server.menus.root(local=False)
        assert items(server.menus.root(local=True))[0][1:3] == ["/chat", "127.0.0.1"]
    finally:
        server.shutdown()


def test_a_server_with_no_chat_keeps_the_old_menu(library):
    server = serve()
    try:
        assert "/chat" not in talk(server, "")
        assert talk(server, "/chat\thello").startswith("3")
    finally:
        server.shutdown()


def test_chat_refuses_a_peer_on_the_network(library):
    server = chat_server(lambda h: pytest.fail("the model must not be asked"))
    sent = []

    class Fake(gopher.Handler):
        def __init__(self):
            self.server = server
            self.wfile = type("W", (), {"write": lambda _s, b: sent.append(b)})()
    try:
        Fake()._chat("/chat", "hello", local=False)
        assert sent[0].startswith(b"3Chat answers only on the computer")
        assert "192.168.1.5" not in gopher.LOOPBACK and "127.0.0.1" in gopher.LOOPBACK
    finally:
        server.shutdown()


def test_chat_answer_ends_with_the_next_question_and_keeps_the_conversation(library):
    seen = []

    def reply(history):
        seen.append(list(history))
        return iter(["Hola, ", "soy la IA.\n", "Segunda linea."])
    server = chat_server(reply)
    try:
        first = talk(server, "/chat\tquien eres")
        assert "i> quien eres" in first and "Processing" in first
        assert "iHola, soy la IA." in first and "iSegunda linea." in first and first.endswith(".\r\n")
        next_item, new_item = items(first)
        assert next_item[1].startswith("/chat/") and new_item[1] == "/chat"
        talk(server, f"{next_item[1]}\ty ahora")
        assert [m["content"] for m in seen[1]] == ["quien eres", "Hola, soy la IA.\nSegunda linea.", "y ahora"]
        talk(server, "/chat\totra cosa")
        assert [m["content"] for m in seen[2]] == ["otra cosa"]      # a new conversation
    finally:
        server.shutdown()


def test_the_page_holds_the_whole_conversation(library):
    answers = iter(["First answer.", "Second answer."])
    server = chat_server(lambda h: iter([next(answers)]))
    try:
        first = talk(server, "/chat\tone")
        key = items(first)[0][1]
        second = talk(server, f"{key}\ttwo")
        order = [second.index(t) for t in ("i> one", "iFirst answer.", "i> two", "iSecond answer.")]
        assert order == sorted(order)
        # how the last answer started is not part of the conversation, so a client can drop it
        assert second.count("Processing") == 1
        assert f"Processing ...\t{gopher.CHAT_STATUS}\t" in second
        page = talk(server, key)
        assert "i> two" in page and "iSecond answer." in page and "Processing" not in page
    finally:
        server.shutdown()


def test_the_chat_page_opens_empty_without_asking_the_model(library):
    server = chat_server(lambda h: pytest.fail("the model must not be asked"))
    try:
        page = talk(server, "/chat")
        assert "Type your question" in page and page.endswith(".\r\n")
        assert [i[1] for i in items(page)] == ["/chat"]
        assert talk(server, "/chat/nobody") == page       # a conversation the server no longer has
        assert not server.menus.chat.sessions
    finally:
        server.shutdown()


def test_a_cancelled_question_stays_off_the_page():
    def reply(history):
        yield "An answer.\n"
    chat = gopher.Chat(reply)

    def leaves(text):
        if "An answer" in text:
            raise BrokenPipeError
    with pytest.raises(OSError):
        chat.answer("", "first", leaves, 7070)
    key = next(iter(chat.sessions))
    sent = []
    chat.answer(key, "second", sent.append, 7070)
    assert "first" not in "".join(sent)


def test_a_conversation_page_has_a_limit():
    chat = gopher.Chat(lambda h: iter(["Yes."]))
    sent = []
    chat.answer("", "0", sent.append, 7070)
    key = next(iter(chat.sessions))
    for n in range(1, gopher.CHAT_SHOWN + 3):
        chat.answer(key, str(n), sent.append, 7070)
    page = chat.page(key, 7070)
    assert page.count("iYes.") == gopher.CHAT_SHOWN and "i> 0\t" not in page


def test_the_model_gets_the_recent_part_only_when_it_outgrows_the_budget():
    seen = []

    def reply(history):
        seen.append([m["content"] for m in history])
        return iter(["b" * 40])
    chat = gopher.Chat(reply, budget=200)
    sent = []
    chat.answer("", "a" * 40, sent.append, 7070)
    key = next(iter(chat.sessions))
    for n in range(4):
        chat.answer(key, "a" * 40, sent.append, 7070)
    assert [len(s) for s in seen] == [1, 3, 5, 1, 3]       # a large cut, then it stays put again
    assert all(s[0].startswith("a") for s in seen)         # it opens with a question
    assert len(chat.sessions[key]) == 10                   # the page keeps everything


def test_a_conversation_too_long_for_the_model_is_retried_with_the_question_alone():
    seen = []

    def reply(history):
        seen.append(len(history))
        if len(history) > 1:
            raise gopher.ContextFull("more than the model can hold")
        return iter(["Fine."])
    chat = gopher.Chat(reply)
    sent = []
    chat.answer("", "one", sent.append, 7070)
    key = next(iter(chat.sessions))
    chat.answer(key, "two", sent.append, 7070)
    assert seen == [1, 3, 1] and "iFine." in "".join(sent)


def test_a_question_too_long_by_itself_says_so_and_stays_usable():
    def reply(history):
        raise gopher.ContextFull("more than the model can hold")
    chat = gopher.Chat(reply)
    sent = []
    chat.answer("", "far too long", sent.append, 7070)
    page = "".join(sent)
    assert "too long for this model" in page and "gave no answer" not in page and page.endswith(".\r\n")
    assert chat.lane.acquire(blocking=False)


def saved_chat(tmp_path, answer="An answer."):
    store = chatstore.Store(str(tmp_path / "chats"))
    return gopher.Chat(lambda h: iter([answer]), store), store


def test_a_conversation_survives_the_server(tmp_path):
    chat, store = saved_chat(tmp_path)
    sent = []
    chat.answer("", "Me llamo Ana", sent.append, 7070)
    key = next(iter(chat.sessions))
    again = gopher.Chat(lambda h: iter(["Otra."]), store)
    page = again.page(key, 7070)
    assert "i> Me llamo Ana" in page and "iAn answer." in page and f"/chat/{key}" in page
    sent = []
    again.answer(key, "Y ahora", sent.append, 7070)
    assert [m["content"] for m in store.load(key)] == ["Me llamo Ana", "An answer.", "Y ahora", "Otra."]


def test_a_reopened_conversation_gives_the_model_the_recent_part(tmp_path):
    chat, store = saved_chat(tmp_path, "b" * 100)
    sent = []
    chat.answer("", "a" * 100, sent.append, 7070)
    key = next(iter(chat.sessions))
    for _ in range(9):
        chat.answer(key, "a" * 100, sent.append, 7070)
    seen = []
    again = gopher.Chat(lambda h: seen.append(len(h)) or iter(["c"]), store, budget=1000)
    again.answer(key, "next", sent.append, 7070)
    assert 1 < seen[0] < 10


def test_a_question_that_was_not_answered_is_not_saved(tmp_path):
    store = chatstore.Store(str(tmp_path / "chats"))
    chat = gopher.Chat(lambda h: iter([]), store)
    chat.answer("", "hello", [].append, 7070)
    assert store.keys() == []


def test_earlier_conversations_is_a_menu_that_reopens_them(tmp_path):
    chat, store = saved_chat(tmp_path)
    sent = []
    chat.answer("", "Primera pregunta", sent.append, 7070)
    key = next(iter(chat.sessions))
    assert f"1Earlier conversations\t{gopher.CHATS_SELECTOR}\t" in "".join(sent)
    menu = chat.conversations(7070)
    assert f"Primera pregunta\t/chat/{key}\t127.0.0.1\t7070" in menu
    assert menu.endswith(".\r\n")


def test_nothing_is_deleted_without_saying_yes(tmp_path):
    chat, store = saved_chat(tmp_path)
    sent = []
    chat.answer("", "one", sent.append, 7070)
    key = next(iter(chat.sessions))
    page = chat.forget(key, False, 7070)
    assert store.keys() == [key] and f"/chats/forget/{key}/yes" in page
    page = chat.forget(key, True, 7070)
    assert store.keys() == [] and key not in chat.sessions and "No saved conversations" in page
    chat.answer("", "two", sent.append, 7070)
    chat.answer("", "three", sent.append, 7070)
    assert "/chats/forget/all/yes" in chat.forget("all", False, 7070) and len(store.keys()) == 2
    chat.forget("all", True, 7070)
    assert store.keys() == [] and not chat.sessions


def test_a_conversation_name_cannot_reach_outside_its_folder(tmp_path):
    chat, store = saved_chat(tmp_path)
    secret = tmp_path / "secret.json"
    secret.write_text('{"messages": []}')
    assert store.load("../secret") is None and store.delete("../secret") is False and secret.exists()
    assert "Type your question" in chat.page("../secret", 7070)


def test_conversations_answer_only_this_computer(library):
    server = chat_server(lambda h: iter(["hi"]))
    try:
        sent = []

        class Fake:
            wfile = type("W", (), {"write": staticmethod(sent.append)})()
            connection = None
            server = None
        Fake.server = server
        gopher.Handler._chat(Fake(), "/chats", "", local=False)
        assert sent[0].startswith(b"3Chat answers only on the computer")
        assert gopher.is_chat("/chats") and gopher.is_chat("/chats/forget/all/yes")
    finally:
        server.shutdown()


def test_chat_lines_arrive_before_the_answer_is_finished(library):
    """The whole point of chat over Gopher: nothing is held back to the end."""
    import threading
    release = threading.Event()

    def reply(history):
        yield "x" * 80 + " "
        release.wait(5)
        yield "the end."
    server = chat_server(reply)
    try:
        host, port = server.server_address
        with socket.create_connection((host, port), timeout=5) as s:
            s.sendall(b"/chat\thello\r\n")
            got = b""
            while b"Processing" not in got or b"xxxx" not in got:
                got += s.recv(4096)
            assert b"the end." not in got
            release.set()
            while not got.endswith(b".\r\n"):
                got += s.recv(4096)
            assert b"the end." in got
    finally:
        release.set()
        server.shutdown()


def test_a_chat_answer_does_not_hold_up_knowledge_packs(library):
    import threading
    release = threading.Event()

    def reply(history):
        release.wait(10)
        yield "done"
    server = chat_server(reply)
    host, port = server.server_address
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.sendall(b"/chat\thello\r\n")
        while b"Processing" not in s.recv(4096):
            pass
        assert talk(server, "/list/everyday").startswith("iEveryday Reference")
    finally:
        release.set()
        s.close()
        server.shutdown()


def test_a_second_chat_says_busy_instead_of_hanging(library, monkeypatch):
    import threading
    monkeypatch.setattr(gopher, "BUSY_WAIT", 0.2)
    release = threading.Event()

    def reply(history):
        release.wait(10)
        yield "done"
    server = chat_server(reply)
    host, port = server.server_address
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.sendall(b"/chat\tfirst\r\n")
        while b"Processing" not in s.recv(4096):
            pass
        assert "still answering" in talk(server, "/chat\tsecond")
    finally:
        release.set()
        s.close()
        server.shutdown()


def test_a_client_that_leaves_takes_its_question_with_it():
    seen = []

    def reply(history):
        seen.append([m["content"] for m in history])
        yield "An answer.\n"

    chat = gopher.Chat(reply)
    sent = []

    def leaves_at_the_answer(text):
        if "An answer" in text:
            raise BrokenPipeError
        sent.append(text)

    with pytest.raises(OSError):
        chat.answer("", "first", leaves_at_the_answer, 7070)
    key = next(iter(chat.sessions))
    assert chat.sessions[key] == []
    chat.answer(key, "second", sent.append, 7070)
    assert seen[-1] == ["second"]
    assert chat.lane.acquire(blocking=False)


def test_chat_with_no_model_says_why_and_stays_usable(library):
    def reply(history):
        raise RuntimeError("The chat models on this computer need more memory than its 2048 MiB.")
    server = chat_server(reply)
    try:
        out = talk(server, "/chat\thello")
        assert "need more memory" in out and out.endswith(".\r\n")
        assert "gave no answer" not in out
    finally:
        server.shutdown()


def test_chat_with_an_empty_reply_says_so_and_forgets_the_question(library):
    seen = []

    def reply(history):
        seen.append(list(history))
        return iter([])
    server = chat_server(reply)
    try:
        first = talk(server, "/chat\thello")
        assert "gave no answer" in first
        talk(server, items(first)[0][1] + "\tagain")
        assert [m["content"] for m in seen[1]] == ["again"]
    finally:
        server.shutdown()


def test_a_client_that_leaves_stops_the_model(library):
    import threading
    closed = threading.Event()

    def reply(history):
        try:
            while True:
                yield "word " * 30
                time.sleep(0.01)
        finally:
            closed.set()
    server = chat_server(reply)
    host, port = server.server_address
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.sendall(b"/chat\thello\r\n")
        while b"word" not in s.recv(4096):
            pass
        s.close()
        assert closed.wait(10), "the model kept generating for nobody"
    finally:
        server.shutdown()


def test_line_wrap_keeps_lines_short_and_loses_nothing():
    wrap = gopher.LineWrap(10)
    lines = wrap.feed("uno dos tres cuatro\ncinco ") + wrap.feed("seis") + wrap.tail()
    assert all(len(l) <= 10 for l in lines)
    assert " ".join(lines).split() == "uno dos tres cuatro cinco seis".split()
    assert gopher.LineWrap(5).feed("a" * 12) == ["aaaaa", "aaaaa"]


def _silent_model(cancelled):
    """A reply that says nothing until it is cancelled, as a model reading a prompt."""
    class Silent:
        def __iter__(self):
            if not cancelled.wait(20):
                raise AssertionError("nobody cancelled the silent model")
            raise ConnectionAbortedError("cancelled")
            yield ""

        def cancel(self):
            cancelled.set()
    return Silent()


def test_a_client_that_leaves_during_the_silence_cancels_the_model(library):
    """Nothing is being written while the model reads, so no write can fail."""
    import threading
    cancelled = threading.Event()
    server = chat_server(lambda history: _silent_model(cancelled))
    chat = server.menus.chat
    host, port = server.server_address
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.sendall(b"/chat\thello\r\n")
        got = b""
        while b"Processing" not in got:
            got += s.recv(4096)
        s.close()
        assert cancelled.wait(5), "the model kept reading for nobody"
        assert chat.lane.acquire(timeout=5), "the next question would have to wait"
        chat.lane.release()
        assert next(iter(chat.sessions.values())) == []
    finally:
        cancelled.set()
        server.shutdown()


def test_a_client_that_stays_is_not_cancelled_and_a_model_failure_is_told(library):
    """An OSError from the model is not the client leaving: it hears why, can ask
    again, and the half answer stays out of the conversation."""
    seen = []

    def reply(history):
        seen.append([m["content"] for m in history])
        yield "Half an "
        if len(seen) == 1:
            raise OSError("the model went away")
        yield "answer.\n"
    server = chat_server(reply)
    try:
        first = talk(server, "/chat\tfirst")
        assert "Half an" in first and "stopped before it finished" in first and first.endswith(".\r\n")
        key = items(first)[0][1]
        second = talk(server, f"{key}\tsecond")
        assert "Half an answer." in second
        assert seen[-1] == ["second"]
    finally:
        server.shutdown()


def test_offers_chat_reads_the_menu_not_the_open_port():
    """A port that merely answers must not pass for the chat server."""
    class Other(socketserver.StreamRequestHandler):
        def handle(self):
            self.rfile.readline()
            self.wfile.write(b"iSomething else\t\t\t0\r\n.\r\n")
    other = socketserver.TCPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        assert gopher.offers_chat(other.server_address[1]) is False
    finally:
        other.shutdown()
        other.server_close()
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    assert gopher.offers_chat(port, timeout=1) is False


# ---------------------------------------- Knowledge Packs from the chat window

def add_pack(root, name, title, parts, model="nomic-embed-text-v1.5", **fields):
    """An installed Knowledge Pack: {document: [(text, vector), ...]}."""
    conn = doc.open_store(doc.index_path(name))
    doc.set_store_model(conn, model, 8)
    for document, pieces in parts.items():
        doc.add_document(conn, document, document, [t for t, _ in pieces], [v for _, v in pieces], words=5)
    conn.close()
    manifest = {"id": name, "title": title, "version": "2026-11-08", "license": "MIT",
                "attribution": f"Written for {title}.", "format": 1, **fields}
    (root / f"data/ai2/doc/{name}/manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def menus_for(embed=None, host="127.0.0.1", everything=False):
    return gopher.Menus(gopher.Library(everything), embed or (lambda model_id, text: vec(text)), host, 7071)


def test_chat_offers_the_knowledge_packs_on_empty_and_existing_conversations(library):
    chat = gopher.Chat(lambda history: iter(["An answer."]))
    wanted = "1Search Knowledge Packs\t/knowledge\t127.0.0.1\t7071\r\n"
    assert wanted in chat.page(None, 7071)
    written = []
    chat.answer(None, "hello", written.append, 7071)
    assert wanted in "".join(written)


def test_the_button_comes_before_the_saved_conversations(tmp_path):
    store = chatstore.Store(tmp_path)
    chat = gopher.Chat(lambda history: iter(["An answer."]), store)
    chat.answer(None, "hello", lambda text: None, 7071)
    page = chat.page(None, 7071)
    assert page.index("/knowledge") < page.index("/chats")


def test_the_menu_lists_each_knowledge_pack_with_its_language(library):
    add_pack(library, "water", "Water and Sanitation", {"wells.txt": [("Wells need a cover.", vec("x"))]}, languages=["en"])
    out = menus_for().respond("/knowledge", local=True)
    assert out.startswith("iKnowledge Packs\t")
    assert "Results are passages" in out
    assert "7Search all installed Knowledge Packs\t/knowledge/search\t" in out
    assert "iWater and Sanitation (en)\t" in out and "iEveryday Reference\t" in out
    assert "7Search Water and Sanitation\t/search/water\t" in out
    assert "1Browse the topics of Water and Sanitation\t/list/water\t" in out


def test_a_personal_collection_is_not_a_knowledge_pack_even_with_all(library):
    menus = menus_for(everything=True)
    assert "my-notes" not in menus.respond("/knowledge", local=True)
    assert "private" not in menus.respond("/knowledge/search\tdisk", local=True)
    assert "/search/my-notes" in menus.root()              # --all still serves it where it did


def test_a_knowledge_pack_outside_the_catalog_appears_without_a_restart(library):
    menus = menus_for()
    assert "/search/from-a-friend" not in menus.respond("/knowledge", local=True)
    add_pack(library, "from-a-friend", "From a Friend", {"note.txt": [("The capital is near.", vec("capital"))]})
    assert "/search/from-a-friend" in menus.respond("/knowledge", local=True)
    assert "/doc/from-a-friend/note.txt" in menus.respond("/knowledge/search\tcapital", local=True)


def test_with_nothing_installed_there_is_no_search_and_no_download(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    asked = []
    menus = menus_for(lambda model_id, text: asked.append(text))
    for request in ("/knowledge", "/knowledge/search\tanything"):
        out = menus.respond(request, local=True)
        assert "No Knowledge Packs are installed yet." in out
        assert "ai-2 knowledge install ai2-help" in out
        assert "/knowledge/search" not in out
    assert asked == []


def test_a_blank_question_is_refused_before_any_engine(library):
    asked = []
    out = menus_for(lambda model_id, text: asked.append(text)).respond("/knowledge/search\t   ", local=True)
    assert out.startswith("3Type a question") and asked == []


def test_search_across_knowledge_packs_names_each_source(library):
    add_pack(library, "aid", "First Aid", {"burns.txt": [("The capital rule for burns is cool water.", vec("capital"))]},
             sources=[{"file": "burns.txt", "url": "https://example.org/burns"}])
    out = menus_for().respond("/knowledge/search\tcapital", local=True)
    assert out.startswith("iClosest passages\t") and "closest to your" in out
    assert "First Aid: burns.txt, part 1 of 1" in out and "Everyday Reference: spain.txt, page 1" in out
    assert "/doc/aid/burns.txt\t" in out and "/doc/everyday/spain.txt\t" in out
    assert out.count("0    Read the complete topic\t") == 2
    assert "source: https://example.org/burns" in out
    assert out.count("Written for First Aid.") == 1 and out.count("Facts from Wikidata.") == 1
    assert "7Search again\t/knowledge/search\t" in out and "1Knowledge Packs\t/knowledge\t" in out


def test_three_distinct_topics_not_three_parts_of_one(library):
    many = {"long.txt": [(f"The capital part {i}.", vec("capital")) for i in range(6)],
            "b.txt": [("The capital of b.", vec("capital"))],
            "c.txt": [("The capital of c.", vec("capital"))],
            "d.txt": [("The capital of d.", vec("capital"))]}
    add_pack(library, "big", "Big", many)
    out = menus_for().respond("/knowledge/search\tcapital", local=True)
    assert out.count("0    Read the complete topic\t") == gopher.KNOWLEDGE_HITS
    assert out.count("/doc/big/long.txt\t") <= 1


def test_one_long_topic_does_not_crowd_out_the_others(library):
    long_topic = {"long.txt": [(f"The capital part {i}.", vec("capital")) for i in range(70)]}
    others = {name: [(f"Close to it, {name}.", vec("madrid"))] for name in ("b.txt", "c.txt")}
    add_pack(library, "big", "Big", {**long_topic, **others})
    (library / "data/ai2/doc/everyday/manifest.yml").unlink()   # only this Knowledge Pack
    out = menus_for().respond("/knowledge/search\tcapital", local=True)
    assert out.count("0    Read the complete topic\t") == 3
    assert "/doc/big/b.txt\t" in out and "/doc/big/c.txt\t" in out


def two_models(library):
    add_pack(library, "aa", "Alpha", {"a1.txt": [("Alpha one.", vec("capital"))], "a2.txt": [("Alpha two.", vec("disk"))]}, model="model-a")
    add_pack(library, "bb", "Beta", {"b1.txt": [("Beta one.", vec("capital"))], "b2.txt": [("Beta two.", vec("disk"))]}, model="model-b")
    (library / "data/ai2/doc/everyday/manifest.yml").unlink()   # only the two models under test


def test_two_embedding_models_get_their_own_vector_and_take_turns(library):
    two_models(library)
    asked = []

    def embed(model_id, text):
        asked.append(model_id)
        return vec("capital")

    menus = menus_for(embed)
    first = menus.respond("/knowledge/search\tcapital", local=True)
    assert asked == ["model-a", "model-b"]                     # one question per model
    assert first == menus.respond("/knowledge/search\tcapital", local=True)
    order = [first.index(x) for x in ("/doc/aa/a1.txt", "/doc/bb/b1.txt", "/doc/aa/a2.txt")]
    assert order == sorted(order)                              # turns, not one model's scores first


def test_a_search_hands_back_each_question_vector_and_what_the_parts_scored(library):
    """For every search model that gave a vector it hands back that vector,
    the sum of the scores of the parts of that model and how many there
    were. A model that did not start is not in it."""
    two_models(library)

    def embed(model_id, text):
        if model_id == "model-b":
            raise RuntimeError("did not start")
        return vec("capital")

    menus = menus_for(embed)
    titles = {name: menus.lib.title(name, manifest) for name, manifest in menus.lib.knowledge_packs()}
    stores = {name: doc.open_store(doc.read_index_path(name)) for name in titles}
    try:
        per_group, omitted, reason, asked = menus._closest("capital", titles, stores)
        assert list(asked) == ["model-a"] and omitted == ["Beta"] and reason == "did not start"
        vector, total, count = asked["model-a"]
        scores = [row[0] for row in doc._scored(stores["aa"], vec("capital"))]
        assert vector == vec("capital") and count == 2 and total == pytest.approx(sum(scores))
        assert [h["doc"] for h in per_group[0]] == ["a1.txt", "a2.txt"]
    finally:
        for conn in stores.values():
            conn.close()


def test_the_loaded_model_goes_first_and_the_page_stays_the_same(library):
    two_models(library)
    asked = []

    def embed(model_id, text):
        asked.append(model_id)
        return vec("capital")

    plain = gopher.Menus(gopher.Library(), embed, "127.0.0.1", 7071).respond("/knowledge/search\tcapital", local=True)
    assert asked == ["model-a", "model-b"]
    asked.clear()
    menus = gopher.Menus(gopher.Library(), embed, "127.0.0.1", 7071, resident=lambda: "model-b")
    assert menus.respond("/knowledge/search\tcapital", local=True) == plain
    assert asked == ["model-b", "model-a"]


def test_a_group_that_cannot_be_searched_is_named_and_the_rest_shown(library):
    two_models(library)

    def embed(model_id, text):
        if model_id == "model-b":
            raise RuntimeError("the embedding server is busy")
        return vec("capital")

    out = menus_for(embed).respond("/knowledge/search\tcapital", local=True)
    assert "Not searched this time: Beta" in out
    assert "/doc/aa/a1.txt" in out and "/doc/bb/" not in out


def test_no_engine_at_all_says_unavailable_not_no_match(library):
    def embed(model_id, text):
        raise RuntimeError("the embedding server did not start")

    out = menus_for(embed).respond("/knowledge/search\tcapital", local=True)
    assert out.startswith("3Search is unavailable right now (the embedding server did not start)")
    assert "Closest passages" not in out and "No passages" not in out
    assert "1Knowledge Packs\t/knowledge\t" in out


def test_this_computer_gets_local_links_and_a_peer_the_advertised_name(library):
    menus = menus_for(host="ai2test-pc")
    for request in ("", "/knowledge", "/list/everyday", "/search/everyday\tcapital", "/knowledge/search\tcapital"):
        assert "\tai2test-pc\t" not in menus.respond(request, local=True), request
        peer = menus.respond(request, local=False)
        assert "\t127.0.0.1\t" not in peer and "\tai2test-pc\t" in peer, request


def test_browsing_and_searching_never_ask_the_chat_model(library):
    asked = []
    server = gopher.serve(lambda model_id, text: vec(text), host="127.0.0.1", port=0,
                          chat_reply=lambda history: asked.append(history) or iter(["no"]))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for request in ("/knowledge", "/knowledge/search\tcapital", "/search/everyday\tcapital",
                        "/list/everyday", "/doc/everyday/spain.txt"):
            assert not talk(server, request).startswith("3"), request
        assert asked == []
    finally:
        server.shutdown()


def test_every_question_asks_for_a_running_embedding_server(library, monkeypatch):
    """A server remembered from the last question may have stopped since."""
    import argparse
    from unittest import mock
    from ai2 import cli, runner, runtime
    captured = {}
    urls = iter(["http://127.0.0.1:8081/", "http://127.0.0.1:8081/"])
    ensure = mock.Mock(side_effect=lambda *a, **k: next(urls))
    fake = mock.Mock()
    fake.serve_forever.side_effect = KeyboardInterrupt

    def capture(embed_query, **kwargs):
        captured["embed"] = embed_query
        return fake

    monkeypatch.setattr(cli, "detect", lambda: mock.Mock())
    monkeypatch.setattr(cli, "_usable_model", lambda hw: None)
    monkeypatch.setattr(runner, "_catalog_entry", lambda model_id: {"file": "m.gguf", "label": "M", "id": model_id})
    monkeypatch.setattr(runtime, "find_model_file", lambda name: "/m.gguf")
    monkeypatch.setattr(runner, "_ensure_server", ensure)
    monkeypatch.setattr(doc.EmbedClient, "embed_query", lambda self, text: [1.0])
    monkeypatch.setattr(gopher, "serve", capture)
    args = argparse.Namespace(host="127.0.0.1", port=7071, all=False, advertise=None, workers=1, wait=5, for_chat=False)
    cli.cmd_gopher(args)
    assert captured["embed"]("nomic", "one") == [1.0] and captured["embed"]("nomic", "two") == [1.0]
    assert ensure.call_count == 2


def gopher_embed(monkeypatch):
    """The embed_query that `ai-2 gopher` gives its server."""
    import argparse
    from unittest import mock
    from ai2 import cli, runner, runtime
    captured = {}
    fake = mock.Mock()
    fake.serve_forever.side_effect = KeyboardInterrupt

    def capture(embed_query, **kwargs):
        captured["embed"] = embed_query
        return fake

    monkeypatch.setattr(cli, "detect", lambda: mock.Mock())
    monkeypatch.setattr(cli, "_usable_model", lambda hw: None)
    monkeypatch.setattr(runner, "_catalog_entry", lambda model_id: {"file": "m.gguf", "label": "M", "id": model_id})
    monkeypatch.setattr(runtime, "find_model_file", lambda name: "/m.gguf")
    monkeypatch.setattr(doc.EmbedClient, "embed_query", lambda self, text: [self.model["id"]])
    monkeypatch.setattr(gopher, "serve", capture)
    cli.cmd_gopher(argparse.Namespace(host="127.0.0.1", port=7071, all=False, advertise=None,
                                      workers=1, wait=5, for_chat=False))
    return captured["embed"]


def test_a_second_embedding_model_swaps_the_server(library, monkeypatch):
    from unittest import mock
    from ai2 import knowledgecli, runner, serverstate
    embed = gopher_embed(monkeypatch)
    running = {"model": "model-a"}
    stop = mock.Mock(side_effect=lambda name: running.clear())

    def ensure(hw, model, port, record, wait, idle_timeout):
        assert idle_timeout == 0
        running["model"] = model["id"]
        return "http://127.0.0.1:8081/"

    monkeypatch.setattr(serverstate, "read_server", lambda name: dict(running))
    monkeypatch.setattr(serverstate, "stop_server", stop)
    monkeypatch.setattr(knowledgecli, "_server_busy", lambda url: False)
    monkeypatch.setattr(runner, "_ensure_server", ensure)
    assert embed("model-a", "q") == ["model-a"] and stop.call_count == 0
    assert embed("model-b", "q") == ["model-b"] and stop.call_count == 1
    assert embed("model-a", "q") == ["model-a"] and stop.call_count == 2


def test_a_server_busy_with_another_model_is_left_alone(library, monkeypatch):
    from unittest import mock
    from ai2 import knowledgecli, serverstate
    embed = gopher_embed(monkeypatch)
    stop = mock.Mock()
    monkeypatch.setattr(serverstate, "read_server", lambda name: {"model": "model-a"})
    monkeypatch.setattr(serverstate, "stop_server", stop)
    monkeypatch.setattr(knowledgecli, "_server_busy", lambda url: True)
    with pytest.raises(RuntimeError, match="busy or did not start"):
        embed("model-b", "q")
    assert stop.call_count == 0


# ------------------------------------- the chat asks the Knowledge Packs first

def said(reply: str) -> str:
    """The text lines of a reply as one string, however they were wrapped."""
    return " ".join(l[1:].split("\t")[0] for l in reply.splitlines() if l.startswith("i"))


@pytest.fixture
def big_library(library):
    """The pack of `library` with enough other parts for a standing (doc.stand)."""
    conn = doc.open_store(doc.index_path("everyday"))
    filler = [f"Something else entirely, number {i}." for i in range(doc.STANDING_MIN_PARTS)]
    doc.add_document(conn, "other.txt", "other.txt", filler, [vec("z") for _ in filler], words=5)
    conn.close()
    return library


def test_the_chat_shows_the_knowledge_pack_passage_and_never_asks_the_model(big_library):
    """Rafael, 2026-11-22: the model said the encomienda was slavery practised
    in North America, with the right topic installed on the same computer."""
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Invented."]))
    try:
        first = talk(server, "/chat\twhat is the capital, madrid?")
        assert asked == [] and "Invented" not in first
        assert "The AI model wrote none of this" in said(first)
        assert "[1] Everyday Reference: spain.txt, page 1" in first
        assert "The capital of Spain is Madrid." in first
        # the chat page of the app follows only menu items, so the way to the topic is one
        assert items(first, "0") == []
        assert ["1Read the complete topic [1]", "/topic/everyday/spain.txt"] in [i[:2] for i in items(first, "1")]
        whole = talk(server, "/topic/everyday/spain.txt")
        assert "The currency used in Spain is the euro." in said(whole) and "Everyday Reference (CC0-1.0)" in said(whole)
        assert items(whole, "0") == [] and whole.endswith(".\r\n")
        assert talk(server, "/topic/everyday/nothing.txt").startswith("3")
        assert "From the Knowledge Pack Everyday Reference (CC0-1.0)" in said(first)
        key = items(first)[0][1].split("/")[-1]
        saved = server.menus.chat.sessions[key]
        assert saved[1]["from"] == gopher.FROM_KNOWLEDGE and "Madrid" in saved[1]["content"]
        again = talk(server, f"/chat/{key}")                                         # the page keeps it
        assert "The capital of Spain is Madrid." in again and "/topic/everyday/spain.txt" in again
    finally:
        server.shutdown()


def test_search_terms_labels_preserve_gopher_topic_and_chat_passage(big_library, monkeypatch):
    """Find in titles lets a Knowledge Pack declare the label of its search
    terms paragraphs, in its manifest or through the record of its exact file.
    Neither is anything to Gopher: the topic page and the passage the chat
    quotes stay the same bytes, the terms paragraph is still in them once, the
    index is not touched and the model is not asked."""
    import hashlib
    import re
    from ai2 import pack
    terms = "Search terms: frozen, program, not responding"
    conn = doc.open_store(doc.index_path("everyday"))
    doc.add_document(conn, "frozen.txt", "frozen.txt", [f"A frozen program\n\n{terms}\n\nClose the frozen program."],
                     [vec("frozen program")], words=12, pages=[(1, 1)])
    conn.close()
    index = big_library / "data/ai2/doc/everyday/index.sqlite"
    file = big_library / "data/ai2/doc/everyday/manifest.yml"
    digest = hashlib.sha256(index.read_bytes()).hexdigest()
    plain = dict(yaml.safe_load(file.read_text()), revision=2, index={"sha256": digest})
    record = {"id": "everyday", "revision": 2, "index_sha256": digest, "search_terms_labels": ["Search terms"]}
    vectors = []

    def embed(model_id, text):
        vectors.append(vec(text))
        return vectors[-1]

    def shown(manifest, records):
        file.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        monkeypatch.setattr(pack, "search_terms_records", lambda: records)
        asked = []
        server = gopher.serve(embed, host="127.0.0.1", port=0,
                              chat_reply=lambda history: asked.append(history) or iter(["Invented."]))
        server.menus.port = server.server_address[1]
        import threading
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            passage = talk(server, "/chat\tmy program is frozen")
            topic = talk(server, "/topic/everyday/frozen.txt")
            key = items(passage)[0][1].split("/")[-1]
            saved = server.menus.chat.sessions[key][1]
        finally:
            server.shutdown()
        assert asked == [] and saved["from"] == gopher.FROM_KNOWLEDGE
        for reply in (passage, topic):
            text = " ".join(said(reply).split())
            assert text.count(terms) == 1 and "Close the frozen program." in text, text
        assert ["1Read the complete topic [1]", "/topic/everyday/frozen.txt"] in [i[:2] for i in items(passage, "1")]
        port = str(server.server_address[1])
        return [re.sub(rf"\t{port}\r", "\tPORT\r", reply.replace(key, "KEY")) for reply in (passage, topic)], saved

    before = shown(plain, [])
    assert pack.search_terms_labels(plain, []) == []
    declared = dict(plain, search_terms_labels=["Search terms"])
    assert shown(declared, []) == before and pack.search_terms_labels(declared, []) == ["Search terms"]
    assert shown(plain, [record]) == before and pack.search_terms_labels(plain, [record]) == ["Search terms"]
    assert hashlib.sha256(index.read_bytes()).hexdigest() == digest
    assert vectors and all(v == vectors[0] for v in vectors)


@pytest.mark.parametrize("standing, shown", [(0.52, True), (0.45, True), (0.4499, False), (0.42, False),
                                             (0.40, False), (0.3999, False)])
def test_a_passage_from_0_45_up_is_shown_by_itself(big_library, monkeypatch, standing, shown):
    """The line for showing a passage by itself is 0.45 again (2026-12-19).
    From 2026-12-10 it was 0.40, for the answerable questions standing
    between the two. Two readers then judged what the chat showed for 846
    questions on five libraries: the first passage was on another subject
    than the question for 48 of 105 questions standing at 0.40 to 0.45 and
    for 9 of 70 at 0.45 to 0.50. The standing itself decides, not what it
    rounds to."""
    assert gopher.CHAT_MATCH == 0.40 and gopher.SHOW_MATCH == 0.45
    real = doc.interleave

    def at(per_group):
        hits = [dict(h) for h in real(per_group)]
        for h in hits:
            h["standing"] = standing
        return hits
    monkeypatch.setattr(doc, "interleave", at)
    got = menus_for().chat_passages("what is the capital, madrid?")
    assert isinstance(got, tuple) is shown


# ------------------- Knowledge Packs about safety: one passage, or topics to choose from

@pytest.fixture
def safety_library(big_library):
    """First Aid under its own name and Staying Warm Safely installed under
    another one, beside Everyday Reference. Every topic answers to "x"."""
    packs = {"first-aid": ("first-aid", "First Aid", {
                 "thermal-burn.txt": "Burns from heat\n\nCool the burn under cool running water.",
                 "choking.txt": "Choking\n\nGive back blows."}),
             "warm": ("staying-warm-safely", "Staying Warm Safely", {
                 "frostbite.txt": "Frostbite\n\nWarm the skin slowly. Do not rub it."})}
    for name, (pid, title, topics) in packs.items():
        conn = doc.open_store(doc.index_path(name))
        doc.set_store_model(conn, "nomic-embed-text-v1.5", 8)
        for topic, text in topics.items():
            doc.add_document(conn, topic, topic, [text], [vec("x")], words=8)
        conn.close()
        manifest = {"id": pid, "title": title, "version": "1", "license": "MIT", "format": 1}
        (big_library / f"data/ai2/doc/{name}/manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return big_library


def anyway_of(reply):
    """The selector of the item that asks the model, on a page with a choice."""
    return next(i[1] for i in items(reply, "1") if "/anyway" in i[1])


def ranked_as(monkeypatch, order):
    """What the search finds, in this order: [(collection, document, standing)]."""
    def fixed(per_group):
        hits = []
        for name, topic, standing in order:
            conn = doc.open_store(doc.index_path(name))
            found = next(h for h in doc.best_per_document(conn, vec("x madrid capital"), top=100) if h["doc"] == topic)
            conn.close()
            hits.append(dict(found, collection=name, standing=standing))
        return hits
    monkeypatch.setattr(doc, "interleave", fixed)


def test_a_safety_topic_plainly_first_is_the_one_passage_shown(safety_library, monkeypatch):
    ranked_as(monkeypatch, [("first-aid", "thermal-burn.txt", 0.47), ("warm", "frostbite.txt", 0.41),
                            ("first-aid", "choking.txt", 0.41)])
    shown, text, topics = menus_for().chat_passages("x")
    assert topics == ["first-aid/thermal-burn.txt"]                 # the second passage is not shown beside it
    assert "Cool the burn" in said(shown) and "Frostbite" not in said(shown) and "Warm the skin" not in text


def test_two_safety_topics_close_together_give_titles_and_no_procedure(safety_library, monkeypatch):
    """The audit of 2026-12-18: a hand blistered by a hot pan was shown the
    frostbite topic at 0.4018, with the burn topic at 0.3988 under the line."""
    ranked_as(monkeypatch, [("warm", "frostbite.txt", 0.4018), ("first-aid", "thermal-burn.txt", 0.3988),
                            ("everyday", "spain.txt", 0.31)])
    assert menus_for().chat_passages("x") == {"choose": [
        {"topic": "warm/frostbite.txt", "title": "Staying Warm Safely: Frostbite"},
        {"topic": "first-aid/thermal-burn.txt", "title": "First Aid: Burns from heat"},
        {"topic": "everyday/spain.txt", "title": "Everyday Reference: Spain The capital of Spain is Madrid."}]}
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Put butter on it."]))
    try:
        first = talk(server, "/chat\tgrabbed a hot pan x")
        flat = said(first)
        assert asked == [] and "butter" not in first
        assert "The answer of the AI model is not shown" in flat and "[2] First Aid: Burns from heat" in flat
        assert "Warm the skin" not in first and "Cool the burn" not in first      # titles, no procedure
        assert "ai-2 knowledge install" not in first and "may be wrong" not in flat
        key = items(first)[0][1].split("/")[-1]
        links = [i[:2] for i in items(first, "1")]
        assert ["1[1] Staying Warm Safely: Frostbite", "/topic/warm/frostbite.txt"] in links
        assert ["1[2] First Aid: Burns from heat", "/topic/first-aid/thermal-burn.txt"] in links
        cid = server.menus.chat.sessions[key][1]["id"]
        assert ["1None of these topics, ask the AI model", f"/chat/{key}/anyway/{cid}"] in links
        assert "Cool the burn under cool running water." in said(talk(server, "/topic/first-aid/thermal-burn.txt"))
        saved = server.menus.chat.sessions[key]
        assert saved[1]["from"] == gopher.FROM_CHOICE and len(saved[1]["choices"]) == 3
        again = talk(server, f"/chat/{key}")                                      # the page keeps the choice
        assert "[2] First Aid: Burns from heat" in said(again) and anyway_of(again) == f"/chat/{key}/anyway/{cid}"
        assert asked == []
    finally:
        server.shutdown()


def test_a_safety_topic_first_under_the_line_gives_titles_not_the_model(safety_library, monkeypatch):
    """8 of 20 First Aid questions of that audit had the right topic first,
    under 0.40, and went to the model."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.278), ("everyday", "spain.txt", 0.20),
                            ("warm", "frostbite.txt", 0.10)])
    got = menus_for().chat_passages("x")
    assert [c["topic"] for c in got["choose"]] == ["first-aid/choking.txt", "everyday/spain.txt", "warm/frostbite.txt"]


def test_only_a_safety_topic_in_first_place_changes_anything(safety_library, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.47), ("first-aid", "choking.txt", 0.46),
                            ("warm", "frostbite.txt", 0.43)])
    assert menus_for().chat_passages("x")[2] == ["everyday/spain.txt", "first-aid/choking.txt"]
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.30), ("first-aid", "choking.txt", 0.29)])
    assert menus_for().chat_passages("x") is False
    # another Knowledge Pack close behind a safety topic does not hide its passage
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.45), ("everyday", "spain.txt", 0.44),
                            ("warm", "frostbite.txt", 0.39)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/choking.txt"]
    # a safety topic further behind than the margin is not close
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.50), ("warm", "frostbite.txt", 0.44)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/choking.txt"]
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.50), ("warm", "frostbite.txt", 0.46)])
    assert "choose" in menus_for().chat_passages("x")
    monkeypatch.setattr(gopher, "SAFETY_PACKS", frozenset())
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.278), ("warm", "frostbite.txt", 0.27)])
    assert menus_for().chat_passages("x") is False


def test_the_model_answers_after_a_choice_only_when_the_person_asks_it_to(safety_library, monkeypatch):
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.30), ("warm", "frostbite.txt", 0.29)])
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["A tadpole grows legs."]))
    try:
        first = talk(server, "/chat\ttadpole to frog steps x")
        key = items(first)[0][1].split("/")[-1]
        assert asked == []
        link = anyway_of(first)
        assert "tadpole" in said(talk(server, f"/chat/{key}/anyway")) and asked == []          # no id, nothing asked
        assert "tadpole" in said(talk(server, f"/chat/{key}/anyway/00000000")) and asked == []  # nor with another
        anyway = talk(server, link)
        flat = said(anyway)
        assert asked == [[{"role": "user", "content": "tadpole to frog steps x"}]]
        assert "You asked the AI model after none of the topics fitted." in flat and "may be wrong" in flat
        assert flat.index("may be wrong") < flat.index("A tadpole grows legs.")
        assert "/anyway" not in anyway and "/topic/" not in anyway
        saved = server.menus.chat.sessions[key]
        assert [m["role"] for m in saved] == ["user", "assistant"]
        assert saved[1]["from"] == gopher.FROM_MEMORY and saved[1]["anyway"] is True
        page = said(talk(server, f"/chat/{key}"))
        assert page.count("You asked the AI model") == 1 and "No Knowledge Pack on this computer" not in page
        assert "A tadpole grows legs." in said(talk(server, link)) and len(asked) == 1      # a second click
        # the model does not read a choice it never wrote
        second = talk(server, f"/chat/{key}\tanother x question")
        assert gopher.FROM_CHOICE == server.menus.chat.sessions[key][3]["from"] and len(asked) == 1
        monkeypatch.setattr(doc, "interleave", lambda per_group: [])
        talk(server, f"/chat/{key}\thello there")
        assert asked[1] == [{"role": "user", "content": "tadpole to frog steps x"},
                            {"role": "assistant", "content": "A tadpole grows legs."},
                            {"role": "user", "content": "hello there"}]
        assert "/anyway" in second
    finally:
        server.shutdown()


def test_a_choice_comes_back_when_the_model_gives_no_answer(safety_library, monkeypatch):
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.30)])
    chat = chat_for(menus_for(), lambda history: iter([]))
    reply = ask(chat, None, "x")
    key = next(iter(chat.sessions))
    cid = chat.sessions[key][1]["id"]
    sent = []
    chat.answer(key, "", sent.append, 7070, anyway=cid)
    out = "".join(sent)
    assert "The AI gave no answer to this." in said(out) and f"/chat/{key}/anyway/{cid}" in out
    assert [m.get("from") for m in chat.sessions[key]] == [None, gopher.FROM_CHOICE]

    def gone(history):
        raise OSError("the engine stopped")
        yield
    chat.reply = gone
    sent = []
    chat.answer(key, "", sent.append, 7070, anyway=cid)
    assert "The AI stopped before it finished." in said("".join(sent))
    assert [m.get("from") for m in chat.sessions[key]] == [None, gopher.FROM_CHOICE]
    assert chat.sessions[key][1]["id"] == cid            # the item on the page still works


def test_old_choice_cannot_ask_a_later_question(safety_library, monkeypatch):
    """From the review of 2026-12-18: with the app on the page of an earlier
    choice and a later question asked from elsewhere, the earlier page's item
    put the later question to the model. The item stands for a yes to asking
    the model about the question it was shown with, and no other."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.30)])
    asked = []
    server = chat_server(lambda h: asked.append(h) or iter(["Answer."]))
    try:
        first = talk(server, "/chat\tquestion A x")
        chat = items(first)[0][1]
        old = anyway_of(first)
        second = talk(server, chat + "\tquestion B x")
        assert "question B" in second and "/anyway" in second
        stale = talk(server, old)
        assert asked == [] and "question B" in said(stale) and anyway_of(stale) == anyway_of(second) != old
        talk(server, anyway_of(second))
        assert asked == [[{"role": "user", "content": "question B x"}]]
        # the same question asked twice is two choices
        third = talk(server, chat + "\tquestion B x")
        fourth = talk(server, chat + "\tquestion B x")
        assert anyway_of(third) != anyway_of(fourth)
        talk(server, anyway_of(third))
        assert len(asked) == 1
    finally:
        server.shutdown()


def test_a_choice_saved_without_an_id_gets_one_when_it_is_shown(safety_library, monkeypatch, tmp_path):
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.30)])
    chat = chat_for(menus_for(), lambda history: iter(["Answer."]))
    ask(chat, None, "x")
    key = next(iter(chat.sessions))
    del chat.sessions[key][1]["id"]
    page = chat.page(key, 7070)
    cid = chat.sessions[key][1]["id"]
    assert f"/chat/{key}/anyway/{cid}" in page and chat.page(key, 7070) == page
    chat.sessions[key][1]["id"] = "../x"                 # nor one that could not be a selector
    assert "/anyway/../x" not in chat.page(key, 7070)


@pytest.mark.parametrize("greeting", ["thanks!", "OK", "¿Cómo estás?", "Tschüss", "Dziękuję bardzo.", " hello  there "])
def test_a_greeting_is_not_a_question_about_safety(safety_library, monkeypatch, greeting):
    """RMM-PC with nine Knowledge Packs, 2026-12-18: "thanks!" had a
    handwashing topic first at 0.146 and was told it looked like a question
    about safety or health."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.15), ("warm", "frostbite.txt", 0.14)])
    assert menus_for().chat_passages(greeting) is False
    assert "choose" in menus_for().chat_passages(greeting + " my son is choking")     # the whole message only


def others_stand(monkeypatch, standings, seen=None):
    """What the Knowledge Packs of the catalog that are not here would stand at."""
    from ai2 import packsig

    def fixed(catalog, installed, asked):
        if seen is not None:
            seen.update(installed=set(installed), asked=bool(asked))
        if isinstance(standings, Exception):
            raise standings
        return dict(standings)
    monkeypatch.setattr(packsig, "standings", fixed)


def test_a_safety_question_no_installed_knowledge_pack_covers_is_not_answered_by_the_model(big_library, monkeypatch):
    """A new installation has none of the Knowledge Packs about safety, and
    until 0.40.1 the model answered every such question from memory. The
    signatures in the package tell, with no network."""
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.13)])
    others_stand(monkeypatch, {"first-aid": 0.192, "water-sanitation": 0.12, "basic-physics": 0.15,
                               "health-hygiene": 0.5})          # the steak that will not go down; no lowest standing
    assert menus_for().chat_passages("x") == {"hold": [{"id": "first-aid", "title": "First Aid"}]}
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Give him water."]))
    try:
        first = talk(server, "/chat\tcan't get the steak down x")
        flat = said(first)
        assert asked == [] and "water" not in first
        assert "has not answered by itself" in flat and "If this is an emergency, get help near you now." in flat
        assert "ai-2 knowledge install" not in first and "First Aid" not in first    # the generic warning names none
        key = items(first)[0][1].split("/")[-1]
        saved = server.menus.chat.sessions[key]
        cid = saved[1]["id"]
        links = [i[:2] for i in items(first, "1")]
        assert ["1Find Knowledge Packs for this", f"/chat/{key}/packs/{cid}"] in links
        assert ["1Ask the AI model anyway", f"/chat/{key}/anyway/{cid}"] in links
        assert not any("/topic/" in i[1] for i in items(first, "1"))
        assert saved[1]["from"] == gopher.FROM_CHOICE and saved[1]["choices"] == []
        assert saved[1]["held"] == [{"id": "first-aid", "title": "First Aid"}]
        assert anyway_of(talk(server, f"/chat/{key}")) == f"/chat/{key}/anyway/{cid}"      # the page keeps it
        assert "install" not in talk(server, f"/chat/{key}/packs")                         # no id: the conversation
        packs = talk(server, f"/chat/{key}/packs/{cid}")
        assert "ai-2 knowledge install first-aid" in packs and "Applications > AI-2 > Knowledge Packs" in said(packs)
        assert "internet" in said(packs) and items(packs, "1") == []
        # the chat's own kind of item, so the app opens the conversation with the box to type in
        assert [i[:2] for i in items(packs, "7")] == [["7Back to the conversation", f"/chat/{key}"]]
        back = talk(server, f"/chat/{key}")                                                # what that item asks for
        assert asked == [] and anyway_of(back) == f"/chat/{key}/anyway/{cid}"
        assert asked == []
        anyway = talk(server, anyway_of(first))
        assert "You asked the AI model anyway." in said(anyway) and "Give him water." in said(anyway)
        assert "none of the topics" not in said(anyway) and "/anyway" not in anyway
        assert len(asked) == 1 and "has not answered" not in str(asked[0])     # the model does not read the warning
        saved = server.menus.chat.sessions[key]
        assert saved[1]["from"] == gopher.FROM_MEMORY and saved[1]["anyway"] is True and saved[1]["held"] is True
        assert "You asked the AI model anyway." in said(talk(server, f"/chat/{key}"))
        assert "Give him water." in said(talk(server, f"/chat/{key}/packs/{cid}"))    # nothing held any more: the conversation
    finally:
        server.shutdown()


def test_what_is_held_without_a_knowledge_pack_and_what_goes_on(big_library, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.21)])
    hold = lambda: menus_for().chat_passages("x")       # noqa: E731
    others_stand(monkeypatch, {"first-aid": 0.31, "staying-warm-safely": 0.37, "water-sanitation": 0.2, "basic-math": 0.31})
    assert [p["id"] for p in hold()["hold"]] == ["staying-warm-safely", "first-aid"]     # closest first, a tie holds
    others_stand(monkeypatch, {"first-aid": 0.31, "basic-math": 0.32})                   # another subject is closer
    assert hold() is False
    others_stand(monkeypatch, {"first-aid": 0.31, "looking-after-a-laptop": 0.5})        # a near subject does not release it
    assert "hold" in hold()
    others_stand(monkeypatch, {"health-hygiene": 0.5, "basic-math": 0.2})                # and does not hold it either
    assert hold() is False
    for nothing in ({}, RuntimeError("no signatures")):                                  # as before this rule
        others_stand(monkeypatch, nothing)
        assert hold() is False
    others_stand(monkeypatch, {"first-aid": 0.31})
    assert "hold" in hold()
    # A subject that is installed counts like one that is not: installing the
    # Knowledge Pack a question belongs to must not bring the warning.
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.32)])
    assert hold() is False
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.31)])
    assert "hold" in hold()
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.21)])
    for greeting in ("hello", "Thanks!", "¿Cómo estás?"):
        assert menus_for().chat_passages(greeting) is False
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.47)])                            # an installed passage is shown
    assert isinstance(hold(), tuple)
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.21)])
    view = gopher.Menus(gopher.Library(True), lambda model_id, text: vec(text), "127.0.0.1", 7071)
    view.collection_view = True                                                          # Ask this collection: never
    assert view.chat_passages("x") is False


def test_the_packs_page_names_only_what_can_be_installed(big_library, monkeypatch):
    chat = gopher.Chat(lambda history: iter(["An answer."]))
    chat.installed = lambda: {"everyday"}
    key = "k1"
    chat.sessions[key] = [{"role": "user", "content": "q"},
                          {"role": "assistant", "content": "held", "from": gopher.FROM_CHOICE, "choices": [], "id": "0123456789abcdef",
                           "held": [{"id": "first-aid", "title": "First Aid"}, {"id": "../x", "title": "bad"}, "nonsense",
                                    {"id": "everyday", "title": "Everyday Reference"}]}]
    cid = "0123456789abcdef"
    page = chat.packs_page(key, cid, 7071)
    assert "ai-2 knowledge install first-aid" in page and "../x" not in page
    assert "install everyday" not in page                                               # it is on this computer
    chat.sessions[key][1]["held"] = [{"id": "everyday", "title": "Everyday Reference"}]
    for other in ("", "fedcba9876543210"):                                             # not the id it was shown with
        assert chat.packs_page(key, other, 7071) == chat.page(key, 7071)
    page = chat.packs_page(key, cid, 7071)
    assert "ai-2 knowledge install" not in page and "To see every Knowledge Pack there is" in said(page)
    chat.sessions[key][1] = {"role": "assistant", "content": "An answer.", "from": gopher.FROM_MEMORY}
    assert chat.packs_page(key, cid, 7071) == chat.page(key, 7071)
    assert chat.packs_page("nothing", cid, 7071) == chat.page("nothing", 7071)


def test_a_search_model_that_did_not_start_does_not_let_a_held_question_through(big_library, monkeypatch):
    """Found by the review of the pull request: with one search model down the
    lookup gave up before it weighed the vectors it did have."""
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.21)])
    others_stand(monkeypatch, {"first-aid": 0.52, "using-a-computer": 0.285})
    menus = menus_for()
    search = menus._closest

    def partial(*args):
        groups, _, _, asked = search(*args)
        assert asked
        return groups, ["Spanish history"], "did not start", asked
    monkeypatch.setattr(menus, "_closest", partial)
    calls = []
    chat = chat_for(menus, lambda h: calls.append(h) or iter(["STUB"]))
    reply, _ = ask(chat, None, "x")
    assert not calls and "Ask the AI model anyway" in reply
    others_stand(monkeypatch, {"first-aid": 0.2, "using-a-computer": 0.285})    # nothing to hold: as before, it cannot be said
    assert menus.chat_passages("x") is None
    monkeypatch.setattr(menus, "_closest", lambda *args: ([], ["Everyday Reference"], "did not start", {}))
    assert menus.chat_passages("x") is None                                    # no vector at all, nothing to weigh


def test_an_installed_subject_that_stands_higher_still_counts(big_library, monkeypatch):
    """Found by the same review: installed Knowledge Packs were left out of
    the comparison, so the more of them there were, the more ordinary
    questions got the warning."""
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.31)])
    others_stand(monkeypatch, {"first-aid": 0.11})           # the only missing Knowledge Pack that can be weighed
    assert menus_for().chat_passages("x") is False


def test_an_old_find_item_does_not_show_the_knowledge_packs_of_a_later_question(big_library, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.21)])
    calls = []
    server = chat_server(lambda h: calls.append(h) or iter(["STUB"]))

    def find(page):
        return next(i[1] for i in items(page, "1") if "/packs" in i[1])
    try:
        others_stand(monkeypatch, {"first-aid": 0.52})
        first = talk(server, "/chat\tquestion A x")
        chat = items(first)[0][1]
        old = find(first)
        assert "install first-aid" in talk(server, old)
        others_stand(monkeypatch, {"food-without-power": 0.58})
        second = talk(server, chat + "\tquestion B x")
        assert "install food-without-power" in talk(server, find(second))
        stale = talk(server, old)
        assert "install" not in stale and "question B x" in said(stale)        # the conversation, as it stands
        assert not calls
    finally:
        server.shutdown()


def test_a_subject_of_a_knowledge_pack_that_is_not_here_is_not_held_as_safety(safety_library, monkeypatch):
    """On a computer with few Knowledge Packs a safety topic stands first for
    most questions about anything. One that a Knowledge Pack of the catalog
    would be named for, standing clearly higher, goes on as an ordinary
    question, and is told which one."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.354), ("warm", "frostbite.txt", 0.29)])
    seen = {}
    others_stand(monkeypatch, {"using-a-computer": 0.543, "basic-math": 0.2}, seen)       # "why does ice float on water"
    assert menus_for().chat_passages("x") is False
    assert seen == {"installed": {"everyday", "first-aid", "staying-warm-safely"}, "asked": True}
    others_stand(monkeypatch, {"using-a-computer": 0.4536})                               # exactly enough
    assert menus_for().chat_passages("x") is False
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.39), ("warm", "frostbite.txt", 0.29)])
    assert menus_for().chat_passages("x") is False                                        # 0.05 above 0.39 is 0.44, the bar is higher
    for nothing in ({}, RuntimeError("no signatures")):     # every pack installed, or a fault: the care stays
        others_stand(monkeypatch, nothing)
        assert "choose" in menus_for().chat_passages("x")


@pytest.mark.parametrize("lead, others", [
    (0.220, {"basic-physics": 0.309}),                                   # my child swallowed a battery
    (0.262, {"basic-math": 0.378}),                                      # there's no heat and it's below zero
    (0.239, {"living-things": 0.303, "water-sanitation": 0.441}),        # someone collapsed, its Knowledge Pack not here
    (0.148, {"living-things": 0.286, "food-without-power": 0.474}),      # the same, and one that used to be named
    (0.239, {"basic-physics": 0.315, "health-hygiene": 0.262}),          # how do i sterilise a dummy
    (0.300, {"basic-physics": 0.45, "looking-after-a-laptop": 0.42}),    # one near the subject of safety close behind
    (0.290, {"basic-math": 0.426}),                                      # "there is no heat and it is below zero"
    (0.300, {"basic-physics": 0.4534}),                                  # just under what the chat would name
    (0.420, {"basic-physics": 0.46}),                                    # at the line itself, whatever else stands higher
    (0.390, {"basic-physics": 0.46, "water-sanitation": 0.42}),          # named, but not 0.05 above a missing safety pack
    (0.300, {"health-hygiene": 0.60, "looking-after-a-laptop": 0.60}),   # only Knowledge Packs that never count
])
def test_weak_evidence_of_another_subject_does_not_send_a_safety_question_to_the_model(
        safety_library, monkeypatch, lead, others):
    """The review of 2026-12-18 on the reference laptop: asking only for
    another Knowledge Pack 0.05 higher than a weak safety topic sent these to
    the model. The first rows are its cases, with the standings it measured."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", lead), ("warm", "frostbite.txt", lead - 0.02)])
    others_stand(monkeypatch, others)
    asked = []
    chat = chat_for(menus_for(), lambda history: asked.append(history) or iter(["Invented."]))
    reply, key = ask(chat, None, "x")
    assert asked == [] and "Invented" not in reply
    assert "The answer of the AI model is not shown" in said(reply) and "ai-2 knowledge install" not in reply
    assert chat.sessions[key][1]["from"] == gopher.FROM_CHOICE


def test_a_safety_topic_at_the_line_is_never_given_up_for_another_subject(safety_library, monkeypatch):
    """Same review: with the bypass, "what happens to ice when it melts and
    water when it boils" showed Boiling water and Keeping a home warm as two
    passages, where two safety topics that close together get titles."""
    others_stand(monkeypatch, {"basic-physics": 0.90})
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.477), ("warm", "frostbite.txt", 0.46)])
    got = menus_for().chat_passages("x")
    assert [c["topic"] for c in got["choose"]] == ["first-aid/choking.txt", "warm/frostbite.txt"]
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.477), ("everyday", "spain.txt", 0.46)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/choking.txt"]       # one passage, the safety topic's
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.40), ("warm", "frostbite.txt", 0.30)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/choking.txt"]


def test_a_greeting_followed_by_a_concern_is_weighed_whole(safety_library, monkeypatch):
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.285), ("warm", "frostbite.txt", 0.2)])
    others_stand(monkeypatch, {"php-essentials": 0.153})
    assert "choose" in menus_for().chat_passages("thanks, he is still choking")
    assert menus_for().chat_passages("thanks") is False


def test_anyway_asks_nothing_where_no_choice_was_the_last_answer(big_library):
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Hi."]))
    try:
        first = talk(server, "/chat\twrite me a poem about a frozen program")
        key = items(first)[0][1].split("/")[-1]
        assert len(asked) == 1
        page = talk(server, f"/chat/{key}/anyway/0123456789abcdef")
        assert len(asked) == 1 and "Hi." in said(page) and page.endswith(".\r\n")
        assert talk(server, "/chat/nothing/anyway/0123456789abcdef").endswith(".\r\n") and len(asked) == 1
    finally:
        server.shutdown()


def test_a_saved_choice_that_names_no_real_selector_shows_no_item():
    bad = {"from": gopher.FROM_CHOICE, "choices": [{"topic": "../etc/passwd", "title": "x"},
                                                   {"topic": "ok/a.txt\t/chat", "title": "x"},
                                                   {"topic": "first-aid/", "title": "x"}, "text",
                                                   {"topic": "first-aid/a.txt", "title": "  A   title "}]}
    assert gopher.Chat._choices(bad) == [{"topic": "first-aid/a.txt", "title": "A title"}]


ROUTE_WORDS = ("vivar", "burgos", "cid", "route", "walk", "bike", "published", "sourdough", "bread", "zzz")


def route_vec(text):
    return [1.0 if word in text.lower() else 0.05 for word in ROUTE_WORDS]


@pytest.fixture
def route_library(tmp_path, monkeypatch):
    """A Knowledge Pack of one route in two topics, on foot and by road
    bike, with the two distances its publisher gives, beside enough other
    parts for a standing."""
    # The stand-in search model knows ten words, so its standings bunch
    # together: the follow-up stands at 0.438 in the cycling topic. These
    # tests pin what happens on either side of the chat's line, not its
    # value, so they keep the line they were written at.
    monkeypatch.setattr(gopher, "CHAT_MATCH", 0.45)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    conn = doc.open_store(doc.index_path("vivar-burgos"))
    doc.set_store_model(conn, "nomic-embed-text-v1.5", len(ROUTE_WORDS))
    doc.add_document(conn, "walking-vivar-burgos.txt", "walking-vivar-burgos.txt",
                     ["The published walk from Vivar del Cid to Burgos is 13.02 km long."],
                     [route_vec("published route vivar cid burgos walk")], words=12)
    doc.add_document(conn, "road-cycling-vivar-burgos.txt", "road-cycling-vivar-burgos.txt",
                     ["The published road bike stage from Vivar del Cid to Burgos is 11.88 km long, "
                      "1.14 km shorter than on foot."],
                     [route_vec("published route vivar cid burgos bike")], words=20)
    filler = [f"Something else entirely, number {i}." for i in range(doc.STANDING_MIN_PARTS)]
    doc.add_document(conn, "other.txt", "other.txt", filler, [route_vec("zzz") for _ in filler], words=5)
    conn.close()
    manifest = {"id": "vivar-burgos", "title": "Vivar del Cid to Burgos", "version": "2026-11-28",
                "license": "MIT", "attribution": "Written for the test.", "format": 1}
    (tmp_path / "data/ai2/doc/vivar-burgos/manifest.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def route_server(reply):
    server = gopher.serve(lambda model_id, text: route_vec(text), host="127.0.0.1", port=0, chat_reply=reply)
    server.menus.port = server.server_address[1]
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


WALK = "How far is the published walk from Vivar del Cid to Burgos?"
BIKE = "What if I go by road bike instead?"
OFFER = ('An earlier answer in this conversation came from the Knowledge Pack "Vivar del Cid to Burgos". '
         "The last item under this answer puts this question to that Knowledge Pack alone.")


def test_the_offer_item_looks_up_the_earlier_question_with_the_new_one(route_library):
    """A follow-up such as "And its population?" names nothing, so the item
    searches the question the Knowledge Pack answered together with it, and
    the page still shows the new question alone as asked."""
    seen = []
    server = gopher.serve(lambda model_id, text: (seen.append(text), route_vec(text))[1],
                          host="127.0.0.1", port=0, chat_reply=lambda *a, **k: iter(["About 10 km, I think."]))
    try:
        page = server.collection_menus.search("vivar-burgos", BIKE, local=True, after=WALK)
        assert seen[-1] == WALK + " " + BIKE
        assert BIKE in said(page) and WALK not in said(page)
        server.collection_menus.search("vivar-burgos", BIKE, local=True)
        assert seen[-1] == BIKE                                              # no earlier question, as before
    finally:
        server.server_close()


def test_an_offer_saved_before_the_earlier_question_was_kept_still_works():
    chat = gopher.Chat.__new__(gopher.Chat)
    old = {"role": "assistant", "content": "x", "offer": {"collection": "vivar-burgos", "title": "Vivar"}}
    assert gopher.Chat._offered(old) == {"collection": "vivar-burgos", "title": "Vivar", "earlier": ""}
    chat._known = lambda key: [{"role": "user", "content": BIKE}, old]
    assert chat.asked_again("k") == ("vivar-burgos", BIKE, "")


def test_a_change_of_travel_mode_is_offered_to_the_route_and_finds_the_cycling_distance(route_library):
    """RMM-PC, 2026-11-29: after a sourced answer about the walk, «What if I
    go by road bike instead?» matched nothing across the Knowledge Packs and
    the model answered from memory, while the same words put to that
    Knowledge Pack alone found the cycling route first. The search model
    here is a stand-in that knows ten words, so this pins the steps and not
    what a real search model makes of the sentences."""
    asked = []
    server = route_server(lambda history: asked.append(history) or iter(["About 10 km, I think."]))
    try:
        first = talk(server, f"/chat\t{WALK}")
        assert asked == [] and "[1] Vivar del Cid to Burgos: walking-vivar-burgos.txt" in first
        assert "13.02 km" in said(first)
        key = items(first)[0][1].split("/")[-1]
        assert "An earlier answer in this conversation" not in said(first)
        assert not any(i[1].startswith("/asked/") for i in items(first, "1"))
        assert talk(server, f"/asked/{key}").startswith("3")              # a sourced answer offers nothing
        second = talk(server, f"/chat/{key}\t{BIKE}")
        flat = said(second)
        assert len(asked) == 1 and "About 10 km, I think." in flat          # no passage: the model answered
        assert "No Knowledge Pack on this computer covers this." in flat
        assert flat.index("may be wrong") < flat.index(OFFER) < flat.index("About 10 km, I think.")
        assert items(second, "1")[-1][:2] == ['1Ask "Vivar del Cid to Burgos" this question', f"/asked/{key}"]
        saved = server.menus.chat.sessions[key][-1]
        assert saved["offer"] == {"collection": "vivar-burgos", "title": "Vivar del Cid to Burgos", "earlier": WALK}
        again = talk(server, f"/asked/{key}")                               # the question is not typed again
        flat = said(again)
        assert "Closest passages" in flat and BIKE in flat
        assert "road-cycling-vivar-burgos.txt" in again                    # both questions were looked up together,
        assert "11.88 km" in flat and "1.14 km shorter than on foot" in flat   # and this stand-in model ties the two routes
        assert ["7Search again", "/search/@vivar-burgos"] in [i[:2] for i in items(again)]
        assert len(asked) == 1                                              # the item never asks the model
        page = talk(server, f"/chat/{key}")                                 # the page keeps the offer of the last answer
        assert OFFER in said(page) and f"/asked/{key}" in page
        third = talk(server, f"/chat/{key}\tAnd by bike, how far?")         # and offers the next one too, once
        assert said(third).count("An earlier answer in this conversation") == 1
        assert items(third, "1")[-1][1] == f"/asked/{key}"
        assert "And by bike, how far?" in said(talk(server, f"/asked/{key}"))
        other = talk(server, f"/chat\t{BIKE}")                              # no sourced answer, nothing to offer
        assert "An earlier answer" not in said(other) and "/asked/" not in other
        assert talk(server, "/asked/nothing").startswith("3")
    finally:
        server.shutdown()


def test_no_offer_after_the_subject_changed(route_library):
    """RMM-PC, 2026-11-29: «How do I bake sourdough bread?» after an answer
    from Everyday Reference was offered to it, and the item returned the
    entries of Djibouti and Haiti."""
    server = route_server(lambda history: iter(["Invented."]))
    try:
        bread = "How do I bake sourdough bread?"
        assert server.menus.follows("vivar-burgos", WALK, BIKE)
        assert not server.menus.follows("vivar-burgos", WALK, bread)
        assert not server.menus.follows("gone", WALK, BIKE)
        first = talk(server, f"/chat\t{WALK}")
        key = items(first)[0][1].split("/")[-1]
        second = talk(server, f"/chat/{key}\t{bread}")
        flat = said(second)
        assert "No Knowledge Pack on this computer covers this." in flat and "Invented." in flat
        assert "An earlier answer in this conversation" not in flat and "/asked/" not in second
        assert "offer" not in server.menus.chat.sessions[key][-1]
        assert talk(server, f"/asked/{key}").startswith("3")
        assert "/asked/" not in talk(server, f"/chat/{key}")
        third = talk(server, f"/chat/{key}\t{BIKE}")                        # back on the subject, offered again
        assert OFFER in said(third) and items(third, "1")[-1][1] == f"/asked/{key}"
    finally:
        server.shutdown()


def test_the_subject_is_not_judged_without_a_standing(library):
    """With too few parts there is no standing (doc.stand), so nothing says
    the conversation is still on the subject."""
    server = chat_server(lambda history: iter(["Invented."]))
    try:
        assert not server.menus.follows("everyday", "what is the capital, madrid?", "and what about it instead?")
    finally:
        server.shutdown()


def test_a_fault_in_the_check_of_the_subject_costs_the_offer_and_not_the_answer(big_library):
    def broken(name, earlier, question):
        raise OSError("the search model went away")
    chat = gopher.Chat(lambda history: iter(["Invented."]), lookup=lambda q: False,
                       pack_title=lambda name: "Everyday Reference", follows=broken)
    key, history = chat._session(None)
    history += [{"role": "user", "content": "q"},
                {"role": "assistant", "content": "a", "from": gopher.FROM_KNOWLEDGE, "topics": ["everyday/spain.txt"]}]
    sent = []
    chat.answer(key, "and it?", sent.append, 7070)
    assert "Invented." in said("".join(sent)) and "/asked/" not in "".join(sent)
    assert "offer" not in chat.sessions[key][-1]


def test_no_offer_for_a_knowledge_pack_that_is_gone(big_library):
    chat = gopher.Chat(lambda history: iter(["Invented."]), lookup=lambda q: False, pack_title=lambda name: None)
    key, history = chat._session(None)
    history += [{"role": "user", "content": "q"},
                {"role": "assistant", "content": "a", "from": gopher.FROM_KNOWLEDGE, "topics": ["everyday/spain.txt"]}]
    sent = []
    chat.answer(key, "and y?", sent.append, 7070)
    assert "An earlier answer" not in said("".join(sent)) and "/asked/" not in "".join(sent)
    assert "offer" not in chat.sessions[key][-1] and chat.asked_again(key) is None


@pytest.fixture
def short_library(big_library):
    """big_library plus a topic written the way a Knowledge Pack with short
    answers writes one: title, search terms, the short answer, the facts.
    The parts overlap, as indexed parts do."""
    conn = doc.open_store(doc.index_path("everyday"))
    parts = [("Why is my program frozen?\n\nSearch terms: frozen, program, stuck.\n\nSHORT ANSWER\n\nIt is busy, not",
              vec("frozen program")),
             ("SHORT ANSWER\n\nIt is busy, not broken. Wait a minute before closing it. [S1]\n\nTHE FACTS\n\n1. Reading",
              vec("frozen")),
             ("THE FACTS\n\n1. Reading a slow disk can hold a window still for a while.", vec("disk"))]
    doc.add_document(conn, "frozen.txt", "frozen.txt", [t for t, _ in parts], [v for _, v in parts], words=40)
    conn.close()
    return big_library


def test_the_chat_shows_the_short_answer_when_the_title_and_search_terms_matched(short_library):
    """The closest part of such a topic is its first, which is the title and
    the list of search terms, true to the question and no answer to it."""
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Invented."]))
    try:
        first = talk(server, "/chat\tmy program is frozen")
        assert asked == [] and "Invented" not in first
        assert "[1] Everyday Reference: frozen.txt, SHORT ANSWER\t" in first
        assert "i    It is busy, not broken. Wait a minute before closing it. [S1]\t" in first
        assert "Search terms" not in first and "THE FACTS" not in first and "part 1 of" not in first
        assert ["1Read the complete topic [1]", "/topic/everyday/frozen.txt"] in [i[:2] for i in items(first, "1")]
        key = items(first)[0][1].split("/")[-1]
        saved = server.menus.chat.sessions[key][1]
        assert saved["from"] == gopher.FROM_KNOWLEDGE
        assert saved["content"].startswith("[1] Everyday Reference: frozen.txt, SHORT ANSWER\n"
                                           "It is busy, not broken. Wait a minute before closing it. [S1]\n")
        again = said(talk(server, f"/chat/{key}"))                                   # the page keeps it
        assert "frozen.txt, SHORT ANSWER" in again and "Wait a minute before closing it." in again
        assert "Search terms" not in again
    finally:
        server.shutdown()


def test_a_short_answer_of_two_paragraphs_keeps_them_apart(short_library):
    conn = doc.open_store(doc.index_path("everyday"))
    doc.add_document(conn, "frozen.txt", "frozen.txt",
                     ["Frozen program\n\nSHORT ANSWER\n\nWait a minute.\n\nThen close it.\n\nTHE FACTS\n\n1. One."],
                     [vec("frozen program")], words=14)
    conn.close()
    shown, text, topics = menus_for().chat_passages("my program is frozen")
    lines = [l.split("\t")[0] for l in shown.split("\r\n")]
    at = lines.index("i    Wait a minute.")
    assert lines[at:at + 3] == ["i    Wait a minute.", "i", "i    Then close it."]
    assert text == "[1] Everyday Reference: frozen.txt, SHORT ANSWER\nWait a minute. Then close it.\n"
    assert topics == ["everyday/frozen.txt"]


def test_a_part_in_the_middle_of_the_short_answer_shows_all_of_it(short_library):
    """The rule looks at the last part the short answer lies in, not the
    first. Here it is cut over three parts and the question is closest to the
    middle one."""
    conn = doc.open_store(doc.index_path("everyday"))
    parts = [("Why does it stop?\n\nSearch terms: stuck.\n\nSHORT ANSWER\n\nIt is busy, not", vec("program")),
             ("It is busy, not broken. Wait a minute before", vec("frozen")),
             ("Wait a minute before closing it. [S1]\n\nTHE FACTS\n\n1. Reading a slow one.", vec("disk"))]
    doc.add_document(conn, "frozen.txt", "frozen.txt", [t for t, _ in parts], [v for _, v in parts], words=30)
    found = doc.short_answer(conn, "frozen.txt")
    assert (found["first"], found["last"]) == (0, 2)
    conn.close()
    shown, text, topics = menus_for().chat_passages("it is frozen")
    assert text == ("[1] Everyday Reference: frozen.txt, SHORT ANSWER\n"
                    "It is busy, not broken. Wait a minute before closing it. [S1]\n")


def test_a_fact_matched_after_the_short_answer_is_shown_as_before(short_library):
    server = chat_server(lambda history: iter(["Invented."]))
    try:
        first = talk(server, "/chat\twhy is the disk slow")
        assert "[1] Everyday Reference: frozen.txt, part 3 of 3\t" in first
        assert "1. Reading a slow disk can hold a window still for a while." in first
        assert "SHORT ANSWER" not in first and "It is busy" not in first
    finally:
        server.shutdown()


def test_the_search_page_still_shows_the_closest_passage(short_library):
    out = menus_for().respond("/knowledge/search\tmy program is frozen", local=True)
    assert "frozen.txt, part 1 of 3\t" in out and "Search terms: frozen, program, stuck." in said(out)
    assert "frozen.txt, SHORT ANSWER" not in out


def test_ask_this_collection_shows_the_short_answer_or_the_fact_further_down(short_library):
    """Ask this collection is the chat's way into one collection, so a match
    at the top of a topic gets its short answer there too. Search Knowledge Packs
    Packs keeps the closest passages (the test above)."""
    server = gopher.serve(lambda model, question: vec(question), host="127.0.0.1", port=0,
                          chat_reply=lambda _: pytest.fail("a collection search started the chat model"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        top = talk(server, "/search/@everyday\tmy program is frozen")
        assert top.count("frozen.txt, SHORT ANSWER\t") == 1 and "[1] Everyday Reference: frozen.txt" in top
        assert "[2] Everyday Reference: spain.txt" in top           # numbered on after the one shown
        assert "i    It is busy, not broken. Wait a minute before closing it. [S1]\t" in top
        assert "Search terms: frozen, program, stuck." not in said(top)
        down = talk(server, "/search/@everyday\twhy is the disk slow")
        assert "[1] Everyday Reference: frozen.txt, part 3 of 3\t" in down
        assert "1. Reading a slow disk can hold a window still for a while." in said(down)
    finally:
        server.shutdown()
        server.server_close()


def test_the_chat_says_when_the_answer_has_no_source_and_the_model_does_not_reread_passages(big_library):
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["A poem."]))
    try:
        first = talk(server, "/chat\twhat is the capital, madrid?")
        key = items(first)[0][1].split("/")[-1]
        second = talk(server, f"/chat/{key}\twrite me a poem about a frozen program")
        flat = said(second)
        assert "No Knowledge Pack on this computer covers this." in flat and "may be wrong" in flat
        assert flat.index("may be wrong") < flat.index("A poem.")
        assert asked == [[{"role": "user", "content": "write me a poem about a frozen program"}]]
        assert server.menus.chat.sessions[key][3]["from"] == gopher.FROM_MEMORY
        page = said(talk(server, f"/chat/{key}"))
        assert page.count("may be wrong") == 1 and "The capital of Spain is Madrid." in page
        assert "/topic/" not in second            # the buttons belong to the answer they came with
    finally:
        server.shutdown()


def test_the_chat_says_nothing_about_sources_when_it_could_not_tell(library):
    """Too few parts for a standing, a search model that does not start, or no
    lookup at all: the model answers as it always did."""
    server = chat_server(lambda history: iter(["Hola."]))
    try:
        assert "may be wrong" not in talk(server, "/chat\tmadrid capital")
    finally:
        server.shutdown()

    def broken(model_id, text):
        raise RuntimeError("no embedding server")
    menus = gopher.Menus(gopher.Library(), broken, "127.0.0.1", 7070)
    assert menus.chat_passages("madrid capital") is None
    chat = gopher.Chat(lambda history: iter(["Hola."]), lookup=lambda question: 1 / 0)
    sent = []
    chat.answer("", "madrid", sent.append, 7070)
    assert "Hola." in "".join(sent) and "may be wrong" not in "".join(sent)


def test_ask_this_collection_from_chat_reads_only_the_selected_collection(library, monkeypatch):
    asked = []

    def embed(model, question):
        asked.append(model)
        return vec(question)

    mine = doc.open_store(doc.index_path("my-notes"))
    doc.set_store_model(mine, "notes-model", 8)
    mine.close()
    server = gopher.serve(embed, host="127.0.0.1", port=0,
                          chat_reply=lambda _: pytest.fail("scoped search started the chat model"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert "1Ask this collection\t/collections" in talk(server, "/chat")
        menu = talk(server, "/collections")
        assert "7my-notes\t/search/@my-notes" in menu and "7Everyday Reference\t/search/@everyday" in menu
        result = talk(server, "/search/@my-notes\tdisk")
        assert "My private disk notes" in result and "spain.txt" not in result
        assert "/doc/@my-notes/private.txt" in result and "7Search again\t/search/@my-notes" in result
        assert "My private disk notes" in talk(server, "/doc/@my-notes/private.txt")
        assert asked == ["notes-model"]
        assert "private" not in talk(server, "/search/my-notes\tdisk")
        assert "No knowledge" in talk(server, "/search/@missing\tdisk")
        monkeypatch.setattr(gopher, "_same_account_client", lambda _: False)
        for request in ("/collections", "/search/@my-notes\tdisk", "/doc/@my-notes/private.txt"):
            denied = talk(server, request)
            assert denied.startswith("3") and "my-notes" not in denied and "private" not in denied
        assert asked == ["notes-model"]
    finally:
        server.shutdown()
        server.server_close()


# ------------------- the chat names a Knowledge Pack that is not on the computer

LAPTOP = {"id": "laptop-care", "title": "Looking After a Laptop", "revision": 1, "sha256": "a" * 64,
          "embedder": "nomic-embed-text-v1.5", "parts": 4}
RECIPES = {"id": "recipes", "title": "Recipes", "revision": 1, "sha256": "b" * 64,
           "embedder": "nomic-embed-text-v1.5", "parts": 2}
EVERYDAY = {"id": "everyday", "title": "Everyday Reference", "revision": 1, "sha256": "c" * 64,
            "embedder": "nomic-embed-text-v1.5", "parts": 2}
NONE_FOUND = "I couldn't find a matching passage in your installed Knowledge Packs."
OLD_LINE = ("No Knowledge Pack on this computer covers this. What follows comes from the memory of the AI "
            "model, has no source and may be wrong.")
DISK = "the disk is slow, what can I do"     # no installed Knowledge Pack matches; Looking After a Laptop would
POEM = "write me a poem about a frozen program"       # nothing installed and nothing in the catalog matches


def write_sig(folder, entry, texts):
    """The signature of a cataloged Knowledge Pack whose parts have the
    vectors of `texts`, as tools/build-pack-signatures.py writes one."""
    import array
    import json
    import math
    units = []
    for text in texts:
        length = math.sqrt(sum(x * x for x in vec(text)))
        units.append([x / length for x in vec(text)])
    scale = max(abs(x) for v in units for x in v)
    ints = [array.array("b", (int(round(x / scale * 127)) for x in v)) for v in units]
    norms = array.array("f", (math.sqrt(sum(x * x for x in v)) for v in ints))
    head = {"format": 1, "id": entry["id"], "revision": entry["revision"], "pack_sha256": entry["sha256"],
            "model": entry["embedder"], "dims": 8, "count": len(ints)}
    folder.mkdir(exist_ok=True)
    (folder / (entry["id"] + ".sig")).write_bytes(
        json.dumps(head, separators=(",", ":")).encode() + b"\n" + norms.tobytes() + b"".join(v.tobytes() for v in ints))


@pytest.fixture
def catalog(big_library, monkeypatch):
    """big_library, and a catalog of three Knowledge Packs with their
    signatures. One is installed, one is about disks and one is about
    nothing anybody asks here."""
    # The stand-in search model knows eight words, so its standings bunch
    # together: the disk question stands above 0.40 in the euro passage. These
    # tests pin what happens on either side of the chat's line, not its
    # value, so they keep the line they were written at.
    monkeypatch.setattr(gopher, "CHAT_MATCH", 0.45)
    from ai2 import pack, packsig
    monkeypatch.setattr(pack, "load_catalog", lambda: [EVERYDAY, RECIPES, LAPTOP])
    monkeypatch.setattr(packsig, "SIG_DIR", big_library / "sigs")
    write_sig(big_library / "sigs", EVERYDAY, ["madrid capital", "euro"])
    write_sig(big_library / "sigs", RECIPES, ["x", "y"])
    write_sig(big_library / "sigs", LAPTOP, ["disk", "disk x", "x", "y"])
    return big_library


def chat_for(menus, reply, store=None):
    """The chat wired to the Knowledge Packs the way serve() wires it."""
    return gopher.Chat(reply, store, lookup=menus.chat_passages, installed=menus.installed_ids)


def ask(chat, key, question):
    sent = []
    chat.answer(key, question, sent.append, 7070)
    reply = "".join(sent)
    return reply, next(reversed(chat.sessions)) if chat.sessions else None


def test_the_chat_recommends_a_cataloged_knowledge_pack_when_none_installed_covers_the_question(catalog, tmp_path):
    asked = []
    store = chatstore.Store(str(tmp_path / "chats"))
    menus = menus_for()
    assert menus.chat_passages(DISK) == {"suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}
    chat = chat_for(menus, lambda history: asked.append(history) or iter(["Maybe it is full."]), store)
    reply, key = ask(chat, "", DISK)
    rows = [l[1:].split("\t")[0] for l in reply.splitlines() if l.startswith("i")]
    block = rows[rows.index(NONE_FOUND):rows.index("Maybe it is full.")]
    assert block == [
        NONE_FOUND,
        "",
        'The Knowledge Pack "Looking After a Laptop" may cover it. It is not',
        "installed on this computer. To get it, open",
        "Applications > AI-2 > Knowledge Packs, or type this in a terminal:",
        "    ai-2 knowledge install laptop-care",
        "It needs an internet connection.",
        "",
        "What follows comes from the memory of the AI model, has no source and",
        "may be wrong.",
        "",
    ]
    assert "No Knowledge Pack on this computer covers this." not in said(reply)
    assert asked == [[{"role": "user", "content": DISK}]]                 # the model still answers
    want = {"role": "assistant", "content": "Maybe it is full.", "from": gopher.FROM_MEMORY,
            "suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}
    assert chat.sessions[key][1] == want and store.load(key)[1] == want
    page = chat.page(key, 7070)
    assert "i    ai-2 knowledge install laptop-care\t" in page and page.count("may be wrong") == 1
    # another server, from the disk, shows the same block and the answer under it
    again = chat_for(menus, lambda history: iter(["Otra."]), store).page(key, 7070)
    flat = said(again)
    assert "i    ai-2 knowledge install laptop-care\t" in again and '"Looking After a Laptop" may cover it' in flat
    assert flat.index(NONE_FOUND) < flat.index("may be wrong") < flat.index("Maybe it is full.")
    # asked again in the same conversation, it is said in full again
    reply, _ = ask(chat, key, DISK)
    assert reply.count("i    ai-2 knowledge install laptop-care\t") == 2 and said(reply).count("may cover it") == 2


def test_serve_gives_the_chat_the_knowledge_packs_and_what_is_installed(catalog):
    server = chat_server(lambda history: iter(["Maybe it is full."]))
    try:
        first = talk(server, f"/chat\t{DISK}")
        assert "i    ai-2 knowledge install laptop-care\t" in first and "Maybe it is full." in first
        key = items(first)[0][1].split("/")[-1]
        add_pack(catalog, "laptop-care", "Looking After a Laptop", {"disk.txt": [("Disks.", vec("x"))]})
        page = talk(server, f"/chat/{key}")
        assert "knowledge install" not in page and "Maybe it is full." in page
    finally:
        server.shutdown()


def test_no_recommendation_leaves_the_line_as_it_was(catalog):
    menus = menus_for()
    assert menus.chat_passages(POEM) is False
    chat = chat_for(menus, lambda history: iter(["A poem."]))
    reply, key = ask(chat, "", POEM)
    rows = [l[1:].split("\t")[0] for l in reply.splitlines() if l.startswith("i")]
    assert " ".join(rows[rows.index("") + 1:rows.index("A poem.") - 1]).endswith(OLD_LINE)
    assert OLD_LINE in said(reply) and "knowledge install" not in reply and NONE_FOUND not in said(reply)
    assert chat.sessions[key][1] == {"role": "assistant", "content": "A poem.", "from": gopher.FROM_MEMORY}
    assert OLD_LINE in said(chat.page(key, 7070))


def test_a_recommendation_is_not_redrawn_once_the_pack_is_installed(catalog, tmp_path):
    """The way to get the Knowledge Pack goes. The answer stays, and so does
    the line that says it came from the model's memory, because installing it
    later does not change where that answer came from."""
    store = chatstore.Store(str(tmp_path / "chats"))
    menus = menus_for()
    chat = chat_for(menus, lambda history: iter(["Maybe it is full."]), store)
    _, key = ask(chat, "", DISK)
    assert "knowledge install laptop-care" in chat.page(key, 7070)          # not installed yet, so redrawn
    # installed under another name (--as), and the id in the manifest is what counts
    add_pack(catalog, "my-copy", "Looking After a Laptop", {"disk.txt": [("Disks.", vec("x"))]}, id="laptop-care")
    assert menus.installed_ids() == {"everyday", "laptop-care"}
    for page in (chat.page(key, 7070), chat_for(menus, lambda history: iter([]), store).page(key, 7070)):
        flat = said(page)
        assert "knowledge install" not in page and "may cover it" not in flat and "internet connection" not in flat
        assert NONE_FOUND + " What follows comes from the memory of the AI model, has no source and may be wrong." in flat
        assert flat.index("may be wrong") < flat.index("Maybe it is full.") and flat.count("may be wrong") == 1
    assert store.load(key)[1]["suggest"]["id"] == "laptop-care"             # the saved conversation is not rewritten
    # not knowing what is installed shows it
    for installed in (None, lambda: 1 / 0):
        unsure = gopher.Chat(lambda history: iter([]), store, installed=installed)
        assert "i    ai-2 knowledge install laptop-care\t" in unsure.page(key, 7070)


def test_nothing_is_recommended_when_the_search_could_not_tell(library, monkeypatch):
    """Too few parts for a standing, or a search model that did not start,
    gives no line at all, and the catalog is not even looked at."""
    from ai2 import pack, packsig
    monkeypatch.setattr(gopher, "CHAT_MATCH", 0.45)    # the stand-in model's standings, see `catalog`
    monkeypatch.setattr(pack, "load_catalog", lambda: [LAPTOP])
    monkeypatch.setattr(packsig, "SIG_DIR", library / "sigs")
    write_sig(library / "sigs", LAPTOP, ["disk", "disk x", "x", "y"])
    looked = []
    real = packsig.recommend
    monkeypatch.setattr(packsig, "recommend", lambda *a: looked.append(a) or real(*a))
    menus = menus_for()
    assert menus.chat_passages(DISK) is None and looked == []               # too few parts
    filler = [(f"Something else entirely, number {i}.", vec("z")) for i in range(doc.STANDING_MIN_PARTS)]
    add_pack(library, "big", "Big", {"other.txt": filler})
    assert menus.chat_passages(DISK) == {"suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}
    catalog, installed, asked, line = looked[-1]
    assert line == gopher.RECOMMEND_MATCH and installed == {"everyday", "big"}  # the recommendation's own line
    assert list(asked) == ["nomic-embed-text-v1.5"] and asked["nomic-embed-text-v1.5"][2] == 2 + doc.STANDING_MIN_PARTS
    add_pack(library, "es", "Otro", {"otro.txt": [("Otro.", vec("y"))]}, model="another-model")
    looked.clear()

    def embed(model_id, text):
        if model_id == "another-model":
            raise RuntimeError("did not start")
        return vec(text)
    assert menus_for(embed).chat_passages(DISK) is None and looked == []    # one Knowledge Pack was not searched
    chat = chat_for(menus_for(embed), lambda history: iter(["Hola."]))
    reply, _ = ask(chat, "", DISK)
    assert "Hola." in reply and "may be wrong" not in reply and "knowledge install" not in reply


def test_the_line_a_cataloged_pack_must_reach_is_its_own(catalog, monkeypatch):
    """A Knowledge Pack of the catalog is measured against RECOMMEND_MATCH,
    whatever it is when the question is asked, and never against the chat's
    own line, which is lower."""
    from ai2 import packsig
    lines = []
    real = packsig.recommend
    monkeypatch.setattr(packsig, "recommend", lambda *a: lines.append(a[3]) or real(*a))
    menus = menus_for()
    for line in (0.61, 0.97):
        monkeypatch.setattr(gopher, "RECOMMEND_MATCH", line)
        menus.chat_passages(DISK)
        assert lines[-1] == line and len(lines) == 1 + (line == 0.97)


def test_a_named_pack_would_show_a_passage_once_installed():
    """The chat names a Knowledge Pack only at a standing that would also
    show its passage once it is installed: the recommendation's line is not
    below the chat's. The chat's line is 0.40 since 2026-12-10, measured on
    the design set; the recommendation stays at 0.45."""
    assert gopher.CHAT_MATCH == 0.40 and gopher.RECOMMEND_MATCH == 0.45
    assert gopher.RECOMMEND_MATCH >= gopher.SHOW_MATCH >= gopher.CHAT_MATCH


def test_a_question_reads_the_installed_manifests_once(catalog, monkeypatch):
    """Naming a Knowledge Pack works from the list the search has just read.
    It was read a second time for every unanswered question."""
    menus = menus_for()
    read = []
    real = menus.lib.knowledge_packs
    monkeypatch.setattr(menus.lib, "knowledge_packs", lambda: read.append(1) or real())
    assert menus.chat_passages(DISK) == {"suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}
    assert len(read) == 1
    # installed under another name, the id in the manifest is still what counts
    add_pack(catalog, "my-copy", "Looking After a Laptop", {"disk.txt": [("Disks.", vec("x"))]}, id="laptop-care")
    read.clear()
    assert menus.chat_passages(DISK) is False and len(read) == 1


def test_a_matched_question_gets_no_recommendation(catalog, monkeypatch):
    from ai2 import packsig
    monkeypatch.setattr(packsig, "recommend", lambda *a: pytest.fail("a matched question looked at the catalog"))
    menus = menus_for()
    assert isinstance(menus.chat_passages("what is the capital, madrid?"), tuple)
    chat = chat_for(menus, lambda history: pytest.fail("the model was asked"))
    reply, key = ask(chat, "", "what is the capital, madrid?")
    assert "The capital of Spain is Madrid." in reply and "knowledge install" not in reply
    assert "suggest" not in chat.sessions[key][1]


def test_a_fault_in_the_recommendation_never_costs_the_no_source_line(catalog, monkeypatch):
    """Whatever goes wrong while looking for a Knowledge Pack to name, the
    search still found nothing, and the person is still told the answer has
    no source."""
    from ai2 import pack, packsig
    menus = menus_for()

    def broken(*a):
        raise RuntimeError("boom")
    with monkeypatch.context() as patch:
        patch.setattr(packsig, "recommend", broken)
        assert menus.chat_passages(DISK) is False
        reply, _ = ask(chat_for(menus, lambda history: iter(["Maybe."])), "", DISK)
        assert OLD_LINE in said(reply) and "knowledge install" not in reply
    with monkeypatch.context() as patch:
        patch.setattr(pack, "load_catalog", broken)
        assert menus.chat_passages(DISK) is False
    for entry in ({**LAPTOP, "id": "laptop care"}, {**LAPTOP, "id": "x\tevil\r\n"}, {**LAPTOP, "id": 7}, "junk"):
        with monkeypatch.context() as patch:           # an id nobody could install is not put in a command
            patch.setattr(packsig, "recommend", lambda *a, entry=entry: entry)
            assert menus.chat_passages(DISK) is False
    assert menus.chat_passages(DISK) == {"suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}


def test_a_signature_behind_the_catalog_names_nothing(catalog, monkeypatch):
    from ai2 import pack
    monkeypatch.setattr(pack, "load_catalog", lambda: [EVERYDAY, {**LAPTOP, "sha256": "d" * 64}])
    assert menus_for().chat_passages(DISK) is False


def test_the_model_never_reads_the_recommendation(catalog):
    asked = []
    chat = chat_for(menus_for(), lambda history: asked.append(history) or iter(["Maybe it is full."]))
    _, key = ask(chat, "", DISK)
    ask(chat, key, POEM)
    assert asked[1] == [{"role": "user", "content": DISK}, {"role": "assistant", "content": "Maybe it is full."},
                        {"role": "user", "content": POEM}]


def test_a_broken_answer_saves_no_recommendation(catalog, tmp_path):
    store = chatstore.Store(str(tmp_path / "chats"))

    def stops(history):
        yield "Half an"
        raise OSError("the model went away")
    for reply in (stops, lambda history: iter([]), lambda history: iter(["  "])):
        chat = chat_for(menus_for(), reply, store)
        shown, key = ask(chat, "", DISK)
        assert "i    ai-2 knowledge install laptop-care\t" in shown        # it was said before the model was asked
        assert chat.sessions[key] == [] and store.keys() == []
        assert "knowledge install" not in chat.page(key, 7070)

    def full(history):
        raise gopher.ContextFull("too long")
    chat = chat_for(menus_for(), full, store)
    _, key = ask(chat, "", DISK)
    assert chat.sessions[key] == [] and store.keys() == []


def test_a_saved_recommendation_that_is_not_one_is_shown_as_no_recommendation():
    """A conversation file is the person's own and may have been edited, so only
    an id `ai-2 knowledge install` would take is put in a command."""
    for suggest in ({"id": "x; rm -rf ~", "title": "T"}, {"id": "a\r\niEvil\t", "title": "T"}, {"title": "T"},
                    "first-aid", ["first-aid"], {"id": 5, "title": "T"}):
        chat = gopher.Chat(lambda history: iter([]))
        chat.sessions["k"] = [{"role": "user", "content": "q"},
                              {"role": "assistant", "content": "An answer.", "from": gopher.FROM_MEMORY,
                               "suggest": suggest}]
        page = chat.page("k", 7070)
        assert OLD_LINE in said(page) and "knowledge install" not in page and "An answer." in page
    chat.sessions["k"][1]["suggest"] = {"id": "first-aid", "title": "First\tAid\r\n3x"}
    page = chat.page("k", 7070)
    assert '"First Aid 3x" may cover it' in said(page) and "i    ai-2 knowledge install first-aid\t" in page


def test_the_recommendation_lines_have_spanish_and_german(monkeypatch):
    """gopher.py is not among the files the translation check reads, so the
    four keys are pinned here, and that the chat really asks for them."""
    from ai2 import i18n, pack
    keys = [NONE_FOUND,
            'The Knowledge Pack "{title}" may cover it. It is not installed on this computer. To get it, open '
            "Applications > AI-2 > Knowledge Packs, or type this in a terminal:",
            "It needs an internet connection.",
            "What follows comes from the memory of the AI model, has no source and may be wrong."]
    def tight(text):                   # a line may be wrapped at a hyphen, as in KI-Modells
        return text.replace(" ", "")

    # the wording the owner settled, word for word
    final = {"es": ["En tus Paquetes de Conocimiento instalados no he encontrado ningún pasaje que coincida con tu "
                    "pregunta.",
                    "Puede que el Paquete de Conocimiento «{title}» trate este tema. No está instalado en este "
                    "ordenador. Para instalarlo, abre Aplicaciones > AI-2 > Paquetes de Conocimiento o escribe este "
                    "comando en un terminal:",
                    "Para descargarlo hace falta conexión a internet.",
                    "La siguiente respuesta procede de la memoria del modelo de IA. No cita ninguna fuente y puede "
                    "ser incorrecta."],
             "de": ["Ich habe in deinen installierten Wissenspaketen keine passende Textstelle gefunden.",
                    "Das Wissenspaket „{title}“ könnte zu deiner Frage passen. Es ist auf diesem Computer noch nicht "
                    "installiert. Öffne zum Installieren Anwendungen > AI-2 > Wissenspakete oder gib diesen Befehl "
                    "im Terminal ein:",
                    "Zum Herunterladen brauchst du eine Internetverbindung.",
                    "Die folgende Antwort stammt aus dem Gedächtnis des KI-Modells. Sie nennt keine Quelle und kann "
                    "falsch sein."]}

    english = gopher.Chat._from_memory({"id": "first-aid", "title": "First Aid"})
    for key in keys:
        assert key.format(title="First Aid") in said(english)
    longest = max(pack.load_catalog(), key=lambda entry: len(entry["id"]))
    for lang in ("es", "de"):
        table = i18n.load_catalog(lang)
        assert [table[key] for key in keys] == final[lang]
        for key in keys:
            assert table.get(key) and table[key] != key and ("{title}" in table[key]) == ("{title}" in key)
        assert OLD_LINE in table                                    # the line without a recommendation is kept
        monkeypatch.setattr(i18n, "_catalog", table)
        for entry in pack.load_catalog() + [longest]:
            suggest = {"id": entry["id"], "title": entry["title"]}
            shown = gopher.Chat._from_memory(suggest)
            for key in keys:
                assert tight(table[key].format(title=entry["title"])) in tight(said(shown))
                assert key.format(title="x") not in said(shown)
            rows = [l[1:].split("\t")[0] for l in shown.splitlines()]
            assert "    ai-2 knowledge install " + entry["id"] in rows          # the command is never translated or wrapped
            assert max(len(row) for row in rows) <= gopher.WRAP
            assert not [row for row in rows if row.startswith(">")]         # that is how a question is drawn
            hidden = said(gopher.Chat._from_memory(suggest, prompt=False))
            assert tight(table[keys[0]] + " " + table[keys[3]]) in tight(hidden) and "knowledge install" not in hidden


def test_ask_this_collection_names_no_knowledge_pack(catalog):
    """Ask this collection searches the one collection the person chose and
    shows its closest passages. It never points to the catalog, and it has no
    line about the model's memory, since no model answers there."""
    scoped = gopher.Menus(gopher.Library(everything=True), lambda model_id, text: vec(text), "127.0.0.1", 7070,
                          collection_view=True)
    assert menus_for().chat_passages(DISK) == {"suggest": {"id": "laptop-care", "title": "Looking After a Laptop"}}
    assert scoped.chat_passages(DISK) is False
    server = gopher.serve(lambda model, question: vec(question), host="127.0.0.1", port=0,
                          chat_reply=lambda _: pytest.fail("a collection search started the chat model"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert server.collection_menus.chat is None
        result = talk(server, f"/search/@everyday\t{DISK}")
        assert "[1] Everyday Reference:" in result
        assert "knowledge install" not in result and "may cover it" not in said(result) and "may be wrong" not in said(result)
    finally:
        server.shutdown()
        server.server_close()


# ------------------- how sure the chat is of a passage: the second one, the line, the topics to choose from

@pytest.fixture
def two_topics(big_library):
    """Everyday Reference with a second topic that answers to "x" too."""
    conn = doc.open_store(doc.index_path("everyday"))
    doc.add_document(conn, "france.txt", "france.txt", ["France\n\nThe capital of France is Paris."],
                     [vec("x")], words=8)
    conn.close()
    return big_library


def test_the_second_passage_is_shown_only_close_to_the_first(two_topics, monkeypatch):
    """Two readers, 2026-12-19: of 204 second passages shown on five
    libraries, 120 were on another subject than the question."""
    assert gopher.PASSAGE_NEAR == 0.05
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.50), ("everyday", "france.txt", 0.4501)])
    shown, text, topics = menus_for().chat_passages("x")
    assert topics == ["everyday/spain.txt", "everyday/france.txt"]
    assert "[2] Everyday Reference: france.txt" in text
    # 0.4499 reads as 0.45 too when rounded: the standing itself decides
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.50), ("everyday", "france.txt", 0.4499)])
    shown, text, topics = menus_for().chat_passages("x")
    assert topics == ["everyday/spain.txt"]
    assert "Madrid" in text and "Paris" not in text and "Paris" not in said(shown)


def test_a_far_second_passage_does_not_cost_the_first(two_topics, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.66), ("everyday", "france.txt", 0.46)])
    server = chat_server(lambda history: iter(["Invented."]))
    try:
        first = talk(server, "/chat\tx")
        assert "The capital of Spain is Madrid." in first and "Paris" not in first and "Invented" not in first
        topics = [i[1] for i in items(first, "1") if i[1].startswith("/topic/")]
        assert topics == ["/topic/everyday/spain.txt"]
    finally:
        server.shutdown()


def test_the_line_for_a_passage_leaves_the_care_for_safety_as_it_was(safety_library, monkeypatch):
    """A safety topic plainly first is still the one passage from 0.40 up,
    and two close together still give titles: SHOW_MATCH moves neither."""
    ranked_as(monkeypatch, [("first-aid", "thermal-burn.txt", 0.42), ("everyday", "spain.txt", 0.41),
                            ("warm", "frostbite.txt", 0.33)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/thermal-burn.txt"]
    ranked_as(monkeypatch, [("first-aid", "thermal-burn.txt", 0.42), ("warm", "frostbite.txt", 0.41),
                            ("everyday", "spain.txt", 0.33)])
    assert "choose" in menus_for().chat_passages("x")
    ranked_as(monkeypatch, [("first-aid", "thermal-burn.txt", 0.3999), ("everyday", "spain.txt", 0.33)])
    assert "choose" in menus_for().chat_passages("x")


def test_a_passage_between_the_two_lines_gives_its_title_and_asks_no_model(two_topics, monkeypatch):
    """Rafael, 2026-12-19. With the line for a passage at 0.45 alone, a
    question that stood between 0.40 and 0.45 went to the model by itself:
    all 44 that lost a passage with 16 Knowledge Packs installed."""
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.4499), ("everyday", "france.txt", 0.3999)])
    assert menus_for().chat_passages("x") == {"unsure": [
        {"topic": "everyday/spain.txt", "title": "Everyday Reference: Spain The capital of Spain is Madrid."}]}
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Invented."]))
    try:
        first = talk(server, "/chat\tx")
        assert asked == [] and "Invented" not in first
        assert "I'm not sure I found an answer in your Knowledge Packs. You can open a topic below" in said(first)
        assert "safety" not in said(first) and "health" not in said(first) and "emergency" not in said(first)
        assert "The capital of Spain is Madrid." in said(first)            # its title, in the list
        assert "From the Knowledge Packs on this computer" not in said(first)   # no passage shown as an answer
        ones = [i[:2] for i in items(first, "1")]
        assert ["1[1] Everyday Reference: Spain The capital of Spain is Madrid.", "/topic/everyday/spain.txt"] in ones
        assert "1None of these topics, ask the AI model" in [i[0] for i in ones]
        assert "1Find Knowledge Packs for this" not in [i[0] for i in ones]
        key = items(first)[0][1].split("/")[-1]
        saved = server.menus.chat.sessions[key]
        assert saved[1]["from"] == gopher.FROM_CHOICE and saved[1][gopher.UNSURE] is True
        assert gopher.HELD not in saved[1]
        again = talk(server, f"/chat/{key}")                               # the page keeps the choice
        assert anyway_of(again) == anyway_of(first) and asked == []
        assert "The capital of Spain" in said(talk(server, "/topic/everyday/spain.txt"))
        after = talk(server, anyway_of(first))                             # the model, when the person says so
        assert len(asked) == 1 and asked[0][-1] == {"role": "user", "content": "x"}
        assert "Invented." in said(after) and "You asked the AI model after none of the topics fitted" in said(after)
        assert server.menus.chat.sessions[key][1].get("from") == gopher.FROM_MEMORY
    finally:
        server.shutdown()


@pytest.mark.parametrize("first, second, topics", [
    (0.4499, 0.4001, ["everyday/spain.txt", "everyday/france.txt"]),      # both in, 0.0498 apart
    (0.4499, 0.3999, ["everyday/spain.txt"]),                             # the second under the lower line
    (0.4499, 0.40, ["everyday/spain.txt", "everyday/france.txt"]),
    (0.40, 0.3999, ["everyday/spain.txt"]),                               # the lower line itself is in
])
def test_the_topics_to_choose_from_are_the_first_and_a_close_second(two_topics, monkeypatch, first, second, topics):
    ranked_as(monkeypatch, [("everyday", "spain.txt", first), ("everyday", "france.txt", second)])
    got = menus_for().chat_passages("x")
    assert [c["topic"] for c in got["unsure"]] == topics


def test_outside_the_two_lines_nothing_changes(two_topics, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.45), ("everyday", "france.txt", 0.4499)])
    # the line is for the first passage: a second one close to it is shown from 0.40 up
    assert menus_for().chat_passages("x")[2] == ["everyday/spain.txt", "everyday/france.txt"]
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.4501), ("everyday", "france.txt", 0.4002)])
    assert menus_for().chat_passages("x")[2] == ["everyday/spain.txt", "everyday/france.txt"]
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.4501), ("everyday", "france.txt", 0.4000)])
    assert menus_for().chat_passages("x")[2] == ["everyday/spain.txt"]    # 0.0501 apart
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.3999), ("everyday", "france.txt", 0.39)])
    assert not isinstance(menus_for().chat_passages("x"), tuple)
    assert "unsure" not in (menus_for().chat_passages("x") or {})


def test_a_greeting_between_the_two_lines_goes_on_as_before(two_topics, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.42)])
    assert "unsure" in menus_for().chat_passages("thanks x")
    assert "unsure" not in (menus_for().chat_passages("thanks") or {})


def test_the_care_for_safety_comes_before_the_topics_to_choose_from(safety_library, monkeypatch):
    """Between the two lines a safety topic that is first keeps its own
    handling, and one that is second is offered like any other topic."""
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.43), ("everyday", "spain.txt", 0.42)])
    assert menus_for().chat_passages("x")[2] == ["first-aid/choking.txt"]
    ranked_as(monkeypatch, [("first-aid", "choking.txt", 0.43), ("warm", "frostbite.txt", 0.42)])
    assert "choose" in menus_for().chat_passages("x")
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.43), ("first-aid", "choking.txt", 0.42)])
    assert [c["topic"] for c in menus_for().chat_passages("x")["unsure"]] == ["everyday/spain.txt",
                                                                             "first-aid/choking.txt"]


def test_a_stale_item_of_such_a_choice_asks_nothing(two_topics, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.42)])
    asked = []
    server = chat_server(lambda history: asked.append(history) or iter(["Invented."]))
    try:
        first = talk(server, "/chat\tx")
        key = items(first)[0][1].split("/")[-1]
        old = anyway_of(first)
        second = talk(server, f"/chat/{key}\tx again")
        assert anyway_of(second) != old and asked == []
        talk(server, old)                                                  # a page left open from the first question
        assert asked == []
    finally:
        server.shutdown()


def test_unusable_topic_still_needs_explicit_model_request(tmp_path):
    """Review of 2026-12-20: a document named with a tab, in a Knowledge Pack
    AI-2 had installed, left no topic that can be linked, and the question
    went to the model by itself."""
    calls = []

    def lookup(question):
        return {"unsure": [{"topic": "notes/my\tnotes.txt", "title": "Notes"}]}
    store = chatstore.Store(str(tmp_path / "chats"))
    chat = gopher.Chat(lambda h: calls.append(h) or iter(["STUB"]), store, lookup=lookup)
    reply, key = ask(chat, None, "make a new folder for my homework")
    assert not calls
    assert "/topic/" not in reply
    assert "/anyway/" in reply
    assert "safety" not in said(reply) and "health" not in said(reply)
    assert "the closest topic cannot be opened from here" in said(reply)
    ones = [i[0] for i in items(reply, "1")]
    assert "1Ask the AI model anyway" in ones and "1Find Knowledge Packs for this" not in ones
    saved = chat.sessions[key][1]
    assert saved["from"] == gopher.FROM_CHOICE and saved[gopher.UNSURE] is True and gopher.HELD not in saved
    cid = saved["id"]
    # read again from the saved file by a new chat: a wrong id asks nothing, the right one once
    again = gopher.Chat(lambda h: calls.append(h) or iter(["STUB"]), store, lookup=lookup)
    assert f"/anyway/{cid}" in again.page(key, 7070)
    sent = []
    again.answer(key, "", sent.append, 7070, anyway="0" * 16)
    assert not calls
    sent = []
    again.answer(key, "", sent.append, 7070, anyway=cid)
    assert len(calls) == 1 and calls[0][-1] == {"role": "user", "content": "make a new folder for my homework"}
    assert "You asked the AI model anyway" in said("".join(sent)) and "STUB" in said("".join(sent))
    sent = []
    again.answer(key, "", sent.append, 7070, anyway=cid)               # the same click again
    assert len(calls) == 1


def test_one_unusable_topic_does_not_cost_the_other():
    calls = []

    def lookup(question):
        return {"unsure": [{"topic": "notes/my\tnotes.txt", "title": "Notes"},
                           {"topic": "notes/other.txt", "title": "Notes: Other"}]}
    chat = gopher.Chat(lambda h: calls.append(h) or iter(["STUB"]), lookup=lookup)
    reply, key = ask(chat, None, "x")
    assert not calls
    ones = [i[:2] for i in items(reply, "1")]
    assert ["1[1] Notes: Other", "/topic/notes/other.txt"] in ones
    assert "1None of these topics, ask the AI model" in [i[0] for i in ones]


def test_title_read_failure_does_not_authorize_model(two_topics, monkeypatch):
    ranked_as(monkeypatch, [("everyday", "spain.txt", 0.42)])
    menus = menus_for()

    def unavailable(*args):
        raise OSError("the title could not be read")
    monkeypatch.setattr(menus, "_topic_title", unavailable)
    calls = []
    chat = chat_for(menus, lambda h: calls.append(h) or iter(["STUB"]))
    reply, key = ask(chat, None, "x")
    assert not calls
    assert "/anyway/" in reply
    assert "safety" not in said(reply)
    # the name of the document stands in for the title, and the topic still opens
    assert ["1[1] Everyday Reference: spain.txt", "/topic/everyday/spain.txt"] in [i[:2] for i in items(reply, "1")]


def test_safety_topics_that_cannot_be_linked_still_need_the_click():
    """The same hole in the list of safety topics, there since 0.40.0."""
    calls = []

    def lookup(question):
        return {"choose": [{"topic": "first-aid/my\tburn.txt", "title": "First Aid: Burns"}]}
    chat = gopher.Chat(lambda h: calls.append(h) or iter(["STUB"]), lookup=lookup)
    reply, key = ask(chat, None, "grabbed a hot pan")
    assert not calls and "/anyway/" in reply and "/topic/" not in reply
    assert "This may be a question about health or safety" in said(reply)
    assert chat.sessions[key][1][gopher.HELD] == []
