"""The top bar's clock, battery and network, read from the system's own files.

Nothing polls. It reads again when the minute turns, and when the kernel says
that a link, an address or the battery changed.
"""

import glob
import json
import os
import socket
import time
from functools import lru_cache

from gi.repository import GLib
from PIL import Image, ImageDraw

ROOT = ""  # a test points this at files of its own
CONFIG = "~/.config/cardputerzero/config.json"
LINK_AND_ADDRESS = 0x1 | 0x10  # RTMGRP_LINK, RTMGRP_IPV4_IFADDR
NETLINK_KOBJECT_UEVENT = 15
SCALE = 4


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ""


def wifi_bars(text):
    """0 to 4, from /proc/net/wireless: link quality out of 70."""
    for line in text.splitlines()[2:]:
        try:
            quality = float(line.split()[2].rstrip("."))
        except (IndexError, ValueError):
            continue
        return sum(quality > step for step in (0, 20, 40, 55))
    return 2  # connected, strength unknown


class Status:
    def __init__(self, changed):
        self.changed = changed
        self.now = None     # what the bar shows, to redraw only for news
        self._timer = 0
        self._watches = []  # (socket, GLib source)

    def start(self):
        self.stop()
        for proto, groups in ((socket.NETLINK_ROUTE, LINK_AND_ADDRESS),
                              (NETLINK_KOBJECT_UEVENT, 1)):
            try:
                s = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, proto)
            except OSError:
                continue
            try:
                s.setblocking(False)
                s.bind((0, groups))
            except OSError:
                s.close()
                continue
            source = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, s.fileno(),
                                           GLib.IOCondition.IN, self._event, s)
            self._watches.append((s, source))
        self._minute()

    def stop(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        for s, source in self._watches:
            GLib.source_remove(source)
            s.close()
        self._watches = []

    def _event(self, fd, condition, s):
        """Any message means: look again. They are drained, not parsed."""
        try:
            while s.recv(8192):
                pass
        except OSError:
            pass
        self.look()
        return True

    def _minute(self):
        self.look()
        left = 60 - time.time() % 60
        self._timer = GLib.timeout_add(int(left * 1000) + 30, self._minute)
        return False

    def look(self):
        now = (self._clock(), self._battery(), self._network())
        if now != self.now:
            self.now = now
            self.changed()

    def _clock(self):
        try:
            config = json.loads(read(ROOT + os.path.expanduser(CONFIG)) or "{}")
            twelve = config.get("gh0st.clock") == "12h"
        except (ValueError, AttributeError):
            twelve = False
        t = time.localtime()
        return "%d:%02d" % (t.tm_hour % 12 or 12, t.tm_min) if twelve \
            else "%02d:%02d" % (t.tm_hour, t.tm_min)

    def _battery(self):
        """(percent, charging), or None without a battery."""
        for d in sorted(glob.glob(ROOT + "/sys/class/power_supply/*")):
            # A Bluetooth or USB gadget's own battery says "Device".
            if read(d + "/type") != "Battery" or read(d + "/scope") == "Device":
                continue
            level = read(d + "/capacity")
            if level.isdigit():
                return min(100, int(level)), read(d + "/status") == "Charging"
        return None

    def _network(self):
        """"cable", 0 to 4 Wi-Fi bars, or None when offline."""
        wifi = False
        for d in glob.glob(ROOT + "/sys/class/net/*"):
            if read(d + "/operstate") != "up" or not os.path.exists(d + "/device"):
                continue
            if not os.path.exists(d + "/wireless"):
                return "cable"
            wifi = True
        return wifi_bars(read(ROOT + "/proc/net/wireless")) if wifi else None


# The icons: drawn large, then scaled down for smooth edges. Each is kept.

def _canvas(w, h):
    img = Image.new("RGBA", (w * SCALE, h * SCALE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def line(points, fill, width=1.4):
        d.line([(x * SCALE, y * SCALE) for x, y in points], fill=fill,
               width=round(width * SCALE), joint="curve")
    return img, d, line


def _small(img):
    return img.resize((img.width // SCALE, img.height // SCALE), Image.LANCZOS)


@lru_cache(maxsize=32)
def battery_icon(level, charging, on, off, low, critical, bolt):
    img, d, _ = _canvas(20, 12)
    s = SCALE
    d.rounded_rectangle((0, 1 * s, 17 * s, 11 * s - 1), 2 * s, outline=on, width=round(1.2 * s))
    d.rectangle((17.6 * s, 4 * s, 19 * s, 8 * s), fill=on)
    fill = bolt if charging else critical if level <= 5 else low if level <= 20 else on
    end = 2.2 + 12.6 * level / 100
    if level:
        d.rectangle((2.2 * s, 3.2 * s, end * s, 8.8 * s - 1), fill=fill)
    if charging:
        shape = [(9.8, 1.6), (5.2, 6.6), (8.2, 6.6), (7.2, 10.4), (11.8, 5.4), (8.8, 5.4)]
        d.polygon([(x * s, y * s) for x, y in shape], fill=on, outline=off, width=s // 2)
    return _small(img)


@lru_cache(maxsize=16)
def network_icon(state, on, off):
    img, d, line = _canvas(15, 12)
    s = SCALE
    if state == "cable":
        d.rounded_rectangle((2 * s, 1 * s, 13 * s, 9 * s), s, outline=on, width=round(1.3 * s))
        for x in (5, 7.5, 10):
            line([(x, 1.5), (x, 4.5)], on, 1.1)
        line([(5, 10.4), (10, 10.4)], on, 1.6)
        return _small(img)
    # A dot and three arcs, lit from the bottom up as the signal grows.
    cx, cy = 7.5, 10.2
    for i, radius in enumerate((1.3, 4.1, 6.9, 9.7)):
        colour = on if state is not None and i < state else off
        box = [v * s for v in (cx - radius, cy - radius, cx + radius, cy + radius)]
        if i == 0:
            d.ellipse(box, fill=colour)
        else:
            d.arc(box, 225, 315, fill=colour, width=round(1.7 * s))
    if state is None:
        line([(2.5, 1), (12.5, 11)], on, 1.4)
    return _small(img)


@lru_cache(maxsize=8)
def bluetooth_icon(colour):
    img, _, line = _canvas(9, 13)
    line([(1.2, 3.6), (7.2, 9.2), (4.2, 12), (4.2, 1), (7.2, 3.8), (1.2, 9.4)], colour, 1.2)
    return _small(img)
