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
import time
import uuid

from .i18n import tr

ID = "AI-2 Knowledge Packs"             # own-wifi-guard.sh knows the network by it
NOTE = "/run/ai2/own-wifi"
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"     # none that is easily taken for another
WAIT = 60.0

NM = "org.freedesktop.NetworkManager"
ROOT = "/org/freedesktop/NetworkManager"
WIFI = 2                                # device type
CAN_BE_AP = 0x40                        # wireless capability
UNAVAILABLE, DISCONNECTED = 20, 30      # device states
ACTIVATED, DEACTIVATED = 2, 4           # states of a connection


class Trouble(Exception):
    """Why there is no network, in words for the person."""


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

    def call(self, path, interface, method, signature=None, *args):
        try:
            out = self.bus.call_sync(NM, path, interface, method,
                                     self.GLib.Variant(signature, args) if signature else None,
                                     None, self.Gio.DBusCallFlags.NONE, 30000, None)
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
              "computer and the other devices to it, then choose Share on this network.")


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
            state = bus.get(path, NM + ".Device", "State")
            if state < DISCONNECTED:
                off = off or state == UNAVAILABLE
                continue
            active = bus.get(path, NM + ".Device", "ActiveConnection")
            now = [bus.get(active, NM + ".Connection.Active", x) for x in ("Id", "Connection")] if active != "/" else []
            cards.append(Card(path, bus.get(path, NM + ".Device", "Interface"), *now))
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
    """The network, from start() until stop() or the end of the program."""

    def __init__(self, bus, card: Card):
        self.bus, self.card = bus, card
        self.name = f"AI-2 Knowledge Packs {secrets.randbelow(90) + 10}"      # so that two laptops in a room differ
        self.password = "".join(secrets.choice(LETTERS) for _ in range(10))
        self.host = ""
        self._active = None

    @property
    def code(self) -> str:
        return join_code(self.name, self.password)

    def start(self) -> None:
        ident = str(uuid.uuid4())
        try:
            self._active = self.bus.add(settings(self.name, self.password, ident), self.card.path)
            self._wait()
            config = self.bus.get(self._active, NM + ".Connection.Active", "Ip4Config")
            self.host = self.bus.get(config, NM + ".IP4Config", "AddressData")[0]["address"]
        except (OSError, LookupError) as exc:
            self.stop()
            if "PermissionDenied" in str(exc):
                raise Trouble(tr("This account may not make a Wi-Fi network. It has to be logged in at the "
                                 "computer itself.")) from exc
            raise Trouble(tr("The Wi-Fi network could not be started.") + "\n" + other_ways()) from exc
        if not guarded(self.card.name, ident):
            self.stop()
            raise Trouble(tr("The Wi-Fi network was stopped again, because this computer could not keep it apart "
                             "from its other networks. Restart the computer, then try again."))

    def _wait(self) -> None:
        end = time.monotonic() + WAIT
        while (state := self.bus.get(self._active, NM + ".Connection.Active", "State")) != ACTIVATED:
            if state == DEACTIVATED or time.monotonic() > end:
                raise OSError("", "the network did not come up")
            time.sleep(0.2)

    def stop(self) -> None:
        """Ends it and goes back to the Wi-Fi network the computer was on. Not
        when it is down already: then somebody chose another one meanwhile."""
        active, self._active = self._active, None
        if active:
            try:
                self.bus.call(ROOT, NM, "DeactivateConnection", "(o)", active)
                if self.card.connection:
                    self.bus.call(ROOT, NM, "ActivateConnection", "(ooo)", self.card.connection, self.card.path, "/")
            except OSError:
                pass


def guarded(card: str, ident: str) -> bool:
    try:
        with open(NOTE, encoding="ascii") as f:
            return f.read().split() == [card, ident]
    except (OSError, ValueError):
        return False
