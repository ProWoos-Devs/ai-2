"""Run by test_packwindow.py on a virtual screen: the sharing page of the
Knowledge Packs window, pressed like a person would. Prints what it saw."""
import json
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

sys.path[:0] = [str(pathlib.Path(__file__).parent), str(pathlib.Path(__file__).parents[1])]
import test_webshare as t                                   # noqa: E402
from ai2 import doc, ownwifi, packwindow, webshare                   # noqa: E402
from ai2.packwindow import GLib, Gtk                        # noqa: E402

case = sys.argv[1]
with socket.socket() as free:
    free.bind(("127.0.0.1", 0))
    webshare.PORT = free.getsockname()[1]
webshare.addresses = lambda: [("wlan0", "127.0.0.1")]
packwindow.LOOK_EVERY = 1
has = [True]
webshare.has_address = lambda address: has[0]
seen = {}


def turn(seconds=0.0, until=lambda: False):
    end = time.monotonic() + (seconds or 15)
    while time.monotonic() < end and not until():
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.01)
    assert seconds or until(), "did not happen in time"


def answers():
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{webshare.PORT}/", timeout=2).status == 200
    except OSError:
        return False


def words(widget):
    if not widget.get_visible():
        return []
    if isinstance(widget, (Gtk.Label, Gtk.Button)):
        return [widget.get_label() or ""]
    return sum((words(c) for c in widget.get_children()), []) if isinstance(widget, Gtk.Container) else []


for n in range(8):
    t.add_pack(f"pack-{n}", {"a.txt": [f"Topic {n}"]}, f"Knowledge Pack number {n}")
if case == "all-held":
    for n in range(8):
        t.add_own(f"pack-{n}", "diary.txt", "mine")
if case == "bad-code":
    webshare.qr_png = lambda text, dot=6: b"\x89PNG\r\n\x1a\nnot really"
slow = [case == "close"]
if case == "close":
    def held(text, dot=6):
        while slow[0]:
            time.sleep(0.01)
    webshare.qr_png = held

calls = []


class PaperWifi(ownwifi.OwnWifi):
    def start(self):
        calls.append("start")
        self.host = "127.0.0.1"

    def stop(self):
        calls.append("stop")


ownwifi.Bus, ownwifi.OwnWifi = object, PaperWifi
ownwifi.find_card = lambda bus: ownwifi.Card("/d", "wlan0", "Home", "/s")
own = case.startswith("own-wifi")
if case == "own-wifi-taken":
    taken = socket.create_server(("127.0.0.1", webshare.PORT))
packwindow.PackWindow.message = lambda self, text, confirm=False: seen.setdefault("message", text)


def press(label, widget):
    if isinstance(widget, Gtk.Button) and widget.get_label() == label:
        widget.clicked()
        return True
    return isinstance(widget, Gtk.Container) and any(press(label, c) for c in widget.get_children())


window = packwindow.PackWindow()
window.present()
turn(0.3)
seen["before"] = answers()
if own:
    assert press(packwindow.tr("Share with a Wi-Fi network of its own"), window)
    turn(until=lambda: not window.busy)
    turn(0.3)
    seen["offer"], seen["calls before"] = "\n".join(words(window)), list(calls)
    assert press(packwindow.tr("Start the network"), window)
else:
    window.share()
if case == "close":
    turn(0.5)
    window.close()
    turn(0.5)
    seen["while closing"] = answers()
    slow[0] = False
    gone = []
    window.connect("destroy", lambda *_: gone.append(1))
    Gtk.main_quit = lambda: None
    turn(until=lambda: gone)
    seen["after"] = answers()
else:
    turn(until=lambda: not window.busy)
    turn(0.3)
    seen["sharing"] = answers()
    seen["stop"] = window.stop_button.get_visible()
    seen["words"] = "\n".join(words(window))
    if own:
        seen["height"] = window.get_size()
        if len(sys.argv) > 2:                       # by hand: a picture of the page
            subprocess.run(["import", "-window", "root", sys.argv[2]])
        seen["calls sharing"] = list(calls)
        if case == "own-wifi":
            window.stop_button.clicked()
        elif case == "own-wifi-close":
            Gtk.main_quit = lambda: None
            window.close()
        turn(0.3)
        seen["after"], seen["calls"] = answers() if case != "own-wifi-taken" else None, calls
    if case == "changes":
        for n in range(6):
            t.replace(f"pack-{n}", {"b.txt": ["New"]}, "Another")
        turn(until=lambda: "no longer" in window.status.get_text())
        turn(0.3)
        seen["words"], seen["status"] = "\n".join(words(window)), window.status.get_text()
        seen["height"] = [window.get_size()[1], window.get_preferred_height()[0]]
        if len(sys.argv) > 2:                       # by hand: a picture of the page
            subprocess.run(["import", "-window", "root", sys.argv[2]])
        reader = socket.create_connection(("127.0.0.1", webshare.PORT), timeout=5)
        time.sleep(0.3)
        window.stop_button.clicked()
        try:
            reader.sendall(b"GET /pack/pack-7 HTTP/1.0\r\n\r\n")
            seen["page after stop"] = len(reader.recv(9999))
        except OSError:
            seen["page after stop"] = 0
        turn(0.3)
        seen["after"], seen["stop after"] = answers(), window.stop_button.get_visible()
        seen["height after"] = window.get_size()[1]
    if case == "network":
        has[0] = None
        turn(2.5)
        seen["unknown"] = answers()
        has[0] = False
        turn(until=lambda: window.sharing is None)
        has[0] = True
        turn(1.5)
        seen["after"], seen["status"] = answers(), window.status.get_text()
        window.share()
        turn(until=lambda: window.sharing is not None and answers())
        seen["again"], seen["status again"] = answers(), window.status.get_text()
        Gtk.main_quit = lambda: None
        window.close()
        turn(0.5)
        seen["closed"] = answers()
print("SEEN" + json.dumps(seen))
