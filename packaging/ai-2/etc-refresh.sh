#!/bin/sh
# AI-2: bring /etc/motd and the greeter configuration up to date after an
# upgrade, without ever overwriting what somebody changed.
#
# Both files reach an installed machine from the ISO overlay, and both are
# also inside the ai-2 package (/usr/share/ai2/). Nothing copied them, so a
# machine that upgraded for months kept the login message and the greeter of
# the image it was installed from, while everything else moved on.
#
# The rule: replace /etc only when what is there is byte-for-byte a copy AI-2
# itself shipped at some point (etc-known.sha256, every version of those files
# that has been committed). A file that was edited, by the user or by anything
# else, matches nothing in that list; it is left exactly as it is and the new
# version is written beside it as FILE.ai2new, the way pacman does it. Once
# FILE is up to date, a FILE.ai2new that is still a copy of ours is removed.
set -e

KNOWN=/usr/share/ai2/etc-known.sha256
[ -f "$KNOWN" ] || exit 0

known() {
    grep -q "^$(sha256sum < "$1" | cut -d' ' -f1)  $2\$" "$KNOWN"
}

# the version written beside a file that is up to date now says nothing new
tidy() {
    if [ -f "$1.ai2new" ] && known "$1.ai2new" "$2"; then
        rm -f "$1.ai2new"
    fi
}

refresh() {
    src=$1
    dest=$2
    name=$3
    [ -f "$src" ] || return 0
    if [ ! -f "$dest" ]; then
        install -Dm644 "$src" "$dest"
        tidy "$dest" "$name"
        return 0
    fi
    have=$(sha256sum < "$dest" | cut -d' ' -f1)
    want=$(sha256sum < "$src" | cut -d' ' -f1)
    if [ "$have" = "$want" ]; then
        tidy "$dest" "$name"
        return 0
    fi
    if known "$dest" "$name"; then
        install -Dm644 "$src" "$dest"
        tidy "$dest" "$name"
        echo "AI-2: $dest brought up to date."
    else
        install -Dm644 "$src" "$dest.ai2new"
        echo "AI-2: $dest was changed on this computer, so it is kept; the new version is $dest.ai2new"
    fi
}

refresh /usr/share/ai2/motd /etc/motd motd
refresh /usr/share/ai2/lightdm-gtk-greeter.conf \
        /etc/lightdm/lightdm-gtk-greeter.conf lightdm-gtk-greeter.conf
