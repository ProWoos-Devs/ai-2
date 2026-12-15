"""A volume control in the panel, placed once per account.

Xfce's stock panel has no volume control, and AI-2 used that layout
unchanged: with a sound server running (packaging/ai-2/sound-session.sh)
there was still nothing on screen to turn the sound down with. At a login
this adds the PulseAudio plugin to the panel that holds the notification
area, right after it, or before the clock, or at the end of the first panel.

Once per account (marker ~/.config/ai2/volume-icon-placed), so a person who
removes the icon does not get it back at every login, and never a second one
where a panel already has it. The panel's settings are read and written
through xfconf-query, as a person would; the panel is restarted afterwards,
because it reads its list of items only when it starts. Run in the background
by ai2-first-boot. On a first login the panel may not have written its
settings yet, so this waits for them, and with no panel settings to be found
it leaves no marker and tries again at the next login.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

CHANNEL = "xfce4-panel"
PLUGIN = "pulseaudio"
PLUGIN_FILE = "/usr/share/xfce4/panel/plugins/pulseaudio.desktop"


def marker_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "ai2", "volume-icon-placed")


def _query(*args: str, run=subprocess.run) -> str | None:
    try:
        proc = run(["xfconf-query", "-c", CHANNEL, *args], capture_output=True,
                   text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def numbers(text: str | None) -> list[int]:
    """The numbers of an array as xfconf-query prints it: a heading line, an
    empty line, then one value per line. A single number is a list of one."""
    if not text:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.isdigit():
            out.append(int(line))
    return out


def read_panels(run=subprocess.run) -> dict[int, list[tuple[int, str]]]:
    """Every panel with its items in order: {panel: [(id, kind), ...]}.
    Empty when the panel has no settings (yet), or this is not Xfce."""
    panels: dict[int, list[tuple[int, str]]] = {}
    for panel in numbers(_query("-p", "/panels", run=run)):
        items = []
        for ident in numbers(_query("-p", f"/panels/panel-{panel}/plugin-ids", run=run)):
            kind = (_query("-p", f"/plugins/plugin-{ident}", run=run) or "").strip()
            items.append((ident, kind))
        panels[panel] = items
    return panels


def plan(panels: dict[int, list[tuple[int, str]]]) -> tuple[int, int, list[int]] | None:
    """Where the volume control goes: (panel, new id, that panel's new list
    of ids). None when a panel already has one, or there is no panel."""
    if not panels or any(kind == PLUGIN for items in panels.values() for _, kind in items):
        return None
    new = max((ident for items in panels.values() for ident, _ in items), default=0) + 1
    for anchor, after in (("systray", True), ("clock", False)):
        for panel in sorted(panels):
            kinds = [kind for _, kind in panels[panel]]
            if anchor in kinds:
                at = kinds.index(anchor) + (1 if after else 0)
                ids = [ident for ident, _ in panels[panel]]
                return panel, new, ids[:at] + [new] + ids[at:]
    panel = min(panels)
    return panel, new, [ident for ident, _ in panels[panel]] + [new]


def place(run=subprocess.run, wait: float = 60.0, sleep=time.sleep) -> str:
    """Add the volume control if this account never had the question settled.
    Returns what happened: 'done before', 'no panel', 'already there',
    'placed' or 'failed'."""
    marker = marker_path()
    if os.path.exists(marker):
        return "done before"
    if not shutil.which("xfconf-query") or not os.path.exists(PLUGIN_FILE):
        return "no panel"
    panels = read_panels(run)
    waited = 0.0
    while not panels and waited < wait:
        sleep(2)
        waited += 2
        panels = read_panels(run)
    if not panels:
        return "no panel"
    step = plan(panels)
    result = "already there"
    if step is not None:
        panel, new, ids = step
        # the item first, then the list that names it; the panel reads both when it starts
        if _query("-p", f"/plugins/plugin-{new}", "-n", "-t", "string", "-s", PLUGIN, run=run) is None:
            return "failed"
        args = ["-p", f"/panels/panel-{panel}/plugin-ids", "-n", "-a"]
        for ident in ids:
            args += ["-t", "int", "-s", str(ident)]
        if _query(*args, run=run) is None:
            return "failed"
        try:
            run(["xfce4-panel", "-r"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass                    # the icon is there from the next login
        result = "placed"
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w") as fh:
        fh.write(result + "\n")
    return result


def main() -> int:
    place()
    return 0
