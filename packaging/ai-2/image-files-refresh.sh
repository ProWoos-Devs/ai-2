#!/bin/sh
# AI-2: put back the files of other packages that the AI-2 image replaces.
#
# The image copies its own version over a few files that belong to other
# packages, and pacman does not treat them as configuration, so an update of
# the package silently brings its own version back. xfdesktop 4.20.3 did that
# to the wallpaper (RMM-PC, 2026-12-22): an account that never chose one shows
# /usr/share/backgrounds/xfce/xfce-x.svg, and the Xfce mouse was there again.
# The boot menu theme (artix-grub-theme), /etc/lsb-release (lsb-release) and
# Xfce's default applications (xfce4-settings) can lose theirs the same way.
#
# AI-2's copies are in /usr/share/ai2/image/PACKAGE/, each under its full path.
# This runs from a pacman hook after an install or upgrade of those packages,
# and of ai-2, which repairs a computer where it already happened.
#
# The rule: a file is replaced only when it is byte for byte the one its
# package installed, by the checksum pacman keeps. A file somebody changed is
# left alone. A file the package does not have (the fonts and the logo of the
# boot menu) is added when it is missing.
#
# Only on an installed AI-2: /usr/share/backgrounds/ai2 comes from the image,
# so another system that installs the ai-2 package keeps its own files.
# To keep the packages' own versions, mask the hook and reinstall the package:
#   sudo mkdir -p /etc/pacman.d/hooks
#   sudo ln -s /dev/null /etc/pacman.d/hooks/zz-ai2-image-files.hook
set -e

IMAGE=/usr/share/ai2/image

[ -d /usr/share/backgrounds/ai2 ] || exit 0

for dir in "$IMAGE"/*/; do
    [ -d "$dir" ] || continue
    pkg=$(basename "$dir")
    # "name version", or nothing when the package is not installed
    installed=$(/usr/bin/pacman -Q "$pkg" 2>/dev/null) || continue
    mtree=/var/lib/pacman/local/${installed% *}-${installed#* }/mtree
    [ -f "$mtree" ] || continue
    sums=$(zcat "$mtree")
    count=$(find "$dir" -type f | while read -r src; do
        dest=/${src#"$dir"}
        entry=$(printf '%s\n' "$sums" | awk -v f=".$dest" '$1 == f')
        if [ -n "$entry" ]; then
            [ -f "$dest" ] || continue
            have=$(sha256sum < "$dest" | cut -d' ' -f1)
            case "$entry" in *"sha256digest=$have"*) ;; *) continue ;; esac
        elif [ -e "$dest" ]; then
            continue
        fi
        install -Dm644 "$src" "$dest"
        echo "$dest"
    done | wc -l)
    [ "$count" -eq 0 ] || echo "AI-2: files of $pkg set back to AI-2's version: $count"
done
