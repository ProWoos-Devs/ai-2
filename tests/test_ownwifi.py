"""The Wi-Fi network this computer makes (ai2/ownwifi.py), with a NetworkManager
of paper, and the guard that keeps it apart, on real network namespaces."""
import os
import pathlib
import shutil
import subprocess

import pytest

from ai2 import ownwifi

GUARD = pathlib.Path(__file__).parents[1] / "packaging/ai-2/own-wifi-guard.sh"
NM = ownwifi.NM


class PaperBus:
    """`cards`: (name, type, capabilities, state, network or None)"""

    def __init__(self, *cards, comes_up=True, refuses=None):
        self.cards, self.comes_up, self.refuses, self.calls, self.asked = cards, comes_up, refuses, [], None

    def call(self, path, interface, method, signature=None, *args):
        self.calls.append((method, *args))
        return [[f"/d/{n}" for n in range(len(self.cards))]] if method == "GetDevices" else []

    def get(self, path, interface, name):
        if path.startswith("/d/"):
            card = self.cards[int(path[3:])]
            return {"DeviceType": card[1], "WirelessCapabilities": card[2], "State": card[3], "Interface": card[0],
                    "ActiveConnection": "/a/home" if card[4] else "/"}[name]
        return {"Id": "Home", "Connection": "/s/home", "State": 2 if self.comes_up else 4, "Ip4Config": "/ip",
                "AddressData": [{"address": "10.42.0.1", "prefix": 24}]}[name]

    def add(self, settings, device):
        if self.refuses:
            raise OSError(self.refuses, "no")
        self.asked = settings
        return "/a/own"


WIFI = ("wlan0", 2, 0x40, 30, None)


def test_a_free_card_goes_before_one_in_use_and_a_cable_is_no_card():
    bus = PaperBus(("eth0", 1, 0, 100, None), ("wlan0", 2, 0x40, 100, "Home"), ("wlan1", 2, 0x40, 30, None))
    assert ownwifi.find_card(bus).name == "wlan1"
    card = ownwifi.find_card(PaperBus(("wlan0", 2, 0x40, 100, "Home")))
    assert (card.network, card.connection) == ("Home", "/s/home")


@pytest.mark.parametrize("cards, says", [
    ([("eth0", 1, 0, 100, None)], "no Wi-Fi card"),
    ([("wlan0", 2, 0, 30, None)], "cannot make a network"),
    ([("wlan0", 2, 0x40, 20, None)], "switched off")])
def test_it_says_why_there_is_no_network(cards, says):
    with pytest.raises(ownwifi.Trouble, match=says):
        ownwifi.find_card(PaperBus(*cards))


def started(monkeypatch, bus, guarded=True):
    monkeypatch.setattr(ownwifi, "guarded", lambda card, ident: guarded)
    wifi = ownwifi.OwnWifi(bus, ownwifi.find_card(bus))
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


def test_stop_goes_back_to_the_network_it_was_on(monkeypatch):
    bus = PaperBus(("wlan0", 2, 0x40, 100, "Home"))
    wifi = started(monkeypatch, bus)
    wifi.stop()
    wifi.stop()
    assert bus.calls[1:] == [("DeactivateConnection", "/a/own"), ("ActivateConnection", "/s/home", "/d/0", "/")]


def test_a_network_that_is_not_kept_apart_is_taken_down(monkeypatch):
    bus = PaperBus(WIFI)
    with pytest.raises(ownwifi.Trouble, match="keep it apart"):
        started(monkeypatch, bus, guarded=False)
    assert ("DeactivateConnection", "/a/own") in bus.calls


def test_a_network_that_does_not_come_up(monkeypatch):
    with pytest.raises(ownwifi.Trouble, match="could not be started"):
        started(monkeypatch, PaperBus(WIFI, comes_up=False))
    with pytest.raises(ownwifi.Trouble, match="logged in at the computer"):
        started(monkeypatch, PaperBus(WIFI, refuses=NM + ".PermissionDenied"))


def test_the_note_is_for_this_network_only(tmp_path, monkeypatch):
    monkeypatch.setattr(ownwifi, "NOTE", str(tmp_path / "own-wifi"))
    assert not ownwifi.guarded("wlan0", "abc")
    (tmp_path / "own-wifi").write_text("wlan0 abc\n")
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
CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 pre-up; look ours; echo "note $(cat $AI2_RUN/own-wifi)"
CONNECTION_ID="AI-2 Knowledge Packs" sh "$GUARD" wlan0 up; CONNECTION_ID=Cable CONNECTION_UUID=c sh "$GUARD" eth0 up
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
        "none:": free, "other:": free, "ours:": kept, "note": "wlan0 one", "late:": kept, "down:": free}
    assert out.stdout.splitlines()[-1].startswith("down:")          # and no note is left


def test_the_package_ships_the_guard_where_networkmanager_waits_for_it():
    build = (GUARD.parent / "PKGBUILD").read_text()
    assert 'own-wifi-guard.sh "$dispatcher/90-ai2-own-wifi"' in build
    assert 'ln -s ../90-ai2-own-wifi "$dispatcher/pre-up.d/90-ai2-own-wifi"' in build
    depends = build[build.index("\ndepends=("):build.index("\ncheckdepends")]
    assert "'dnsmasq'" in depends and "'nftables'" in depends and os.access(GUARD, os.X_OK)
