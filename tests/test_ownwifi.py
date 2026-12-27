"""The Wi-Fi network this computer makes (ai2/ownwifi.py), with a NetworkManager
of paper, and the guard that keeps it apart, on real network namespaces."""
import os
import pathlib
import shutil
import subprocess
import threading
import time

import pytest

from ai2 import ownwifi

GUARD = pathlib.Path(__file__).parents[1] / "packaging/ai-2/own-wifi-guard.sh"
NM = ownwifi.NM


class PaperBus:
    """`cards`: (name, type, capabilities, state, network or None)"""

    def __init__(self, *cards, comes_up=True, refuses=None, address="10.42.0.1"):
        self.cards = {f"/d/{n}": list(card) for n, card in enumerate(cards)}
        self.comes_up, self.refuses, self.address = comes_up, refuses, address
        self.calls, self.asked, self.own = [], None, None       # own: the card of our network while it is up
        self.deaf = self.silent = self.no_way_back = False
        self.until, self.joins, self.meanwhile = None, 2, None  # joins: the state an earlier network gets to

    def call(self, path, interface, method, signature=None, *args):
        if method == "GetDevices":
            return [list(self.cards)]
        self.calls.append((method, *args))
        if method == "DeactivateConnection":
            if self.deaf:
                raise OSError("org.freedesktop.DBus.Error.NoReply", "Timeout was reached")
            self.own = None
            if self.meanwhile:                                  # somebody chooses another one just then
                self.cards["/d/0"][4] = self.meanwhile
        elif self.no_way_back:
            raise OSError("x", "no")
        else:
            if self.joins:
                self.cards[args[1]][4] = args[0][3:]
            return ["/a/" + args[0][3:]]
        return []

    def get(self, path, interface, name):
        if self.silent:
            raise OSError("org.freedesktop.DBus.Error.NoReply", "Timeout was reached")
        if path in self.cards:
            card = self.cards[path]
            active = "/a/own" if self.own == path else f"/a/{card[4]}" if card[4] else "/"
            return {"DeviceType": card[1], "WirelessCapabilities": card[2], "State": card[3], "Interface": card[0],
                    "ActiveConnection": active}[name]
        if name == "ActiveConnections":
            return ["/a/cable"] + (["/a/own"] if self.own else [])
        if name == "Uuid":
            return self.asked["connection"]["uuid"][1] if path == "/a/own" else "other"
        if name == "State" and path != "/a/own":
            return self.joins
        return {"Id": path[3:], "Connection": "/s/" + path[3:], "State": 2 if self.comes_up else 1, "Ip4Config": "/ip",
                "AddressData": [{"address": self.address, "prefix": 24}]}[name]

    def add(self, settings, device):
        self.calls.append(("add", device))
        if self.refuses:
            raise OSError(self.refuses, "no")
        self.asked, self.own, self.cards[device][4] = settings, device, None
        return "/a/own"


WIFI = ("wlan0", 2, 0x40, 30, None)
HOME = ("wlan0", 2, 0x40, 100, "Home")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(ownwifi, "STOP_WAIT", 0.2)
    monkeypatch.setattr(ownwifi, "BACK_WAIT", 0.5)
    monkeypatch.setattr(ownwifi, "PLACE", f"\0ai2-test-{os.getpid()}")


def test_a_free_card_goes_before_one_in_use_and_a_cable_is_no_card():
    bus = PaperBus(("eth0", 1, 0, 100, None), ("wlan0", 2, 0x40, 100, "Home"), ("wlan1", 2, 0x40, 30, None))
    assert ownwifi.find_card(bus).name == "wlan1"
    card = ownwifi.find_card(PaperBus(HOME))
    assert (card.network, card.connection) == ("Home", "/s/Home")


@pytest.mark.parametrize("cards, says", [
    ([("eth0", 1, 0, 100, None)], "no Wi-Fi card"),
    ([("wlan0", 2, 0, 30, None)], "cannot make a network"),
    ([("wlan0", 2, 0x40, 20, None)], "switched off")])
def test_it_says_why_there_is_no_network(cards, says):
    with pytest.raises(ownwifi.Trouble, match=says):
        ownwifi.find_card(PaperBus(*cards))


def made(monkeypatch, bus, guarded=True):
    monkeypatch.setattr(ownwifi, "guarded", lambda card, ident: guarded)
    return ownwifi.OwnWifi(bus, ownwifi.find_card(bus))


def started(monkeypatch, bus):
    wifi = made(monkeypatch, bus)
    wifi.start()
    return wifi


def test_the_network_has_a_password_and_only_this_account_sees_it(monkeypatch):
    bus = PaperBus(WIFI)
    wifi = started(monkeypatch, bus)
    assert wifi.host == "10.42.0.1" and len(wifi.password) == 10 and len(wifi.name.encode()) <= 32
    security = bus.asked["802-11-wireless-security"]
    assert security["psk"][1] == wifi.password and security["proto"][1] == ["rsn"]
    assert bus.asked["connection"]["permissions"][1] and bus.asked["connection"]["id"][1] in GUARD.read_text()
    assert ownwifi.OwnWifi(bus, wifi.card).password != wifi.password
    wifi.stop()


BACK = ("ActivateConnection", "/s/Home", "/d/0", "/")
DOWN = ("DeactivateConnection", "/a/own")


def test_stop_goes_back_to_the_network_it_was_on(monkeypatch):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    assert wifi.stop() and wifi.stop() and not wifi.on
    assert bus.calls[1:] == [DOWN, BACK]


def test_a_network_that_somebody_chose_meanwhile_stays(monkeypatch):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    bus.own, bus.cards["/d/0"][4] = None, "Library"
    assert wifi.stop() and bus.calls == [("add", "/d/0")]


@pytest.mark.parametrize("fault", ["deaf", "silent"])
def test_a_stop_that_is_not_confirmed_says_so_and_can_be_repeated(monkeypatch, fault):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    setattr(bus, fault, True)
    for _ in range(2):
        with pytest.raises(ownwifi.Trouble, match="may still be on"):
            wifi.stop()
        assert wifi.on and bus.own
    setattr(bus, fault, False)
    assert wifi.stop() and not wifi.on and not bus.own and bus.calls[-2:] == [DOWN, BACK]


def test_it_ends_late_after_a_stop_that_was_not_confirmed(monkeypatch):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    bus.deaf = True
    with pytest.raises(ownwifi.Trouble):
        wifi.stop()
    bus.own = None
    assert wifi.stop() and bus.calls[-1] == BACK


@pytest.mark.parametrize("state", [1, 2])                       # still joining it, or on it
def test_a_network_chosen_during_the_stop_stays(monkeypatch, state):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    bus.meanwhile, bus.joins = "Library", state
    assert wifi.stop() and bus.calls[1:] == [DOWN] and bus.cards["/d/0"][4] == "Library"


def test_the_earlier_network_that_came_back_by_itself_is_not_asked_for(monkeypatch):
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    bus.meanwhile = "Home"
    assert wifi.stop() and bus.calls[1:] == [DOWN]


@pytest.mark.parametrize("fault", ["refused", "ends", "never gets there"])
def test_no_way_back_is_said(monkeypatch, fault):
    bus, told = PaperBus(HOME), []
    wifi = started(monkeypatch, bus)
    bus.no_way_back = fault == "refused"
    bus.joins = {"refused": 2, "ends": 0, "never gets there": 1}[fault]
    assert wifi.stop(lambda: told.append(1)) is False and not wifi.on and told == [1]
    assert bus.calls[1:] == [DOWN, BACK] and bus.until is None


def test_a_window_that_closes_asks_for_the_earlier_network_and_does_not_wait(monkeypatch):
    monkeypatch.setattr(ownwifi, "BACK_WAIT", 30)
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    bus.joins = 1
    wifi.cancel()
    begin = time.monotonic()
    assert wifi.stop() and bus.calls[1:] == [DOWN, BACK] and time.monotonic() - begin < 2


def test_no_call_waits_beyond_the_end_of_a_stop():
    bus = object.__new__(ownwifi.Bus)
    bus.until = None
    assert bus._patience("Get") == 10000
    bus.until = time.monotonic() + 9
    assert bus._patience("Get") == 2000 and 8900 < bus._patience("DeactivateConnection") <= 9000
    bus.until = time.monotonic() + 1
    assert bus._patience("Get") <= 1000 and bus._patience("DeactivateConnection") <= 1000
    bus.until = time.monotonic() - 1
    assert bus._patience("Get") == 50


def test_a_slow_service_does_not_make_a_stop_longer(monkeypatch):
    monkeypatch.setattr(ownwifi, "STOP_WAIT", 1.0)
    bus = PaperBus(HOME)
    wifi = started(monkeypatch, bus)
    real = bus.call

    def slow(path, interface, method, signature=None, *args):
        if method == "DeactivateConnection":
            time.sleep(max(bus.until - time.monotonic(), 0))    # as long as Bus lets it
            raise OSError("org.freedesktop.DBus.Error.NoReply", "Timeout was reached")
        return real(path, interface, method, signature, *args)
    bus.call = slow
    begin = time.monotonic()
    with pytest.raises(ownwifi.Trouble, match="may still be on"):
        wifi.stop()
    assert time.monotonic() - begin < 1.5
    bus.call = real
    assert wifi.stop() and not bus.own


def test_a_start_whose_answer_never_came_is_ended_too(monkeypatch):
    bus = PaperBus(HOME)
    real = bus.add

    def add(settings, device):
        real(settings, device)
        raise OSError("org.freedesktop.DBus.Error.NoReply", "Timeout was reached")
    bus.add = add
    wifi = made(monkeypatch, bus)
    with pytest.raises(ownwifi.Trouble, match="could not be started"):
        wifi.start()
    assert wifi.on and bus.own
    assert wifi.stop() and not bus.own and bus.calls[-2:] == [DOWN, BACK]


def test_a_network_that_is_not_kept_apart_is_not_used(monkeypatch):
    bus = PaperBus(WIFI)
    wifi = made(monkeypatch, bus, guarded=False)
    with pytest.raises(ownwifi.Trouble, match="keep it apart"):
        wifi.start()
    assert wifi.on and wifi.stop() and not bus.own


def test_a_network_that_does_not_come_up(monkeypatch):
    monkeypatch.setattr(ownwifi, "WAIT", 0.1)
    wifi = made(monkeypatch, PaperBus(WIFI, comes_up=False))
    with pytest.raises(ownwifi.Trouble, match="could not be started"):
        wifi.start()
    wifi.stop()
    bus = PaperBus(HOME, refuses=NM + ".PermissionDenied")
    wifi = made(monkeypatch, bus)
    with pytest.raises(ownwifi.Trouble, match="logged in at the computer"):
        wifi.start()
    assert wifi.stop() and bus.calls == [("add", "/d/0")]      # still at home, nothing to go back to


@pytest.mark.parametrize("before, after", [("Home", "School"), (None, "School"), ("Home", None)])
def test_a_card_that_changed_since_the_page_was_read_is_asked_about_again(monkeypatch, before, after):
    bus = PaperBus(("wlan0", 2, 0x40, 100, before))
    wifi = made(monkeypatch, bus)
    bus.cards["/d/0"][4] = after
    with pytest.raises(ownwifi.Changed):
        wifi.start()
    assert not wifi.on and bus.calls == [] and wifi.stop()
    started(monkeypatch, bus).stop()                            # and the place is free again


def test_one_network_per_computer(monkeypatch):
    bus = PaperBus(WIFI, ("wlan1", 2, 0x40, 30, None))
    first = started(monkeypatch, bus)
    second = ownwifi.OwnWifi(bus, ownwifi.Card("/d/1", "wlan1"))
    with pytest.raises(ownwifi.Trouble, match="already shares"):
        second.start()
    second.stop()
    assert bus.own == "/d/0" and len(bus.calls) == 1
    with pytest.raises(ownwifi.Trouble, match="already shares"):       # the place is still the first one's
        second.start()
    first.stop()
    second.start()
    second.stop()


def test_cancel_ends_the_wait_and_before_it_nothing_starts(monkeypatch):
    bus = PaperBus(WIFI)
    wifi = made(monkeypatch, bus)
    wifi.cancel()
    with pytest.raises(ownwifi.Trouble):
        wifi.start()
    assert bus.calls == [] and wifi.stop()
    bus.comes_up = False
    wifi = made(monkeypatch, bus)
    threading.Timer(0.2, wifi.cancel).start()
    begin = time.monotonic()
    with pytest.raises(ownwifi.Trouble, match="Canceled"):
        wifi.start()
    assert time.monotonic() - begin < 2 and wifi.stop() and not bus.own


def test_the_note_is_for_this_network_only(tmp_path, monkeypatch):
    monkeypatch.setattr(ownwifi, "NOTE", str(tmp_path / "own-wifi-"))
    assert not ownwifi.guarded("wlan0", "abc")
    (tmp_path / "own-wifi-wlan0").write_text("wlan0 abc\n")
    assert ownwifi.guarded("wlan0", "abc") and not ownwifi.guarded("wlan0", "abd")


def test_the_code_for_the_camera():
    assert ownwifi.join_code("A;b", "x:y") == "WIFI:T:WPA;S:A\\;b;P:x\\:y;;"


# One computer (this namespace) with the network it makes, wlan0, and another
# one, eth0. `reader` has joined the first, `outside` is on the second.
SCENE = r"""
set -e
unshare -n sleep 40 & reader=$!
unshare -n sleep 40 & outside=$!
python3 - <<'P' &
import socket, threading, time
def serve(port):
    s = socket.create_server(("", port))
    while True: s.accept()[0].close()
for p in (7080, 7071): threading.Thread(target=serve, args=(p,), daemon=True).start()
time.sleep(40)
P
sleep 1
ip link add wlan0 type veth peer name r0 netns $reader
ip link add eth0 type veth peer name o0 netns $outside
ip addr add 10.42.0.1/24 dev wlan0; ip addr add 192.168.77.1/24 dev eth0
ip link set lo up; ip link set wlan0 up; ip link set eth0 up
sysctl -qw net.ipv4.ip_forward=1
in_reader() { nsenter -t $reader -n "$@"; }
in_outside() { nsenter -t $outside -n "$@"; }
in_reader ip addr add 10.42.0.2/24 dev r0; in_reader ip link set r0 up; in_reader ip route add default via 10.42.0.1
in_outside ip addr add 192.168.77.2/24 dev o0; in_outside ip link set o0 up; in_outside ip route add default via 192.168.77.1
listen='
import socket, sys
s = socket.create_server(("", int(sys.argv[1])))
while True: s.accept()[0].close()'
in_outside python3 -c "$listen" 80 &
in_reader python3 -c "$listen" 7080 &
sleep 0.5
try() { python3 -c '
import socket, sys
try: socket.create_connection((sys.argv[1], int(sys.argv[2])), 2); print("yes", end=" ")
except OSError: print("no", end=" ")' "$1" "$2"; }
export -f try
look() {
    echo "$1: $(in_reader bash -c 'try 10.42.0.1 7080; try 10.42.0.1 7071; try 192.168.77.2 80')$(in_outside bash -c 'try 192.168.77.1 7071; try 10.42.0.2 7080')"
}
export CONNECTION_UUID=one
look none
CONNECTION_ID=Home sh "$GUARD" wlan0 pre-up; look other
CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 pre-up; look ours; echo "note $(cat $AI2_RUN/own-wifi-wlan0)"
CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 up; CONNECTION_ID="AI-2 Knowledge Packs" CONNECTION_UUID=two sh "$GUARD" wlan1 pre-up; look second
CONNECTION_ID="AI-2 Knowledge Packs" CONNECTION_UUID=two sh "$GUARD" wlan1 down; look second-gone; CONNECTION_ID=Cable CONNECTION_UUID=c sh "$GUARD" eth0 up
CONNECTION_UUID=old CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 down; look late
CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 down; look down; ls $AI2_RUN
"""


def test_the_guard_lets_the_devices_reach_the_pages_only(tmp_path):
    if not all(shutil.which(x) for x in ("unshare", "nsenter", "nft", "ip", "bash")) or subprocess.run(
            ["unshare", "-rnp", "--fork", "--mount-proc", "nft", "add", "table", "inet", "x"], capture_output=True).returncode:
        pytest.skip("needs network namespaces and nft")
    out = subprocess.run(["unshare", "-rnp", "--fork", "--kill-child", "--mount-proc", "bash", "-c", SCENE], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "GUARD": str(GUARD), "AI2_RUN": str(tmp_path / "run")})
    seen = dict(line.split(" ", 1) for line in out.stdout.splitlines() if " " in line)
    # reader: pages, chat, the other network's web; outside: this computer's chat, the reader
    free, kept = "yes yes yes yes yes", "yes no no yes no"
    assert out.returncode == 0, out.stderr
    assert {k: v.strip() for k, v in seen.items()} == {
        "none:": free, "other:": free, "ours:": kept, "note": "wlan0 one", "second:": kept, "second-gone:": kept, "late:": kept, "down:": free}
    assert out.stdout.splitlines()[-1].startswith("down:")          # and no note is left


def test_the_package_ships_the_guard_where_networkmanager_waits_for_it():
    build = (GUARD.parent / "PKGBUILD").read_text()
    assert 'own-wifi-guard.sh "$dispatcher/90-ai2-own-wifi"' in build
    assert 'ln -s ../90-ai2-own-wifi "$dispatcher/pre-up.d/90-ai2-own-wifi"' in build
    depends = build[build.index("\ndepends=("):build.index("\ncheckdepends")]
    assert "'dnsmasq'" in depends and "'nftables'" in depends and os.access(GUARD, os.X_OK)
