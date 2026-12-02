#!/usr/bin/env python3
"""selfflash.py : the self-flash (debug channel, no buttons) back end of tools/flash.py, plus dev commands.
Flash firmware with tools/flash.py IMAGE; it uses this when the running image has the selfflash mod.

    selfflash.py verify IMAGE                          CRC-compare the radio's flash with IMAGE (needs flasher)
    selfflash.py enter                                 start the flasher only (the app stops), ping it
    selfflash.py reset                                 tell a running flasher to reset the radio
    selfflash.py scratch                               hardware test: write + restore the blank block 0x080F4000
    selfflash.py selftest [IMAGE_A IMAGE_B]            offline: build + emulate (USB and flash controller models)

How: the running image must carry the `selfflash` mod (patches/mods/selfflash): the host calls its
loader over the debug channel, which copies the flasher (patches/selfflash/flasher.c, linked at FIXED_BASE
0x20003000 in app RAM) and jumps to it. It never returns: interrupts off, DMA off, then it polls the USB peripheral and keeps the
app's enumeration, so the same /dev/ttyACM stays open and the host streams 4 KB blocks with CRC32.
Unchanged blocks are skipped (by CRC32 of the radio's block), unless --all. The bootloader is never written, so if anything
fails mid-way the radio is recoverable the stock way (tools/flash.py: PTT+PF3 bootloader mode).
If the host dies mid-way the flasher keeps running: rerun the same command, it picks up.
Range: blocks 0x08004000-0x080F4FFF. 0x080F5000+ (the app-managed area from 0x080F5800 shares its
4 KB block) is never touched; the image must be blank (0xFF) there. A shorter image is padded with
0xFF, so stale bytes of an older, longer image don't survive.
"""
import argparse
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "patches"))
import elflink  # noqa: E402
import hcfg  # noqa: E402

SRC = HERE.parent / "patches" / "selfflash" / "flasher.c"
VERSION = 1
APP, FL_HI = 0x08004000, 0x080F5000
BLOCK = 0x1000
IMG_MAX = 0x080F5800 - APP
FIXED_BASE = 0x20003000    # selfflash mod: flasher copied here (app RAM, dead once the loader stopped the app)
P3_SITE = 0x080813D4        # debug v2: task_p3's bl -> dbg_link_step (patches/mkpatch_debug.py)
P3_SITES = (P3_SITE, 0x0808140C)  # same call site on D878UV / D878UVII (tools/port_model.py)
CFLAGS = ["--target=thumbv7em-none-eabi", "-mcpu=cortex-m4", "-mthumb", "-mfloat-abi=soft", "-Oz",
          "-ffreestanding", "-fno-builtin", "-fomit-frame-pointer", "-nostdlib", "-fno-common", "-fno-pic",
          "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-fno-exceptions",
          "-Wall", "-Wextra", "-Werror", "-std=c11"]


def build(base):
    """Compile + link the flasher at `base` -> (blob, entry address with Thumb bit)."""
    with tempfile.TemporaryDirectory() as tmp:
        o = Path(tmp) / "flasher.o"
        subprocess.run(["clang", *CFLAGS, "-c", str(SRC), "-o", str(o)], check=True)
        blob, syms = elflink.link(o.read_bytes(), base, {})
    return blob, syms["flasher_entry"]


def image_has_selfflash(img):
    """True if IMAGE's mod table (patches/modbuild.py header at 0x080E7800) lists the selfflash mod."""
    o = 0x080E7800 - APP
    if img[o:o + 8] != b"D878MODS":
        return False
    n = struct.unpack_from("<H", img, o + 10)[0]
    return any(img[o + 16 + 32 * i:o + 28 + 32 * i].rstrip(b"\0") == b"selfflash" for i in range(n))


def load_image(path):
    img = Path(path).read_bytes()
    if len(img) > IMG_MAX:
        raise SystemExit("image is %d bytes, more than the %d below the app-managed area" % (len(img), IMG_MAX))
    tail = img[FL_HI - APP:]
    if tail.strip(b"\xff"):
        raise SystemExit("image has data at 0x080F5000+ (shares a block with the app-managed area): refused")
    img = img[:FL_HI - APP]
    sp, reset = struct.unpack_from("<II", img)
    if sp & 0xFFF00000 != 0x20000000 or not APP <= reset & ~1 < FL_HI:
        raise SystemExit("%s does not look like an app image (SP %#x, reset %#x)" % (path, sp, reset))
    return img + b"\xff" * (FL_HI - APP - len(img))


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


# ---------------- protocol (transport: send(bytes), recv() -> 12 bytes) ----------------
class FlasherError(Exception):
    pass


def cmd(t, op, a=0, x=0):
    t.send(b"SF" + op.encode() + b"\0" + struct.pack("<II", a, x))
    return parse(t.recv(), op)


def parse(r, op=None):
    if len(r) != 12 or r[:2] != b"SF":
        raise FlasherError("bad reply %r" % r)
    rop, st = chr(r[2]), r[3]
    a, v = struct.unpack_from("<II", r, 4)
    if op is not None and rop != op:
        raise FlasherError("reply %r to %r (st %#x a %#x v %#x)" % (rop, op, st, a, v))
    return st, a, v


def write_block(t, addr, data):
    st, _, _ = cmd(t, "B", addr, crc(data))
    if st:
        raise FlasherError("block %#x refused (status %d)" % (addr, st))
    t.send(data)
    st, a, v = parse(t.recv(), "D")
    if st or a != addr:
        raise FlasherError("block %#x: status %d, error %#x (1 = data CRC, 3 = flash)" % (addr, st, v))


def flash_image(t, img, force=False, log=print):
    blocks = range(APP, FL_HI, BLOCK)
    t0, done, skipped = time.time(), 0, 0
    for i, a in enumerate(blocks):
        data = img[a - APP:a - APP + BLOCK]
        if not force and cmd(t, "C", a)[2] == crc(data):
            skipped += 1
            continue
        write_block(t, a, data)
        done += 1
        if done % 16 == 0:
            log("  %3d/%d blocks, %d written, %.0f s" % (i + 1, len(blocks), done, time.time() - t0))
    log("wrote %d blocks, %d unchanged, %.1f s" % (done, skipped, time.time() - t0))
    return done


def verify(t, img):
    bad = [a for a in range(APP, FL_HI, BLOCK) if cmd(t, "C", a)[2] != crc(img[a - APP:a - APP + BLOCK])]
    return bad


# ---------------- real radio ----------------
class SerialT:
    def __init__(self, s, timeout=5.0):
        self.s = s
        self.timeout = timeout

    def send(self, b):
        self.s.write(b)
        self.s.flush()

    def recv(self):
        self.s.timeout = self.timeout
        r = self.s.read(12)
        if len(r) != 12:
            raise FlasherError("no reply from the flasher (got %r)" % r)
        return r


def probe_flasher(s):
    """True if the flasher (not the app) is on the port: it answers anything non-protocol with 'SF?'."""
    s.reset_input_buffer()
    s.write(bytes([0xD0, 0x64, 4, 0]) + struct.pack("<I", APP))   # a debug peek: harmless for the app
    s.flush()
    s.timeout = 1.0
    r = s.read(12)
    time.sleep(0.05)
    s.reset_input_buffer()
    return r[:3] == b"SF?"


def open_radio():
    from radio import Radio
    r = Radio()
    in_flasher = probe_flasher(r.s)
    return r, in_flasher


def start_flasher(r, log=print):
    """App running with the debug channel + selfflash mod: call its loader; returns the serial transport."""
    if r.peek(0x200001B1, 1)[0]:
        raise SystemExit("radio is transmitting")
    w = lambda a: int.from_bytes(r.peek(a, 4), "little")  # noqa: E731
    ep1, ep3, bt = w(0x40005C04), w(0x40005C0C), w(0x40005C50) & 0xFFF8
    # layout flasher.c assumes: EP1R = bulk IN EA 1, EP3R = bulk OUT EA 3, buffer descriptors sane
    pma = lambda off: int.from_bytes(r.peek(0x40006000 + 2 * off, 2), "little")  # noqa: E731
    if ep1 & 0x60F != 1 or ep3 & 0x60F != 3 or pma(bt + 8 * 1) >= 0x200 or pma(bt + 8 * 3 + 4) >= 0x200:
        raise SystemExit("USB endpoint layout not as expected (EP1R %#x EP3R %#x BTABLE %#x): refused"
                         % (ep1, ep3, bt))
    mods = r.mods()
    if "selfflash" not in mods:
        raise SystemExit("the running image has no selfflash mod (patches/mods/selfflash): flash an image built "
                         "with it via bootloader mode (tools/flash.py)")
    _, entry = build(FIXED_BASE)
    call = mods["selfflash"]["code"] | 1
    log("flasher: in the selfflash mod at %#x, loading to %#x" % (call & ~1, FIXED_BASE))
    try:
        r.call(call)                   # never answers
    except IOError:
        pass
    t = SerialT(r.s)
    time.sleep(0.1)
    r.s.reset_input_buffer()
    st, a, v = cmd(t, "P")
    if v != VERSION or a != entry:
        raise SystemExit("flasher ping: unexpected %#x/%#x" % (a, v))
    log("flasher running (v%d)" % v)
    return t


def get_flasher(log=print):
    r, in_fl = open_radio()
    if in_fl:
        log("flasher already running")
        t = SerialT(r.s)
        cmd(t, "P")
        return r, t
    return r, start_flasher(r, log)


def wait_app(log=print, timeout=40):
    from radio import Radio
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(2)
        try:
            r = Radio()
        except (SystemExit, OSError, Exception):
            continue
        try:
            r.peek(APP, 4)
            log("app is back with the debug channel (%.0f s)" % (time.time() - t0))
            return True
        except Exception:
            pass
        finally:
            try:
                r.s.close(); r.lock.close()
            except Exception:
                pass
    log("no debug channel answering after %d s (an image without it, or the app did not start: "
        "PTT+PF3 recovery)" % timeout)
    return False


def reset(r, t, log=print):
    cmd(t, "X")
    log("reset sent")
    try:
        r.s.close(); r.lock.close()
    except Exception:
        pass
    return wait_app(log)


def do_scratch(args):
    a = 0x080F4000
    r, t = get_flasher()
    if cmd(t, "C", a)[2] != crc(b"\xff" * BLOCK):
        raise SystemExit("scratch block %#x is not blank on this radio: refused" % a)
    pat = bytes((i * 7 + (i >> 8)) & 0xFF for i in range(BLOCK))
    write_block(t, a, pat)
    print("write pattern:", "crc ok" if cmd(t, "C", a)[2] == crc(pat) else "CRC MISMATCH")
    write_block(t, a, b"\xff" * BLOCK)
    print("restore blank:", "crc ok" if cmd(t, "C", a)[2] == crc(b"\xff" * BLOCK) else "CRC MISMATCH")
    st, _, _ = cmd(t, "B", a, 0)
    t.send(pat)
    print("bad data CRC rejected:", "yes" if parse(t.recv(), "D")[0] == 1 else "NO")
    for bad in (0x08000000, 0x08003000, 0x080F5000, 0x08004800):
        st = cmd(t, "B", bad, 0)[0]
        print("block %#x refused: %s" % (bad, "yes" if st == 2 else "NO (status %d)" % st))
        if st == 0:
            raise SystemExit("flasher accepted a forbidden block; stop and investigate")
    print("flasher left running: `selfflash.py reset` (or verify/flash)")


# ---------------- emulation ----------------
class Emu:
    """flasher.c under unicorn with models of the USB device peripheral (EPnR toggle/clear semantics,
    PMA at 2x stride, bulk EP3 OUT / EP1 IN) and the flash controller (lock/keys, PG/PER/START,
    program-only-when-erased, page erase; bank1 page size configurable). Any write outside what real
    hardware would accept, or into the bootloader / app-managed area, is recorded in .violations."""

    def __init__(self, flash, base=FIXED_BASE, page1=0x1000):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_WRITE
        import unicorn.arm_const as A
        self.A = A
        self.blob, self.entry = build(base)
        u = self.u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        u.mem_map(0x08000000, 0x100000)
        u.mem_write(0x08000000, bytes(flash))
        u.mem_map(0x20000000, 0x18000)
        u.mem_write(base, self.blob)
        u.mem_map(0x40000000, 0x5000)
        u.mmio_map(0x40005000, 0x1000, self._usb_r, None, self._usb_w, None)
        u.mem_map(0x40006000, 0x1000)
        u.mem_map(0x40007000, 0x1B000)
        u.mmio_map(0x40022000, 0x1000, self._fmc_r, None, self._fmc_w, None)
        u.mem_map(0x40023000, 0xD000)
        u.mmio_map(0xE000E000, 0x1000, lambda *a: 0, None, self._scb_w, None)
        u.hook_add(UC_HOOK_MEM_WRITE, self._flash_w, begin=0x08000000, end=0x080FFFFF)
        self.page1 = page1
        self.violations, self.replies, self.queue = [], [], []
        self.reset = False
        self.erases = []
        self.epr = {0: 0x7220, 1: 0x0021, 2: 0x0622, 3: 0x2003}  # EP3 RX NAK (app consumed the call)
        self.idle = 0
        # buffer table at 0: EP1 TX @0x40, EP3 RX @0x80 (64 B)
        self._pma_w16(8 * 1 + 0, 0x40)
        self._pma_w16(0, 0x140)
        self._pma_w16(4, 0x100)
        self._pma_w16(6, 0x8400)
        self.ep0_queue, self.ep0_replies = [], []
        self._pma_w16(8 * 3 + 4, 0x80)
        self._pma_w16(8 * 3 + 6, 0x8400)
        self.fmc = {0: dict(lk=1, key=0, ctl=0, stat=0, addr=0), 0x40: dict(lk=1, key=0, ctl=0, stat=0, addr=0)}
        self.pc = self.entry
        u.reg_write(A.UC_ARM_REG_SP, 0x20010000)

    # PMA helpers (byte offset -> 16-bit at 32-bit stride)
    def _pma_w16(self, off, v):
        self.u.mem_write(0x40006000 + 2 * off, struct.pack("<H", v & 0xFFFF))

    def _pma_r16(self, off):
        return struct.unpack("<H", self.u.mem_read(0x40006000 + 2 * off, 2))[0]

    def _usb_r(self, u, off, size, _):
        off += 0x40005000
        if off == 0x40005C50:
            return 0
        n = (off - 0x40005C00) // 4
        if 0 <= n < 8:
            v = self.epr.get(n, 0)
            if n == 0 and not v & 0x8000 and v & 0x3000 == 0x3000 and self.ep0_queue:
                setup, pkt = self.ep0_queue.pop(0)
                for i in range(0, len(pkt), 2):
                    self._pma_w16(0x100 + i, pkt[i] | ((pkt[i + 1] if i + 1 < len(pkt) else 0) << 8))
                self._pma_w16(6, 0x8400 | len(pkt))
                v = (v & ~0x3800) | 0x2000 | 0x8000 | (0x0800 if setup else 0)
                self.epr[0] = v
                self.idle = 0
            if n == 3 and not v & 0x8000 and v & 0x3000 == 0x3000:
                if self.queue:
                    pkt = self.queue.pop(0)
                    for i in range(0, len(pkt), 2):
                        self._pma_w16(0x80 + i, pkt[i] | ((pkt[i + 1] if i + 1 < len(pkt) else 0) << 8))
                    self._pma_w16(8 * 3 + 6, 0x8400 | len(pkt))
                    v = (v & ~0x3000) | 0x2000 | 0x8000      # NAK + CTR_RX
                    v ^= 0x4000                              # DTOG_RX
                    self.epr[3] = v
                    self.idle = 0
                else:
                    self.idle += 1
                    if self.idle > 2000:
                        u.emu_stop()
            return v
        return 0

    def _usb_w(self, u, off, size, val, _):
        off += 0x40005000
        n = (off - 0x40005C00) // 4
        if not 0 <= n < 8:
            return
        old = self.epr.get(n, 0)
        new = old & (0x8000 | 0x0080 | 0x0800)            # CTR_RX, CTR_TX, SETUP (read-only)
        if not val & 0x8000:
            new &= ~0x8000
        if not val & 0x0080:
            new &= ~0x0080
        new |= val & 0x070F                               # EP_TYPE, EP_KIND, EA
        tog = val & 0x7070                                # DTOG/STAT RX+TX toggle bits
        new |= (old & 0x7070) ^ tog
        if (new & 0x060F) != (old & 0x060F):
            self.violations.append("EP%dR type/addr changed %#x -> %#x" % (n, old, new))
        if n == 1 and new & 0x30 == 0x30:                 # IN armed: host collects it
            cnt = self._pma_r16(8 * 1 + 2) & 0x3FF
            addr = self._pma_r16(8 * 1)
            data = b"".join(struct.pack("<H", self._pma_r16(addr + i)) for i in range(0, cnt, 2))[:cnt]
            self.replies.append(data)
            new = (new & ~0x30) | 0x20 | 0x80
            new ^= 0x40
            # (no emu_stop here: unicorn re-executes a store stopped inside its MMIO callback;
            # the run ends at the next idle EP3R poll, where re-executing the load is harmless)
        if n == 0 and new & 0x30 == 0x30:
            cnt = self._pma_r16(2) & 0x3FF
            self.ep0_replies.append(
                b"".join(struct.pack("<H", self._pma_r16(0x140 + i)) for i in range(0, cnt, 2))[:cnt])
            new = (new & ~0x30) | 0x20 | 0x80
        if n not in (0, 1, 3) and new != old:
            self.violations.append("EP%dR touched" % n)
        self.epr[n] = new

    def _fmc_r(self, u, off, size, _):
        b = 0x40 if off >= 0x40 else 0
        f = self.fmc[b]
        o = off - b
        if o == 0x10:
            return f["ctl"] | (f["lk"] << 7)
        if o == 0x0C:
            return f["stat"]
        if o == 0x14:
            return f["addr"]
        return 0

    def _fmc_w(self, u, off, size, val, _):
        b = 0x40 if off >= 0x40 else 0
        f = self.fmc[b]
        o = off - b
        if o == 0x04:
            if f["key"] == 0 and val == 0x45670123:
                f["key"] = 1
            elif f["key"] == 1 and val == 0xCDEF89AB:
                f["lk"], f["key"] = 0, 0
            else:
                self.violations.append("bad key sequence bank %#x" % b)
        elif o == 0x0C:
            f["stat"] &= ~(val & 0x34)
        elif o == 0x14:
            if f["lk"]:
                self.violations.append("ADDR write while locked")
            f["addr"] = val
        elif o == 0x10:
            if val & 0x80:
                f["lk"] = 1
            if f["lk"] and val & 0x47:
                self.violations.append("CTL %#x while locked" % val)
                return
            if val & 0x40 and val & 2:
                a = f["addr"]
                ps = 0x800 if b == 0 else self.page1
                lo = a & ~(ps - 1)
                if not (APP <= lo and lo + ps <= FL_HI) or (a >= 0x08080000) != bool(b):
                    self.violations.append("erase %#x (page %#x+%#x) bank %#x" % (a, lo, ps, b))
                else:
                    u.mem_write(lo, b"\xff" * ps)
                    self.erases.append(lo)
            f["ctl"] = val & 0x07

    def _flash_w(self, u, access, addr, size, val, _):
        b = 0x40 if addr >= 0x08080000 else 0
        f = self.fmc[b]
        cur = struct.unpack("<H", u.mem_read(addr & ~1, 2))[0]
        if size != 2 or addr & 1 or f["lk"] or not f["ctl"] & 1:
            self.violations.append("flash write %#x size %d (lk %d ctl %#x)" % (addr, size, f["lk"], f["ctl"]))
        elif cur != 0xFFFF:
            self.violations.append("program over non-erased %#x" % addr)
        elif not APP <= addr < FL_HI:
            self.violations.append("program outside range %#x" % addr)

    def _scb_w(self, u, off, size, val, _):
        if off == 0xD0C and val == 0x05FA0004:
            self.reset = True
            u.emu_stop()

    # transport
    def send(self, b):
        for i in range(0, len(b), 64):
            self.queue.append(b[i:i + 64])

    def recv(self):
        while not self.replies:
            self.run()
            if not self.replies and (self.reset or self.idle > 2000):
                raise FlasherError("emulated flasher idle without reply")
        return self.replies.pop(0)

    def run(self, count=400_000_000):
        self.idle = 0
        self.u.emu_start(self.pc | 1, 0xFFFFFFF0, count=count)
        self.pc = self.u.reg_read(self.A.UC_ARM_REG_PC)

    def flash(self):
        return bytes(self.u.mem_read(0x08000000, 0x100000))


def do_selftest(args):
    import random
    rnd = random.Random(1)
    blo = bytes(rnd.getrandbits(8) for _ in range(0x4000))          # stand-in bootloader
    tail = bytes(rnd.getrandbits(8) for _ in range(0x100000 - (FL_HI - 0x08000000)))  # app-managed etc.
    if args.images:
        a, b = (load_image(p) for p in args.images)
    else:
        a = bytes(rnd.getrandbits(8) for _ in range(FL_HI - APP))
        b = bytearray(a)
        for off in (0, 0x123, 0x8000, 0x7C000, 0x7C001, FL_HI - APP - 2, 0x60000):  # incl. bank0/1 edges
            b[off] ^= 0x5A
        b[0x90000:0x91000] = b"\xff" * 0x1000                          # a block that becomes blank
        b = bytes(b)
    ok = True
    for page1 in (0x1000, 0x800):
        e = Emu(blo + a + tail, page1=page1)
        t = e
        st, ent, ver = cmd(t, "P")
        assert ver == VERSION and ent == e.entry, (ent, ver)
        t.send(bytes([0xD0, 0x64, 4, 0]) + struct.pack("<I", APP))     # a debug-channel packet
        assert parse(t.recv(), "?")[0] == 0xFF
        # what cdc_acm sends on close + reopen: SET_CONTROL_LINE_STATE, SET_LINE_CODING (+7 data bytes),
        # GET_LINE_CODING (+ host's status ZLP), SET_CONTROL_LINE_STATE
        e.ep0_queue += [(1, bytes.fromhex("2122000000000000")), (1, bytes.fromhex("2120000000000700")),
                        (0, bytes.fromhex("00c20100000008")), (1, bytes.fromhex("a121000000000700")),
                        (0, b""), (1, bytes.fromhex("2122030000000000"))]
        cmd(t, "P")
        assert e.ep0_replies == [b"", b"", bytes.fromhex("00c20100000008"), b""], e.ep0_replies
        for bad in (0x08000000, 0x08003000, FL_HI, 0x08004800, 0x08100000):
            assert cmd(t, "B", bad, 0)[0] == 2, hex(bad)
        assert cmd(t, "C", 0x08000000)[2] == crc(blo[:BLOCK])
        # corrupted data: refused, nothing written
        st, _, _ = cmd(t, "B", 0x08010000, crc(b"x" * BLOCK))
        t.send(b"y" * BLOCK)
        assert parse(t.recv(), "D")[0] == 1
        nblk = sum(a[i:i + BLOCK] != b[i:i + BLOCK] for i in range(0, len(a), BLOCK))
        n = flash_image(t, b, log=lambda *x: None)
        assert n == nblk, (n, nblk)
        assert not verify(t, b)
        fl = e.flash()
        good = (fl[:0x4000] == blo and fl[0x4000:FL_HI - 0x08000000] == b
                and fl[FL_HI - 0x08000000:] == tail and not e.violations)
        e.erases.clear()                     # rewriting identical data: erased + reprogrammed
        write_block(t, APP, b[:BLOCK])
        assert len(e.erases) == 2 and e.flash()[0x4000:0x5000] == b[:BLOCK]
        cmd(t, "X")
        good = good and e.reset
        print("  %s bank1 page %#x: %d blocks written, flash %s, violations %s, reset %s" % (
            "ok  " if good else "FAIL", page1, n, "matches" if fl[0x4000:FL_HI - 0x08000000] == b else "DIFFERS",
            e.violations[:3] or "none", e.reset))
        ok &= good
    print("flasher %d bytes" % len(e.blob))
    sys.exit(0 if ok else 1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("image")
    sub.add_parser("enter")
    sub.add_parser("reset")
    sub.add_parser("scratch")
    s = sub.add_parser("selftest")
    s.add_argument("images", nargs="*")
    args = p.parse_args()
    if args.cmd == "selftest":
        if len(args.images) not in (0, 2):
            raise SystemExit("selftest takes zero or two images")
        return do_selftest(args)
    if args.cmd == "scratch":
        return do_scratch(args)
    r, t = get_flasher()
    if args.cmd == "verify":
        bad = verify(t, load_image(args.image))
        print("verify: %s" % ("all blocks match" if not bad else "differs at " + ", ".join(hex(x) for x in bad)))
    elif args.cmd == "reset":
        reset(r, t)
    elif args.cmd == "enter":
        print("flasher running; next: verify IMAGE / reset, or tools/flash.py IMAGE")


if __name__ == "__main__":
    main()
