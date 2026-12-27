"""The sharing page of the Knowledge Packs window, on a virtual screen. Where
there is no GTK or no Xvfb, as in the package's build container, it is skipped."""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("xvfb-run") or importlib.util.find_spec("gi") is None,
                                reason="needs GTK and xvfb-run")


def drive(case, home):
    env = {**os.environ, "XDG_DATA_HOME": str(home / "data"), "AI2_SYSTEM_DOC_DIR": str(home / "system"),
           "XDG_STATE_HOME": str(home / "state"), "GDK_BACKEND": "x11", "LC_ALL": "C.UTF-8", "LANGUAGE": "en"}
    out = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", sys.executable,
                          str(pathlib.Path(__file__).with_name("packwindow_driver.py")), case],
                         env=env, capture_output=True, text=True, timeout=90)
    line = next((x for x in out.stdout.splitlines() if x.startswith("SEEN")), None)
    assert line, out.stdout + out.stderr
    return json.loads(line[4:])


def test_closing_while_it_starts_shares_nothing(tmp_path):
    assert drive("close", tmp_path) == {"before": False, "while closing": False, "after": False}


def test_a_code_that_cannot_be_read_leaves_the_address_and_the_button(tmp_path):
    seen = drive("bad-code", tmp_path)
    assert seen["sharing"] and seen["stop"]
    assert "http://127.0.0.1:" in seen["words"] and "without a password" in seen["words"]


def test_many_changes_keep_the_window_on_the_screen(tmp_path):
    seen = drive("changes", tmp_path)
    assert all(f"Knowledge Pack number {n}" in seen["words"] for n in range(8))
    assert "No longer shared" in seen["words"] and len(seen["status"]) < 100
    assert max(*seen["height"], seen["height after"]) <= 560
    assert not seen["after"] and not seen["stop after"] and seen["page after stop"] == 0


def test_losing_the_address_ends_sharing_and_it_does_not_come_back_by_itself(tmp_path):
    seen = drive("network", tmp_path)
    assert seen["sharing"] and seen["unknown"]
    assert not seen["after"] and "no longer has the address 127.0.0.1" in seen["status"]
    assert seen["again"] and seen["status again"] == "" and not seen["closed"]


def test_when_every_pack_is_left_out_it_says_why(tmp_path):
    seen = drive("all-held", tmp_path)
    assert not seen["sharing"] and not seen["stop"]
    assert "There is no Knowledge Pack to share." in seen["words"]
    assert seen["words"].count("it also holds documents of your own") == 8


def test_a_wifi_network_of_its_own_starts_on_the_button_and_ends_with_sharing(tmp_path):
    for case in ("own-wifi", "own-wifi-close"):
        seen = drive(case, tmp_path)
        assert "leaves the Wi-Fi network “Home”" in seen["offer"] and seen["calls before"] == []
        assert seen["sharing"] and seen["stop"] and seen["calls sharing"] == ["start"]
        assert "AI-2 Knowledge Packs " in seen["words"] and "Password:" in seen["words"]
        assert "http://127.0.0.1:" in seen["words"] and "without a password" not in seen["words"]
        assert max(seen["height"]) <= 640
        assert not seen["after"] and seen["calls"] == ["start", "stop"]


def test_the_network_is_taken_down_when_sharing_cannot_start(tmp_path):
    seen = drive("own-wifi-taken", tmp_path)
    assert "already shared" in seen["message"] and seen["calls"] == ["start", "stop"] and not seen["stop"]
