# Remote control over BLE (RadioHead)

The `tnc` mod (v5+) carries a small command channel next to KISS on the APRS/BT board's BLE pipe
(service `ffe1`: write `ffe3`, notify `ffe2`; see `docs/features.md` "Over Bluetooth"). It's for
the RadioHead Android app. Plain KISS (APRSdroid, `tools/ble_kiss_bridge.py`) is unaffected and
stays open; the remote commands need a login. Requires TNC mode and Bluetooth on.

## Framing

Commands are KISS SetHardware frames (`C0 06 … C0`, escaped as usual) whose payload starts with
`R`. Replies come back over BLE as the same kind of frame with payload starting `r`, sent between
APRS frames (never inside one). Commands from USB are ignored. BLE writes must stay under 100 bytes.

## Login

`R L <key[16]>` → `r L <ok>` (1 = session open, 0 = wrong key). The key is 16 random bytes in
`work/radiohead.key` (hex; created on the first `tnc` build, never committed) and is compiled into
the image. The session closes after 15 s without a command, so the app polls status about once a
second. Without a session, `S` and `K` are ignored (no reply).

Deliberately simple: the key goes over BLE in the clear once per connection. It keeps casual
nearby BLE clients away from the controls; it doesn't stop someone sniffing BLE next to you.

## Commands

| Request | Reply | Notes |
|---|---|---|
| `R S` | `r S` + rx_main u32, tx_main u32, rx_sub u32, tx_sub u32 (10 Hz units, LE), main_side u8 (0 A, 1 B), dual_watch u8, tx_on u8, squelch_open u8, rssi u8 (AT1846S reg 0x1B >> 8; 0xFF = chip busy), tnc_on u8, name_main[16], name_sub[16] | names from the channel records (+0x23), 0-padded |
| `R K <code>` | `r K <code>` | one short key press (`docs/ui.md` key codes: 0x0D Menu, 0x0E Exit, 0x0F/0x10 Up/Down, 0x11/0x12 knob, 0x13/0x14 P1/P2, 0x15–0x17 PF1–3). Codes outside 1–0x17 are refused, so PTT (0x18/0x19) can't be injected |
