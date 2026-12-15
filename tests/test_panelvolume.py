"""The volume control in the panel (ai2/panelvolume.py): where it goes, that
it is placed once per account, and that nothing is written without a panel."""
from types import SimpleNamespace

import pytest

from ai2 import panelvolume

STOCK = {1: [(1, "applicationsmenu"), (2, "tasklist"), (3, "separator"), (4, "pager"),
             (5, "separator"), (6, "systray"), (7, "separator"), (8, "clock"),
             (9, "separator"), (10, "actions")],
         2: [(11, "showdesktop"), (12, "separator"), (13, "launcher"), (18, "directorymenu")]}


class Panel:
    """xfconf-query and xfce4-panel, as far as the module uses them."""

    def __init__(self, panels):
        self.props = {}
        if panels:
            self.props["/panels"] = sorted(panels)
            for panel, items in panels.items():
                self.props[f"/panels/panel-{panel}/plugin-ids"] = [i for i, _ in items]
                for ident, kind in items:
                    self.props[f"/plugins/plugin-{ident}"] = kind
        self.restarts = 0

    def run(self, cmd, **kw):
        if cmd[0] == "xfce4-panel":
            self.restarts += 1
            return SimpleNamespace(returncode=0, stdout="")
        assert cmd[:3] == ["xfconf-query", "-c", "xfce4-panel"]
        args = cmd[3:]
        prop = args[args.index("-p") + 1]
        values = [args[i + 1] for i, a in enumerate(args) if a == "-s"]
        if values:
            self.props[prop] = [int(v) for v in values] if "-a" in args else values[0]
            return SimpleNamespace(returncode=0, stdout="")
        if prop not in self.props:
            return SimpleNamespace(returncode=1, stdout="")
        value = self.props[prop]
        if isinstance(value, list):
            out = f"Value is an array with {len(value)} items:\n\n" + "".join(f"{v}\n" for v in value)
        else:
            out = f"{value}\n"
        return SimpleNamespace(returncode=0, stdout=out)


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(panelvolume.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(panelvolume.os.path, "exists",
                        lambda p, real=panelvolume.os.path.exists:
                        True if p == panelvolume.PLUGIN_FILE else real(p))
    return tmp_path


def test_numbers_reads_an_array_as_xfconf_query_prints_it():
    assert panelvolume.numbers("Value is an array with 2 items:\n\n1\n2\n") == [1, 2]
    assert panelvolume.numbers("7\n") == [7]
    assert panelvolume.numbers(None) == []


def test_it_goes_right_after_the_notification_area():
    assert panelvolume.plan(STOCK) == (1, 19, [1, 2, 3, 4, 5, 6, 19, 7, 8, 9, 10])


def test_without_a_notification_area_it_goes_before_the_clock_or_at_the_end():
    no_tray = {1: [(1, "applicationsmenu"), (8, "clock"), (10, "actions")]}
    assert panelvolume.plan(no_tray) == (1, 11, [1, 11, 8, 10])
    bare = {2: [(4, "launcher")], 1: [(1, "applicationsmenu")]}
    assert panelvolume.plan(bare) == (1, 5, [1, 5])


def test_a_panel_that_has_one_gets_no_second():
    mine = {1: STOCK[1], 2: [(11, "pulseaudio")]}
    assert panelvolume.plan(mine) is None
    assert panelvolume.plan({}) is None


def test_placed_once_and_never_again(account):
    panel = Panel(STOCK)
    assert panelvolume.place(run=panel.run) == "placed"
    assert panel.props["/plugins/plugin-19"] == "pulseaudio"
    assert panel.props["/panels/panel-1/plugin-ids"] == [1, 2, 3, 4, 5, 6, 19, 7, 8, 9, 10]
    assert panel.restarts == 1
    # the person removes it: it does not come back at the next login
    panel.props["/panels/panel-1/plugin-ids"].remove(19)
    assert panelvolume.place(run=panel.run) == "done before"
    assert 19 not in panel.props["/panels/panel-1/plugin-ids"] and panel.restarts == 1


def test_an_account_that_added_its_own_is_left_alone_and_not_asked_again(account):
    panel = Panel({1: STOCK[1] + [(30, "pulseaudio")]})
    before = dict(panel.props)
    assert panelvolume.place(run=panel.run) == "already there"
    assert panel.props == before and panel.restarts == 0
    assert panelvolume.place(run=panel.run) == "done before"


def test_no_panel_settings_leaves_no_marker_so_the_next_login_tries_again(account):
    panel = Panel({})
    slept = []
    assert panelvolume.place(run=panel.run, wait=6, sleep=slept.append) == "no panel"
    assert slept == [2, 2, 2]
    assert not (account / "config" / "ai2" / "volume-icon-placed").exists()
    # the panel has written its settings by the next login
    assert panelvolume.place(run=Panel(STOCK).run) == "placed"


def test_the_login_script_runs_it_in_the_background():
    text = open("branding/ai2-first-boot").read()
    assert "panelvolume.main()" in text
    line = next(l for l in text.splitlines() if "panelvolume.main()" in l)
    assert line.startswith("(") and line.rstrip().endswith("&)")
