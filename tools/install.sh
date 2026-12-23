#!/usr/bin/env bash
# Installs or updates BTaudioRec on a CardputerZero, then prints a health
# report. Not part of the package. From another computer:
#
#   ssh -t USER@IP "curl -fsSL https://raw.githubusercontent.com/Tri95182/BTaudioRecZero/main/tools/install.sh | bash"
#
# Options go after "bash -s --":
#   --check   report only, without installing
#   --mic     also set up and test the microphone for calls: sends call audio
#             from the Bluetooth chip to Linux, and measures 3 seconds of the
#             microphone's level. Nothing is recorded to a file.
#
# BRANCH=name before "bash" installs that branch, to test it.
set -uo pipefail

SRC_URL="https://github.com/Tri95182/BTaudioRecZero/archive/refs/heads/${BRANCH:-main}.tar.gz"
APP=/usr/share/APPLaunch/apps/btaudiorec/app.py
tmp=""

section() { printf '\n===== %s =====\n' "$*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }
has() { [[ "$(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null)" == installed ]]; }
apt_get() { sudo env DEBIAN_FRONTEND=noninteractive apt-get "$@" </dev/null; }

install_app() {
    local had_bt=no deb
    section "Installing BTaudioRec"
    command -v dpkg-deb >/dev/null || fail "this isn't a Debian system. Run it on the CardputerZero."
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    chmod 755 "$tmp" # apt reads the package as its own user

    echo "Downloading $SRC_URL"
    curl -fsSL --proto '=https' --retry 3 -o "$tmp/src.tar.gz" "$SRC_URL" ||
        fail "download failed. Is the CardputerZero online?"
    mkdir "$tmp/src"
    tar -xzf "$tmp/src.tar.gz" -C "$tmp/src" --strip-components=1 || fail "the download is damaged"
    (cd "$tmp/src" && sh ./build-deb.sh) || fail "couldn't build the package"
    deb="$(ls "$tmp"/src/btaudiorec_*.deb)" || fail "no package was built"

    has libspa-0.2-bluetooth && had_bt=yes
    # A running copy would keep the old code.
    pkill -TERM -u "$(id -u)" -f "^python3 $APP" 2>/dev/null
    # Its first name. Both would show on the home screen.
    if has bt-receiver; then apt_get remove -y bt-receiver; fi

    # --reinstall: a new build can carry the same version number.
    if ! apt_get install -y --reinstall "$deb"; then
        echo "Trying again with fresh package lists"
        apt_get update || fail "apt-get update failed"
        apt_get install -y --reinstall "$deb" || fail "apt couldn't install it (see above)"
    fi
    if [[ "$had_bt" == no ]]; then
        echo "Bluetooth audio support is new here: restarting the sound session"
        systemctl --user restart wireplumber 2>/dev/null
        sleep 3
    fi
}

# The built-in radio, not a USB one: hci0, usually.
builtin_radio() {
    local d
    for d in /sys/class/bluetooth/hci*; do
        [[ "$d" == *:* || ! -e "$d" ]] && continue
        [[ "$(readlink -f "$d")" == */usb* ]] || { basename "$d"; return; }
    done
}

# Where the Broadcom chip sends call audio: 00 its own pins, 01 Linux.
# The answer's bytes: 01 1D FC, a status, then the five settings.
routing() {
    sudo hcitool -i "$1" cmd 0x3f 0x1d </dev/null 2>/dev/null |
        awk '/^ / && $2 == "1D" && $3 == "FC" && $4 == "00" { print $5; exit }'
}

setup_mic() {
    local radio route
    section "Microphone for calls"
    radio="$(builtin_radio)"
    if [[ -z "$radio" ]]; then
        echo "  no built-in radio found: turn on Bluetooth and run this again"
    elif ! command -v hcitool >/dev/null; then
        echo "  hcitool is missing: can't read the chip's setting"
    else
        route="$(routing "$radio")"
        echo "  call audio goes to: ${route:-no answer} (01 is Linux, 00 is the chip's own pins)"
        if [[ -n "$route" && "$route" != 01 ]]; then
            # The setting Raspberry Pi's own pi-bluetooth package uses.
            sudo hcitool -i "$radio" cmd 0x3f 0x1c 0x01 0x02 0x00 0x01 0x01 </dev/null >/dev/null 2>&1
            echo "  changed to: $(routing "$radio") (until Bluetooth or the device restarts)"
        fi
    fi

    if ! timeout 5 pactl info >/dev/null 2>&1; then
        echo "  the sound server doesn't answer"
        return
    fi
    echo "  microphone: $(pactl get-default-source)"
    echo "  >>> Talk for 3 seconds..."
    timeout 3 parecord --raw --format=s16le --channels=1 --rate=16000 </dev/null 2>/dev/null |
        python3 -c '
import array, sys
a = array.array("h", sys.stdin.buffer.read(200000)[:96000])
peak = max(map(abs, a), default=0) * 100 // 32768
print("  heard nothing: no sound arrived" if not a else
      "  loudest level: %d%%%s" % (peak, "" if peak > 2 else " (very quiet: is the mic muted?)"))'
}

report() {
    local show
    section "System"
    (. /etc/os-release && echo "$PRETTY_NAME")
    uname -srm
    free -m | sed -n '1,2p'
    dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\n' \
        btaudiorec bluez libspa-0.2-bluetooth wireplumber pipewire-pulse 2>/dev/null

    section "Bluetooth"
    # Chosen lines only: the rest holds the device's address.
    show="$(timeout 5 bluetoothctl show </dev/null 2>/dev/null)"
    if [[ -z "$show" ]]; then
        echo "  no radio found: turn on Bluetooth in Settings"
    else
        grep -E '^[[:space:]]*(Alias|Powered|PowerState|Discoverable):' <<<"$show"
        if grep -qi '0000110b-' <<<"$show"; then
            echo "  can receive audio: yes"
        else
            echo "  can receive audio: NO. Restart the device, then see the README"
        fi
        if grep -qi '0000111e-' <<<"$show"; then
            echo "  can take calls: yes"
        else
            echo "  can take calls: NO. The sound server doesn't offer it"
        fi
    fi

    section "Sound outputs"
    if timeout 5 pactl info >/dev/null 2>&1; then
        echo "  in use: $(pactl get-default-sink)"
        pactl list short sinks | awk '{print "  " $2 "  " $NF}'
    else
        echo "  the sound server doesn't answer"
    fi

    section "App log (last 10 minutes)"
    { journalctl --user -u APPLaunch -u gh0st --since -10min --no-pager 2>/dev/null; } |
        grep -iE 'btaudiorec|Traceback|Error' | tail -n 30

    section "Done"
    if has btaudiorec; then
        echo "Open BTaudioRec from the home screen. If it isn't there, restart the device."
    else
        echo "BTaudioRec isn't installed."
    fi
}

# In a function, so bash has read the whole script before anything runs.
main() {
    case "${1:-}" in
        "" | --mic | --check) ;;
        *) fail "unknown option: $1" ;;
    esac
    [[ "${1:-}" == --check ]] || install_app
    [[ "${1:-}" == --mic ]] && setup_mic
    report
}
main "$@"
