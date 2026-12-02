# Setup and internals

For humans who want the details, and for your agent.

**Agents:** start with `CLAUDE.md` (also `AGENTS.md`): bootstrap order, house rules. Then `OVERVIEW.md`, and keep it up to date as you work; it has the rules.

Tools for reverse engineering and modifying the firmware of the AnyTone AT-D878UV (and D878UVII)
DMR/analog handhelds, from Linux:

- **A scripted Ghidra project**: one command imports the stock V4.00 firmware and applies all
  shared annotations (~700 function names, ~60 typed RAM globals, memory map, recovered functions),
  so the decompiler reads `if (screen_id == 0xd) menu_open();` instead of `*DAT_08011204 == '\r'`.
- **A headless Ghidra service** with a small HTTP API, and command-line tools on top of it
  (decompile, xrefs, call sweeps, menu maps, renaming) that work well from scripts and LLM agents.
- **Patch builders** that assemble, place and **emulate** firmware patches before writing an image:
  band unlock (region 1) and a USB debug channel (RAM peek/poke/function call/key injection on the
  running radio) form the baseline; everything else is a **mod** written in C, with its own code,
  RAM, hooks and emulation test, placed in a dedicated area after the stock image
  (`patches/modbuild.py`, `docs/mods.md`).
- **`tools/radio.py`**: talks to the radio over the programming cable: flash firmware, dump the
  SPI NAND, and (with the debug patch) inspect and drive it live.

Written knowledge lives in `docs/`: the RAM debug channel (`debug_channel.md`), the PC/USB
protocol (`pc_link.md`), the menu/UI engine (`ui.md`), the band-unlock patch (`patch.md`), mods
(`mods.md`), APRS and the KISS TNC (`aprs.md`), transmit audio over USB (`tx_audio.md`). `OVERVIEW.md` is a dense map of the whole
firmware (hardware, tasks, RF, DMR chip protocol), written for AI coding agents but useful to humans.

> **The firmware is not included.** It's AnyTone's copyright. Everyone uses their own copy of the
> official V4.00 package; the scripts verify it by hash. Nothing derived from it (Ghidra project,
> builds, decompiles, radio dumps) is committed either; see `.gitignore`.

## Requirements

- Linux, Python 3.10+, `curl`, `clang` (any recent version; compiles mods); `pdftotext` (poppler-utils) for the reference docs.
- The stock firmware package (AnyTone D878UV V4.00, 2025-07-25), which you supply yourself: see `firmware/README.md`.
- For radio work: the AnyTone USB programming cable, and read/write access to the serial device
  (see [Serial port access](#serial-port-access-linux) below).
- For reverse engineering only: **Ghidra 12.1.x** (release zip from
  github.com/NationalSecurityAgency/ghidra, unzipped to `~/opt/ghidra_12.1.4_PUBLIC` or anywhere
  with `GHIDRA_INSTALL_DIR` pointing at it) and a **JDK 21**. Building mods, flashing and live
  debugging don't need Ghidra.
- Optional: the GhidraMCP extension (LaurieWired, 2.x) if you want Ghidra as an MCP server for an
  AI assistant (`.mcp.json` is local; the harness itself doesn't need it).

## Serial port access (Linux)

The radio shows up as a USB serial port, normally `/dev/ttyACM0`. All the tools (`radio.py`,
`flash.py`, `kiss.py`, ...) need to read and write it as your normal user. Never run them with sudo.

**1. See who owns the port** (with the radio plugged in and switched on):

```sh
ls -l /dev/ttyACM*        # crw-rw---- 1 root dialout ... /dev/ttyACM0
```

The group is `dialout` on Debian, Ubuntu, Mint and Fedora, and `uucp` on Arch and Manjaro.

**2. Join that group, then log out and back in:**

```sh
sudo usermod -aG dialout "$USER"     # Arch/Manjaro: uucp instead of dialout
```

Group changes only take effect in a new login session. A reboot also works. To try it in the
current terminal without logging out, run `newgrp dialout`. Then check:

```sh
id -nG | grep -wE 'dialout|uucp'
.venv/bin/python -c "import serial; serial.Serial('/dev/ttyACM0'); print('ok')"
```

**3. Recommended: a udev rule** for a fixed group, desktop-user access and no ModemManager probing.
ModemManager (installed on most desktop distros) sends AT commands to every new `ttyACM` port,
which can hold the port busy for several seconds right after the radio connects.

```sh
sudo tee /etc/udev/rules.d/99-anytone-d878.rules <<'RULE'
# AnyTone D878UV (GD32 USB CDC, 28e9:018a): app and bootloader enumerate the same
SUBSYSTEM=="tty", ATTRS{idVendor}=="28e9", ATTRS{idProduct}=="018a", MODE="0660", GROUP="dialout", TAG+="uaccess", ENV{ID_MM_DEVICE_IGNORE}="1"
RULE
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Use `GROUP="uucp"` on Arch. `TAG+="uaccess"` also gives the logged-in desktop user access without
the group. `28e9:018a` is GigaDevice's generic ID, so the rule also matches other GD32 USB serial
gadgets. That's harmless.

**Troubleshooting**

- *Permission denied*: you haven't logged out and back in since `usermod` (check `id -nG`).
- *Device or resource busy*: another program has the port open (`fuser -v /dev/ttyACM0`). Usually
  it's the CPS under Wine, a serial terminal, a running `kiss.py`, or ModemManager (see step 3).
- *No `/dev/ttyACM0`*: the radio is off, or the cable is a charge-only one (`lsusb | grep 28e9`).
  If it shows up as `ttyACM1` (another CDC device took `ttyACM0`), set `export D878_PORT=/dev/ttyACM1`.

## Setup

Build, flash and debug (no Ghidra):

```sh
scripts/setup_venv.sh                      # .venv: capstone, keystone, unicorn, pyserial
scripts/get_firmware.py ~/Downloads/D878UV*.zip   # -> firmware/, hash-checked
.venv/bin/python -I patches/mkpatch_bandunlock.py uv   # baseline, step 1: band unlock
.venv/bin/python -I patches/mkpatch_debug.py           # baseline, step 2: debug channel
.venv/bin/python -I patches/modbuild.py tnc scope knobmenu selfflash   # baseline + mods
scripts/selftest.sh                        # rebuilds everything to pinned hashes; ALL PASSED
```

Reverse engineering, on top of that:

```sh
export GHIDRA_INSTALL_DIR=~/opt/ghidra_12.1.4_PUBLIC
scripts/setup_venv.sh                      # again: adds pyghidra from your Ghidra install
scripts/fetch_refs.sh                      # public datasheets -> docs/ref/ (optional, recommended)
scripts/bootstrap.sh                       # -> work/ghidra, fully annotated (~4 min)
                                           # (or: scripts/project_pack.sh import <shared .gzf>)
scripts/ghidractl start                    # harness API on 127.0.0.1:8081
scripts/selftest.sh                        # now also checks the API
```

Ghidra refuses project paths with a directory starting with `.` (e.g. a clone under `~/.cache`):
keep the checkout, or the project directory you pass to `bootstrap.sh`, on a plain path.

The expected firmware files and hashes are listed in `firmware/README.md` and `tools/hcfg.py`.

**Getting a radio onto the harness** (once): back up the NAND first (`tools/radio.py dump`, see
Radio safety), then flash a build that includes `selfflash` in bootloader mode: `tools/flash.py
out/<build>` asks you to power on holding PTT + PF3. From then on every flash is buttonless.

## Everyday use

```sh
tools/dec.py 40 0x08044cf2         # compact decompile
tools/decr.py menu_open_addr...    # full decompile
tools/fnprofile.py 3 0x0800d8a8    # what is this function about? (callees, strings, menus)
tools/trace.py aprs_rx_frame_byte  # callers, callees, globals touched, decompile (+ unnamed callees)
tools/xrefs.py -w screen_id        # who writes a global (names or addresses)
tools/globname.py 20000F4A aprs_rx_frame_ready u8 "comment"   # name a global, live + globals.txt
tools/ramref.py 0x20000951         # who touches screen_id (-r N: also as a struct field)
tools/txaudio.py --tts "N0CALL test" --yes   # transmit audio through the USB link (docs/tx_audio.md)
tools/callsweep.py 0x0807A6FC      # every AT1846S register write with its constant args
echo "0807bb12 adc_dma_init" | tools/ren.py   # rename, then:
tools/names_snapshot.py            # record names in annotations/names.txt
```

To run a Ghidra script on the project, stop the service first (`scripts/ghidractl stop`), run
`$GHIDRA_INSTALL_DIR/support/analyzeHeadless work/ghidra d878 -process D878UV_V4.00.bin -noanalysis
-scriptPath ghidra_scripts -postScript Script.java args...`, then start it again. Using the Ghidra
GUI is fine too: open `work/ghidra/d878.gpr` while the service is stopped.

## Radio safety

- Back up first: `tools/radio.py dump out/nand_backup.bin` reads the whole SPI NAND (codeplug,
  calibration/factory block, contacts) in about 15 minutes. It's read-only. The dump contains your
  personal data: keep it out of the repo (it is, under `out/`).
- Flashing: power on holding **PTT + PF3** (red LED blinks; this is the bootloader, which stays
  intact), then `tools/flash.py out/<build>` (it detects bootloader mode itself). A bad image can be fixed the
  same way with the stock `.CDD`. Don't do the PTT+PF1 "Initialize" step unless the radio asks;
  it resets settings and channels.
- **Flashing without buttons** (radio already runs a build with the `selfflash` mod, e.g.
  `patches/modbuild.py tnc scope knobmenu selfflash`): the same `tools/flash.py out/<build>`. Rewrites only the 4 KB blocks that changed
  (`--all`: every block, ~35 s), verifies everything, then reboots. The app stops while it runs; if
  the host side dies mid-way, rerun the same command (it resumes). The bootloader is never touched,
  so PTT+PF3 always remains the way back. It refuses an image without the debug channel or the selfflash mod unless you
  pass `--no-selfflash-ok` (after that, only PTT+PF3 flashing works). `--boot` forces PTT+PF3 mode.
- Live debugging needs the debug-channel firmware: see `docs/debug_channel.md` (build, flash,
  `radio.py peek/poke/call/key/screen`, wire format).
- `radio.py` refuses writes outside RAM and requires `--yes` for anything that changes the radio.
  The `Y` PC command keys the transmitter; nothing in the harness sends it.
- The band-unlock patch opens TX too. Transmit only where your license allows, into a proper
  antenna or dummy load; the PA and harmonic filters are only designed for the stock bands.

## Working together

- **`annotations/` is the shared brain**, all plain text so git can merge it: `names.txt`
  (function names), `functions.txt` (exact function boundaries), `globals.txt` (RAM variable
  names/types) and `comments.txt`. Your local Ghidra project is rebuilt from them, so everyone's
  project is identical. After renaming, run `tools/names_snapshot.py` (writes names + functions);
  name globals with `tools/globname.py` (applies live and updates `globals.txt`; after a `git pull`,
  `tools/globname.py --apply` brings your project up to date); export
  comments with `ghidra_scripts/ExportComments.java`.
- **Skipping the bootstrap:** `scripts/project_pack.sh export` writes the analyzed project as a
  `.gzf`; the other person runs `scripts/project_pack.sh import file.gzf`. A `.gzf` contains the
  whole firmware image, so pass it privately to someone who has their own firmware copy, never
  via the repo. Merge work through `annotations/`, not by swapping project files.
- Write findings into `docs/` (human write-ups) and `OVERVIEW.md` (the dense map). Describe
  how things work, not the story of finding them.
- Every patch builder must refuse anything but the exact stock image, assert the bytes it
  replaces, prove its patch space is unreferenced (`patches/bandunlock_sigs.unsafe_refs`) and
  emulate its code under unicorn before writing. Add its pinned output hash to
  `scripts/selftest.sh`.
- Commit newly mapped functions and globals (`annotations/`) regularly, not just at the end.
- Run `scripts/selftest.sh` before pushing.

## Layout

```
annotations/     names.txt, globals.txt  (shared RE knowledge)
docs/            debug_channel.md, pc_link.md, ui.md, patch.md, stdperiph_order.txt; docs/ref/ = fetched datasheets (ignored)
ghidra_scripts/  Java scripts: bootstrap pipeline + utilities
patches/         patch builders (+ signature/reference-safety helpers)
scripts/         setup_venv, get_firmware, fetch_refs, bootstrap, ghidractl/ghidra_serve, selftest
tools/           Python CLIs (hcfg.py = config, gh.py = API client, radio.py = radio I/O)
firmware/  work/  out/  vendor/   local only (git-ignored)
```

