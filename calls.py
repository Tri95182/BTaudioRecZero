"""Phone calls, through the sound server's telephony service on the session bus.

PipeWire speaks to the phone as a hands-free kit and offers each call here.
Without that service calls still work, and are answered on the phone. Names and
numbers are shown, never logged or kept.
"""

import dbus
from dbus.mainloop.glib import DBusGMainLoop

SERVICE = "org.pipewire.Telephony"
ROOT = "/org/pipewire/Telephony"
GATEWAY = "org.pipewire.Telephony.AudioGateway1"
CALL = "org.pipewire.Telephony.Call1"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
PROPS = "org.freedesktop.DBus.Properties"

# The call a person must deal with comes first.
ORDER = ("incoming", "waiting", "active", "dialing", "alerting", "held")


class Calls:
    def __init__(self, changed, say):
        self.changed, self.say = changed, say
        self.bus = None
        self.owner = None
        self.calls = {}  # path -> properties
        self.gateways = set()  # phones and computers connected for calls

    def start(self):
        try:
            self.bus = dbus.SessionBus(mainloop=DBusGMainLoop())
        except dbus.DBusException:
            return
        self.bus.add_signal_receiver(self._added, "InterfacesAdded", OBJECTS, SERVICE)
        self.bus.add_signal_receiver(self._removed, "InterfacesRemoved", OBJECTS, SERVICE)
        self.bus.add_signal_receiver(self._props, "PropertiesChanged", PROPS, SERVICE,
                                     path_keyword="path")
        self.bus.watch_name_owner(SERVICE, self._owner)

    def _owner(self, name):
        self.owner = str(name) or None
        self.reload()

    def reload(self):
        self.calls, self.gateways = {}, set()
        if self.owner:
            self._objects(ROOT, self._gateways)
        self.changed()

    def _objects(self, path, done):
        self.bus.call_async(SERVICE, path, OBJECTS, "GetManagedObjects", "", (),
                            done, lambda e: None, timeout=10)

    def _gateways(self, objects):
        for path, ifaces in objects.items():
            if GATEWAY in ifaces:
                self._added(path, ifaces)

    def _take(self, objects):
        for path, ifaces in objects.items():
            self._added(path, ifaces)

    def _added(self, path, ifaces):
        if CALL in ifaces:
            self.calls[str(path)] = dict(ifaces[CALL])
            self.changed()
        elif GATEWAY in ifaces:
            self.gateways.add(str(path))
            self._objects(str(path), self._take)

    def _removed(self, path, ifaces):
        path = str(path)
        if GATEWAY in ifaces:
            self.gateways.discard(path)
        gone = [p for p in self.calls if p == path or p.startswith(path + "/")]
        for p in gone:
            del self.calls[p]
        if gone:
            self.changed()

    def _props(self, iface, new, gone, path=None):
        if str(iface) == CALL and str(path) in self.calls:
            self.calls[str(path)].update(new)
            self.changed()

    def linked(self):
        """Something is connected for calls, so it can use the microphone. None: can't tell."""
        return bool(self.gateways) if self.owner else None

    def _state(self, path):
        return str(self.calls[path].get("State", ""))

    def current(self):
        """(path, state) of the call to show, or None."""
        live = [p for p in self.calls if self._state(p) in ORDER]
        if not live:
            return None
        path = min(live, key=lambda p: ORDER.index(self._state(p)))
        return path, self._state(path)

    def who(self, path):
        call = self.calls.get(path, {})
        number = str(call.get("LineIdentification", "")).strip()
        if number == "withheld":
            number = ""
        return str(call.get("Name", "")).strip() or number or "Unknown caller"

    def _tell(self, path, iface, method):
        self.bus.call_async(SERVICE, path, iface, method, "", (), lambda *a: None,
                            lambda e: self.say("Use the phone for that"), timeout=10)

    def answer(self):
        call = self.current()
        if call and call[1] == "incoming":
            self._tell(call[0], CALL, "Answer")
        elif call and call[1] == "waiting":  # a second call: the first goes on hold
            self._tell(call[0].rsplit("/", 1)[0], GATEWAY, "HoldAndAnswer")

    def hang_up(self):
        call = self.current()
        if call:
            self._tell(call[0], CALL, "Hangup")
