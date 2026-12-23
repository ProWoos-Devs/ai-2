"""Packaging invariants that no build can catch by itself."""
import hashlib
import pathlib

PKG = pathlib.Path("packaging")


def test_gate_copies_are_identical():
    """makepkg sources must sit next to their PKGBUILD, so the ISA gate lives
    three times. The engines and Valhalla rely on the same gate; a fix in one
    copy that never reaches the others would silently weaken it."""
    llama = (PKG / "ai2-llama-cpp" / "isa-check.sh").read_bytes()
    whisper = (PKG / "ai2-whisper-cpp" / "isa-check.sh").read_bytes()
    valhalla = (PKG / "ai2-valhalla" / "isa-check.sh").read_bytes()
    assert llama == whisper == valhalla


def test_valhalla_package_routes_only_and_runs_on_the_oldest_cpu():
    """Routing only (map data is built elsewhere), protobuf linked in so an
    Artix protobuf update can never block -Syu, plain x86-64 checked."""
    text = (PKG / "ai2-valhalla" / "PKGBUILD").read_text()
    for flag in ("-DENABLE_DATA_TOOLS=OFF", "-DENABLE_SERVICES=OFF", "-DENABLE_HTTP=OFF",
                 "-DBUILD_SHARED_LIBS=OFF", "-Dprotobuf_ABSL_PROVIDER=package",
                 "-march=x86-64 -mtune=generic"):
        assert flag in text, flag
    assert "bash isa-check.sh baseline" in text
    assert "protobuf" not in text.split("depends=(")[1].split(")")[0]
    patch = (PKG / "ai2-valhalla" / "routing-only-bindings.patch").read_bytes()
    assert hashlib.sha256(patch).hexdigest() in text


def test_whisper_package_is_one_package_with_dispatch():
    text = (PKG / "ai2-whisper-cpp" / "PKGBUILD").read_text()
    assert "pkgname=ai2-whisper-cpp\n" in text and "pkgbase=" not in text
    for flag in ("-DGGML_BACKEND_DL=ON", "-DGGML_CPU_ALL_VARIANTS=ON", "-DGGML_NATIVE=OFF",
                 "-DWHISPER_COMMON_FFMPEG=OFF", "-DWHISPER_SDL2=OFF", "-DWHISPER_USE_SYSTEM_GGML=OFF"):
        assert flag in text, flag
    assert "isa-check.sh ctors" in text and "libggml-cpu-x64.so) bash ../../isa-check.sh baseline" in text


def test_the_gopher_app_is_the_tested_file_unstripped():
    """Stripping cuts the Dart program off the end of the companion, and no
    build step complains. The checksum is what ties the package to the file
    that was tested, so it must never be SKIP for that file."""
    text = (PKG / "ai-2-gopher" / "PKGBUILD").read_text()
    assert "options=('!strip' '!debug')" in text
    assert "sha256sums=('" in text and "sha256sums=('SKIP'" not in text
    entry = (PKG / "ai-2-gopher" / "org.gopherclient.gopher_flutter_client.desktop").read_text()
    assert "Exec=/usr/bin/ai-2-gopher %u\n" in entry


def _etc_refresh_case(tmp_path, etc_motd: bytes | None, also_known: bytes | None = None):
    """Run etc-refresh.sh against a fake root: the script with its absolute
    paths rewritten to tmp_path, so nothing on this machine is touched.
    `also_known` is a copy the list should call one of ours (an older shipped
    motd, which is the case that matters; the real list is built from git by
    tools/update-etc-known.py)."""
    import shutil
    import subprocess
    root = pathlib.Path(tmp_path)
    (root / "usr/share/ai2").mkdir(parents=True)
    (root / "etc/lightdm").mkdir(parents=True)
    shutil.copy("branding/motd", root / "usr/share/ai2/motd")
    shutil.copy("branding/lightdm-gtk-greeter.conf", root / "usr/share/ai2/lightdm-gtk-greeter.conf")
    known = pathlib.Path("packaging/ai-2/etc-known.sha256").read_text()
    if also_known is not None:
        known += f"{hashlib.sha256(also_known).hexdigest()}  motd\n"
    (root / "usr/share/ai2/etc-known.sha256").write_text(known)
    if etc_motd is not None:
        (root / "etc/motd").write_bytes(etc_motd)
    script = pathlib.Path("packaging/ai-2/etc-refresh.sh").read_text()
    run = root / "etc-refresh.sh"
    run.write_text(script.replace("/usr/share/ai2/", f"{root}/usr/share/ai2/")
                         .replace("/etc/motd", f"{root}/etc/motd")
                         .replace("/etc/lightdm/", f"{root}/etc/lightdm/"))
    out = subprocess.run(["sh", str(run)], capture_output=True, text=True, check=True).stdout
    return root, out


def test_the_etc_hook_updates_an_untouched_file_and_never_a_changed_one(tmp_path):
    """/etc/motd and the greeter arrive from the ISO overlay and were never
    refreshed by an upgrade, so an old machine kept the login message of its
    image. Replaced only when it is still a copy AI-2 shipped."""
    current = pathlib.Path("branding/motd").read_bytes()
    older = b"AI-2\n\nthe login message of an older image\n"
    # an /etc/motd from an older AI-2: brought up to date
    root, out = _etc_refresh_case(tmp_path / "old", older, also_known=older)
    assert (root / "etc/motd").read_bytes() == current and "brought up to date" in out
    assert (root / "etc/lightdm/lightdm-gtk-greeter.conf").exists(), "a missing file is installed"
    # one the user edited: kept, with the new version beside it
    mine = current + b"\n# my own line\n"
    root, out = _etc_refresh_case(tmp_path / "mine", mine)
    assert (root / "etc/motd").read_bytes() == mine and "was changed on this computer" in out
    assert (root / "etc/motd.ai2new").read_bytes() == current
    # already current: nothing said, nothing written beside it
    root, out = _etc_refresh_case(tmp_path / "same", current)
    assert out == "" and not (root / "etc/motd.ai2new").exists()


def test_the_known_list_has_the_files_as_they_are_now():
    """tools/update-etc-known.py must be re-run when either file changes, or
    the hook would treat the new text as somebody's local edit."""
    known = pathlib.Path("packaging/ai-2/etc-known.sha256").read_text()
    for path, name in (("branding/motd", "motd"),
                       ("branding/lightdm-gtk-greeter.conf", "lightdm-gtk-greeter.conf")):
        digest = hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
        assert f"{digest}  {name}" in known, f"run tools/update-etc-known.py after changing {path}"


def test_the_pack_packages_match_the_catalog():
    """A pack that comes with AI-2 must be the file the catalog publishes,
    or a machine installed from the ISO would carry something no other
    install path can verify. The PKGBUILDs are generated from the catalog;
    this fails when they have drifted."""
    import subprocess
    import sys
    rc = subprocess.run([sys.executable, "tools/render-pack-packages.py", "--check"],
                        capture_output=True, text=True)
    assert rc.returncode == 0, rc.stdout + rc.stderr


def test_each_pack_package_installs_only_its_own_read_only_files():
    """Nothing in these packages may land outside /usr/share/ai2/doc/<id>/,
    and nothing may be executable."""
    import re
    import yaml
    catalog = {p["id"]: p for p in yaml.safe_load(
        pathlib.Path("ai2/data/packs.yml").read_text())["packs"]}
    for pack_id in ("ai2-help", "everyday", "linux-essentials"):
        name = pack_id if pack_id.startswith("ai2-") else "ai2-" + pack_id
        body = (PKG / name / "PKGBUILD").read_text()
        assert f'/usr/share/ai2/doc/{pack_id}"' in body
        assert catalog[pack_id]["sha256"] in body and catalog[pack_id]["url"] in body
        assert "install -Dm755" not in body and "chmod 755" not in body
        assert re.search(r"^depends=\('ai-2'\)$", body, re.M)


def test_the_sound_server_is_a_dependency_and_starts_at_login():
    """runit has no user services, so nothing started PipeWire and the volume
    control had no server behind it. The package asks for the provider name,
    never pipewire-pulse itself: that package conflicts with pulseaudio, and
    an update must not stop on a computer where somebody installed it."""
    pkgbuild = (PKG / "ai-2" / "PKGBUILD").read_text()
    depends = pkgbuild.split("depends=(", 1)[1].split(")", 1)[0]
    assert "'pulse-native-provider'" in depends
    assert "'pipewire-pulse'" not in depends and "'pulseaudio'" not in depends
    assert 'packaging/ai-2/sound-session.sh "$pkgdir/usr/lib/ai2/sound-session"' in pkgbuild
    assert 'branding/desktop/ai2-sound.desktop "$pkgdir/etc/xdg/autostart/ai2-sound.desktop"' in pkgbuild
    entry = pathlib.Path("branding/desktop/ai2-sound.desktop").read_text()
    assert "Exec=/usr/lib/ai2/sound-session\n" in entry
    assert "OnlyShowIn" not in entry          # sound is not an XFCE matter
    script = (PKG / "ai-2" / "sound-session.sh").read_text()
    # PipeWire first, the other two after it, and nothing where PulseAudio serves
    assert script.index("\npipewire >") < script.index("\nwireplumber >") < script.index("\npipewire-pulse >")
    assert "command -v pipewire-pulse" in script and "-x pulseaudio" in script


def _wallpaper_case(tmp_path, default: bytes | None, ai2_image: bool = True):
    """Run wallpaper-refresh.sh against a fake root, as _etc_refresh_case does."""
    import shutil
    import subprocess
    usr = pathlib.Path(tmp_path) / "usr/share"
    dest = usr / "backgrounds/xfce/xfce-x.svg"
    dest.parent.mkdir(parents=True)
    (usr / "ai2").mkdir()
    shutil.copy("branding/xfce-x.svg", usr / "ai2/xfce-x.svg")
    if ai2_image:
        (usr / "backgrounds/ai2").mkdir()
    if default is not None:
        dest.write_bytes(default)
    run = pathlib.Path(tmp_path) / "wallpaper-refresh.sh"
    run.write_text((PKG / "ai-2/wallpaper-refresh.sh").read_text().replace("/usr/share/", f"{usr}/"))
    subprocess.run(["sh", str(run)], check=True)
    return dest


def test_an_xfdesktop_update_does_not_bring_the_xfce_mouse_back(tmp_path):
    """The default wallpaper is a file of the xfdesktop package that the image
    replaces, so xfdesktop 4.20.3 put the Xfce mouse on every AI-2 whose user
    never chose a wallpaper (RMM-PC, 2026-12-23)."""
    ours = pathlib.Path("branding/xfce-x.svg").read_bytes()
    assert _wallpaper_case(tmp_path / "updated", b"<svg>mouse</svg>").read_bytes() == ours
    assert _wallpaper_case(tmp_path / "same", ours).read_bytes() == ours
    # the ai-2 package on another system, and no xfdesktop: nothing is written
    assert _wallpaper_case(tmp_path / "other", b"<svg>mouse</svg>", ai2_image=False).read_bytes() == b"<svg>mouse</svg>"
    assert not _wallpaper_case(tmp_path / "none", None).exists()


def test_the_wallpaper_hook_is_shipped_and_runs_for_both_packages():
    """xfdesktop is what overwrites the file; ai-2 repairs a computer where it
    already happened. The image must still carry the same file."""
    hook = (PKG / "ai-2/ai2-wallpaper.hook").read_text()
    assert "Target = xfdesktop\n" in hook and "Target = ai-2\n" in hook
    assert "When = PostTransaction\n" in hook and "Exec = /usr/lib/ai2/wallpaper-refresh.sh\n" in hook
    pkgbuild = (PKG / "ai-2/PKGBUILD").read_text()
    assert 'packaging/ai-2/wallpaper-refresh.sh "$pkgdir/usr/lib/ai2/wallpaper-refresh.sh"' in pkgbuild
    assert '"$pkgdir/usr/share/libalpm/hooks/zz-ai2-wallpaper.hook"' in pkgbuild
    assert 'branding/xfce-x.svg "$pkgdir/usr/share/ai2/xfce-x.svg"' in pkgbuild
    image = pathlib.Path("iso/profiles/ai2/root-overlay/usr/share/backgrounds/xfce/xfce-x.svg")
    assert image.read_bytes() == pathlib.Path("branding/xfce-x.svg").read_bytes()
