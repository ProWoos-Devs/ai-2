"""Packaging invariants that no build can catch by itself."""
import hashlib
import os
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


def test_the_etc_hook_removes_its_own_leftover_copy_only(tmp_path):
    """RMM-PC kept a greeter .ai2new from its image build, identical to the
    file in use. One that somebody edited is theirs."""
    import subprocess
    current = pathlib.Path("branding/motd").read_bytes()
    for name, beside, stays in (("ours", current, False), ("edited", current + b"mine\n", True)):
        root, _ = _etc_refresh_case(tmp_path / name, current)
        (root / "etc/motd.ai2new").write_bytes(beside)
        subprocess.run(["sh", str(root / "etc-refresh.sh")], check=True)
        assert (root / "etc/motd.ai2new").exists() is stays
        # also when the file itself was gone and had to be put back
        (root / "etc/motd").unlink()
        (root / "etc/motd.ai2new").write_bytes(beside)
        subprocess.run(["sh", str(root / "etc-refresh.sh")], check=True)
        assert (root / "etc/motd").read_bytes() == current
        assert (root / "etc/motd.ai2new").exists() is stays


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


OVERLAY = pathlib.Path("iso/profiles/ai2/root-overlay")
IMAGE_FILES = {                       # package: what the ai-2 package keeps of the image
    "xfdesktop": ["usr/share/backgrounds/xfce/xfce-x.svg"],
    "lsb-release": ["etc/lsb-release"],
    "xfce4-settings": ["etc/xdg/xfce4/helpers.rc"],
    "artix-grub-theme": sorted(p.relative_to(OVERLAY).as_posix() for p in
                               (OVERLAY / "usr/share/grub/themes/artix").rglob("*") if p.is_file()),
}


def _image_files_case(tmp_path, now: dict, owned: dict | None = None, ai2_image: bool = True, installed: bool = True,
                      prepare=None, fails: bool = False):
    """Run image-files-refresh.sh for lsb-release and the boot menu theme
    against a fake root, as _etc_refresh_case does. `now` is what is on disk,
    `owned` what the package installed (the same, unless given)."""
    import gzip
    import shutil
    import subprocess
    root = pathlib.Path(tmp_path)
    if ai2_image:
        (root / "usr/share/backgrounds/ai2").mkdir(parents=True)
    for pkg in ("lsb-release", "artix-grub-theme"):
        for rel in IMAGE_FILES[pkg]:
            kept = root / "usr/share/ai2/image" / pkg / rel
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(OVERLAY / rel, kept)
        db = root / f"var/lib/pacman/local/{pkg}-1.0-1"
        db.mkdir(parents=True)
        lines = [f"./{rel} time=1.0 size=1 sha256digest={hashlib.sha256(data).hexdigest()}\n"
                 for rel, data in (owned or now).items() if rel in IMAGE_FILES[pkg]]
        (db / "mtree").write_bytes(gzip.compress(("#mtree\n" + "".join(lines)).encode()))
    for rel, data in now.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    pacman = root / "pacman"
    pacman.write_text('#!/bin/sh\necho "$2 1.0-1"\n' if installed else "#!/bin/sh\nexit 1\n")
    pacman.chmod(0o755)
    script = (PKG / "ai-2/image-files-refresh.sh").read_text()
    for path in ("/usr/share/ai2/image", "/usr/share/backgrounds/ai2", "/var/lib/pacman", "/boot/grub"):
        script = script.replace(path, f"{root}{path}")
    script = script.replace("/usr/bin/pacman", str(pacman)).replace("dest=/$", f"dest={root}/$")
    script = script.replace('f=".$dest"', f'f=".${{dest#{root}}}"')
    run = root / "image-files-refresh.sh"
    run.write_text(script)
    env = dict(os.environ, PATH=f"{root}/bin:{os.environ['PATH']}")
    if prepare:
        prepare(root)
    done = subprocess.run(["sh", str(run)], env=env, capture_output=True, text=True)
    assert (done.returncode != 0) is fails, done.stdout + done.stderr
    (root / "out").write_text(done.stdout + done.stderr)
    return root


def _broken(root, tool: str, when: str):
    """A `tool` that fails when `when` is true, and else does its work."""
    import shutil
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / tool).write_text(f'#!/bin/sh\nif {when}; then exit 1; fi\nexec {shutil.which(tool)} "$@"\n')
    (root / "bin" / tool).chmod(0o755)


def test_an_update_of_another_package_does_not_undo_the_image(tmp_path):
    """xfdesktop 4.20.3 put the Xfce mouse back on every AI-2 whose user never
    chose a wallpaper (RMM-PC, 2026-12-23). The boot menu theme, lsb-release
    and Xfce's default applications can be undone the same way."""
    lsb, theme = "etc/lsb-release", "usr/share/grub/themes/artix/theme.txt"
    stock = {lsb: b"Artix\n", theme: b"stock theme\n"}
    ours = {rel: (OVERLAY / rel).read_bytes() for rel in stock}
    root = _image_files_case(tmp_path / "updated", stock)
    assert all((root / rel).read_bytes() == ours[rel] for rel in stock)
    # what the theme needs and its package does not have is there as well
    for rel in IMAGE_FILES["artix-grub-theme"]:
        assert (root / rel).read_bytes() == (OVERLAY / rel).read_bytes(), rel
    # changed by somebody, so not the package's own any more: kept
    mine = {lsb: b"my own\n", theme: b"stock theme\n"}
    root = _image_files_case(tmp_path / "mine", mine, owned=stock)
    assert (root / lsb).read_bytes() == b"my own\n" and (root / theme).read_bytes() == ours[theme]
    # another system with the ai-2 package, or without the other packages
    for name, kw in (("other", {"ai2_image": False}), ("absent", {"installed": False})):
        root = _image_files_case(tmp_path / name, stock, **kw)
        assert all((root / rel).read_bytes() == stock[rel] for rel in stock)
        assert not (root / "usr/share/grub/themes/artix/ai2-logo.png").exists()


def test_the_image_files_hook_never_writes_what_it_could_not_check(tmp_path):
    """Review of #260: a failed sha256sum gave an empty checksum, which matched
    anything, and the file was replaced with exit status 0."""
    lsb, theme = "etc/lsb-release", "usr/share/grub/themes/artix/theme.txt"
    stock = {lsb: b"Artix\n", theme: b"stock theme\n"}
    mine = {lsb: b"my own\n", theme: b"my theme\n"}
    root = _image_files_case(tmp_path / "sum", mine, owned=stock, fails=True,
                             prepare=lambda r: _broken(r, "sha256sum", "true"))
    assert all((root / rel).read_bytes() == mine[rel] for rel in mine)
    assert "could not be read" in (root / "out").read_text()
    root = _image_files_case(tmp_path / "db", stock, fails=True,
                             prepare=lambda r: (r / "var/lib/pacman/local/lsb-release-1.0-1/mtree").write_bytes(b"x"))
    assert (root / lsb).read_bytes() == stock[lsb]
    assert (root / theme).read_bytes() == (OVERLAY / theme).read_bytes(), "the other packages are still done"
    # a link somebody made is theirs, even to a copy of the package's own file
    def link(r):
        (r / "copy").write_bytes(stock[lsb])
        (r / lsb).unlink()
        (r / lsb).symlink_to(r / "copy")
    root = _image_files_case(tmp_path / "link", stock, prepare=link)
    assert (root / lsb).is_symlink() and (root / "copy").read_bytes() == stock[lsb]


def test_a_failed_copy_is_reported_and_the_other_files_are_still_done(tmp_path):
    lsb, theme = "etc/lsb-release", "usr/share/grub/themes/artix/theme.txt"
    back = "usr/share/grub/themes/artix/background.png"
    stock = {lsb: b"Artix\n", theme: b"stock theme\n", back: b"stock"}
    root = _image_files_case(tmp_path, stock, fails=True, prepare=lambda r: _broken(
        r, "install", 'case "$*" in *background.png*) true ;; *) false ;; esac'))
    assert (root / back).read_bytes() == b"stock" and "background.png could not be written" in (root / "out").read_text()
    for rel in [lsb, *IMAGE_FILES["artix-grub-theme"]]:
        assert rel == back or (root / rel).read_bytes() == (OVERLAY / rel).read_bytes(), rel
    assert not list(root.rglob("*.ai2tmp"))


def test_the_boot_menu_waits_for_a_grub_cfg_that_loads_its_fonts(tmp_path):
    """An installation from before 2026-08-26 has a grub.cfg that loads the
    16 and 20 point fonts only; the theme needs 12 and 14."""
    import subprocess
    art = "usr/share/grub/themes/artix"
    stock = {f"{art}/theme.txt": b"stock theme\n", f"{art}/highlight_c.png": b"stock"}

    def cfg(*fonts):
        return "".join(f"loadfont ($root)/{art}/{f}.pf2\n" for f in fonts) + f"set theme=($root)/{art}/theme.txt\n"

    def write(r, text):
        (r / "boot/grub").mkdir(parents=True, exist_ok=True)
        (r / "boot/grub/grub.cfg").write_text(text)
    now = ("dejavu-sans-mono-12", "dejavu-sans-mono-14")
    root = _image_files_case(tmp_path / "old", stock,
                             prepare=lambda r: write(r, cfg("dejavu-sans-mono-16", "dejavu-sans-mono-20")))
    assert all((root / rel).read_bytes() == data for rel, data in stock.items())
    assert not (root / art / "ai2-logo.png").exists() and "grub-mkconfig" in (root / "out").read_text()
    assert all((root / art / f"{f}.pf2").is_file() for f in now), "so grub-mkconfig finds them"
    # the two commands it names
    write(root, cfg(*now))
    subprocess.run(["sh", str(root / "image-files-refresh.sh")], check=True)
    for rel in IMAGE_FILES["artix-grub-theme"]:
        assert (root / rel).read_bytes() == (OVERLAY / rel).read_bytes(), rel
    # no theme in the boot menu at all: nothing to wait for
    root = _image_files_case(tmp_path / "text", stock, prepare=lambda r: write(r, "menuentry AI-2\n"))
    assert (root / art / "theme.txt").read_bytes() == (OVERLAY / art / "theme.txt").read_bytes()


def test_the_image_files_hook_is_shipped_and_runs_for_every_package():
    """Each package that overwrites a file triggers it; ai-2 repairs a computer
    where it already happened."""
    hook = (PKG / "ai-2/ai2-image-files.hook").read_text()
    pkgbuild = (PKG / "ai-2/PKGBUILD").read_text()
    for pkg, files in IMAGE_FILES.items():
        assert f"Target = {pkg}\n" in hook and f'"$image/{pkg}/' in pkgbuild
        assert files and all((OVERLAY / rel).is_file() for rel in files)
    assert "Target = ai-2\n" in hook
    assert "When = PostTransaction\n" in hook and "Exec = /usr/lib/ai2/image-files-refresh.sh\n" in hook
    assert 'packaging/ai-2/image-files-refresh.sh "$pkgdir/usr/lib/ai2/image-files-refresh.sh"' in pkgbuild
    assert '"$pkgdir/usr/share/libalpm/hooks/zz-ai2-image-files.hook"' in pkgbuild
