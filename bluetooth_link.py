"""BlueZ over the system bus: being found, pairing, and the phone's player.

Every call is asynchronous and nothing polls: BlueZ's signals drive it.
"""

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
PLAYER = "org.bluez.MediaPlayer1"
TRANSPORT = "org.bluez.MediaTransport1"
MEDIA = "org.bluez.Media1"
MANAGER = "org.bluez.AgentManager1"
AGENT = "org.bluez.Agent1"
PROPS = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
AGENT_PATH = "/app/btaudiorec/agent"

BASE = "-0000-1000-8000-00805f9b34fb"
A2DP_SOURCE = "0000110a" + BASE
A2DP_SINK = "0000110b" + BASE
LE_AUDIO = "00001850" + BASE  # Published Audio Capabilities
HANDS_FREE = "0000111e" + BASE
# What a phone may open here: music, its remote control, calls, and LE Audio.
ALLOWED = {A2DP_SOURCE, A2DP_SINK, HANDS_FREE} | {
    short + BASE for short in ("0000110c", "0000110d", "0000110e", "0000111f",
                               "00001108", "00001112", "0000184e", "00001850")}

VISIBLE_SECONDS = 180


class Rejected(dbus.DBusException):
    _dbus_error_name = "org.bluez.Error.Rejected"


class Agent(dbus.service.Object):
    """Answers BlueZ when a phone pairs. A person says yes to every pairing."""

    def __init__(self, bus, link):
        super().__init__(bus, AGENT_PATH)
        self.link = link

    def check(self, sender):
        if sender != self.link.owner:
            raise Rejected("only BlueZ may ask")

    @dbus.service.method(AGENT, in_signature="ou", out_signature="", sender_keyword="sender",
                         async_callbacks=("ok", "fail"))
    def RequestConfirmation(self, device, passkey, ok, fail, sender=None):
        self.check(sender)
        self.link.ask(str(device), "%06d" % passkey, ok, fail)

    @dbus.service.method(AGENT, in_signature="o", out_signature="", sender_keyword="sender",
                         async_callbacks=("ok", "fail"))
    def RequestAuthorization(self, device, ok, fail, sender=None):
        self.check(sender)
        self.link.ask(str(device), "", ok, fail)

    @dbus.service.method(AGENT, in_signature="os", out_signature="", sender_keyword="sender")
    def AuthorizeService(self, device, uuid, sender=None):
        self.check(sender)
        if str(uuid).lower() not in ALLOWED or not self.link.prop(str(device), DEVICE, "Paired"):
            raise Rejected("audio from paired devices only")

    @dbus.service.method(AGENT, in_signature="o", out_signature="s", sender_keyword="sender")
    def RequestPinCode(self, device, sender=None):
        raise Rejected("no PIN pairing")

    @dbus.service.method(AGENT, in_signature="o", out_signature="u", sender_keyword="sender")
    def RequestPasskey(self, device, sender=None):
        raise Rejected("no passkey entry")

    @dbus.service.method(AGENT, in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode):
        raise Rejected("no PIN pairing")

    @dbus.service.method(AGENT, in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered):
        pass

    @dbus.service.method(AGENT, in_signature="", out_signature="", sender_keyword="sender")
    def Cancel(self, sender=None):
        self.check(sender)
        self.link.cancelled()

    @dbus.service.method(AGENT, in_signature="", out_signature="")
    def Release(self):
        pass


class Question:
    def __init__(self, device, name, code, ok, fail):
        self.device, self.name, self.code = device, name, code
        self.ok, self.fail = ok, fail


class Bluetooth:
    def __init__(self, changed, say):
        self.changed = changed
        self.say = say          # a short message for the person
        self.bus = None
        self.owner = None       # bluetoothd's unique name, or None when it isn't running
        self.objects = {}       # path -> {interface: {property: value}}
        self.question = None    # the pairing that waits for an answer
        self._accepted = set()  # devices the person said yes to, until they are paired
        self._was_pairable = None

    def start(self):
        try:
            self.bus = dbus.SystemBus(mainloop=DBusGMainLoop())
        except dbus.DBusException:
            return
        self.agent = Agent(self.bus, self)
        self.bus.add_signal_receiver(self._added, "InterfacesAdded", OBJECTS, BLUEZ)
        self.bus.add_signal_receiver(self._removed, "InterfacesRemoved", OBJECTS, BLUEZ)
        self.bus.add_signal_receiver(self._props, "PropertiesChanged", PROPS, BLUEZ,
                                     path_keyword="path")
        self.bus.watch_name_owner(BLUEZ, self._owner)

    def _call(self, path, iface, method, sig="", args=(), done=None, failed=None):
        if not self.owner:
            return
        self.bus.call_async(BLUEZ, path, iface, method, sig, args,
                            done or (lambda *a: None), failed or (lambda e: None), timeout=20)

    def _set(self, path, iface, name, value, failed=None):
        self._call(path, PROPS, "Set", "ssv", (iface, name, value), failed=failed)

    # BlueZ's objects

    def _owner(self, name):
        self.owner = str(name) or None
        self.objects = {}
        self.question = None
        if self.owner:
            self._call("/org/bluez", MANAGER, "RegisterAgent", "os", (AGENT_PATH, "DisplayYesNo"),
                       done=lambda: self._call("/org/bluez", MANAGER, "RequestDefaultAgent",
                                               "o", (AGENT_PATH,)))
            self.reload()
        self.changed()

    def reload(self):
        self._call("/", OBJECTS, "GetManagedObjects", done=self._all)

    def _all(self, objects):
        self.objects = {str(p): {str(i): dict(v) for i, v in ifaces.items()}
                        for p, ifaces in objects.items()}
        if self._was_pairable is None and self.adapter():
            self._was_pairable = bool(self.prop(self.adapter(), ADAPTER, "Pairable"))
        self.changed()

    def _added(self, path, ifaces):
        mine = self.objects.setdefault(str(path), {})
        mine.update({str(i): dict(v) for i, v in ifaces.items()})
        self.changed()

    def _removed(self, path, ifaces):
        mine = self.objects.get(str(path), {})
        for i in ifaces:
            mine.pop(str(i), None)
        if not mine:
            self.objects.pop(str(path), None)
        self.changed()

    def _props(self, iface, new, gone, path=None):
        path, iface = str(path), str(iface)
        mine = self.objects.setdefault(path, {}).setdefault(iface, {})
        mine.update(new)
        for name in gone:
            mine.pop(name, None)
        if iface == DEVICE and new.get("Paired") and path in self._accepted:
            # Trusted: the phone comes back later without asking again.
            self._accepted.discard(path)
            self._set(path, DEVICE, "Trusted", dbus.Boolean(True))
            self.say("Paired with %s" % self.name(path))
            self.set_visible(False)
        if iface == ADAPTER and "Discoverable" in new and not new["Discoverable"]:
            self._set(path, ADAPTER, "Pairable", dbus.Boolean(False))
        if set(new) - {"Position", "RSSI", "Delay"} or gone:
            self.changed()

    def prop(self, path, iface, name, default=None):
        return self.objects.get(path, {}).get(iface, {}).get(name, default)

    def _with(self, iface, under=""):
        return sorted(p for p, i in self.objects.items() if iface in i and p.startswith(under))

    # The adapter

    def adapter(self):
        found = self._with(ADAPTER)
        # A plugged-in dongle that can do LE Audio goes before the built-in radio.
        return next((a for a in found if self._le(a)), found[0] if found else None)

    def _le(self, adapter):
        return LE_AUDIO in {str(u) for u in self.prop(adapter, MEDIA, "SupportedUUIDs", ())}

    def le_audio(self):
        return bool(self.adapter() and self._le(self.adapter()))

    def powered(self):
        return bool(self.prop(self.adapter(), ADAPTER, "Powered"))

    def visible(self):
        return bool(self.prop(self.adapter(), ADAPTER, "Discoverable"))

    def our_name(self):
        return str(self.prop(self.adapter(), ADAPTER, "Alias", "") or "CardputerZero")

    def can_receive(self):
        """The sound server has offered itself to BlueZ as a speaker."""
        return A2DP_SINK in {str(u) for u in self.prop(self.adapter(), ADAPTER, "UUIDs", ())}

    def can_call(self):
        """The sound server has offered itself to BlueZ as a hands-free kit."""
        return HANDS_FREE in {str(u) for u in self.prop(self.adapter(), ADAPTER, "UUIDs", ())}

    def power_on(self):
        self._set(self.adapter(), ADAPTER, "Powered", dbus.Boolean(True),
                  lambda e: self.say("Turn on Bluetooth in Settings"))

    def set_visible(self, on):
        adapter = self.adapter()
        if not adapter:
            return
        if on:
            self._set(adapter, ADAPTER, "DiscoverableTimeout", dbus.UInt32(VISIBLE_SECONDS))
            self._set(adapter, ADAPTER, "Pairable", dbus.Boolean(True))
        self._set(adapter, ADAPTER, "Discoverable", dbus.Boolean(on),
                  lambda e: self.say("Bluetooth didn't answer. Try again"))

    # Pairing

    def ask(self, device, code, ok, fail):
        if self.question or not self.visible():
            fail(Rejected("not pairing now"))
            return
        self.question = Question(device, self.name(device), code, ok, fail)
        self.changed()

    def answer(self, yes):
        q, self.question = self.question, None
        if q and yes:
            self._accepted.add(q.device)
            q.ok()
        elif q:
            q.fail(Rejected("refused"))
        self.changed()

    def cancelled(self):
        self.question = None
        self.say("Pairing stopped")
        self.changed()

    # The phone

    def name(self, device):
        return str(self.prop(device, DEVICE, "Alias") or self.prop(device, DEVICE, "Name")
                   or "Unknown device")

    def _is_source(self, device):
        uuids = {str(u) for u in self.prop(device, DEVICE, "UUIDs", ())}
        return A2DP_SOURCE in uuids or bool(self._with(TRANSPORT, device + "/"))

    def known(self):
        """A paired phone or computer that can send sound."""
        return next((d for d in self._with(DEVICE)
                     if self.prop(d, DEVICE, "Paired") and self._is_source(d)), None)

    def source(self):
        """The connected device: the one that plays, else the first."""
        found = [d for d in self._with(DEVICE, (self.adapter() or "-") + "/")
                 if self.prop(d, DEVICE, "Connected") and self._is_source(d)]
        return next((d for d in found if self.streaming(d)), found[0] if found else None)

    def streaming(self, device):
        return any(self.prop(t, TRANSPORT, "State") == "active"
                   for t in self._with(TRANSPORT, device + "/"))

    def codec(self, device):
        for t in self._with(TRANSPORT, device + "/"):
            number = int(self.prop(t, TRANSPORT, "Codec", -1))
            if str(self.prop(t, TRANSPORT, "UUID", ""))[:8] not in ("0000110a", "0000110b"):
                return "LE Audio"
            if number == 0xFF:
                c = bytes(self.prop(t, TRANSPORT, "Configuration", ()))[:6]
                return {b"\x4f\x00\x00\x00\x01\x00": "aptX", b"\xd7\x00\x00\x00\x24\x00": "aptX HD",
                        b"\x2d\x01\x00\x00\xaa\x00": "LDAC"}.get(c, "")
            return {0: "SBC", 1: "MP3", 2: "AAC"}.get(number, "")
        return ""

    def _player(self, device):
        chosen = self.prop(device, "org.bluez.MediaControl1", "Player")
        if chosen and PLAYER in self.objects.get(str(chosen), {}):
            return str(chosen)
        return next(iter(self._with(PLAYER, device + "/")), None)

    def track(self, device):
        """(title, artist), empty where the phone doesn't say."""
        t = self.prop(self._player(device), PLAYER, "Track", {})
        return str(t.get("Title", "")).strip(), str(t.get("Artist", "")).strip()

    def playing(self, device):
        status = self.prop(self._player(device), PLAYER, "Status")
        return status == "playing" if status else self.streaming(device)

    def control(self, method):
        """Play, Pause, Next or Previous on the phone."""
        device = self.source()
        player = device and self._player(device)
        if player:
            self._call(player, PLAYER, method,
                       failed=lambda e: self.say("The phone didn't take that"))
        elif device:
            self.say("This device has no remote control")

    def connect(self):
        device = self.known()
        if not device:
            self.say("Nothing paired yet. Press 4")
            return
        name = self.name(device)
        self.say("Connecting to %s…" % name)
        self._call(device, DEVICE, "Connect", failed=lambda e: self.say("%s didn't answer" % name))

    def disconnect(self):
        device = self.source()
        if device:
            self._call(device, DEVICE, "Disconnect")

    def stop(self):
        """Hidden again, and the phone let go. Sent without waiting for answers."""
        if not self.owner:
            return
        self.answer(False)
        self.disconnect()
        if self.adapter():
            self.set_visible(False)
            if self._was_pairable is not None:
                self._set(self.adapter(), ADAPTER, "Pairable", dbus.Boolean(self._was_pairable))
        self._call("/org/bluez", MANAGER, "UnregisterAgent", "o", (AGENT_PATH,))
        self.bus.flush()
