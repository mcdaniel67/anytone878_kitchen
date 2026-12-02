#!/usr/bin/env python3
"""ble_kiss_bridge.py [--port 8001] [--addr 00:1B:10:52:63:92] : KISS over TCP <-> the radio's BLE TNC.

Serves plain KISS on 127.0.0.1:PORT and relays it to the radio's BLE pipe (APRS/BT board module,
service ffe1: write ffe3, notify ffe2; the tnc mod in TNC mode, docs/features.md "Over Bluetooth").
Any KISS-over-TCP client works: APRSdroid's "TCP/IP" TNC (from the Android emulator the host is
10.0.2.2), Direwolf-style tools, `kissattach` via socat. One client at a time; the BLE link is held
only while a client is connected (the radio takes one BLE connection, so a phone can't be connected
at the same time).

Runs on the system python (needs python-dbus and python-gobject for BlueZ), not the kitchen venv.
"""
import argparse
import socket
import sys
import time

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

CHUNK = 64          # the radio parses a 2-digit length per BLE write: keep writes < 100 bytes


class Radio:
    def __init__(self, bus, addr):
        self.bus = bus
        self.path = "/org/bluez/hci0/dev_" + addr.replace(":", "_")
        self.on_data = None
        self.queue = bytearray()
        self.writing = False

    def _managed(self):
        om = dbus.Interface(self.bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
        return om.GetManagedObjects()

    def connect(self):
        objs = self._managed()
        if self.path not in objs:
            ad = dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez/hci0"), "org.bluez.Adapter1")
            ad.SetDiscoveryFilter({"Transport": "le"})
            ad.StartDiscovery()
            try:
                for _ in range(100):
                    if self.path in self._managed():
                        break
                    time.sleep(0.2)
                else:
                    raise RuntimeError("radio not found: is Bluetooth on and TNC mode on?")
            finally:
                ad.StopDiscovery()
        dev = self.bus.get_object("org.bluez", self.path)
        props = dbus.Interface(dev, "org.freedesktop.DBus.Properties")
        dbus.Interface(dev, "org.bluez.Device1").Connect()
        for _ in range(75):
            if props.Get("org.bluez.Device1", "ServicesResolved"):
                break
            time.sleep(0.2)
        chars = {}
        for p, ifaces in self._managed().items():
            c = ifaces.get("org.bluez.GattCharacteristic1")
            if p.startswith(self.path) and c:
                chars[str(c["UUID"])[4:8]] = p
        if "ffe3" not in chars or "ffe2" not in chars:
            raise RuntimeError("radio has no ffe1 pipe (characteristics: %s)" % sorted(chars))
        self.tx = dbus.Interface(self.bus.get_object("org.bluez", chars["ffe3"]), "org.bluez.GattCharacteristic1")
        rx_path = chars["ffe2"]
        self.bus.add_signal_receiver(self._notify, "PropertiesChanged", "org.freedesktop.DBus.Properties",
                                     path=rx_path)
        dbus.Interface(self.bus.get_object("org.bluez", rx_path), "org.bluez.GattCharacteristic1").StartNotify()
        time.sleep(0.3)     # the module can drop a write that arrives right after the connection comes up

    def disconnect(self):
        try:
            dbus.Interface(self.bus.get_object("org.bluez", self.path), "org.bluez.Device1").Disconnect()
        except dbus.DBusException:
            pass

    def _notify(self, iface, changed, invalidated):
        if "Value" in changed and self.on_data:
            self.on_data(bytes(changed["Value"]))

    def send(self, data):
        self.queue += data
        self._pump()

    def _pump(self):
        if self.writing or not self.queue:
            return
        chunk, self.queue = bytes(self.queue[:CHUNK]), self.queue[CHUNK:]
        self.writing = True
        self.tx.WriteValue(dbus.ByteArray(chunk), {"type": "request"},
                           reply_handler=self._written, error_handler=self._write_error)

    def _written(self):
        self.writing = False
        self._pump()

    def _write_error(self, e):
        print("BLE write failed:", e, file=sys.stderr, flush=True)
        self.writing = False
        self._pump()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--addr", default="00:1B:10:52:63:92", help="the radio's BLE address (ELET_AGHF_LE...)")
    a = ap.parse_args()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    radio = Radio(dbus.SystemBus(), a.addr)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", a.port))
    srv.listen(1)
    print("KISS on 127.0.0.1:%d (emulator: 10.0.2.2:%d) -> BLE %s" % (a.port, a.port, a.addr), flush=True)
    client = {"sock": None, "watch": None}

    def drop(reason):
        s = client["sock"]
        if s:
            print("client gone (%s); releasing the radio" % reason, flush=True)
            GLib.source_remove(client["watch"])
            s.close()
            client["sock"] = None
            radio.on_data = None
            radio.disconnect()

    def from_client(fd, cond):
        try:
            data = client["sock"].recv(4096)
        except OSError:
            data = b""
        if not data:
            drop("closed")
            return False
        radio.send(data)
        return True

    def to_client(data):
        try:
            client["sock"].sendall(data)
        except OSError:
            drop("send failed")

    def accept(fd, cond):
        s, peer = srv.accept()
        if client["sock"]:
            s.close()            # one client: the radio has one BLE link
            return True
        print("client %s:%d, connecting to the radio..." % peer, flush=True)
        try:
            radio.connect()
        except Exception as e:
            print("BLE connect failed:", e, flush=True)
            s.close()
            return True
        client["sock"] = s
        radio.on_data = to_client
        client["watch"] = GLib.io_add_watch(s.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, from_client)
        print("bridging", flush=True)
        return True

    GLib.io_add_watch(srv.fileno(), GLib.IO_IN, accept)
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        drop("interrupted")


if __name__ == "__main__":
    main()
