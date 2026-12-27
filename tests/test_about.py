"""ai-2 about: the five lines, and that the base line never claims Artix
where it is not."""
import pathlib

from ai2 import __version__, about, cli
from ai2.about import open_window as _real_open_window

AI2_OS_RELEASE = pathlib.Path("iso/profiles/ai2/root-overlay/etc/os-release")


def test_ai2_image_reads_as_artix_with_its_init(tmp_path):
    values = about.read_os_release(str(AI2_OS_RELEASE))
    assert values["ID"] == "ai2"
    assert about.base_system(values, "runit") == "Artix Linux (runit)"


def test_the_image_claims_no_os_version():
    """It said VERSION_ID="0.1" on every image up to 0.18, a version that
    never shipped. AI-2 is rolling; the tool version is `ai-2 --version`."""
    values = about.read_os_release(str(AI2_OS_RELEASE))
    assert "VERSION_ID" not in values and "VERSION" not in values
    assert values["BUILD_ID"] == "rolling"


def test_plain_artix_install_with_the_package():
    assert about.base_system({"ID": "artix", "NAME": "Artix Linux"}, "openrc") == "Artix Linux (openrc)"


def test_other_systems_show_their_own_name():
    values = {"ID": "manjaro", "ID_LIKE": "arch", "PRETTY_NAME": "Manjaro Linux"}
    assert about.base_system(values, "systemd") == "Manjaro Linux (systemd)"


def test_missing_os_release_and_unknown_init(tmp_path):
    values = about.read_os_release(str(tmp_path / "absent"))
    assert values == {}
    assert about.base_system(values, "unknown") == "unknown"


def test_the_seven_lines_in_order():
    lines = about.about_lines(os_release={"ID": "ai2", "ID_LIKE": "artix arch"},
                              init_system="runit", score={"ai_score": 29},
                              packs=["AI-2 Help", "Everyday Reference"])
    assert lines == [
        ("Version", __version__),
        ("Based on", "Artix Linux (runit)"),
        ("AI Score", "29/100"),
        # a headline of the distro, so it sits with the version and the score (Rafael, 2026-09-18)
        ("Knowledge Packs", "2 installed (AI-2 Help, Everyday Reference); ask them: Applications > AI-2 > Knowledge Packs"),
        # where packs are downloaded and shared, pointed at from everywhere (Rafael, 2026-09-19)
        ("Pack catalog", "https://github.com/ProWoos-Devs/ai2-knowledge"),
        ("Website", "https://prowoos.com/software-development/linux/ai-2/"),
        ("License", "MIT"),
    ]
    from ai2 import pack
    assert about.CATALOG_URL == pack.CATALOG_URL


def test_no_score_yet_says_how_to_measure():
    assert about.score_text(None) == "not measured yet (run: ai-2 benchmark)"
    assert about.score_text({"tg_tps": 2.0}) == "not measured yet (run: ai-2 benchmark)"


def test_render_aligns_the_values():
    text = about.render([("Version", "1"), ("AI Score", "2/100")])
    assert text.splitlines() == ["Version   1", "AI Score  2/100"]


def test_cli_about_wait_returns_on_end_of_input(monkeypatch, capsys):
    monkeypatch.setattr(about, "read_os_release", lambda path=about.OS_RELEASE: {"ID": "artix"})
    monkeypatch.setattr(about, "detect_init_system", lambda: "runit")
    monkeypatch.setattr(about, "load_score", lambda: {"ai_score": 23})

    def no_input(prompt=""):
        print(prompt, end="")
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert cli.main(["about", "--wait"]) == 0
    out = capsys.readouterr().out
    assert "Artix Linux (runit)" in out
    assert "23/100" in out
    assert out.rstrip().endswith("Press Enter to close this window.")


def test_window_uses_the_wizards_terminals_in_order():
    have = {"xterm", "x-terminal-emulator", "xfce4-terminal"}
    cmd = about.window_command(which=lambda name: name in have)
    assert cmd == ["xfce4-terminal", "--title=About AI-2", "--geometry=96x16", "--hide-menubar", "--disable-server",
                   "-x", "ai-2", "about", "--wait"]
    have.discard("xfce4-terminal")
    assert about.window_command(which=lambda name: name in have)[:2] == ["x-terminal-emulator", "-e"]
    have.discard("x-terminal-emulator")
    assert about.window_command(which=lambda name: name in have)[:3] == ["xterm", "-T", "About AI-2"]
    assert about.window_command(which=lambda name: False) is None


def test_cli_window_without_a_terminal_prints_instead(monkeypatch, capsys):
    monkeypatch.setattr(about, "open_window", _real_open_window)   # no terminal, so it opens nothing
    monkeypatch.setattr(about, "window_command", lambda which=None: None)
    monkeypatch.setattr(about, "read_os_release", lambda path=about.OS_RELEASE: {})
    monkeypatch.setattr(about, "detect_init_system", lambda: "unknown")
    monkeypatch.setattr(about, "load_score", lambda: None)
    assert cli.main(["about", "--window"]) == 0
    captured = capsys.readouterr()
    assert "No terminal program found" in captured.err
    # the label column is as wide as its longest label, now "Knowledge Packs"
    assert "License          MIT" in captured.out and "Knowledge Packs  " in captured.out


def test_about_says_how_to_get_packs_when_there_are_none():
    assert about.packs_text([]) == "none yet (run: ai-2 knowledge available)"


def test_a_window_gets_its_own_terminal_process():
    """Without --disable-server the second xfce4-terminal is only a client:
    the window is opened by the instance already running, and its child
    inherits that instance's stdin. The setup window is such an instance, so
    the Search Knowledge Packs window it opened read EOF at once and closed before
    anything could be read (found in a QEMU install, 2026-09-21)."""
    cmd = about.terminal_window("Search Knowledge Packs", "100x38", ["ai-2", "doc", "search"],
                                which=lambda n: "/usr/bin/" + n if n == "xfce4-terminal" else None)
    assert "--disable-server" in cmd and cmd.index("--disable-server") < cmd.index("-x")
