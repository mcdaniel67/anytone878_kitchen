#!/usr/bin/env python3
"""Talk to the D878UV over its USB CDC programming link (protocol: docs/pc_link.md).

Read-only by default. Subcommands:
  radio.py info                     PROGRAM handshake + model query, then END (radio reboots)
  radio.py dump OUT [START END]     read SPI NAND [START,END) (default all 128 MB) into OUT; rerun with START to resume
  radio.py dump OUT --skip-contacts  same, but skip the DMR ID / digital contact database
                                    (0x04000000-0x044BFFFF index, 0x04500000-0x07FFFFFF records; reald map)
  radio.py read ADDR LEN            hexdump SPI flash
  (firmware flashing: tools/flash.py)
Debug-patch commands (firmware built by patches/mkpatch_debug.py; work in normal operation, no session):
  radio.py peek ADDR [LEN]          memory read (RAM / flash / peripherals), hexdump
  radio.py poke ADDR HEX --yes      RAM write (0x20000000-0x20018000 only unless --any)
  radio.py call FN [A0..A3] --yes   call a Thumb function, print r0/r1
  radio.py key CODE [CODE..]        inject key codes (0x0D Menu, 0x0E Exit, 0x0F/0x10 Up/Down, 1-10 digits)
  radio.py screen                   print screen ID / menu node / path
  radio.py mods                     list the mods installed in the mod area (patches/modbuild.py images)
"""
import sys, os, time, struct, argparse, fcntl, termios
import serial

import hcfg

PORT = hcfg.PORT
ACK = 0x06
MOD_AREA = 0x080E7800   # patches/modbuild.py header


class Radio:
    def __init__(self, port=PORT, timeout=1.0):
        # single user of the port at a time (dump vs. debug sessions)
        hcfg.OUT.mkdir(exist_ok=True)
        self.lock = open(hcfg.OUT / ".radio.lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("radio port busy (out/.radio.lock held)")
        self.lock.write(str(os.getpid())); self.lock.flush()
        for _ in range(30):  # after END the radio reboots; wait for udev perms
            if os.access(port, os.R_OK | os.W_OK): break
            time.sleep(1)
        self.s = serial.Serial(port, 115200, timeout=timeout)
        # In TNC mode a KISS frame can sit in the radio's IN endpoint while nobody has the port open;
        # it arrives a moment after the open, so wait for it before discarding the input.
        time.sleep(0.1)
        self.s.reset_input_buffer()
        self.in_session = False

    def xfer(self, data, n=None, wait=0.5):
        self.s.reset_input_buffer()
        self.s.write(data)
        self.s.flush()
        if n is not None:
            return self.s.read(n)
        time.sleep(wait)
        return self.s.read(self.s.in_waiting or 1)

    def program(self):
        r = self.xfer(b"PROGRAM", 3)
        if r != b"QX\x06":
            raise IOError("PROGRAM handshake failed: %r" % r)
        self.in_session = True
        return r

    def model(self):
        r = self.xfer(b"\x02", wait=0.3)
        return r

    def read(self, addr, n=16, tries=3):
        # stock firmware accepts len 1..255 (reply buf 1 KB); 255 gives ~150 KB/s
        assert 1 <= n <= 255 and addr + n <= 0x8000000
        req = b"R" + struct.pack(">IB", addr, n)
        for _ in range(tries):
            r = self.xfer(req, 8 + n)
            if len(r) == 8 + n and r[0] == 0x57 and r[1:6] == req[1:6] and r[-1] == ACK:
                if sum(r[1:6 + n]) & 0xFF == r[6 + n]:
                    return r[6:6 + n]
            time.sleep(0.05)
        raise IOError("read %08x failed: %r" % (addr, r))

    def end(self):
        self.s.write(b"END")
        self.s.flush()
        self.in_session = False

    def close(self):
        self.s.close()

    def reopen(self, wait=60):
        """Reopen the serial port after the radio rebooted/disappeared (keeps the port lock)."""
        try:
            self.s.close()
        except Exception:
            pass
        port = self.s.port
        for _ in range(wait):
            if os.access(port, os.R_OK | os.W_OK):
                try:
                    self.s = serial.Serial(port, 115200, timeout=self.s.timeout)
                    self.s.reset_input_buffer()
                    return
                except (OSError, serial.SerialException, termios.error):
                    pass
            time.sleep(1)
        raise IOError("radio port %s did not come back within %d s" % (port, wait))

    # ---- debug patch (dbg_hook @0x080065C8) ----
    def peek(self, addr, n):
        out = b""
        while n:
            k = min(n, 240)
            req = bytes([0xD0, 0x64, k, 0]) + struct.pack("<I", addr)
            for attempt in range(3):           # a stale KISS packet (TNC mode) can eat one reply
                r = self.xfer(req, 5 + k)
                if len(r) == 5 + k and r[0] == 0xD0 and r[1] == k and sum(r[:4 + k]) & 0xFF == r[4 + k]:
                    break
                time.sleep(0.05)
            else:
                raise IOError("peek %08x: bad reply %r (debug firmware not running?)" % (addr, r[:16]))
            out += r[4:4 + k]
            addr += k; n -= k
        return out

    def poke(self, addr, data, any_addr=False):
        if not any_addr and not (0x20000000 <= addr and addr + len(data) <= 0x20018000):
            raise ValueError("poke outside SRAM refused (use --any)")
        for i in range(0, len(data), 48):  # stay inside one 64-byte USB packet
            c = data[i:i + 48]
            r = self.xfer(bytes([0xD1, 0x64, len(c), 0]) + struct.pack("<I", addr + i) + c, 2)
            if r != b"\xd1\x06":
                raise IOError("poke %08x: bad reply %r" % (addr + i, r))

    def call(self, fn, *args):
        a = list(args) + [0] * (4 - len(args))
        r = self.xfer(bytes([0xD2, 0x64, 0, 0]) + struct.pack("<5I", fn, *a), 12, )
        if len(r) != 12 or r[:2] != b"\xd2\x06":
            raise IOError("call %08x: bad reply %r" % (fn, r))
        return struct.unpack_from("<II", r, 4)

    def mods(self):
        """Mod table from the mod area header (patches/modbuild.py): {name: dict(version, code,
        code_len, ram, ram_len)}; {} on an image without mods."""
        h = self.peek(MOD_AREA, 16)
        if h[:8] != b"D878MODS":
            return {}
        fmt, n, _end = struct.unpack_from("<HHI", h, 8)
        if fmt != 1:
            raise IOError("mod table format %d unknown" % fmt)
        out = {}
        raw = self.peek(MOD_AREA + 16, 32 * n) if n else b""
        for k in range(n):
            e = raw[32 * k:32 * k + 32]
            name = e[:12].rstrip(b"\0").decode()
            ver, _, code, code_len, ram, ram_len = struct.unpack_from("<HHIIII", e, 12)
            out[name] = dict(version=ver, code=code, code_len=code_len, ram=ram, ram_len=ram_len)
        return out

    def fw_model(self):
        """Which model's debug-channel image is running: task_p3's call into dbg_fast sits at a
        model-specific site (tools/selfflash.py P3_SITES)."""
        if getattr(self, "_fw_model", None):
            return self._fw_model
        for m, site in (("uv", 0x080813D4), ("uvii", 0x0808140C)):
            h1, h2 = struct.unpack("<HH", self.peek(site, 4))
            if h1 & 0xF800 == 0xF000 and h2 & 0xD000 == 0xD000:
                s = (h1 >> 10) & 1
                off = (s << 24) | ((1 - (((h2 >> 13) & 1) ^ s)) << 23) | ((1 - (((h2 >> 11) & 1) ^ s)) << 22) \
                    | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
                t = site + 4 + off - ((1 << 25) if s else 0)
                if 0x080078EC <= t < 0x08007B28:
                    self._fw_model = m
                    return m
        raise IOError("can't tell the model: no debug channel v2 at a known site")

    def sym(self, name):
        """Address of a named function/global for the running model (annotations/ or annotations/uvii/)."""
        m = self.fw_model()
        d = hcfg.ROOT / "annotations" / ("" if m == "uv" else m)
        for fn in ("names.txt", "globals.txt"):
            for line in (d / fn).read_text().splitlines():
                f = line.split("#")[0].split()
                if len(f) >= 2 and f[1] == name:
                    return int(f[0], 16)
        raise KeyError("%s not known for %s" % (name, m))

    def key(self, code):
        """Same as keypad_scan: key code -> key_post_code, key_post_wait posts it to the UI task's mailbox
        and blocks until task_p10_keys_ui has handled it (so the reply means the key is done)."""
        self.poke(self.sym("key_post_code"), bytes([code]))
        self.call(self.sym("key_post_wait"))

    # ---- firmware update (protocol: pc_write_codeplug_block, screen 0x13) ----
    # ---- bootloader firmware update (PTT+PF3 at power-on; docs/pc_link.md §9). Use tools/flash.py. ----
    def boot_handshake(self):
        """UPDATE + 02: the bootloader answers with its identity (model at [1:7], hw at [9:13]); the app
        never does (it ignores 02 outside a session), so a reply means bootloader mode. -> ident or None."""
        if self.xfer(b"UPDATE", 1) != b"\x06":
            return None
        ident = self.xfer(b"\x02", wait=0.3)
        return ident if len(ident) >= 13 else None

    def boot_upload(self, cdd, start, log=print):
        """After boot_handshake: 32-byte 01 blocks, then 18 (close)."""
        data = cdd + bytes(-len(cdd) % 32)
        t0 = time.time()
        for off in range(0, len(data), 32):
            blk = struct.pack("<I", start + off) + data[off:off + 32]
            pkt = b"\x01" + blk + struct.pack("<H", sum(blk) & 0xFFFF) + b"\x06"
            for _ in range(3):
                if self.xfer(pkt, 1) == b"\x06":
                    break
            else:
                raise IOError("block %#x not acked; stop here and retry the whole upload" % (start + off))
            if off % 0x8000 == 0:
                log("  %6.1f%%  %.0f s" % (100.0 * off / len(data), time.time() - t0))
        if self.xfer(b"\x18", 1) != b"\x06":
            raise IOError("close (0x18) not acked")
        log("upload complete (%.0f s)" % (time.time() - t0))


def hexdump(addr, b):
    for i in range(0, len(b), 16):
        c = b[i:i + 16]
        print("%08x  %-48s %s" % (addr + i, " ".join("%02x" % x for x in c),
                                  "".join(chr(x) if 32 <= x < 127 else "." for x in c)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--port", default=PORT)
    ap.add_argument("--no-end", action="store_true", help="leave session open (no reboot)")
    ap.add_argument("--yes", action="store_true", help="confirm a write/flash/call")
    ap.add_argument("--skip-contacts", action="store_true", help="dump: skip the DMR ID database")
    ap.add_argument("--any", action="store_true", help="allow addresses outside the safe ranges")
    a = ap.parse_args()
    r = Radio(a.port)
    try:
        if a.cmd == "info":
            print("PROGRAM ->", r.program())
            m = r.model()
            print("model ->", m, m.hex())
        elif a.cmd == "read":
            r.program()
            addr, n = int(a.args[0], 0), int(a.args[1], 0)
            buf = b""
            for x in range(addr, addr + n, 16):
                buf += r.read(x, min(16, addr + n - x))
            hexdump(addr, buf)
        elif a.cmd == "dump":
            out = a.args[0]
            start = int(a.args[1], 0) if len(a.args) > 1 else 0
            stop = int(a.args[2], 0) if len(a.args) > 2 else 0x8000000  # 1 Gbit SPI NAND
            r.program()
            mode = "r+b" if os.path.exists(out) else "wb"
            with open(out, mode) as f:
                t0 = time.time()
                C = 240  # 15x16: keeps progress/alignment arithmetic simple
                skip = [(0x04000000, 0x044C0000), (0x04500000, 0x08000000)] if a.skip_contacts else []
                for x in range(start, stop, C):
                    if any(lo <= x < hi for lo, hi in skip):
                        continue
                    f.seek(x)  # file offset == flash address, so START resumes in place
                    f.write(r.read(x, min(C, stop - x)))
                    if (x - start) % (C * 4096) == 0:
                        f.flush()
                        el = time.time() - t0
                        done = x - start + 16
                        print("%08x  %.0f KB/s  eta %.0f s" % (x, done / 1024 / max(el, 1e-3),
                              (stop - x) / max(done / max(el, 1e-3), 1)), flush=True)
        elif a.cmd == "peek":
            addr = int(a.args[0], 0); n = int(a.args[1], 0) if len(a.args) > 1 else 64
            if not (0x08000000 <= addr < 0x08100000 or 0x20000000 <= addr < 0x20018000
                    or 0x40000000 <= addr < 0x50000000 or 0xE0000000 <= addr < 0xE0100000) and not a.any:
                ap.error("address outside flash/SRAM/peripherals (use --any)")
            hexdump(addr, r.peek(addr, n))
        elif a.cmd == "poke":
            if not a.yes:
                ap.error("poke writes live RAM; pass --yes")
            r.poke(int(a.args[0], 0), bytes.fromhex(a.args[1]), a.any)
            print("ok")
        elif a.cmd == "call":
            if not a.yes:
                ap.error("call runs arbitrary firmware code; pass --yes")
            r0, r1 = r.call(*[int(x, 0) for x in a.args])
            print("r0=%#010x r1=%#010x" % (r0, r1))
        elif a.cmd == "key":
            for k in a.args:
                r.key(int(k, 0)); time.sleep(0.3)
            print("screen=%#04x" % r.peek(r.sym("screen_id"), 1)[0])
        elif a.cmd == "mods":
            ms = r.mods()
            if not ms:
                print("no mod table at %#x (baseline/stock image)" % MOD_AREA)
            for n, m in ms.items():
                print("%-12s v%-3d code %#x+%-5d RAM %#x+%d" % (n, m["version"], m["code"], m["code_len"], m["ram"], m["ram_len"]))
        elif a.cmd == "screen":
            scr = r.peek(r.sym("screen_id"), 1)[0]; node = r.peek(r.sym("menu_node"), 1)[0]
            depth = r.peek(r.sym("menu_depth"), 1)[0]
            path = struct.unpack("<10I", r.peek(r.sym("menu_path"), 40))
            print("screen=%#04x node=%d depth=%d path=%s" % (scr, node, depth, list(path[:max(depth, 1)])))
        else:
            ap.error("unknown cmd")
    finally:
        if r.in_session and not a.no_end:
            r.end()
        r.close()


if __name__ == "__main__":
    main()
