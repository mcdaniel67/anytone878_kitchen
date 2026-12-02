#!/usr/bin/env python3
"""flash.py : the one firmware flashing tool. Picks the method from what's on the port.

    flash.py IMAGE [--all] [--boot] [--no-selfflash-ok]

IMAGE = a patches/modbuild.py build: its output directory, its .bin, or its .CDD (the .CDD/.CDI/.spi
trio must sit next to it for bootloader mode).

  1. A flasher already running (an earlier run died)        -> resume it
  2. The app with the debug channel and the selfflash mod   -> self-flash: no buttons, only changed 4 KB
                                                               blocks, verify, reset (tools/selfflash.py)
  3. Otherwise                                              -> bootloader mode: asks you to power on
                                                               holding PTT+PF3, waits for it, uploads the
                                                               whole .CDD, then verifies via self-flash if
                                                               the new image supports it

Probe order (never sends UPDATE to a running app first): a debug peek (our app answers it, a running
flasher answers "SF?"), then UPDATE + 02 (only the bootloader answers 02 with its identity; the app
ignores 02 outside a session). The bootloader and the app enumerate identically (28e9:018a, same strings).

Refuses an image without the debug channel or the selfflash mod (after it, only bootloader flashing
works) unless --no-selfflash-ok. --all rewrites every block when self-flashing; --boot forces bootloader
mode (testing, or when self-flash is broken).
"""
import argparse
import struct
import sys
import time
from pathlib import Path

import selfflash as SF
from radio import Radio

SPI_LEN, CDI_LEN = 51, 278
DBG_P3 = bytes.fromhex("86f7bffa")    # baseline debug v2: task_p3's bl -> dbg_link_step at SF.P3_SITE
FAST_HOLE = (0x080078EC, 0x08007B28)  # dbg_fast's home (patches/mkpatch_debug.py), same on every model


def bl_target(img, site):
    """Target of a Thumb-2 BL at `site`, or None."""
    o = site - SF.APP
    h1, h2 = struct.unpack_from("<HH", img, o)
    if h1 & 0xF800 != 0xF000 or h2 & 0xD000 != 0xD000:
        return None
    s = (h1 >> 10) & 1
    j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
    i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
    off = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
    if s:
        off -= 1 << 25
    return site + 4 + off


def has_debug_channel(img):
    """task_p3's call to usb_pc_link_step redirected into dbg_fast (UV site, or the UVII site)."""
    for site in SF.P3_SITES:
        t = bl_target(img, site)
        if t is not None and FAST_HOLE[0] <= t < FAST_HOLE[1]:
            return True
    return False


def find_files(arg):
    p = Path(arg)
    d = p if p.is_dir() else p.parent
    if p.is_dir():
        bins = [b for b in d.glob("*.bin")]
        if len(bins) != 1:
            raise SystemExit("%s: expected one .bin in the build directory, found %d" % (d, len(bins)))
        img_path = bins[0]
    else:
        img_path = p
    if p.suffix.upper() == ".CDD":
        cdd = p
    else:
        cdds = list(d.glob("*.CDD"))
        cdd = cdds[0] if len(cdds) == 1 else None
    img = SF.load_image(img_path)
    boot = None
    if cdd is not None:
        cdi, spi = cdd.with_suffix(".CDI"), cdd.with_suffix(".spi")
        if cdi.exists() and spi.exists():
            c, s, i = cdd.read_bytes(), spi.read_bytes(), cdi.read_bytes()
            start, size = struct.unpack_from("<II", i, 256)
            ok = (len(s) == SPI_LEN and len(i) == CDI_LEN and i[:6] == s[14:20] and size == len(c)
                  == struct.unpack_from("<I", s, 6)[0] and start == SF.APP)
            if not ok:
                raise SystemExit("%s: .CDD/.CDI/.spi don't agree" % cdd)
            k = min(len(c), len(img))                # .CDD runs to 0x080F5800, img stops at FL_HI
            if c[:k] != img[:k] or c[k:].strip(b"\xff") or img[k:].strip(b"\xff"):
                raise SystemExit("%s differs from %s" % (cdd, img_path))
            boot = dict(cdd=c, start=start, model=s[14:20], hw=s[22:26])
    return img, boot


def probe(r):
    """-> 'flasher' | 'app' (debug channel) | ('boot', ident) | None (an app without our debug channel)."""
    r.s.reset_input_buffer()
    r.s.write(bytes([0xD0, 0x64, 4, 0]) + struct.pack("<I", SF.APP))
    r.s.flush()
    r.s.timeout = 1.0
    a = r.s.read(12)
    time.sleep(0.05)
    r.s.reset_input_buffer()
    if a[:3] == b"SF?":
        return "flasher"
    if len(a) >= 9 and a[0] == 0xD0 and a[1] == 4:
        return "app"
    ident = r.boot_handshake()
    return ("boot", ident) if ident else None


def close(r):
    try:
        r.s.close(); r.lock.close()
    except Exception:
        pass


def selfflash(r, img, how, args):
    if how == "app":
        t = SF.start_flasher(r)
    else:
        print("flasher already running (resuming)")
        t = SF.SerialT(r.s)
    SF.flash_image(t, img, args.all)
    bad = SF.verify(t, img)
    if bad:
        raise SystemExit("VERIFY FAILED at %s; the flasher is still running, rerun the same command. "
                         "Do not power off." % ", ".join(hex(a) for a in bad[:8]))
    print("verified all %d blocks" % ((SF.FL_HI - SF.APP) // SF.BLOCK))
    SF.reset(r, t)


def wait_boot(r, boot, timeout=180):
    print("bootloader mode needed: power the radio off, then power it on holding PTT + PF3 "
          "(red LED blinks). Waiting up to %d s ..." % timeout)
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if r is None:
                r = Radio()
            how = probe(r)
            if isinstance(how, tuple):
                return r, how[1]
        except (OSError, IOError, Exception):
            close(r) if r is not None else None
            r = None
        time.sleep(2)
    raise SystemExit("no bootloader after %d s" % timeout)


def bootflash(r, img, boot, ident, args):
    if ident[1:7] != boot["model"] or ident[9:13] != boot["hw"]:
        raise SystemExit("radio %r does not match firmware %r/%r" % (ident, boot["model"], boot["hw"]))
    print("bootloader: radio %s %s, sending %d bytes" % (boot["model"].decode(), boot["hw"].decode(), len(boot["cdd"])))
    r.boot_upload(boot["cdd"], boot["start"])
    close(r)
    if not SF.image_has_selfflash(img):
        print("done; power-cycle the radio if it doesn't restart by itself (this image can't self-flash, so "
              "no readback verify)")
        return
    print("waiting for the new image to boot (power-cycle the radio if it doesn't)")
    if not SF.wait_app(timeout=90):
        raise SystemExit("the new image didn't come up with the debug channel")
    r = Radio()
    t = SF.start_flasher(r)
    bad = SF.verify(t, img)
    if bad:
        raise SystemExit("VERIFY FAILED at %s after the bootloader upload; rerun flash.py (it will self-flash "
                         "the difference)" % ", ".join(hex(a) for a in bad[:8]))
    print("verified all %d blocks" % ((SF.FL_HI - SF.APP) // SF.BLOCK))
    SF.reset(r, t)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--all", action="store_true", help="self-flash: rewrite every block")
    ap.add_argument("--boot", action="store_true", help="force bootloader mode even if self-flash is available")
    ap.add_argument("--no-selfflash-ok", action="store_true",
                    help="allow an image without the debug channel / selfflash mod")
    args = ap.parse_args()
    img, boot = find_files(args.image)
    live_ok = has_debug_channel(img)
    if not (live_ok and SF.image_has_selfflash(img)) and not args.no_selfflash_ok:
        raise SystemExit("IMAGE lacks the debug channel or the selfflash mod (patches/modbuild.py ... selfflash): "
                         "after this flash only bootloader mode works. Pass --no-selfflash-ok if intended.")
    try:
        r = Radio()
        how = probe(r)
    except (OSError, IOError):
        r, how = None, None
    if not args.boot and (how == "flasher" or (how == "app" and "selfflash" in r.mods())):
        return selfflash(r, img, how, args)
    if boot is None:
        raise SystemExit("self-flash isn't available on the running image and %s has no .CDD/.CDI/.spi next "
                         "to it for bootloader mode" % args.image)
    if isinstance(how, tuple):
        return bootflash(r, img, boot, how[1], args)
    if args.boot:
        print("--boot: using bootloader mode")
    elif how == "app":
        print("running app has the debug channel but no selfflash mod")
    else:
        print("running app has no debug channel (or nothing answered)")
    close(r) if r is not None else None
    r, ident = wait_boot(None, boot)
    bootflash(r, img, boot, ident, args)


if __name__ == "__main__":
    main()
