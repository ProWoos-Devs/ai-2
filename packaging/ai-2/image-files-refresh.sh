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
# package installed, by the checksum pacman keeps. One that was changed and is
# still there when this runs is left alone, and so is a symbolic link. (An
# upgrade of the owning package has by then replaced an edited file with its
# own; pacman does that on any system.) A file the package does not have (the
# fonts and the logo of the boot menu) is added when it is missing. A file that
# cannot be checked is not touched, and the hook then ends in an error.
#
# GRUB loads only the fonts that were in the theme when grub.cfg was made. An
# installation from before 2026-08-26 names others, so there the boot menu
# keeps its package's look, and the person is told how to get AI-2's.
#
# Only on an installed AI-2: /usr/share/backgrounds/ai2 comes from the image,
# so another system that installs the ai-2 package keeps its own files.
# To keep the packages' own versions, mask the hook and reinstall the package:
#   sudo mkdir -p /etc/pacman.d/hooks
#   sudo ln -s /dev/null /etc/pacman.d/hooks/zz-ai2-image-files.hook
set -e

IMAGE=/usr/share/ai2/image
GRUB_CFG=/boot/grub/grub.cfg
failed=0

[ -d /usr/share/backgrounds/ai2 ] || exit 0

problem() {
    echo "AI-2: $1" >&2
    failed=1
}

# the checksum of a file, or a failure; never an empty answer
digest() {
    sum=$(sha256sum < "$1") || return 1
    sum=${sum%% *}
    [ ${#sum} -eq 64 ] && echo "$sum"
}

# grub.cfg shows this theme and does not load every font it needs
fonts_not_loaded() {
    [ -f "$GRUB_CFG" ] && grep -q "themes/artix/theme.txt" "$GRUB_CFG" || return 1
    for font in "$IMAGE"/artix-grub-theme/usr/share/grub/themes/artix/*.pf2; do
        grep -qF "/${font##*/}" "$GRUB_CFG" || return 0
    done
    return 1
}

# Written beside the file first, so a full disk leaves no half file behind.
put() {
    if install -Dm644 "$1" "$2.ai2tmp" && mv -f "$2.ai2tmp" "$2"; then
        count=$((count + 1))
    else
        rm -f "$2.ai2tmp"
        problem "$2 could not be written"
    fi
}

for dir in "$IMAGE"/*/; do
    [ -d "$dir" ] || continue
    pkg=$(basename "$dir")
    # "name version", or nothing when the package is not installed
    installed=$(/usr/bin/pacman -Q "$pkg" 2>/dev/null) || continue
    mtree=/var/lib/pacman/local/${installed% *}-${installed#* }/mtree
    if ! sums=$(zcat "$mtree") || ! files=$(find "$dir" -type f); then
        problem "the files of $pkg could not be checked, so they are left as they are"
        continue
    fi
    hold=no
    if [ "$pkg" = artix-grub-theme ] && fonts_not_loaded; then hold=yes; fi
    count=0
    held=0
    while read -r src; do
        dest=/${src#"$dir"}
        [ ! -L "$dest" ] || continue
        # "-" when the package does not have the file, else its checksum
        stock=$(printf '%s\n' "$sums" | awk -v f=".$dest" '
            $1 == f { found = 1; for (i = 2; i <= NF; i++) if (sub(/^sha256digest=/, "", $i)) print $i }
            END { if (!found) print "-" }')
        if [ "$stock" = "-" ]; then
            [ ! -e "$dest" ] || continue
            case "$hold$dest" in yes*.pf2 | no*) put "$src" "$dest" ;; esac
        elif [ -f "$dest" ]; then
            if ! have=$(digest "$dest"); then
                problem "$dest could not be read, so it is left as it is"
            elif [ "$have" = "$stock" ]; then
                if [ $hold = yes ]; then held=1; else put "$src" "$dest"; fi
            fi
        fi
    done <<EOF
$files
EOF
    if [ $held = 1 ]; then
        echo "AI-2: the boot menu shows the look of the $pkg package. To get AI-2's back, run:"
        echo "  sudo grub-mkconfig -o $GRUB_CFG"
        echo "  sudo /usr/lib/ai2/image-files-refresh.sh"
    elif [ $count -gt 0 ]; then
        echo "AI-2: files of $pkg set back to AI-2's version: $count"
    fi
done
exit $failed
