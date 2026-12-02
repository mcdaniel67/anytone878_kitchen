# Agent entry point (CLAUDE.md; AGENTS.md is a symlink to this file)

Firmware kitchen for the AnyTone AT-D878UV: build, flash, live-debug and reverse engineer its
firmware. The human owner points you at it and asks for things.

- **Read `OVERVIEW.md` first.** It's the dense map of the firmware and the harness, and it has
  rules for keeping it current: revise it as things change, and don't let it turn into a changelog.
- `README.md` is the owner's pitch to humans: **don't edit it** unless asked. Agent-written docs go
  in `docs/` (`docs/setup.md`: setup and internals; `docs/features.md`: user guide per feature).
- Run Python as `.venv/bin/python` (`-I` for the builders), never the system python.
- Never commit firmware, builds or radio dumps (`firmware/`, `out/`, `work/` are git-ignored for
  that reason). The vendor firmware is copyrighted, and dumps hold personal data.

## Bootstrapping a fresh checkout

Check what already exists (`.venv/`, `firmware/*.CDD`, `out/`, `work/ghidra`, `scripts/ghidractl
status`) and do only what's missing. `docs/setup.md` "Requirements" and "Setup" have the commands. In order:

1. **System packages:** python3 (3.10+), clang, curl. Ask the owner before installing anything with
   sudo.
2. **`scripts/setup_venv.sh`.** It works without Ghidra.
3. **Firmware:** the owner supplies the vendor package (zip or folder), and
   `scripts/get_firmware.py` checks it by hash. You can't download it for them: it's copyrighted
   and sits behind distributor pages.
4. **Baseline:** `patches/mkpatch_bandunlock.py uv`, then `patches/mkpatch_debug.py`. After that,
   `patches/modbuild.py <mods…> selfflash` for flashable images.
5. **`scripts/selftest.sh`** should end with ALL PASSED. Without the Ghidra service it skips the API
   checks.
6. **Only for reverse engineering:**
   - Ghidra 12.1.x (GitHub release zip, needs JDK 21), with `GHIDRA_INSTALL_DIR` pointing at it.
   - Rerun `setup_venv.sh` to add pyghidra.
   - `scripts/fetch_refs.sh`, then `scripts/bootstrap.sh` (~4 min), then `scripts/ghidractl start`.
   - Ghidra rejects project paths that have a component starting with `.`.
7. **Radio:**
   - The cable shows up as `/dev/ttyACM0`; the user needs `dialout` group access.
   - Back up the NAND before the first flash: `tools/radio.py dump`.
   - The first flash goes through the bootloader (`tools/flash.py out/<build>` prompts for
     PTT+PF3). Once the radio runs an image with `selfflash`, flashing is buttonless.

## Working rules that bite

- Anything that transmits needs the owner's go-ahead: their license, their callsign. Before keying,
  check the frequency, the repeater offset and the channel mode.
- Don't send keys or retune while the owner may be using the radio. RAM pokes are temporary;
  NAND writes are not.
- Name what you learn as you go (`tools/ren.py`, `tools/globname.py`; see OVERVIEW). `annotations/`
  is shared with collaborators.
