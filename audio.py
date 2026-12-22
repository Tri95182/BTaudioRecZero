"""Where the phone's sound plays, and the microphone it hears, through pactl.

The sound server itself receives the Bluetooth stream and plays it on the
default output. During a call it also sends the default microphone to the phone.
This module picks the output, and sets volumes and mute. It never opens a
sound device and never records.
"""

import json

from gi.repository import Gio, GLib

SPEAKER, HDMI, USB = "speaker", "hdmi", "usb"
KINDS = (SPEAKER, HDMI, USB)
QUERY = ("pactl -f json info; echo @@; pactl -f json list sinks; echo @@; "
         "pactl -f json list sink-inputs; echo @@; pactl -f json list cards; echo @@; "
         "pactl -f json list source-outputs; echo @@; pactl -f json list sources")
NO_SINK = 0xFFFFFFFF


def kind_of(name):
    """Which output an ALSA sink or card is, from its name. None: not one of ours."""
    if not name.startswith(("alsa_output.", "alsa_card.")):
        return None
    if "hdmi" in name:
        return HDMI
    if ".usb-" in name:
        return USB
    return SPEAKER


def is_bluetooth(stream):
    props = stream.get("properties", {})
    return (props.get("node.name", "").startswith("bluez_input.")
            or props.get("api.bluez5.profile", "").endswith("source"))


def is_uplink(stream):
    """The stream that carries the microphone to the phone."""
    props = stream.get("properties", {})
    return (props.get("node.name", "").startswith("bluez_output.")
            or props.get("api.bluez5.profile", "") == "headset-audio-gateway")


def percent(volume):
    return max((int(v["value_percent"].rstrip("%")) for v in volume.values()), default=0)


class Audio:
    def __init__(self, changed):
        self.changed = changed
        self.sinks = {}        # kind -> the sink, as pactl gives it
        self.cards = {}        # kind -> a card with no sink but a usable profile
        self.default = ""      # the default sink's name
        self.server = False    # the sound server answered
        self.volume = 0
        self.muted = False
        self._launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
        self._launcher.setenv("LC_ALL", "C.UTF-8", True)
        self._watcher = None
        self._timer = 0
        self._retry = 0
        self._wait = 2
        self._busy = False
        self._again = False
        self._want = None      # an output to pick once its sink appears
        self._moved = set()    # (stream, sink) already tried: never fight the server
        self._volume_busy = False
        self._volume_next = None
        self.uplink = None     # the stream to the phone while it listens, else None
        self.mic_muted = False
        self.mic = ""          # the default microphone's name
        self.mic_level = 0

    # Starting and stopping

    def start(self):
        self.stop()
        try:
            proc = self._launcher.spawnv(["pactl", "subscribe"])
        except GLib.Error:
            self.server = False
            self.changed()
            return
        self._watcher = proc
        stream = Gio.DataInputStream.new(proc.get_stdout_pipe())
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._event, proc)
        self.refresh()

    def stop(self):
        proc, self._watcher = self._watcher, None
        if proc:
            proc.force_exit()
        for name in ("_timer", "_retry"):
            if getattr(self, name):
                GLib.source_remove(getattr(self, name))
                setattr(self, name, 0)

    def _event(self, stream, result, proc):
        try:
            line, _ = stream.read_line_finish_utf8(result)
        except GLib.Error:
            line = None
        if proc is not self._watcher:
            return
        if line is None:  # the sound server went away: wait for it, ever longer
            self._watcher = None
            self.server = False
            self.changed()
            self._retry = GLib.timeout_add_seconds(self._wait, self._restart)
            self._wait = min(self._wait * 2, 60)
            return
        # Not "client": each pactl of ours is one, and would wake us again.
        if any(w in line for w in (" on sink ", " on sink-input ", " on card ", " on server ",
                                " on source ", " on source-output ")):
            self._wait = 2
            if not self._timer:
                self._timer = GLib.timeout_add(120, self._settled)
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._event, proc)

    def _restart(self):
        self._retry = 0
        self.start()
        return False

    def _settled(self):
        self._timer = 0
        self.refresh()
        return False

    # Reading

    def refresh(self):
        if self._busy:
            self._again = True
            return
        self._busy = True
        self._run(["sh", "-c", QUERY], self._read)

    def _read(self, out):
        self._busy = False
        try:
            info, sinks, streams, cards, uplinks, mics = [
                json.loads(p) for p in out.split("@@")]
            self._take_mic(info, uplinks, mics)
            self._take(info, sinks, streams, cards)
            self.server = True
        except (ValueError, KeyError, TypeError, AttributeError):
            self.server = False
            self.sinks, self.cards, self.uplink = {}, {}, None
        self.changed()
        if self._again:
            self._again = False
            self.refresh()

    def _take_mic(self, info, uplinks, mics):
        # What the server says now, never what was asked for: a mute sign that
        # is wrong is worse than none.
        stream = next((s for s in uplinks if is_uplink(s)), None)
        self.uplink = stream["index"] if stream else None
        self.mic_muted = bool(stream and stream["mute"])
        self.mic = info.get("default_source_name") or ""
        mic = next((m for m in mics if m["name"] == self.mic), None)
        if not mic or self.mic.endswith(".monitor"):
            self.mic = ""  # a monitor hears the speaker, not a person
        else:
            self.mic_level = percent(mic["volume"])
            self.mic_muted = self.mic_muted or bool(mic["mute"] and stream)

    def _take(self, info, sinks, streams, cards):
        self.default = info["default_sink_name"]
        by_kind, by_name = {}, {}
        for s in sinks:
            by_name[s["name"]] = s
            kind = kind_of(s["name"])
            # Two USB cards: keep the one in use, else the first.
            if kind and (kind not in by_kind or s["name"] == self.default):
                by_kind[kind] = s
        self.sinks = by_kind
        self.cards = {}
        for c in cards:
            kind = kind_of(c["name"])
            if kind and kind not in by_kind and kind not in self.cards:
                profile = best_profile(c)
                if profile:
                    self.cards[kind] = (c["name"], profile)

        now = by_name.get(self.default)
        if now:
            self.muted = bool(now["mute"])
            if not self._volume_busy:
                self.volume = percent(now["volume"])

        if self._want in by_kind:
            kind, self._want = self._want, None
            self.pick(kind)
        elif now:
            self._follow(streams, now)

    def _follow(self, streams, sink):
        """Moves the phone's stream to the default output, if it isn't there."""
        live = set()
        for s in streams:
            if not is_bluetooth(s):
                continue
            key = (s["index"], sink["index"])
            live.add(key)
            if s["sink"] not in (sink["index"], NO_SINK) and key not in self._moved:
                self._moved.add(key)
                self._run(["pactl", "move-sink-input", str(s["index"]), sink["name"]])
        self._moved &= live

    # Outputs

    def current(self):
        return kind_of(self.default)

    def ready(self, kind):
        return kind in self.sinks or kind in self.cards

    def detail(self, kind):
        """What a USB or HDMI output calls itself."""
        sink = self.sinks.get(kind)
        return sink.get("description") or "" if sink and kind != SPEAKER else ""

    def jack(self):
        """True or False where the sound driver reports the plug, else None."""
        sink = self.sinks.get(SPEAKER)
        for port in (sink or {}).get("ports") or []:
            if "headphone" in port.get("name", "").lower():
                state = port.get("availability", "")
                if state in ("available", "not available"):
                    return state == "available"
        return None

    def pick(self, kind):
        """Plays on this output. False when nothing is connected there."""
        sink = self.sinks.get(kind)
        if sink:
            self._moved.clear()
            self._run(["pactl", "set-default-sink", sink["name"]], lambda _: self.refresh())
            return True
        if kind in self.cards:  # its card is switched off: turn it on, then pick it
            card, profile = self.cards[kind]
            self._want = kind
            self._run(["pactl", "set-card-profile", card, profile], lambda _: self.refresh())
            return True
        return False

    # The microphone

    def toggle_mic(self):
        """Mutes or unmutes what the phone hears. False when it isn't listening."""
        if self.uplink is None:
            return False
        script = 'pactl set-source-output-mute "$1" "$2"'
        if self.mic_muted and self.mic:  # it may be the microphone itself that is off
            script += '; pactl set-source-mute "$3" 0'
        self._run(["sh", "-c", script, "sh", str(self.uplink), "0" if self.mic_muted else "1",
                   self.mic], lambda _: self.refresh())
        return True

    def step_mic(self, by):
        if self.mic:
            self.mic_level = max(0, min(100, self.mic_level + by))
            self._run(["pactl", "set-source-volume", self.mic, "%d%%" % self.mic_level],
                      lambda _: self.refresh())
            self.changed()

    # Volume

    def step_volume(self, by):
        if not self.default or not self.server:
            return
        self.volume = max(0, min(100, self.volume + by))
        self.muted = self.muted and by < 0
        self._volume_next = self.volume
        self._send_volume()
        self.changed()

    def _send_volume(self):
        """One pactl at a time: a held key only moves the target."""
        if self._volume_busy or self._volume_next is None:
            return
        level, self._volume_next = self._volume_next, None
        self._volume_busy = True
        script = 'pactl set-sink-volume "$1" "$2"'
        if not self.muted:
            script += '; pactl set-sink-mute "$1" 0'
        self._run(["sh", "-c", script, "sh", self.default, "%d%%" % level], self._volume_sent)

    def _volume_sent(self, _):
        self._volume_busy = False
        self._send_volume()

    # Jobs

    def _run(self, argv, then=None):
        def done(proc, result):
            try:
                _, out, _ = proc.communicate_utf8_finish(result)
            except GLib.Error:
                out = ""
            if then:
                then(out or "")
        try:
            self._launcher.spawnv(argv).communicate_utf8_async(None, None, done)
        except GLib.Error:
            if then:
                GLib.idle_add(lambda: then("") and False)


def best_profile(card):
    """The best usable output profile of a card that is switched off."""
    if card.get("active_profile") not in ("off", None):
        return None
    best = None
    for name, p in (card.get("profiles") or {}).items():
        if name in ("off", "pro-audio") or not p.get("sinks") or p.get("available") is False:
            continue
        if best is None or p.get("priority", 0) > best[1]:
            best = (name, p.get("priority", 0))
    return best and best[0]
