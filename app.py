#!/usr/bin/env python3
"""BTaudioRec: makes the CardputerZero a Bluetooth speaker.

The sound server receives and plays the stream, and sends the microphone to the
phone during a call. This app makes the device visible, answers pairing, picks
the output, and shows and controls playback and calls.

On a PC, one frame into a file:
    python3 app.py --fb /tmp/frame.raw --size 320x170 --once
"""

import argparse
import os
import signal
import sys

from gi.repository import GLib
from PIL import Image, ImageDraw, ImageFont

import audio as au
from audio import Audio
from bluetooth_link import Bluetooth
from calls import Calls
from device import Keyboard, Link, Screen
from status import Status, battery_icon, bluetooth_icon, network_icon

# linux/input-event-codes.h
ESC, ENTER, SPACE = 1, 28, 57
KEY4, KEY5, KEY6, KEY7, KEY8 = 5, 6, 7, 8, 9
Q, R, D, H, M, HELP = 16, 19, 32, 35, 50, 138
UP, DOWN = (103, 33), (108, 45)      # Fn+F and F, Fn+X and X
LEFT, RIGHT = (105, 44), (106, 46)   # Fn+Z and Z, Fn+C and C
CHIP_X = (49, 105, 161, 217, 273)    # the centres of keys 4 to 8

BG, BAR, CARD = (11, 13, 18), (22, 26, 36), (28, 34, 48)
TEXT, DIM, FAINT = (240, 243, 248), (152, 162, 180), (92, 101, 118)
ACCENT, OK, WARN = (86, 156, 255), (74, 210, 149), (255, 184, 77)
CRITICAL = (255, 92, 92)

LABELS = {au.SPEAKER: "Speaker / 3.5mm", au.HDMI: "HDMI", au.USB: "USB audio"}
MISSING = {au.SPEAKER: "not found", au.HDMI: "no display", au.USB: "not plugged in"}
HELP_LINES = (
    ("4", "Visible, to pair a phone"), ("5 6 7", "Previous, play, next"),
    ("8", "Choose the output"), ("F  X", "Volume up, down"),
    ("R  D", "Reconnect, disconnect"), ("M", "Mute the mic while it is live"),
    ("Q", "Quit, and disconnect"),
)


CALL_WORDS = {"incoming": "Incoming call", "waiting": "Second call", "active": "On a call",
              "dialing": "Calling…", "alerting": "Ringing…", "held": "On hold"}


def version():
    """From the package's control file: build-deb.sh copies the number to VERSION."""
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("VERSION", "DEBIAN/control"):
        try:
            with open(os.path.join(here, name)) as f:
                for line in f:
                    if line.startswith("Version: "):
                        return line.split()[1]
        except OSError:
            continue
    return ""


def load_font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/" + name, size)
    except OSError:
        return ImageFont.load_default(size)


class App:
    def __init__(self, screen, keyboard, link, loop):
        self.screen, self.keyboard, self.link, self.loop = screen, keyboard, link, loop
        self.tiny, self.small, self.font = load_font(10), load_font(11), load_font(13)
        self.bold, self.big, self.huge = load_font(13, True), load_font(18, True), load_font(30, True)
        self.version = version()
        self.page = "main"
        self.row = 0
        self.message = ""
        self.paused = False
        self.awake = False
        self._message_timer = self._draw_source = self._key_source = 0
        self.audio = Audio(self.changed)
        self.bt = Bluetooth(self.changed, self.say)
        self.calls = Calls(self.changed, self.say)
        self.status = Status(self.changed)

    # Events

    def start(self):
        self.open_keys()
        if self.link.sock:
            GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self.link.sock.fileno(),
                                  GLib.IOCondition.IN | GLib.IOCondition.HUP, self.on_link)
        self.status.start()
        self.audio.start()
        self.bt.start()
        self.calls.start()
        self.changed()

    def open_keys(self):
        self.keyboard.open()
        self._key_source = GLib.unix_fd_add_full(
            GLib.PRIORITY_DEFAULT, self.keyboard.fd,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR, self.on_keys)

    def close_keys(self):
        if self._key_source:
            GLib.source_remove(self._key_source)
            self._key_source = 0
        self.keyboard.close()

    def on_keys(self, fd, condition):
        if not condition & GLib.IOCondition.IN:
            self._key_source = 0  # the keyboard is gone: stop watching it
            return False
        try:
            keys = self.keyboard.read()
        except OSError:
            self._key_source = 0
            return False
        for code, value in keys:
            self.key(code, value == 2)
        return True

    def on_link(self, fd, condition):
        for fields in self.link.read():
            if fields[0] == "pause":
                # The sound server plays on: only this screen and its helper stop.
                self.paused = True
                self.close_keys()
                self.status.stop()
                self.audio.stop()
                self.link.send("paused")
            elif fields[0] == "resume" and self.paused:
                self.paused = False
                try:
                    self.open_keys()
                except OSError:
                    self.quit()
                    return False
                self.status.start()
                self.audio.start()
                self.bt.reload()
                self.calls.reload()
                self.draw(whole=True)
        return self.link.sock is not None

    def quit(self, *_):
        self.loop.quit()
        return False

    def stop(self):
        self.status.stop()
        self.audio.stop()
        self.bt.stop()
        self.close_keys()

    def say(self, text):
        self.message = text
        if self._message_timer:
            GLib.source_remove(self._message_timer)
        self._message_timer = GLib.timeout_add_seconds(4, self._unsay)
        self.changed()

    def _unsay(self):
        self._message_timer = 0
        self.message = ""
        self.changed()
        return False

    def changed(self):
        """Something moved: draw once, after everything that came with it."""
        if not self._draw_source and not self.paused:
            self._draw_source = GLib.idle_add(self._draw_soon)

    def _draw_soon(self):
        self._draw_source = 0
        if not self.paused:
            # The screen stays on only to pair, in a call, or while the phone hears.
            awake = bool(self.bt.question or self.bt.visible() or self.calls.current()
                         or self.audio.uplink is not None)
            if awake != self.awake:
                self.awake = awake
                self.link.send("awake", "1" if awake else "0")
            self.draw()
        return False

    # Keys

    def key(self, code, repeat):
        if self.bt.question:
            if not repeat and code in (ENTER, KEY8):
                self.bt.answer(True)
            elif not repeat and code in (ESC, KEY4):
                self.bt.answer(False)
            return
        call = self.calls.current()
        if call and self.call_key(code, repeat, call[1]):
            self.changed()
            return
        if code in UP and self.page != "output":
            self.audio.step_volume(5)
        elif code in DOWN and self.page != "output":
            self.audio.step_volume(-5)
        elif repeat:
            return
        elif code == Q:
            self.quit()
        elif self.page == "output":
            self.output_key(code)
        elif self.page == "help":
            self.page = "main"
        elif code in (H, HELP):
            self.page = "help"
        elif code == ESC:
            if self.link.sock:
                self.link.send("close-hint")
            else:
                self.quit()
        elif code == KEY4:
            self.pair()
        elif code == KEY5 or code in LEFT:
            self.bt.control("Previous")
        elif code in (KEY6, SPACE):
            device = self.bt.source()
            self.bt.control("Pause" if device and self.bt.playing(device) else "Play")
        elif code == KEY7 or code in RIGHT:
            self.bt.control("Next")
        elif code in (KEY8, ENTER):
            self.page = "output"
            current = self.audio.current()
            self.row = au.KINDS.index(current) if current else 0
        elif code == M:
            self.mute()
        elif code == R:
            self.bt.connect()
        elif code == D:
            self.bt.disconnect()
        self.changed()

    def ringing(self, call):
        return bool(call) and call[1] in ("incoming", "waiting")

    def call_key(self, code, repeat, state):
        """The keys a call changes. True when it took this one."""
        if state in ("incoming", "waiting"):
            if not repeat and code in (KEY8, ENTER):
                self.calls.answer()
            elif not repeat and code == KEY4:
                self.calls.hang_up()
            else:
                return code in (KEY4, KEY8, ENTER)
            return True
        if self.page != "main":
            return False
        if code in LEFT or code in RIGHT:
            self.audio.step_mic(5 if code in RIGHT else -5)
        elif code not in (KEY4, KEY5, KEY6, KEY7, SPACE):
            return False
        elif repeat:
            pass
        elif code == KEY4:
            self.calls.hang_up()
        elif code in (KEY6, SPACE):
            self.mute()
        return True

    def mute(self):
        if self.audio.toggle_mic():
            return
        if not self.bt.source():
            self.say("Nothing is connected")
        elif self.calls.linked() is False:
            self.say("Connected without the mic. Pair again")
        else:
            self.say("Nothing is using the mic yet")

    def output_key(self, code):
        if code in UP:
            self.row = (self.row - 1) % len(au.KINDS)
        elif code in DOWN:
            self.row = (self.row + 1) % len(au.KINDS)
        elif code in (ENTER, KEY8):
            kind = au.KINDS[self.row]
            if self.audio.pick(kind):
                self.page = "main"
            else:
                self.say("%s: %s" % (LABELS[kind], MISSING[kind]))
        elif code in (ESC, KEY4):
            self.page = "main"

    def pair(self):
        if not self.bt.adapter():
            return
        if not self.bt.powered():
            self.bt.power_on()
        else:
            self.bt.set_visible(not self.bt.visible())

    # Drawing

    def fit(self, text, font, width):
        if font.getlength(text) <= width:
            return text
        while text and font.getlength(text + "…") > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def centre(self, y, text, font, fill=TEXT):
        text = self.fit(text, font, self.w - 20)
        self.d.text((self.w / 2, y), text, font=font, fill=fill, anchor="ma")

    def chips(self, *labels):
        """Labels over keys 4 to 8. None leaves a key blank."""
        top = self.h - 22
        for x, label in zip(CHIP_X, labels):
            if label:
                x = x * self.w / 320
                self.d.rounded_rectangle((x - 26, top, x + 26, self.h - 4), 5, fill=CARD)
                self.d.text((x, top + 9), label, font=self.small, fill=TEXT, anchor="mm")

    def draw(self, whole=False):
        self.w, self.h = self.screen.width, self.screen.height
        img = Image.new("RGB", (self.w, self.h), BG)
        self.d = ImageDraw.Draw(img)
        self.d.rectangle((0, 0, self.w, 18), fill=BAR)
        self.d.text((8, 9), "BTaudioRec", font=self.bold, fill=TEXT, anchor="lm")
        self.d.text((self.version_x(), 9), self.version, font=self.tiny, fill=DIM, anchor="lm")
        self.draw_status(img)
        call = self.calls.current()
        if self.bt.question:
            self.draw_question()
        elif self.ringing(call):
            self.draw_call(call)
        elif self.page == "help":
            self.draw_help()
        elif self.page == "output":
            self.draw_output()
        elif call:
            self.draw_call(call)
        else:
            self.draw_main()
        if self.message:
            text = self.fit(self.message, self.font, self.w - 40)
            # Over the whole output row, so nothing shows half covered.
            self.d.rectangle((0, 104, self.w, 143), fill=BG)
            self.d.rounded_rectangle((12, 106, self.w - 13, 130), 8, fill=ACCENT)
            self.d.text((self.w / 2, 118), text, font=self.font, fill=BG, anchor="mm")
        self.screen.show(img, whole)

    def version_x(self):
        return 8 + self.bold.getlength("BTaudioRec") + 5

    def tag(self, text, fill):
        """The page's own word, after the version. About 50 pixels are free."""
        x = self.version_x() + self.tiny.getlength(self.version) + 7
        self.d.text((x, 9), text, font=self.small, fill=fill, anchor="lm")

    def draw_status(self, img):
        """The device, from the right: clock, battery, network, Bluetooth."""
        clock, battery, network = self.status.now or ("", None, None)
        x = self.w - 7
        if clock:
            self.d.text((x, 9), clock, font=self.small, fill=TEXT, anchor="rm")
            x -= self.small.getlength(clock) + 8
        if battery:
            level, charging = battery
            self.d.text((x, 9), "%d%%" % level, font=self.small, anchor="rm",
                        fill=CRITICAL if level <= 5 and not charging else TEXT)
            x -= self.small.getlength("%d%%" % level) + 3
            x = self.icon(img, battery_icon(level, charging, TEXT, BAR, WARN, CRITICAL, OK), x)
        x = self.icon(img, network_icon(network, TEXT, FAINT), x)
        on = self.bt.powered()
        self.icon(img, bluetooth_icon(ACCENT if on and self.bt.source() else
                                      TEXT if on else FAINT), x)

    def icon(self, img, icon, right):
        """Draws an icon that ends at `right`. Gives where the next one ends."""
        left = int(right) - icon.width
        img.paste(icon, (left, 9 - icon.height // 2), icon)
        return left - 7

    def problem(self):
        """What stops this from working, and what to do about it."""
        bt = self.bt
        if bt.bus is None:
            return "No access to Bluetooth", "Allow Network in Settings > Apps"
        if not bt.owner or not bt.adapter():
            return "No Bluetooth radio", "Turn on Bluetooth in Settings"
        if not bt.powered():
            return "Bluetooth is off", "Press 4 to turn it on"
        if not self.audio.server:
            return "No sound server", "Restart the device"
        if not bt.can_receive():
            return "Bluetooth audio isn't ready", "See README: seat monitoring"
        return None

    def draw_main(self):
        bt = self.bt
        problem = self.problem()
        device = None if problem else bt.source()
        tag, colour = "", DIM
        if problem:
            self.centre(50, problem[0], self.big, WARN)
            self.centre(78, problem[1], self.font, DIM)
        elif device:
            playing = bt.playing(device)
            title, artist = bt.track(device)
            self.centre(28, bt.name(device), self.font, ACCENT)
            self.centre(50, title or ("Playing" if playing else "Connected"), self.big)
            self.centre(78, artist or ("" if playing else "Press play on your phone"),
                        self.font, DIM)
            tag, colour = bt.codec(device), OK if playing else DIM
        elif bt.visible():
            self.centre(28, "On your phone, pair with", self.font, DIM)
            self.centre(50, bt.our_name(), self.big, ACCENT)
            self.centre(78, "Visible for 3 minutes", self.font, DIM)
            tag, colour = "Visible", ACCENT
        else:
            self.centre(50, "No phone connected", self.big)
            known = bt.known()
            self.centre(78, "R: reconnect %s" % bt.name(known) if known
                        else "Press 4 to pair one", self.font, DIM)
        if self.audio.uplink is not None:  # an app on the phone has opened the microphone
            tag, colour = ("Mic off", WARN) if self.audio.mic_muted else ("Mic live", CRITICAL)
        if tag:
            self.tag(tag, colour)
        if self.audio.server:
            self.draw_level()
        off = not problem and not bt.visible()
        self.chips("On" if problem and problem[0] == "Bluetooth is off"
                   else None if problem else "Pair" if off else "Hide",
                   "Prev" if device else None,
                   ("Pause" if bt.playing(device) else "Play") if device else None,
                   "Next" if device else None,
                   "Output" if self.audio.server else None)

    def output_name(self):
        kind = self.audio.current()
        if kind == au.SPEAKER and self.audio.jack() is not None:
            return "3.5mm jack" if self.audio.jack() else "Speaker"
        return LABELS.get(kind, "Other output")

    def draw_level(self):
        y, left, right = 118, 168, self.w - 48
        self.d.text((14, y), self.fit(self.output_name(), self.bold, left - 22),
                    font=self.bold, fill=TEXT, anchor="lm")
        self.d.rounded_rectangle((left, y - 3, right, y + 3), 3, fill=CARD)
        level = 0 if self.audio.muted else self.audio.volume
        if level:
            end = left + max(6, (right - left) * min(level, 100) / 100)
            self.d.rounded_rectangle((left, y - 3, end, y + 3), 3, fill=ACCENT)
        self.d.text((self.w - 12, y), "Mute" if self.audio.muted else "%d%%" % level,
                    font=self.small, fill=DIM, anchor="rm")

    def draw_call(self, call):
        path, state = call
        ringing = self.ringing(call)
        self.tag("Call", OK)
        self.centre(28, CALL_WORDS[state], self.font, ACCENT)
        self.centre(50, self.calls.who(path), self.big)
        if self.audio.uplink is None:
            self.centre(78, "" if ringing else "Sound is on the phone", self.font, DIM)
        elif not self.audio.mic:
            self.centre(78, "No microphone found", self.font, WARN)
        elif self.audio.mic_muted:
            self.centre(78, "Mic muted", self.bold, WARN)
        else:
            self.centre(78, "Mic live, %d%%   Z  C" % self.audio.mic_level, self.bold, CRITICAL)
        if self.audio.server:
            self.draw_level()
        if ringing:
            self.chips("Reject", None, None, None, "Answer")
        else:
            live = self.audio.uplink is not None
            self.chips("Hang up", None, ("Unmute" if self.audio.mic_muted else "Mute")
                       if live else None, None, "Output")

    def draw_output(self):
        self.tag("Output", DIM)
        for i, kind in enumerate(au.KINDS):
            y = 26 + i * 38
            ready = self.audio.ready(kind)
            if i == self.row:
                self.d.rounded_rectangle((8, y, self.w - 9, y + 33), 6, fill=CARD, outline=ACCENT)
            self.d.text((20, y + 17), LABELS[kind], font=self.bold,
                        fill=TEXT if ready else FAINT, anchor="lm")
            if not ready:
                note, fill = MISSING[kind], FAINT
            elif kind == self.audio.current():
                note, fill = "In use", OK
            elif kind == au.SPEAKER:
                note, fill = "Jack when plugged", DIM
            else:
                note, fill = self.audio.detail(kind) or "Ready", DIM
            self.d.text((self.w - 20, y + 17), self.fit(note, self.small, 135),
                        font=self.small, fill=fill, anchor="rm")
        self.chips("Back", None, None, None, "Select")

    def draw_question(self):
        q = self.bt.question
        self.tag("Pairing", ACCENT)
        self.centre(28, q.name, self.big)
        if q.code:
            self.centre(56, "Same code on the phone?", self.font, DIM)
            self.centre(78, q.code[:3] + " " + q.code[3:], self.huge, ACCENT)
        else:
            self.centre(66, "Let it pair with this device?", self.font, DIM)
        self.chips("No", None, None, None, "Yes")

    def draw_help(self):
        self.tag("Help", DIM)
        for i, (keys, text) in enumerate(HELP_LINES):
            y = 29 + i * 16
            self.d.text((14, y), keys, font=self.bold, fill=ACCENT, anchor="lm")
            self.d.text((72, y), text, font=self.font, fill=TEXT, anchor="lm")
        le = "ready" if self.bt.le_audio() else "not supported by this radio"
        calls = "ready" if self.bt.can_call() else "not offered by the sound server"
        self.d.text((14, 144), "Calls: " + calls, font=self.small, fill=DIM, anchor="lm")
        self.d.text((14, 159), "LE Audio: " + le, font=self.small, fill=DIM, anchor="lm")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fb", help="framebuffer, or a file with --size")
    parser.add_argument("--size", help="WxH, for a plain file on a PC")
    parser.add_argument("--once", action="store_true", help="draw one frame and exit")
    args = parser.parse_args()
    size = tuple(int(v) for v in args.size.split("x")) if args.size else None

    loop = GLib.MainLoop()
    app = App(Screen(args.fb, size), Keyboard(), Link(), loop)
    if args.once:
        app.draw()
        return 0
    # Esc held 3 s sends SIGTERM: let the phone go and leave.
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, app.quit)
    app.start()
    try:
        loop.run()
    finally:
        app.stop()
        app.screen.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
