"""A Wi-Fi network made by this computer, for reading its Knowledge Packs
where there is no network at all, such as a classroom without Wi-Fi.

NetworkManager does the work. The network is never saved, and it is tied to
the program that asked for it: when that program ends, also by a crash,
NetworkManager takes the network down. Whoever is logged in at the computer
may start one, without a password.

It leads nowhere but to the pages. NetworkManager would pass everything on to
the computer's other networks, so own-wifi-guard.sh blocks that and writes a
note; without the note the network is taken down again."""
from __future__ import annotations

import os
import pwd
import secrets
import socket
import threading
import time
import uuid

from .i18n import tr

ID = "AI-2 Knowledge Packs"             # own-wifi-guard.sh knows the network by it
NOTE = "/run/ai2/own-wifi-"             # and the name of the card
PLACE = "\0ai2-own-wifi"                 # an address in the kernel, see OwnWifi._reserve
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"     # none that is easily taken for another
WAIT = 60.0
STOP_WAIT = 10.0                        # for all of it, the time its calls take included
BACK_WAIT = 30.0                        # to join the earlier network again, slow on an old card
CALL_WAIT, LOOK_WAIT = 10.0, 2.0        # for the answer to one call, and to one question while time is short

NM = "org.freedesktop.NetworkManager"
ROOT = "/org/freedesktop/NetworkManager"
WIFI = 2                                # device type
CAN_BE_AP = 0x40                        # wireless capability
UNAVAILABLE, DISCONNECTED = 20, 30      # device states
ACTIVATED, DEACTIVATED = 2, 4           # states of a connection


class Trouble(Exception):
    """Why there is no network, in words for the person."""


class Changed(Trouble):
    """The Wi-Fi card is not as it was when the person was told what would happen."""


class Bus:
    """The few calls to NetworkManager, through the program's own connection
    to the system bus, which is what the network's life is tied to."""

    def __init__(self):
        from gi.repository import Gio, GLib
        self.GLib, self.Gio = GLib, Gio
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error as exc:
            raise Trouble(no_answer()) from exc
        self.bus.set_exit_on_close(False)
        self.until = None               # when set, no call waits for its answer beyond this moment

    def _patience(self, method) -> int:
        """In milliseconds."""
        if self.until is None:
            return int(CALL_WAIT * 1000)
        left = min(self.until - time.monotonic(), LOOK_WAIT if method == "Get" else CALL_WAIT)
        return max(int(left * 1000), 50)

    def call(self, path, interface, method, signature=None, *args):
        try:
            out = self.bus.call_sync(NM, path, interface, method,
                                     self.GLib.Variant(signature, args) if signature else None,
                                     None, self.Gio.DBusCallFlags.NONE, self._patience(method), None)
        except self.GLib.Error as exc:
            raise OSError(self.Gio.DBusError.get_remote_error(exc) or "", exc.message) from exc
        return out.unpack()

    def get(self, path, interface, name):
        return self.call(path, "org.freedesktop.DBus.Properties", "Get", "(ss)", interface, name)[0]

    def add(self, settings, device):
        """Starts the network. Returns the path of the active connection."""
        V = self.GLib.Variant
        settings = {part: {k: V(*v) for k, v in values.items()} for part, values in settings.items()}
        options = {"persist": V("s", "volatile"), "bind-activation": V("s", "dbus-client")}
        return self.call(ROOT, NM, "AddAndActivateConnection2",
                         "(a{sa{sv}}ooa{sv})", settings, device, "/", options)[1]


class Card:
    def __init__(self, path: str, name: str, network: str | None = None, connection: str | None = None):
        self.path, self.name = path, name
        self.network = network          # the Wi-Fi network it is connected to now
        self.connection = connection    # and NetworkManager's path of it, to go back afterwards


def no_answer() -> str:
    return tr("The network service of this computer does not answer.")


def other_ways() -> str:
    return tr("Other ways: a router, which needs no internet for this, or the hotspot of a phone. Connect this "
              "computer and the other devices to it, then choose On the network you are using.")


def read_card(bus, path: str) -> Card | None:
    """The card as it is now, None when it cannot be used."""
    if bus.get(path, NM + ".Device", "State") < DISCONNECTED:
        return None
    active = bus.get(path, NM + ".Device", "ActiveConnection")
    now = [bus.get(active, NM + ".Connection.Active", x) for x in ("Id", "Connection")] if active != "/" else []
    return Card(path, bus.get(path, NM + ".Device", "Interface"), *now)


def find_card(bus) -> Card:
    """The Wi-Fi card to use, a free one before one that is connected."""
    cards, off, seen = [], False, False
    try:
        for path in bus.call(ROOT, NM, "GetDevices")[0]:
            if bus.get(path, NM + ".Device", "DeviceType") != WIFI:
                continue
            seen = True
            if not bus.get(path, NM + ".Device.Wireless", "WirelessCapabilities") & CAN_BE_AP:
                continue
            card = read_card(bus, path)
            if card:
                cards.append(card)
            else:
                off = off or bus.get(path, NM + ".Device", "State") == UNAVAILABLE
    except OSError as exc:
        raise Trouble(no_answer()) from exc
    if cards:
        return min(cards, key=lambda c: c.network is not None)
    if off:
        raise Trouble(tr("The Wi-Fi of this computer is switched off. Switch it on, then try again."))
    if seen:
        raise Trouble(tr("The Wi-Fi card of this computer cannot make a network of its own.") + "\n" + other_ways())
    raise Trouble(tr("This computer has no Wi-Fi card that works.") + "\n" + other_ways())


def settings(name: str, password: str, ident: str) -> dict:
    return {
        "connection": {"id": ("s", ID), "uuid": ("s", ident), "type": ("s", "802-11-wireless"),
                       "autoconnect": ("b", False),
                       "permissions": ("as", [f"user:{pwd.getpwuid(os.getuid()).pw_name}:"])},
        "802-11-wireless": {"ssid": ("ay", name.encode()), "mode": ("s", "ap"),
                            "band": ("s", "bg"),            # the band every phone and tablet has
                            "ap-isolation": ("i", 1)},      # the devices do not reach each other
        "802-11-wireless-security": {"key-mgmt": ("s", "wpa-psk"), "proto": ("as", ["rsn"]),
                                     "pairwise": ("as", ["ccmp"]), "group": ("as", ["ccmp"]),
                                     "psk": ("s", password)},
        "ipv4": {"method": ("s", "shared")},
        "ipv6": {"method": ("s", "disabled")},
    }


def join_code(name: str, password: str) -> str:
    """What a phone's camera reads to join the network."""
    def safe(text):
        return "".join("\\" + c if c in '\\;,:"' else c for c in text)
    return f"WIFI:T:WPA;S:{safe(name)};P:{safe(password)};;"


class OwnWifi:
    """The network, from start() until stop() or the end of the program.
    Whoever calls start() calls stop() too, also when start() failed."""

    def __init__(self, bus, card: Card):
        self.bus, self.card = bus, card
        self.name = f"AI-2 Knowledge Packs {secrets.randbelow(90) + 10}"      # so that two laptops in a room differ
        self.password = "".join(secrets.choice(LETTERS) for _ in range(10))
        self.host = ""
        self.ident = str(uuid.uuid4())
        self._asked = False             # NetworkManager was asked for it, and its end is not confirmed
        self._active = None
        self._unsure = True             # until it has run: whether we or somebody else ended it
        self._cancelled = threading.Event()
        self._place = None

    @property
    def code(self) -> str:
        return join_code(self.name, self.password)

    @property
    def on(self) -> bool:
        """Whether it is up, or may be."""
        return self._asked

    def cancel(self) -> None:
        """From another thread: start() gives up, and stop() does not wait for the earlier network."""
        self._cancelled.set()

    def start(self) -> None:
        self._go_on()
        self._reserve()
        try:
            now = read_card(self.bus, self.card.path)
            if now is None or now.connection != self.card.connection:
                raise Changed(tr("The Wi-Fi of this computer has changed meanwhile. Please read this page again."))
            self._go_on()
            self._asked = True
            self._active = self.bus.add(settings(self.name, self.password, self.ident), self.card.path)
            self._wait()
            config = self.bus.get(self._active, NM + ".Connection.Active", "Ip4Config")
            self.host = self.bus.get(config, NM + ".IP4Config", "AddressData")[0]["address"]
        except (OSError, LookupError) as exc:
            if "PermissionDenied" in str(exc):
                raise Trouble(tr("This account may not make a Wi-Fi network. It has to be logged in at the "
                                 "computer itself.")) from exc
            raise Trouble(tr("The Wi-Fi network could not be started.") + "\n" + other_ways()) from exc
        self._unsure = False
        if not self.guarded():
            raise Trouble(tr("The Wi-Fi network cannot be used, because this computer could not keep it apart "
                             "from its other networks. Restart the computer, then try again."))

    def guarded(self) -> bool:
        return guarded(self.card.name, self.ident)

    def _go_on(self) -> None:
        if self._cancelled.is_set():
            raise Trouble(tr("Canceled."))

    def _reserve(self) -> None:
        """One such network per computer. The name is in the kernel, not on
        disk: only one program can have it, and it is free when that ends."""
        place = socket.socket(socket.AF_UNIX)
        try:
            place.bind(PLACE)
        except OSError as exc:
            place.close()
            raise Trouble(tr("Another window on this computer already shares with a Wi-Fi network of its own. "
                             "Stop sharing there first.")) from exc
        self._place = place

    def _wait(self) -> None:
        end = time.monotonic() + WAIT
        while (state := self.bus.get(self._active, NM + ".Connection.Active", "State")) != ACTIVATED:
            if state == DEACTIVATED or time.monotonic() > end:
                raise OSError("", "the network did not come up")
            if self._cancelled.wait(0.2):
                self._go_on()

    def _find(self) -> str | None:
        """Its path while it is up. By its identity when the answer to add()
        never came. Raises OSError when that cannot be found out."""
        active = self.bus.get(ROOT, NM, "ActiveConnections")
        if self._active:
            return self._active if self._active in active else None
        return next((p for p in active if self.bus.get(p, NM + ".Connection.Active", "Uuid") == self.ident), None)

    def stop(self, going_back=lambda: None) -> bool:
        """Ends it, and goes on only when NetworkManager says it is gone;
        otherwise Trouble, and it can be called again. The computer goes back
        to the Wi-Fi network it was on, False when that did not work. Where
        it was down already, somebody ended it, and the card is left alone."""
        if self._asked:
            try:
                was_up = self._end()
            finally:
                self.bus.until = None
            self._asked = False
        else:
            was_up = False
        if self._place:
            self._place.close()
            self._place = None
        return self._go_back(going_back) if was_up and self.card.connection else True

    def _end(self) -> bool:
        """Whether it was up until now, as far as is known."""
        self.bus.until = end = time.monotonic() + STOP_WAIT
        sent = False
        while True:
            try:
                self._active = self._find()
                if self._active is None:
                    return sent or self._unsure
                if not sent:
                    sent = True
                    self.bus.call(ROOT, NM, "DeactivateConnection", "(o)", self._active)
                    continue
            except OSError:             # not a no: it may have ended by itself just now
                self._unsure = True
            if time.monotonic() >= end:
                self._unsure = True
                raise Trouble(tr("The Wi-Fi network may still be on. Choose Stop sharing again. It ends in any "
                                 "case when you close this window."))
            time.sleep(0.1)

    def _go_back(self, going_back) -> bool:
        """To the earlier network, unless the card is on another one or joining
        it: then somebody chose that, before or during the stop. The answer to
        the request only says that it is being tried, so this follows it to
        the end. When the window is closing, asking is all."""
        begin, asked = time.monotonic(), None
        self.bus.until = begin + BACK_WAIT
        try:
            while time.monotonic() < self.bus.until:
                try:
                    active = self.bus.get(self.card.path, NM + ".Device", "ActiveConnection")
                    if active != "/":
                        if self.bus.get(active, NM + ".Connection.Active", "Connection") != self.card.connection:
                            return True
                        if self.bus.get(active, NM + ".Connection.Active", "State") == ACTIVATED:
                            return True
                    elif asked:
                        if asked not in self.bus.get(ROOT, NM, "ActiveConnections"):
                            return False
                    elif self.bus.get(self.card.path, NM + ".Device", "State") >= DISCONNECTED:
                        going_back()
                        try:
                            asked = self.bus.call(ROOT, NM, "ActivateConnection", "(ooo)",
                                                  self.card.connection, self.card.path, "/")[0]
                        except OSError:
                            return False
                except OSError:         # what was asked about has just gone, or no answer: look again
                    pass
                if self._cancelled.is_set() and (asked or time.monotonic() - begin > 2):
                    return True
                time.sleep(0.2)
            return False
        finally:
            self.bus.until = None


def guarded(card: str, ident: str) -> bool:
    try:
        with open(NOTE + card, encoding="ascii") as f:
            return f.read().split() == [card, ident]
    except (OSError, ValueError):
        return False
