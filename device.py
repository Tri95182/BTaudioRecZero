"""The panel, the keyboard and the Gh0st shell link, by the launcher's contract."""

import fcntl
import mmap
import os
import socket
import struct

from PIL import Image, ImageChops

FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602
EVENT = struct.Struct("llHHi")  # struct input_event
FIX = struct.Struct("16sL4I3HI")  # struct fb_fix_screeninfo, up to line_length
EV_KEY = 1

KEYBOARDS = (
    "/dev/input/cardputer-zero-internal",
    "/dev/input/by-path/platform-3f804000.i2c-event",
)


class Screen:
    """The panel. Its path comes from the launcher, its size from the driver."""

    def __init__(self, path=None, size=None):
        path = (path or os.environ.get("LV_LINUX_FBDEV_DEVICE")
                or os.environ.get("APPLAUNCH_LINUX_FBDEV_DEVICE") or "/dev/fb_lcd")
        if size:  # a plain file on a PC: no driver to ask
            self.width, self.height = size
            self.stride = self.width * 2
            self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
            os.ftruncate(self.fd, self.stride * self.height)
        else:
            self.fd = os.open(path, os.O_RDWR)
            var = bytearray(160)
            fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, var)
            self.width, self.height = struct.unpack_from("2I", var, 0)
            bpp = struct.unpack_from("I", var, 24)[0]
            if bpp != 16:
                raise OSError("expected a 16-bit framebuffer, got %d" % bpp)
            fix = bytearray(FIX.size)
            fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, fix)
            self.stride = FIX.unpack(fix)[-1]
        self.map = mmap.mmap(self.fd, self.stride * self.height)
        self.last = None  # the frame on the panel, to send only changed rows

    def show(self, img, whole=False):
        r, g, b = img.split()
        high = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
        low = ImageChops.add(g.point(lambda v: (v << 3) & 0xE0), b.point(lambda v: v >> 3))
        data = Image.merge("LA", (low, high)).tobytes()
        row = self.width * 2
        for y in range(self.height):
            new = data[y * row:(y + 1) * row]
            if whole or self.last is None or new != self.last[y * row:(y + 1) * row]:
                self.map[y * self.stride:y * self.stride + row] = new
        self.last = data

    def close(self):
        self.map.close()
        os.close(self.fd)


class Keyboard:
    """The launcher's keyboard node. Never grabbed."""

    def __init__(self):
        self.fd = None

    def open(self):
        self.close()
        paths = [os.environ.get("LV_LINUX_KEYBOARD_DEVICE"),
                 os.environ.get("APPLAUNCH_LINUX_KEYBOARD_DEVICE"), *KEYBOARDS]
        for path in filter(None, paths):
            try:
                self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                return
            except OSError:
                continue
        raise OSError("no keyboard")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def read(self):
        """Presses (1) and repeats (2) as (code, value)."""
        try:
            data = os.read(self.fd, EVENT.size * 64)
        except BlockingIOError:
            return []
        keys = []
        for i in range(0, len(data) - EVENT.size + 1, EVENT.size):
            _, _, kind, code, value = EVENT.unpack_from(data, i)
            if kind == EV_KEY and value in (1, 2):
                keys.append((code, value))
        return keys


class Link:
    """The Gh0st shell link. Absent on stock firmware: every call is a no-op."""

    def __init__(self):
        fd = os.environ.pop("GH0ST_SHELL_FD", None)
        self.sock = None
        if fd and fd.isdigit():
            try:
                self.sock = socket.socket(fileno=int(fd))
                self.sock.set_inheritable(False)
                self.sock.setblocking(False)
                self.send("hello", "5")
            except OSError:
                self.sock = None

    def send(self, *fields):
        if self.sock:
            try:
                self.sock.send("\t".join(fields).encode(), socket.MSG_NOSIGNAL)
            except OSError:
                pass

    def read(self):
        messages = []
        while self.sock:
            try:
                packet = self.sock.recv(8192)
            except BlockingIOError:
                break
            except OSError:
                packet = b""
            if not packet:
                self.sock = None
                break
            messages.append(packet.decode(errors="replace").split("\t"))
        return messages
