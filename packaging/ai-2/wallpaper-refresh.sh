#!/bin/sh
# AI-2: keep the AI-2 wallpaper where xfdesktop looks for its default.
#
# An account that never chose a wallpaper has none in its settings, and
# xfdesktop then shows the file built into it,
# /usr/share/backgrounds/xfce/xfce-x.svg. The AI-2 image puts its own wallpaper
# there. The file belongs to the xfdesktop package, so an xfdesktop upgrade
# brings the Xfce mouse back (4.20.2 to 4.20.3, 2026-12-22); that is why this
# runs from a pacman hook after every xfdesktop install or upgrade, and after
# an ai-2 one, which repairs a computer where it already happened. The desktop
# shows it from the next login. A wallpaper somebody chose is not touched: it
# is another file, named in that account's own settings.
#
# Only on an installed AI-2: /usr/share/backgrounds/ai2 comes from the image,
# so another system that installs the ai-2 package keeps its own default.
# To keep Xfce's own picture, mask the hook:
#   sudo ln -s /dev/null /etc/pacman.d/hooks/zz-ai2-wallpaper.hook
# and reinstall xfdesktop.
set -e

src=/usr/share/ai2/xfce-x.svg
dest=/usr/share/backgrounds/xfce/xfce-x.svg

[ -d /usr/share/backgrounds/ai2 ] || exit 0
[ -f "$src" ] && [ -f "$dest" ] || exit 0
install -m644 "$src" "$dest"
