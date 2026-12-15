#!/bin/sh
# AI-2: start the sound server for this login.
#
# PipeWire needs three programs running in the user's session: pipewire,
# a session manager (wireplumber) and pipewire-pulse, the part every desktop
# program talks to (the panel's volume control, Sound settings, Firefox).
# Other systems start them as user services. Artix has user services for
# dinit and openrc only, and none for runit, so on AI-2 nothing started them:
# the image carried a volume control with no sound server behind
# it (found in a video review of 2026-10-14, whose author installed
# pulseaudio to get sound).
#
# Started by /etc/xdg/autostart/ai2-sound.desktop. It stays for the life of
# the session and stops the three at logout, so the next person to log in
# gets the sound card. A computer where somebody installed PulseAudio has no
# pipewire-pulse (the two packages conflict) and PulseAudio starts itself
# there: this script then does nothing.
command -v pipewire >/dev/null 2>&1 || exit 0
command -v pipewire-pulse >/dev/null 2>&1 || exit 0
command -v wireplumber >/dev/null 2>&1 || exit 0
rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
[ -d "$rt" ] || exit 0
XDG_RUNTIME_DIR="$rt"; export XDG_RUNTIME_DIR
me=$(id -u)
# a second login of the same account, or a server somebody started by hand
pgrep -u "$me" -x pipewire >/dev/null 2>&1 && exit 0
pgrep -u "$me" -x pulseaudio >/dev/null 2>&1 && exit 0

session=$PPID
pids=
stop() {
    # shellcheck disable=SC2086
    [ -n "$pids" ] && kill $pids 2>/dev/null
    exit 0
}
trap stop INT TERM HUP

pipewire >/dev/null 2>&1 &
pids="$!"
# the other two connect to pipewire's socket; give it up to 5 seconds
n=0
while [ ! -S "$rt/pipewire-0" ] && [ "$n" -lt 50 ]; do
    sleep 0.1
    n=$((n + 1))
done
wireplumber >/dev/null 2>&1 &
pids="$pids $!"
pipewire-pulse >/dev/null 2>&1 &
pids="$pids $!"

# until the session that started this is gone. /proc, not kill -0: started
# by something that did not stay its parent, the parent is init, which an
# ordinary account may not signal, and the sound would stop at once. With
# init as the parent it stays until the computer is switched off, and the
# check at the top keeps a later login from starting a second one.
while [ -d "/proc/$session" ]; do
    # in the background and waited for, so a signal is acted on at once
    sleep 5 &
    wait $!
done
stop
