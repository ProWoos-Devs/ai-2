#!/bin/sh
# Run by NetworkManager for every network that comes up or goes down, as
# root: INTERFACE ACTION. It acts on one only, the Wi-Fi network that the
# Knowledge Packs window makes to share its pages (ai2/ownwifi.py).
#
# NetworkManager passes everything from such a network on to the other
# networks of the computer, and that cannot be switched off in its settings.
# The people who join are there to read Knowledge Packs, so this keeps them
# to that: an address of their own (DHCP) and the pages on port 7080. They get
# no internet through this computer, not even the names of sites (DNS), do not
# reach the network it is connected to, and do not reach its other services.
#
# NetworkManager waits for "pre-up" before it calls the network ready, and
# the window shares nothing until it has read the note written here.

iface=$1
action=$2
case $iface in *[!A-Za-z0-9_.-]*|'') exit 0 ;; esac
run=${AI2_RUN:-/run/ai2}
# Of this card only, so that one network never touches the rules of another.
note=$run/own-wifi-$iface
table=ai2_own_wifi_$iface

ours() { [ "$CONNECTION_ID" = "AI-2 Knowledge Packs" ]; }

open_again() {
    nft delete table inet $table 2>/dev/null
    rm -f "${run:?}/own-wifi-$iface"
}

case $action in
pre-up)
    if ours; then
        rm -f "${run:?}/own-wifi-$iface"
        nft -f - <<EOF || exit 1
table inet $table
delete table inet $table
table inet $table {
    chain input {
        type filter hook input priority -5; policy accept;
        iifname != "$iface" accept
        ct state established,related accept
        udp dport 67 accept
        tcp dport 7080 accept
        meta l4proto icmp accept
        meta l4proto tcp reject with tcp reset
        reject with icmpx type port-unreachable
    }
    chain forward {
        type filter hook forward priority -5; policy accept;
        iifname "$iface" reject with icmpx type admin-prohibited
        oifname "$iface" drop
    }
}
EOF
        mkdir -p "$run" && echo "$iface $CONNECTION_UUID" > "$note.new" && chmod 644 "$note.new" &&
            mv "$note.new" "$note"
        exit
    fi
    ;;
up) ours && exit 0 ;;
down)
    # A "down" can arrive late, when the next one is already up.
    [ "$(cat "$note" 2>/dev/null)" = "$iface $CONNECTION_UUID" ] && open_again
    exit 0
    ;;
*) exit 0 ;;
esac

# Another network is up on the card that had ours, and no "down" was seen.
[ -e "$note" ] && open_again
exit 0
